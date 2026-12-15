# -*- coding: utf-8 -*-
"""客户端 auth → vault 账号库 单向同步（不依赖 wb-switch，纯本地只读客户端文件）。

目的：vault 是签到/旅行唯一的凭据来源；客户端是当前登录账号的权威来源。
客户端刷新 token 或重新登录后，本模块把新 AT/RT 回填进 vault，
这样 vault 永远不拿着被吊销的旧 refreshToken 去空刷。

只做一件事：
    ~/.workbuddy/auth/workbuddy-desktop.info  (客户端 5.13+ 新路径，信封加密)
        ↓ 解密 AT/RT
    C:\\tools\\wb-checkin\\vault.json         (按 uid 更新对应账号)

不读写 wb-switch 的任何文件，不依赖其进程/目录/旧 auth 路径。
旧的明文路径 `%LOCALAPPDATA%\\CodeBuddyExtension\\Data\\Public\\auth\\` 仅作兼容回退。

用法：
    python client_auth_sync.py            # 同步一次，打印结果
    python client_auth_sync.py --quiet    # 静默（只看退出码）
    python client_auth_sync.py --current  # 只打印客户端当前 uid
"""
import argparse
import base64
import hashlib
import json
import os
import shutil
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
VAULT = os.path.join(HERE, "vault.json")
BAK_DIR = os.path.join(HERE, "vault-backups")

NEW_AUTH = os.path.join(os.path.expanduser("~"), ".workbuddy", "auth", "workbuddy-desktop.info")
_LOCAL = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
OLD_AUTH = os.path.join(_LOCAL, "CodeBuddyExtension", "Data", "Public", "auth", "workbuddy-desktop.info")
ATREST_KEY_FILE = os.path.join(os.path.expanduser("~"), ".workbuddy", "scripts", "atrest.key")
PROTECTOR_CANDIDATES = [
    os.path.join(HERE, "protector.json"),
    os.path.join(HERE, "..", "workbuddy-travel", "protector.json"),
]


# ---------------------------------------------------------------- 解密

def _aad(suite, key_id):
    return (b"WB-AAD\x00" + b"\x01"
            + (5).to_bytes(4, "big") + b"WBEV1"
            + (6).to_bytes(4, "big") + b"sym-v1"
            + int(suite).to_bytes(4, "big")
            + (16).to_bytes(4, "big") + key_id.encode("utf-8")
            + b"\x02" + b"\x00" + b"\x00")


def _key_candidates():
    """收集本机所有可用的 at-rest 密钥（bytes），去重。"""
    secrets = []
    try:
        with open(ATREST_KEY_FILE, "r", encoding="utf-8") as f:
            s = f.read().strip()
        if s:
            secrets.append(s)
    except Exception:
        pass
    for p in PROTECTOR_CANDIDATES:
        try:
            with open(p, "r", encoding="utf-8") as f:
                s = (json.load(f).get("atRestSecretKey") or "").strip()
            if s:
                secrets.append(s)
        except Exception:
            continue
    out, seen = [], set()
    for s in secrets:
        k = hashlib.sha256(s.encode("utf-8")).digest()
        if k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _unwrap(value, keys):
    if isinstance(value, str):
        return value
    if not isinstance(value, dict) or not value.get("envelope"):
        raise ValueError("不认识的 token 字段类型")
    try:
        env = json.loads(base64.b64decode(value["envelope"]))
    except Exception as e:
        raise ValueError("信封解析失败：%r" % (e,))
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except Exception:
        raise RuntimeError("缺少 cryptography，无法解密客户端 token")
    nonce = base64.b64decode(env["nonce"])
    ct = base64.b64decode(env["ciphertext"])
    tag = base64.b64decode(env["authTag"])
    aad = _aad(env.get("suite", 1), env.get("keyId", ""))
    last = None
    for key in keys:
        try:
            return AESGCM(key).decrypt(nonce, ct + tag, aad).decode("utf-8")
        except Exception as e:  # 换下一把密钥
            last = e
    raise ValueError("当前 at-rest 密钥解不开客户端信封：%r" % (last,))


# ---------------------------------------------------------------- 读取客户端

def _read_client_raw():
    """返回 (data, path)；优先新路径，新路径不存在时兼容旧明文路径。"""
    for p in (NEW_AUTH, OLD_AUTH):
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict):
                return d, p
        except Exception:
            continue
    return None, None


def current_uid():
    """客户端当前登录账号的 uid（明文，无需解密）。"""
    d, _ = _read_client_raw()
    if not d:
        return None
    uid = (d.get("account") or {}).get("uid")
    if uid:
        return uid
    for a in d.get("accounts") or []:
        if isinstance(a, dict):
            info = a.get("account") if isinstance(a.get("account"), dict) else a
            if info.get("lastLogin") and info.get("uid"):
                return info["uid"]
    return None


