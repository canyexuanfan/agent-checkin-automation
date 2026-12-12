#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WorkBuddy 每日积分自动签到（Windows / macOS 通用，同一份脚本两边都能跑）

用法:
    Windows:  python  wb_checkin.py            # 执行签到
    macOS:    python3 wb_checkin.py
              python3 wb_checkin.py --status   # 只查状态，不签到
              python3 wb_checkin.py --verbose  # 详细输出

凭据自动按平台定位本机 WorkBuddy 客户端的 auth 文件:
    Windows  %LOCALAPPDATA%\\CodeBuddyExtension\\Data\\Public\\auth\\
    macOS    ~/Library/Application Support/CodeBuddyExtension/Data/Public/auth/
只在本地读取，不上传任何数据。

完整说明见同目录《自动领取workBuddy积分的脚本.md》。

---
出品：同城牛 · 阿may（2026-09-08）
免费供同城牛联盟成员、内部团队与学员个人自用，禁止任何形式的商用。
只读取本机 WorkBuddy 客户端已有的登录凭据调官方接口，不上传任何数据。
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = "https://copilot.tencent.com"
STATUS_URL = BASE + "/billing/meter/checkin-status"
CHECKIN_URL = BASE + "/billing/meter/daily-checkin"

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "checkin.log")


def auth_dir():
    """跨平台定位 WorkBuddy auth 目录。"""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser(
            r"~\AppData\Local"
        )
        return os.path.join(base, "CodeBuddyExtension", "Data", "Public", "auth")
    if sys.platform == "darwin":
        return os.path.expanduser(
            "~/Library/Application Support/CodeBuddyExtension/Data/Public/auth"
        )
    return os.path.expanduser("~/.config/CodeBuddyExtension/Data/Public/auth")


LOG_MAX_BYTES = 2 * 1024 * 1024  # 单文件上限 2MB，超出滚动为 .1（只留一代）


def _rotate_log(path, max_bytes=LOG_MAX_BYTES):
    """日志超限时滚动为 path.1（覆盖旧备份），避免无限增长。"""
    try:
        if not os.path.exists(path) or os.path.getsize(path) <= max_bytes:
            return
        bak = path + ".1"
        if os.path.exists(bak):
            os.remove(bak)
        os.replace(path, bak)
    except Exception:
        pass


def log(msg):
    line = "[%s] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line)
    try:
        _rotate_log(LOG_PATH)
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


DECRYPT_HELPER_DIR = os.path.dirname(os.path.abspath(__file__))  # wb_auth_decrypt.py 同目录


LOCK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".checkin.lock")
_lock_fp = None


def acquire_run_lock():
    """进程级互斥：避免「计划任务」与「supervisor 补跑」同时运行本脚本。

    用内核文件锁，进程退出自动释放，不会因崩溃留下死锁。
    返回 True=已获取；False=已有实例在跑（调用方应跳过而非报错）。
    """
    global _lock_fp
    try:
        fp = open(LOCK_PATH, "a+")
    except Exception:
        return True  # 锁文件都建不了（如目录只读）时不拦，避免误伤正常签到
    try:
        fp.seek(0)
        if fp.read(1) == "":
            fp.write("x")
            fp.flush()
        fp.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _lock_fp = fp
        return True
    except Exception:
        try:
            fp.close()
        except Exception:
            pass
        return False


