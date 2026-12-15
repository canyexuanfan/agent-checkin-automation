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

# 2026-12-12 实测：旧状态接口 /billing/meter/checkin-status 已废弃——
# 对任何账号（连签 72/74 天的老号也一样）都返回
# {"active":false,"today_checked_in":false,"total_credits":0,"streak_days":0,...} 的占位数据，
# 日志里那句「今日已签到=False 总积分=0」就是它给的假象。
# 真数据只在 /v2/billing/meter/checkin-activity-status（同样 POST + Bearer + X-User-Id，
# 且在 copilot.tencent.com / www.codebuddy.cn / www.workbuddy.cn 三个域返回一致）。
STATUS_PATH = "/v2/billing/meter/checkin-activity-status"
STATUS_PATH_LEGACY = "/billing/meter/checkin-status"
# 注意：状态请求一律走 fetch_status()，不要再单独拼 STATUS_* 常量——
# 否则回退逻辑会被绕过，又可能读到旧接口的占位数据。
# 签到写接口新旧前缀都能用（实测两前缀对已签账号都答 10001「今天已签到」），保持原路径。
CHECKIN_PATH = "/billing/meter/daily-checkin"
CHECKIN_URL = BASE + CHECKIN_PATH

LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "checkin.log")


def auth_dir():
    """跨平台定位 WorkBuddy auth 目录。

    客户端 5.13.0 起把 auth 迁到 ~/.workbuddy/auth（信封加密），旧的
    CodeBuddyExtension 路径不再更新；优先新目录，存在才用，否则兼容旧路径。
    """
    new_dir = os.path.join(os.path.expanduser("~"), ".workbuddy", "auth")
    if os.path.exists(os.path.join(new_dir, "workbuddy-desktop.info")):
        return new_dir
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
    """发 POST，返回 (http_status, json_body)。非 2xx 也解析业务 JSON。

    网络层失败（DNS、连接拒绝、超时）统一折成 status=0 + code=-1 返回，
    不抛异常：签到脚本是计划任务常驻跑的，网络抖动不该让整轮直接崩栈
    （2026-12-12 实测：原来只处理 HTTPError，ConnectionRefused 会把单账号
    整条路径炸掉，多账号循环里的账号也跟着本轮无结果）。
    """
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
    except urllib.error.URLError as e:
        return 0, {"code": -1, "msg": "网络错误：%s" % (getattr(e, "reason", e),)}
    except Exception as e:
        return 0, {"code": -1, "msg": "%s: %s" % (type(e).__name__, e)}


def fetch_status(base, token, uid):
    """查签到状态，返回 (http_code, body, 实际使用的 path)。

    统一入口，避免各分支各写一份 URL：
      1. 先打新接口 /v2/billing/meter/checkin-activity-status —— 只有它给真数据；
      2. 新接口非 2xx 或业务码非 0 时，回退旧接口 /billing/meter/checkin-status
         （旧接口 2026-12-12 起只返回 active=false / 全 0 的占位值，仅作连通性兜底，
         并在日志里明确标出，避免又把它当真实状态）；
      3. 401/403 属鉴权问题，换路径无意义，直接返回给上层处理（换 domain / 换 token）。
    """
    last = (0, {}, STATUS_PATH)
    for path in (STATUS_PATH, STATUS_PATH_LEGACY):
        code, res = make_request(base + path, token, uid)
        last = (code, res, path)
        if code in (401, 403):
            return last
        if isinstance(res, dict) and res.get("code") == 0:
            if path == STATUS_PATH_LEGACY:
                log("状态接口 %s 不可用，已回退旧接口（该接口返回占位数据，仅供参考）"
                    % STATUS_PATH)
            return last
    return last


# 账号库是本机可写文件，其中的 domain 会被拼进请求地址；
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
    """企业账号没有签到机制（官方实测报“企业账号不支持该操作”），跳过。"""
    if acc.get("enterpriseId") or acc.get("enterprise_id"):
        return True
    pr = acc.get("profile_raw") or {}
    return bool(pr.get("enterpriseId")) or pr.get("type") in ("ultimate", "enterprise")