def current_session():
    """返回客户端当前登录账号的完整会话信息；读不到/解不开返回 None。"""
    d, path = _read_client_raw()
    if not d:
        return None
    auth = d.get("auth") or {}
    acc = d.get("account") or {}
    if not auth.get("accessToken") or not acc.get("uid"):
        return None
    keys = _key_candidates()
    try:
        at = _unwrap(auth.get("accessToken"), keys)
        rt = _unwrap(auth.get("refreshToken"), keys) if auth.get("refreshToken") else ""
    except Exception as e:
        return {"error": str(e), "uid": acc.get("uid"), "path": path}
    nick = acc.get("nickname")
    if isinstance(nick, dict):
        try:
            nick = _unwrap(nick, keys)
        except Exception:
            nick = None
    return {
        "uid": acc.get("uid"),
        "nickname": nick if isinstance(nick, str) and nick else None,
        "type": acc.get("type"),
        "access_token": at,
        "refresh_token": rt,
        "expires_at": auth.get("expiresAt"),
        "refresh_expires_at": auth.get("refreshExpiresAt"),
        "last_refresh_at": auth.get("lastRefreshTime"),
        "domain": auth.get("domain"),
        "path": path,
    }


# ---------------------------------------------------------------- 同步进 vault

def _load_vault_file():
    try:
        with open(VAULT, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("accounts"), list):
            return d
    except Exception:
        pass
    return None


def _save_vault_file(d):
    try:
        os.makedirs(BAK_DIR, exist_ok=True)
        if os.path.exists(VAULT):
            name = "vault.%s.json" % datetime.now().strftime("%Y%m%d-%H%M%S-%f")[:-3]
            shutil.copy2(VAULT, os.path.join(BAK_DIR, name))
            olds = sorted(n for n in os.listdir(BAK_DIR) if n.startswith("vault."))
            for n in olds[:-10]:
                try:
                    os.remove(os.path.join(BAK_DIR, n))
                except Exception:
                    pass
    except Exception:
        pass
    tmp = VAULT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.replace(tmp, VAULT)


def sync_to_vault(quiet=False):
    """把客户端当前账号的最新 AT/RT 回填 vault。返回 dict(ok, changed, uid, nickname, reason)。"""
    sess = current_session()
    if not sess:
        return {"ok": False, "changed": False, "reason": "读不到客户端 auth 文件或字段不全"}
    if sess.get("error"):
        return {"ok": False, "changed": False, "uid": sess.get("uid"), "reason": sess["error"]}
    uid = sess["uid"]
    at, rt = sess["access_token"], sess["refresh_token"]

    d = _load_vault_file()
    if d is None:
        return {"ok": False, "changed": False, "uid": uid, "reason": "vault.json 不可读"}
    accounts = d["accounts"]
    hit = None
    for a in accounts:
        if a.get("uid") == uid:
            hit = a
            break

    now = int(time.time() * 1000)
    if hit is None:
        rec = {
            "nickname": sess.get("nickname") or ("uid:%s" % uid[:8]),
            "uid": uid,
            "email": "",
            "domain": sess.get("domain") or "",
            "enterprise_id": None,
            "enterprise_name": None,
            "access_token": at,
            "refresh_token": rt,
            "expires_at": sess.get("expires_at"),
            "refresh_expires_at": sess.get("refresh_expires_at"),
            "last_login_at": sess.get("last_refresh_at") or now,
            "status": "ok" if rt else "no_refresh_token",
            "alias": sess.get("nickname") or uid[:8],
            "imported_from": "client-auth-sync",
            "added_at": now,
            "updated_at": now,
        }
        accounts.append(rec)
        _save_vault_file(d)
        if not quiet:
            print("[客户端同步] 新账号入库：%s(%s)" % (rec["nickname"], uid[:8]))
        return {"ok": True, "changed": True, "uid": uid, "nickname": rec["nickname"], "added": True}

    need = (
        hit.get("access_token") != at
        or hit.get("refresh_token") != rt
        or hit.get("status") != "ok"
        or bool(hit.get("last_error"))
        or (sess.get("expires_at") and hit.get("expires_at") != sess.get("expires_at"))
        or (sess.get("refresh_expires_at") and hit.get("refresh_expires_at") != sess.get("refresh_expires_at"))
    )
    if not need:
        return {"ok": True, "changed": False, "uid": uid, "nickname": hit.get("nickname")}

    hit["access_token"] = at
    if rt:
        hit["refresh_token"] = rt
    if sess.get("expires_at"):
        hit["expires_at"] = sess["expires_at"]
    if sess.get("refresh_expires_at"):
        hit["refresh_expires_at"] = sess["refresh_expires_at"]
    if sess.get("last_refresh_at"):
        hit["last_refresh_at"] = sess["last_refresh_at"]
    hit["status"] = "ok"
    hit.pop("last_error", None)
    hit["updated_at"] = now
    _save_vault_file(d)
    if not quiet:
        print("[客户端同步] %s(%s) 最新 token 已回填 vault"
              % (hit.get("nickname") or "?", uid[:8]))
    return {"ok": True, "changed": True, "uid": uid, "nickname": hit.get("nickname")}


def main():
    ap = argparse.ArgumentParser(description="客户端 auth → vault 账号库 单向同步")
    ap.add_argument("--quiet", action="store_true", help="静默（只看退出码）")
    ap.add_argument("--current", action="store_true", help="只打印客户端当前账号 uid")
    args = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if args.current:
        print(current_uid() or "")
        return 0
    r = sync_to_vault(quiet=args.quiet)
    if not r.get("ok"):
        if not args.quiet:
            print("[客户端同步] 跳过：%s" % r.get("reason"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