def release_run_lock():
    global _lock_fp
    if _lock_fp is None:
        return
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(_lock_fp.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(_lock_fp.fileno(), fcntl.LOCK_UN)
    except Exception:
        pass
    try:
        _lock_fp.close()
    except Exception:
        pass
    _lock_fp = None


class CredentialDecryptError(RuntimeError):
    """凭据解密失败（缺密钥/密钥过期/缺依赖）。

    与「身份失效」区分开：这类错误是部署问题，不该触发回退到另一个身份，
    否则会静默签成 .ai 那个账号，而主号漏签且日志看不出异常。
    """


def _unwrap_token(value):
    """兼容新旧 auth 格式：明文字符串直接返回；{\"$wbEncrypted\":1,...} 信封自动解密。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        if DECRYPT_HELPER_DIR not in sys.path:
            sys.path.insert(0, DECRYPT_HELPER_DIR)
        try:
            from wb_auth_decrypt import unwrap
        except ImportError:
            raise CredentialDecryptError(
                "凭据是加密信封，但同目录缺少 wb_auth_decrypt.py。\n"
                "  请确认它与本脚本放在同一目录（仓库 workbuddy-checkin/ 下有）。\n"
                "  若已存在仍报此错，说明该文件依赖的 cryptography 未安装。"
            )
        try:
            return unwrap(value)
        except Exception as e:
            msg = str(e)
            # 底层已给出具体原因（缺密钥/缺依赖）时不再重复提示，避免两层包装堆叠
            hint = ""
            if "protector.json" not in msg and "cryptography" not in msg:
                hint = ("\n  常见原因：客户端换了加密密钥。"
                        "请重跑 mem_scan.py 重新提取（或运行 install_windows.ps1，它会自动判断并重扫）。")
            raise CredentialDecryptError("凭据解密失败：%s%s" % (msg, hint))
    raise RuntimeError("无法识别的 accessToken 类型: %s" % type(value).__name__)


# 客户端可能有多个身份文件：
#   workbuddy-desktop.info     主身份（www.codebuddy.cn，token 为加密信封）
#   workbuddy-desktop-ai.info  .ai 身份（www.workbuddy.ai，有时是明文 JWT）
# 按顺序尝试，取第一个能拿到 token+uid 且未过期的。
INFO_CANDIDATES = ("workbuddy-desktop.info", "workbuddy-desktop-ai.info")


def _load_one_info(info_path):
    """从单个 info 文件解析出 (token, uid, nickname, expires_at)，失败抛异常。"""
    with open(info_path, encoding="utf-8") as f:
        data = json.load(f)

    account = data.get("account") or {}
    auth = data.get("auth") or {}

    # 若顶层 account 不完整，退回 accounts 里 lastLogin=true 的那个。
    # 兼容两种结构：旧的嵌套 {account:{...}, auth:{...}} 与当前的扁平 account 对象
    if not auth.get("accessToken"):
        for acc in data.get("accounts") or []:
            if not isinstance(acc, dict):
                continue
            acc_info = acc.get("account") if isinstance(acc.get("account"), dict) else acc
            acc_auth = acc.get("auth") if isinstance(acc.get("auth"), dict) else {}
            if acc_auth.get("accessToken") and acc_info.get("lastLogin"):
                account, auth = acc_info, acc_auth
                break

    token = _unwrap_token(auth.get("accessToken"))
    uid = account.get("uid")
    if not token or not uid:
        raise RuntimeError("没有可用的 accessToken/uid")

    nickname = account.get("nickname")
    if not isinstance(nickname, str) or not nickname:
        nickname = "uid:%s" % uid
    return token, uid, nickname, auth.get("expiresAt") or 0


def load_auth_session():
    """读取本地 auth 文件，返回 (token, uid, nickname, expires_at)。

    按 INFO_CANDIDATES 顺序尝试：主身份优先，其次 .ai 身份；
    每个文件单独判定「不存在 / 已登出 / 解密失败 / 已过期」，全失败时汇总原因。
    """
    d = auth_dir()
    tried = []
    found_any = False

    for name in INFO_CANDIDATES:
        info = os.path.join(d, name)
        if not os.path.exists(info):
            tried.append("%s 不存在" % name)
            continue
        found_any = True
        if os.path.exists(info + ".logged-out"):
            tried.append("%s 已登出(logout marker)" % name)
            continue
        try:
            token, uid, nickname, expires_at = _load_one_info(info)
        except CredentialDecryptError as e:
            # 部署问题（缺密钥/缺依赖/密钥轮换）——就地停下修，不要回退。
            # 回退会用另一个账号的 token 去签到，主号漏签且日志只写一行"已回退"，
            # 极易被当成正常。
            raise CredentialDecryptError(
                "%s 解密失败，已停止（不回退到其它身份，避免签成另一个账号）：\n%s\n"
                "  修好后重跑即可；若确实想改用另一个身份，先处理掉这个 info 文件。"
                % (name, e)
            )
        except Exception as e:
            # 只取首行：解密失败时异常里带多行修复指引，塞进汇总会杂乱
            tried.append("%s 解析失败(%s)" % (name, str(e).splitlines()[0][:90]))
            continue

        if expires_at and expires_at < time.time() * 1000:
            tried.append(
                "%s Token 已过期(%s)"
                % (name, datetime.fromtimestamp(expires_at / 1000).strftime("%Y-%m-%d"))
            )
            continue
        if name != INFO_CANDIDATES[0]:
            # 两个 info 可能对应不同账号，回退时必须留痕，否则会签成另一个号而不自知。
            # 同时带上主身份失败原因：否则新机缺 protector.json 时会一路走到 HTTP 401，
            # 让人误以为「token 失效要重新登录」，实际该做的是补齐解密密钥。
            log(
                "主身份不可用（%s）；已回退使用 %s（uid=%s nick=%s）"
                % (tried[-1] if tried else "原因未知", name, uid, nickname)
            )
        return token, uid, nickname, expires_at

    if not found_any:
        raise RuntimeError(
            "Auth 文件不存在（已查 %s）。请先打开 WorkBuddy 客户端登录一次。"
            % "、".join(INFO_CANDIDATES)
        )
    raise RuntimeError(
        "没有可用的 auth 凭据。逐个尝试结果：%s。请打开 WorkBuddy 客户端重新登录。"
        % "；".join(tried)
    )


def make_request(url, token, uid, body=None, timeout=30):
    """发 POST，返回 (http_status, json_body)。非 2xx 也解析业务 JSON。"""
    payload = json.dumps(body if body is not None else {}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Content-Type", "application/json")
    req.add_header("X-User-Id", uid)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, {"code": -1, "msg": raw[:300]}


WBSWITCH_ACCOUNTS_PATH = os.path.expanduser(r"~\.wb-switch\accounts.json")

# accounts.json 是本机可写文件，其中的 domain 会被拼进请求地址；
# 只放行官方域名后缀，避免凭据被发往任意域名
TRUSTED_DOMAIN_SUFFIXES = ("codebuddy.cn", "workbuddy.cn", "workbuddy.ai", "tencent.com")


def _host_of(dom):
    """取出主机名，容忍 "www.x.cn" / "https://www.x.cn" / 带端口 等写法。

    原实现用 split(":")[0] 取域名，遇到带协议的串会得到 "https"，
    合法域名被判为不在白名单（workbuddy-travel 就因此全账号失败过）。
    本脚本当前传入的 domain 不带协议所以没暴露，但来源是本机可写文件，不能赌格式。
    """
    s = str(dom or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = "https://" + s
    try:
        return (urllib.parse.urlsplit(s).hostname or "").lower()
    except ValueError:
        return ""


def _is_trusted_domain(dom):
    d = _host_of(dom)
    if not d:
        return False
    return any(d == s or d.endswith("." + s) for s in TRUSTED_DOMAIN_SUFFIXES)


def _is_enterprise(acc):
    """企业账号没有签到机制（wb-switch 实测报“企业账号不支持该操作”），跳过。"""
    if acc.get("enterpriseId") or acc.get("enterprise_id"):
        return True
    pr = acc.get("profile_raw") or {}
    return bool(pr.get("enterpriseId")) or pr.get("type") in ("ultimate", "enterprise")


def _load_multi_accounts():
    """多账号凭据来源：优先自有账号库 vault.json，回退 wb-switch accounts.json。

    vault 由本目录的 account_login.py 扫码维护，刷新也由本脚本负责（wb_api），
    不再依赖 wb-switch 是否在运行、是否已经回读客户端。
    """
    try:
        import vault as _vault
        accs = _vault.all_accounts()
        if accs:
            return accs, "vault"
    except Exception as e:
        log("多账号：读取自有账号库失败（%s），回退 accounts.json" % e)
    if os.path.exists(WBSWITCH_ACCOUNTS_PATH):
        try:
            with open(WBSWITCH_ACCOUNTS_PATH, "r", encoding="utf-8") as f:
                return json.load(f), "wb-switch"
        except Exception as e:
            log("多账号：读取 accounts.json 失败：%s" % e)
    return [], None



def _client_token_for(uid):
    """客户端当前登录身份正是这个 uid 时，返回 auth 文件里的最新 token，否则 None。

    wb-switch 的 accounts.json 是它自己的副本，不会回读客户端；客户端一刷新
    （升级或重新登录后服务端还会吊销旧 refresh token），副本就成了死 token。
    这里只在 401 时做只读兜底，不回写 accounts.json，避免和 wb-switch 抢写。
    """
    try:
        token, cuid, _nick, _exp = load_auth_session()
    except Exception:
        return None
    return token if cuid == uid else None


def multi_account_checkin(args):
    """遍历账号库里的全部账号逐个签到，与客户端当前登录状态无关。

    凭据来源：自有 vault.json（account_login.py 扫码维护）优先，
    缺失时回退 wb-switch 的 accounts.json。token 由本脚本用官方
    /v2/plugin/auth/token/refresh 自行续期，不需要任何外部程序。
    """
    accounts, source = _load_multi_accounts()
    if not accounts:
        log("多账号：没有可用账号（vault.json 与 accounts.json 均为空/不存在）")
        return 0
    if args.verbose:
        log("多账号：凭据来源 = %s，共 %d 个账号" % (source, len(accounts)))

    rc = 0
    now_ms = time.time() * 1000
    for acc in accounts:
        nickname = acc.get("nickname") or "?"
        try:
            if _is_enterprise(acc):
                log("多账号 [%s]：企业账号没有签到机制，跳过" % nickname)
                continue
            # vault 来源：到期前先自己刷新（剩余 <24h 或状态非 ok）
            if source == "vault":
                try:
                    import vault as _vault
                    before = acc.get("access_token")
                    acc = _vault.ensure_fresh(acc)
                    if acc.get("access_token") != before:
                        log("多账号 [%s]：已自动刷新 token（RT 剩余 %s 天）"
                            % (nickname, _vault.days_left(acc.get("refresh_expires_at"))))
                except Exception as e:
                    log("多账号 [%s]：刷新异常 %s: %s" % (nickname, type(e).__name__, e))
            token = acc.get("access_token") or (acc.get("auth_raw") or {}).get("accessToken")
            uid = acc.get("uid") or (acc.get("profile_raw") or {}).get("uid")
            if not token or not uid:
                log("多账号 [%s]：缺少 token/uid，跳过" % nickname)
                rc = rc or 1
                continue
            exp = acc.get("expiresAt") or acc.get("expires_at")
            if exp and exp < now_ms:
                log("多账号 [%s]：token 已过期且刷新失败，需重新扫码登录（%s）"
                    % (nickname, acc.get("last_error") or "未刷新"))
                rc = rc or 1
                continue
            if args.verbose and exp:
                log("多账号 [%s]：token 剩余 %.1f 天" % (nickname, (exp - now_ms) / 86400000.0))

            # 先走官方主域 copilot.tencent.com；401/403 时退回账号自带 domain（需过白名单）
            base = BASE
            code, res = make_request(STATUS_URL, token, uid)
            if code in (401, 403) and acc.get("domain"):
                if _is_trusted_domain(acc["domain"]):
                    # 用剥过协议的主机名拼，避免 domain 自带 https:// 时拼成 https://https://…
                    base = "https://" + _host_of(acc["domain"])
                    code, res = make_request(base + "/billing/meter/checkin-status", token, uid)
                else:
                    log("多账号 [%s]：domain 不在白名单（%s），忽略该字段"
                        % (nickname, acc.get("domain")))
            if code in (401, 403):
                # 兜底：wb-switch 的 accounts.json 不会回读客户端，客户端刷新
                # （或升级时重新登录被服务端吊销旧 refresh token）之后，这份副本
                # 就永久 401。若该账号正是客户端当前登录身份，用 auth 文件里
                # 的最新 token 重试一次，避免整个账号漏签。
                fresh = _client_token_for(uid)
                if fresh and fresh != token:
                    token = fresh
                    base = BASE
                    code, res = make_request(STATUS_URL, token, uid)
                    if code in (401, 403):
                        log(
                            "多账号 [%s]：token 无效（HTTP %s，客户端 auth 文件同样失效），跳过"
                            % (nickname, code)
                        )
                        rc = rc or 1
                        continue
                    log(
                        "多账号 [%s]：accounts.json 里的 token 已失效，已回读客户端 auth 文件的最新 token"
                        % nickname
                    )
                else:
                    log("多账号 [%s]：token 无效（HTTP %s），跳过" % (nickname, code))
                    rc = rc or 1
                    continue

            data = (res or {}).get("data") or {}
            if args.verbose:
                log(
                    "多账号 [%s] 状态：今日已签到=%s 连续=%s天"
                    % (nickname, data.get("today_checked_in"), data.get("streak_days"))
                )
            if args.status:
                continue

            code, res = make_request(base + "/billing/meter/daily-checkin", token, uid)
            biz = (res or {}).get("code")
            if biz == 0:
                d = res.get("data") or {}
                log(
                    "多账号 [%s] 签到成功：+%s 积分，连续 %s 天"
                    % (nickname, d.get("credit"), d.get("streak_days"))
                )
            elif biz == 10001 or "已签到" in str(res.get("msg", "")):
                log("多账号 [%s]：今天已签到过了，视为成功" % nickname)
            elif code in (401, 403):
                log("多账号 [%s]：签到失败 HTTP %s，token 无效" % (nickname, code))
                rc = rc or 1
            else:
                log(
                    "多账号 [%s]：签到失败 HTTP %s code=%s msg=%s"
                    % (nickname, code, biz, res.get("msg"))
                )
                rc = rc or 1
        except Exception as e:
            log("多账号 [%s]：异常 %s: %s" % (nickname, type(e).__name__, e))
            rc = rc or 1
    return rc


def check_current_account(args):
    """签客户端当前登录的账号（读 auth 文件）。返回 0 成功 / 1 失败 / 2 需重新登录。"""
    try:
        token, uid, nickname, expires_at = load_auth_session()
    except RuntimeError as e:
        log("失败：%s" % e)
        return 2
    except Exception as e:
        # 权限/文件缺失等：不阻断后面的多账号流程（多账号不依赖 auth 文件）
        log("当前登录账号读取失败（%s: %s），继续多账号签到" % (type(e).__name__, e))
        return 2

    left_days = (expires_at / 1000 - time.time()) / 86400 if expires_at else 0
    if args.verbose:
        plat = {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, sys.platform)
        log("平台：%s  凭据目录：%s" % (plat, auth_dir()))
        log("账号：%s  token 剩余 %.1f 天" % (nickname, left_days))
    if 0 < left_days < 7:
        log("提醒：token 只剩 %.1f 天，记得打开一次 WorkBuddy 客户端刷新" % left_days)

    # 查状态
    code, res = make_request(STATUS_URL, token, uid)
    if args.verbose:
        log("状态响应 HTTP %s：%s" % (code, json.dumps(res, ensure_ascii=False)))

    if code in (401, 403):
        log("失败：HTTP %s，Token 无效或权限不足，请重新登录 WorkBuddy" % code)
        return 2

    data = (res or {}).get("data") or {}
    if res.get("code") == 0:
        log(
            "当前状态：今日已签到=%s  连续=%s天  今日积分=%s  总积分=%s"
            % (
                data.get("today_checked_in"),
                data.get("streak_days"),
                data.get("today_credit"),
                data.get("total_credits"),
            )
        )
    else:
        log("状态查询返回：code=%s msg=%s" % (res.get("code"), res.get("msg")))

    if args.status:
        return 0

    # 执行签到
    code, res = make_request(CHECKIN_URL, token, uid)
    if args.verbose:
        log("签到响应 HTTP %s：%s" % (code, json.dumps(res, ensure_ascii=False)))

    biz = (res or {}).get("code")
    if biz == 0:
        d = res.get("data") or {}
        log(
            "签到成功：+%s 积分，连续 %s 天"
            % (d.get("credit"), d.get("streak_days"))
        )
        return 0
    if biz == 10001 or "已签到" in str(res.get("msg", "")):
        log("今天已签到过了（%s），视为成功" % res.get("msg"))
        return 0
    if code in (401, 403):
        log("签到失败：HTTP %s，Token 无效，请重新登录 WorkBuddy" % code)
        return 2

    log("签到失败：HTTP %s code=%s msg=%s" % (code, biz, res.get("msg")))
    return 1


def main():
    ap = argparse.ArgumentParser(description="WorkBuddy 每日积分签到（支持多账号）")
    ap.add_argument("--status", action="store_true", help="只查询签到状态，不签到")
    ap.add_argument("--verbose", "-v", action="store_true", help="打印完整响应")
    ap.add_argument("--no-lock", action="store_true", help="跳过进程互斥（强制运行）")
    args = ap.parse_args()

    if not args.no_lock and not acquire_run_lock():
        log("已有另一个签到实例在运行（锁被占用），本次跳过以免日志交错")
        return 0
    try:
        # 一、客户端当前登录账号（auth 文件）
        rc_current = check_current_account(args)
        # 二、wb-switch 保存的全部账号（与登录状态无关，个人号逐个签、企业号跳过）
        rc_multi = multi_account_checkin(args)
        return rc_current or rc_multi
    finally:
        release_run_lock()


if __name__ == "__main__":
    sys.exit(main())
