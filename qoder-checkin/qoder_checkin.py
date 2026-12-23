#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Qoder CN 每日 100 Credits 自动签到（Windows，本地读取客户端登录态）

只读本机 Qoder CN 客户端已保存的登录凭据（auth.v1.dat，DPAPI + AES-GCM 解密），
调官方 openapi.qoder.com.cn 活动接口领取每日 Credits；不写客户端文件、不上传数据。

凭据位置（本机实测 v0.6.11）：
    %APPDATA%\\com.qodercn.app.stable\\auth.v1.dat    v10 密文：token(dt-)/refreshToken(drt-)/user.id
    %APPDATA%\\com.qodercn.app.stable\\Local State     os_crypt.encrypted_key -> DPAPI -> AES-256-GCM 密钥
    %APPDATA%\\com.qodercn.app.stable\\auth.machine-id
设备标识（缺 Cosy-ClientType: 10 时服务端直接返回空活动列表）：
    客户端 installDir\\resources\\umid\\runtime-info.exe --account-stdin
    输出 machineToken / machineCode / machineType，另需 build-manifest.json 的 productVersion

接口：
    GET  https://openapi.qoder.com.cn/sash/api/v1/me/campaigns?clientType=10   （只读查活动）
    POST https://openapi.qoder.com.cn/sash/api/v1/me/campaigns/{campaignId}/claim

用法:
    python qoder_checkin.py            # 查活动 + 领取（只领 CLAIMABLE，幂等）
    python qoder_checkin.py --status   # 只查活动状态（只读，不领取）
    python qoder_checkin.py --dry-run  # 只列出将领取的活动（不发 POST）