def _load_multi_accounts():
    """多账号凭据来源：自有账号库 vault.json（唯一来源）。

    vault 由本目录的 account_login.py 扫码维护，token 刷新也由本脚本负责
    （wb_api → 官方 /v2/plugin/auth/token/refresh），与任何外部程序无关。
    """
    try:
        import vault as _vault
        return _vault.all_accounts(), "vault"
    except Exception as e:
        log("多账号：读取自有账号库失败：%s" % e)
        return [], None



def _client_token_for(uid):
    """客户端当前登录身份正是这个 uid 时，返回 auth 文件里的最新 token，否则 None。

    账号库里的 token 由 wb_api 自行续期；万一续期被服务端拒绝，而该账号
    恰是客户端当前登录身份，就用客户端 auth 文件里的 token 重试一次，
    避免整个账号漏签。只读，不回写任何文件。
    """
    try:
        token, cuid, _nick, _exp = load_auth_session()
    except Exception:
        return None
    return token if cuid == uid else None


def multi_account_checkin(args):
    """遍历账号库里的全部账号逐个签到，与客户端当前登录状态无关。

    凭据来源：自有 vault.json（account_login.py 扫码维护）。token 由本脚本用官方
    /v2/plugin/auth/token/refresh 自行续期，不需要任何外部程序。
    """
    accounts, source = _load_multi_accounts()
    if not accounts:
        log("多账号：账号库为空（vault.json 不存在或没有账号）")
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
            code, res, used_path = fetch_status(base, token, uid)
            if code in (401, 403) and acc.get("domain"):
                if _is_trusted_domain(acc["domain"]):
                    # 用剥过协议的主机名拼，避免 domain 自带 https:// 时拼成 https://https://…
                    base = "https://" + _host_of(acc["domain"])
                    code, res, used_path = fetch_status(base, token, uid)
                else:
                    log("多账号 [%s]：domain 不在白名单（%s），忽略该字段"
                        % (nickname, acc.get("domain")))
            if code in (401, 403):
                # 兜底：续期万一被服务端拒绝（例如该账号在别处重新登录、旧会话被吊销），
                # token 就是死的。若该账号正是客户端当前登录身份，用 auth 文件里
                # 的最新 token 重试一次，避免整个账号漏签。
                fresh = _client_token_for(uid)
                if fresh and fresh != token:
                    token = fresh
                    base = BASE
                    code, res, used_path = fetch_status(base, token, uid)
                    if code in (401, 403):
                        log(
                            "多账号 [%s]：token 无效（HTTP %s，客户端 auth 文件同样失效），跳过"
                            % (nickname, code)
                        )
                        rc = rc or 1
                        continue
                    log(
                        "多账号 [%s]：账号库 token 已失效，已回读客户端 auth 文件的最新 token"
                        % nickname
                    )
                else:
                    log("多账号 [%s]：token 无效（HTTP %s），跳过" % (nickname, code))
                    rc = rc or 1
                    continue

            data = (res or {}).get("data") or {}
            if args.verbose:
                log(
                    "多账号 [%s] 状态（%s）：今日已签到=%s 连续=%s天 总积分=%s"
                    % (nickname, used_path, data.get("today_checked_in"),
                       data.get("streak_days"), data.get("total_credits"))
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

    # 查状态（fetch_status 会优先打新接口，旧接口仅在必要时兜底）
    code, res, used_path = fetch_status(BASE, token, uid)
    if args.verbose:
        log("状态接口 %s HTTP %s：%s"
            % (used_path, code, json.dumps(res, ensure_ascii=False)))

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
        # 二、账号库里的全部账号（与登录状态无关，个人号逐个签、企业号跳过）
        rc_multi = multi_account_checkin(args)
        return rc_current or rc_multi
    finally:
        release_run_lock()


if __name__ == "__main__":
    sys.exit(main())