退出码: 0 已领取/今日已领；1 失败；2 活动未下发（交给 supervisor 补跑）
依赖: pip install cryptography
"""

import argparse
import base64
import ctypes
import ctypes.wintypes as wt
import glob
import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
except ImportError:  # 运行环境缺依赖时给出可操作提示，不静默失败
    AESGCM = None

CST = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "qoder-checkin.log")
CACHE = os.path.join(HERE, ".qoder_token_cache.json")

BASE = os.environ.get("QODER_CHECKIN_BASE", "https://openapi.qoder.com.cn").rstrip("/")
CAMPAIGNS_PATH = "/sash/api/v1/me/campaigns?clientType=10"
CLAIM_PATH = "/sash/api/v1/me/campaigns/{cid}/claim"
REFRESH_PATH = "/api/v1/deviceToken/refresh"
UA = "Qoder/claim"
UMID_REL = ("resources", "umid", "runtime-info.exe")

_RISK_CACHE = None  # 进程内缓存设备头，一次运行只调一次 runtime-info.exe


def log(msg):
    line = "[%s] %s" % (datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    if sys.stdout is not None:
        try:
            print(line)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 本机登录态：auth.v1.dat（只读）
# ---------------------------------------------------------------------------
def _dpapi_unprotect(data):
    class _DataBlob(ctypes.Structure):
        _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    src = _DataBlob(len(data), ctypes.create_string_buffer(data, len(data)))
    dst = _DataBlob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(src), None, None, None, None, 0x01, ctypes.byref(dst)):
        raise OSError("DPAPI 解密失败（需同一 Windows 用户且已登录桌面）：%s" % ctypes.WinError())
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(dst.pbData)


def _appdata_roots():
    env = os.environ.get("QODER_AUTH_DIR", "").strip()
    if env:
        return [env]
    base = os.environ.get("APPDATA") or os.path.expanduser(r"~\AppData\Roaming")
    out = []
    for pat in ("com.qodercn.app.*", "com.qoder.app.*"):
        try:
            out += sorted(glob.glob(os.path.join(base, pat)), key=os.path.getmtime, reverse=True)
        except OSError:
            pass
    return out


def read_local_session():
    """解密 auth.v1.dat，返回 session dict；解不开抛 OSError/RuntimeError。"""
    if AESGCM is None:
        raise RuntimeError("缺少 cryptography，请先 pip install cryptography")
    roots = _appdata_roots()
    if not roots:
        raise RuntimeError("未找到 Qoder 客户端数据目录（%%APPDATA%%\\com.qodercn.app.*）")
    errs = []
    for root in roots:
        raw_p = os.path.join(root, "auth.v1.dat")
        state_p = os.path.join(root, "Local State")
        if not (os.path.isfile(raw_p) and os.path.isfile(state_p)):
            errs.append("%s: 缺少 auth.v1.dat 或 Local State" % os.path.basename(root))
            continue
        try:
            raw = open(raw_p, "rb").read()
            if raw[:3] != b"v10":
                raise ValueError("auth.v1.dat 格式不是 v10")
            state = json.load(open(state_p, encoding="utf-8"))
            key_blob = base64.b64decode(state["os_crypt"]["encrypted_key"])
            if key_blob[:5] != b"DPAPI":
                raise ValueError("Local State os_crypt.encrypted_key 不是 DPAPI 格式")
            key = _dpapi_unprotect(key_blob[5:])
            sess = json.loads(AESGCM(key).decrypt(raw[3:15], raw[15:], None).decode("utf-8"))
            if not sess.get("token"):
                raise ValueError("解密结果缺少 token")
            sess["_root"] = root
            return sess
        except Exception as exc:
            errs.append("%s: %s" % (os.path.basename(root), exc))
    raise RuntimeError("解不开 Qoder 本地登录态（请确认已打开并登录 Qoder CN 客户端）：" + "; ".join(errs))


def _epoch(value):
    """expiresAt 兼容 ISO 字符串 / 秒 / 毫秒时间戳。"""
    if value in (None, ""):
        return 0.0
    if isinstance(value, (int, float)):
        return float(value) / 1000.0 if value > 1e12 else float(value)
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _iso(ts):
    if not ts:
        return ""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def read_cache():
    try:
        with open(CACHE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write_cache(token, refresh, expires_at):
    try:
        tmp = CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"token": token, "refreshToken": refresh,
                       "expiresAt": _iso(expires_at), "cachedAt": int(time.time())},
                      f, ensure_ascii=False, indent=1)
        os.replace(tmp, CACHE)
    except OSError as exc:
        log("警告：写入 token 缓存失败：%s" % exc)


# ---------------------------------------------------------------------------
# 设备标识（runtime-info.exe）
# ---------------------------------------------------------------------------
def _config_dirs():
    """从 Qoder CN Launcher 的 state.ini 读取安装目录，外加常见路径/注册表。"""
    roots = []
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
    launcher = os.path.join(local, "Qoder CN", "Qoder CN Launcher")
    for ini in ("state.ini", "install.ini"):
        try:
            for ln in open(os.path.join(launcher, ini), encoding="utf-8", errors="replace"):
                ln = ln.strip()
                if ln.lower().startswith("installdir="):
                    roots.append(ln.split("=", 1)[1].strip())
        except OSError:
            pass
    roots += [
        os.path.join(local, "Programs", "Qoder CN"),
        os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "Qoder CN"),
        os.path.join(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), "Qoder CN"),
    ]
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                key = winreg.OpenKey(hive, r"Software\Microsoft\Windows\CurrentVersion\Uninstall")
            except OSError:
                continue
            try:
                count = winreg.QueryInfoKey(key)[0]
                for i in range(count):
                    try:
                        with winreg.OpenKey(key, winreg.EnumKey(key, i)) as sub:
                            name = str(winreg.QueryValueEx(sub, "DisplayName")[0]).lower()
                            loc = str(winreg.QueryValueEx(sub, "InstallLocation")[0]).strip()
                            if "qoder" in name and loc:
                                roots.append(loc)
                    except OSError:
                        continue
            finally:
                winreg.CloseKey(key)
    except Exception:
        pass
    seen, uniq = set(), []
    for r in roots:
        k = r.lower()
        if r and k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq


def _find_runtime_info():
    env = os.environ.get("QODER_UMID_EXE", "").strip()
    if env:
        return env if os.path.isfile(env) else None
    for root in _config_dirs():
        p = os.path.join(root, *UMID_REL)
        if os.path.isfile(p):
            return p
    return None


def _run_runtime_info(exe):
    try:
        p = subprocess.run([exe, "--account-stdin"], input=b"", capture_output=True,
                           timeout=40, cwd=os.path.dirname(exe))
        lines = [ln for ln in p.stdout.decode("utf-8", "replace").splitlines() if ln.strip()]
        return json.loads(lines[-1]) if lines else {}
    except Exception as exc:
        log("警告：runtime-info.exe 调用失败：%s" % exc)
        return {}


def device_headers():
    global _RISK_CACHE
    if _RISK_CACHE is not None:
        return _RISK_CACHE
    exe = _find_runtime_info()
    h = {}
    if exe:
        ri = _run_runtime_info(exe)
        arch = {"amd64": "x86_64", "x86_64": "x86_64",
                "aarch64": "aarch64", "arm64": "aarch64"}.get(platform.machine().lower(), "x86_64")
        h["Cosy-MachineOS"] = arch + "_windows"
        h["Cosy-MachineHostname"] = socket.gethostname()
        for root in _appdata_roots():
            try:
                mid = open(os.path.join(root, "auth.machine-id"), encoding="utf-8").read().strip()
                if mid:
                    h["Cosy-MachineId"] = mid
                    break
            except OSError:
                continue
        try:
            manifest = os.path.join(os.path.dirname(os.path.dirname(exe)), "build-manifest.json")
            pv = str(json.load(open(manifest, encoding="utf-8")).get("productVersion") or "").strip()
            if pv:
                h["Cosy-Version"] = pv
        except (OSError, ValueError):
            pass
        for src, dst in (("machineToken", "Cosy-MachineToken"),
                         ("machineCode", "Cosy-MachineCode"),
                         ("machineType", "Cosy-MachineType")):
            if ri.get(src):
                h[dst] = str(ri[src])
        if not ri.get("machineToken"):
            log("警告：runtime-info.exe 未返回 machineToken，活动列表可能为空")
    else:
        log("警告：未找到 runtime-info.exe（Qoder CN 安装目录 resources\\umid），活动列表可能为空")
    h["Cosy-ClientType"] = "10"
    _RISK_CACHE = h
    return h


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
def api_call(path, method="GET", token="", body=None):
    headers = {"Accept": "application/json", "User-Agent": UA}
    headers.update(device_headers())
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if method == "POST":
        headers["Content-Type"] = "application/json"
        data = json.dumps(body if body is not None else {}).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            text = resp.read().decode("utf-8", "replace")
            status = resp.status
    except urllib.error.HTTPError as exc:
        try:
            text = exc.read().decode("utf-8", "replace")
        except OSError:
            text = ""
        status = exc.code
    except Exception as exc:
        return 0, str(exc)
    try:
        return status, json.loads(text)
    except ValueError:
        return status, text


def refresh_tokens(refresh_token):
    """用 refreshToken 换新 token；成功返回 (token, refresh, expires_ts)。"""
    if not refresh_token:
        return None
    status, data = api_call(REFRESH_PATH, "POST", body={"refresh_token": refresh_token})
    if status != 200 or not isinstance(data, dict):
        log("刷新 token 失败：HTTP %s %s" % (status, str(data)[:160]))
        return None
    tok = data.get("token") or data.get("accessToken") or data.get("access_token")
    if not tok:
        log("刷新 token 响应缺少 token 字段：%s" % str(data)[:160])
        return None
    new_refresh = data.get("refreshToken") or data.get("refresh_token") or refresh_token
    exp = _epoch(data.get("expiresAt") or data.get("expires_at"))
    return tok, new_refresh, exp


# ---------------------------------------------------------------------------
# 签到流程
# ---------------------------------------------------------------------------
def _describe(c):
    benefit = c.get("benefit") or {}
    amount = benefit.get("amount")
    return "%s amount=%s status=%s" % (c.get("campaignKey") or c.get("campaignId"),
                                       amount if amount is not None else "-",
                                       c.get("claimStatus"))


def run(status_only=False, dry_run=False):
    sess = read_local_session()
    user = sess.get("user") or {}
    uid = str(user.get("id") or "")
    name = user.get("name") or uid[:8] or "Qoder账号"

    # 在客户端登录态与本地续期缓存中取有效期最新的一份 token
    auth_exp = _epoch(sess.get("expiresAt"))
    token, refresh, exp = sess.get("token"), sess.get("refreshToken") or "", auth_exp
    cache = read_cache()
    if cache.get("token"):
        cexp = _epoch(cache.get("expiresAt"))
        if cexp > exp:
            token, refresh, exp = cache["token"], cache.get("refreshToken") or refresh, cexp

    now = time.time()
    if exp and exp - now < 3600:
        r = refresh_tokens(refresh)
        if r:
            token, refresh, new_exp = r
            exp = new_exp or (time.time() + 25 * 86400)
            write_cache(token, refresh, exp)
            log("access token 临近过期，已用 refreshToken 续期")

    status, payload = api_call(CAMPAIGNS_PATH, token=token)
    if status == 401:
        r = refresh_tokens(refresh)
        if r:
            token, refresh, new_exp = r
            exp = new_exp or (time.time() + 25 * 86400)
            write_cache(token, refresh, exp)
            log("access token 被拒（401），已续期后重试")
            status, payload = api_call(CAMPAIGNS_PATH, token=token)
    if status != 200 or not isinstance(payload, dict):
        log("FAIL 查询活动失败 HTTP %s %s" % (status, str(payload)[:200]))
        return 1

    campaigns = payload.get("campaigns")
    if not isinstance(campaigns, list):
        campaigns = []
    benefits = [c for c in campaigns if isinstance(c, dict) and c.get("actionType") == "CLAIM_BENEFIT"]
    claimable = [c for c in benefits if c.get("claimStatus") == "CLAIMABLE"]

    if status_only:
        log("账号 %s (%s) 活动 %d 个：" % (name, uid[:8], len(benefits)))
        for c in benefits:
            log("  · " + _describe(c))
        return 0

    if claimable:
        if dry_run:
            for c in claimable:
                log("[dry-run] 可领取：" + _describe(c))
            return 0
        total, failed = 0.0, 0
        for c in claimable:
            cid = str(c.get("campaignId") or "")
            s2, resp = api_call(CLAIM_PATH.replace("{cid}", cid), "POST", token=token, body={})
            data = resp.get("data") if isinstance(resp, dict) and isinstance(resp.get("data"), dict) else resp
            ok = s2 == 200 and isinstance(data, dict) and data.get("status") == "CLAIMED"
            amount = ((data.get("benefit") or {}).get("amount") if isinstance(data, dict) else None) \
                or (c.get("benefit") or {}).get("amount") or 0
            if ok:
                try:
                    total += float(amount)
                except (TypeError, ValueError):
                    pass
                replayed = bool(isinstance(data, dict) and data.get("replayed"))
                log("签到成功 +%s Credits（活动 %s%s）"
                    % (("%g" % float(amount)) if amount else "?",
                       c.get("campaignKey") or cid, "，幂等重复" if replayed else ""))
            else:
                failed += 1
                log("FAIL 领取失败（活动 %s）：HTTP %s %s"
                    % (c.get("campaignKey") or cid, s2, str(resp)[:200]))
        if failed:
            log("FAIL %d/%d 个活动领取失败" % (failed, len(claimable)))
            return 1
        return 0

    now = time.time()
    claimed = [c for c in benefits if c.get("claimStatus") == "CLAIMED"
               and float(c.get("startAt") or 0) <= now < float(c.get("endAt") or 0)]
    if claimed:
        log("今日已领取（%s），不再发签到请求" % "; ".join(_describe(c) for c in claimed))
        return 0
    if not benefits:
        log("活动未下发（活动列表为空，可能未到 10:00 开放时间或活动已结束）")
        return 2
    log("暂无可领取活动（%s）" % "; ".join(_describe(c) for c in benefits))
    return 2


def main():
    ap = argparse.ArgumentParser(description="Qoder CN 每日 Credits 自动签到")
    ap.add_argument("--status", action="store_true", help="只查活动状态（只读，不领取）")
    ap.add_argument("--dry-run", action="store_true", help="只列出可领取活动（不发 POST）")
    args = ap.parse_args()
    try:
        return run(status_only=args.status, dry_run=args.dry_run)
    except Exception as exc:
        log("FAIL 未捕获异常：%r" % (exc,))
        return 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except KeyboardInterrupt:
        sys.exit(130)
