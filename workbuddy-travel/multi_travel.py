# -*- coding: utf-8 -*-
"""WorkBuddy 宠物旅行多账号闭环：遍历账号库里的全部个人账号，逐个「先领后派」。

与 wb_checkin.py 的 multi_account_checkin 同源思路：
  凭据源 = 自有账号库 vault.json（account_login.py 扫码维护，wb_api 负责续期），
  与客户端当前登录状态、与任何第三方切换工具都无关；企业账号无旅行机制，跳过。
与 buddy_station.py 的 travel_auto 同样的安全约束：
  派遣前必须确认 daily_limit_reached 为假；旅行中/达上限一律跳过，绝不发多余写请求。
日志追加写 multi_travel.log（UTF-8），由 travel_auto.py 在 buddy_station 主账号闭环之后调用。
"""
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import datetime

TRAVEL_DOMAIN = "www.workbuddy.cn"
STATUS_PATH = "/activity/growth/buddy/travel/status"
CLAIM_PATH = "/activity/growth/buddy/travel/claim"
DEPART_PATH = "/activity/growth/buddy/travel/depart"
CONFIG_PATH = "/activity/growth/buddy/travel/config"
LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "multi_travel.log")
_HERE = os.path.dirname(os.path.abspath(__file__))
# 解密助手（wb_auth_decrypt.py）与本脚本同目录，或与本仓库的 workbuddy-checkin/ 同级时都能找到。
# 仓库里只在 workbuddy-checkin/ 放一份，避免双份维护。
DECRYPT_HELPER_DIRS = (
    _HERE,
    os.path.join(_HERE, "..", "workbuddy-checkin"),
    os.path.join(_HERE, "..", "wb-checkin"),
    r"C:\tools\wb-checkin",
)


def _resolve_wb_checkin_dir():
    """定位账号库所在目录：仓库布局（../workbuddy-checkin）与旧部署布局
    （../wb-checkin 或 C:\\tools\\wb-checkin）都支持，也可用 env WB_CHECKIN_DIR 覆盖。"""
    cands = [os.environ.get("WB_CHECKIN_DIR", ""),
             os.path.join(_HERE, os.pardir, "workbuddy-checkin"),
             os.path.join(_HERE, os.pardir, "wb-checkin"),
             r"C:\tools\wb-checkin"]
    for c in cands:
        if c and os.path.exists(os.path.join(c, "vault.py")):
            return os.path.abspath(c)
    return os.path.abspath(os.path.join(_HERE, os.pardir, "workbuddy-checkin"))


# 自有账号库（vault.py / wb_api.py）所在目录：签到脚本目录
WB_CHECKIN_DIR = _resolve_wb_checkin_dir()


def log(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("[%s] %s\n" % (ts, msg))


def _unwrap_token(value):
    """兼容新旧 auth 格式：明文直接返回；{"$wbEncrypted":1,...} 信封自动解密。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        last_err = None
        for d in DECRYPT_HELPER_DIRS:
            d = os.path.abspath(d)
            if not os.path.exists(os.path.join(d, "wb_auth_decrypt.py")):
                continue
            if d not in sys.path:
                sys.path.insert(0, d)
            try:
                from wb_auth_decrypt import unwrap
                return unwrap(value)
            except Exception as exc:
                last_err = exc
                break
        log("token 解密失败（需同目录或 ../workbuddy-checkin/ 下有 wb_auth_decrypt.py + protector.json）：%s"
            % last_err)
        return None
    return None


def _is_enterprise(acc):
    """企业账号没有旅行/签到机制，跳过。"""
    if acc.get("enterpriseId") or acc.get("enterprise_id"):
        return True
    pr = acc.get("profile_raw") or {}
    return bool(pr.get("enterpriseId")) or pr.get("type") in ("ultimate", "enterprise")


def _load_accounts():
    """唯一凭据源：自有账号库 vault.json。返回 (列表, 来源)。"""
    if WB_CHECKIN_DIR not in sys.path:
        sys.path.insert(0, WB_CHECKIN_DIR)
    try:
        import vault
        return (vault.all_accounts() or []), "vault"
    except Exception as exc:  # noqa: BLE001
        log("多账号旅行：读取自有账号库失败 %r" % (exc,))
        return [], None


# fallback_domain 来自本机可写的账号库，只放行官方域名后缀，
# 避免 access_token 被发往任意域名
TRUSTED_DOMAIN_SUFFIXES = ("codebuddy.cn", "workbuddy.cn", "workbuddy.ai", "tencent.com")


def _host_of(dom):
    """取出主机名，容忍 "www.x.cn" / "https://www.x.cn" / "https://www.x.cn/" 三种写法。

    旧实现用 split(":")[0] 取域名，遇到带协议的串会得到 "https"，
    于是合法域名被判为「不在白名单」——2026-12-02 旅行全账号失败就是这个原因。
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


def api(domain, token, path, method="GET", payload=None):
    """调旅行接口，返回 (http_status, json_body)。GET 不带体，POST 带 JSON。"""
    host = _host_of(domain)
    if not _is_trusted_domain(host):
        return 0, {"code": -1, "msg": "domain 不在白名单：" + str(domain)}
    # 用剥过协议的主机名拼 URL：调用方偶尔会传带 https:// 的串，
    # 直接拼会变成 https://https://…（旧版即便白名单放行也会请求失败）。
    url = "https://" + host + path
    body = json.dumps(payload if payload is not None else {}).encode("utf-8") if method == "POST" else None
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", "Bearer " + (token or ""))
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            return exc.code, {"code": -1, "msg": "HTTP " + str(exc.code)}
    except Exception as exc:  # noqa: BLE001
        return 0, {"code": -1, "msg": str(exc)}


def travel_auto_for_account(nickname, token, fallback_domain):
    """单账号旅行闭环。返回行为摘要字符串。"""
    # 账号自己的 domain 就是它 token 的签发域。5.12.2 起客户端整体切到 www.codebuddy.cn，
    # 若仍先打写死的 www.workbuddy.cn，每个账号都要白吃一次 401 再回退。
    domain = fallback_domain or TRAVEL_DOMAIN
    st, body = api(domain, token, STATUS_PATH)
    if st in (401, 403) and domain != TRAVEL_DOMAIN:
        domain = TRAVEL_DOMAIN
        st, body = api(domain, token, STATUS_PATH)
    if st != 200 or not isinstance(body, dict) or body.get("code") != 0:
        return "查询旅行状态失败（HTTP %s, code %s, %s）" % (
            st, body.get("code") if isinstance(body, dict) else "?",
            (body.get("msg") if isinstance(body, dict) else None) or "")

    status = body.get("data") or {}
    state = status.get("state")
    actions = []

    # 1) 先领：到达即领
    if state == "arrived":
        st, body = api(domain, token, CLAIM_PATH, method="POST", payload={})
        if st == 200 and isinstance(body, dict) and body.get("code") == 0:
            credit = (body.get("data") or {}).get("reward_credit")
            actions.append("领取旅行奖励 +%s 积分" % (credit if credit is not None else "?"))
        else:
            actions.append("领取失败（HTTP %s, %s）" % (
                st, (body.get("msg") if isinstance(body, dict) else None) or ""))
        st, body = api(domain, token, STATUS_PATH)
        status = (body.get("data") or {}) if (st == 200 and isinstance(body, dict)
                                              and body.get("code") == 0) else status
        state = status.get("state")

    # 2) 后派：idle 且未达上限才发写请求
    if status.get("daily_limit_reached"):
        actions.append("今日派遣已达上限，跳过")
    elif state in (None, "", "idle"):
        st, cfg = api(domain, token, CONFIG_PATH)
        locations = (cfg.get("data") or {}).get("locations") if (st == 200 and isinstance(cfg, dict)) else None
        ids = [loc.get("id") for loc in (locations or []) if isinstance(loc, dict) and loc.get("id") is not None]
        if not ids:
            actions.append("未获取到可选地点，跳过派遣")
        else:
            loc_id = random.choice(ids)
            st, body = api(domain, token, DEPART_PATH, method="POST", payload={"location_id": loc_id})
            if st == 200 and isinstance(body, dict) and body.get("code") == 0:
                loc = (body.get("data") or {}).get("location") or {}
                actions.append("已派出 → %s" % (loc.get("name") or ("地点 %s" % loc_id)))
            else:
                actions.append("派遣失败（HTTP %s, %s）" % (
                    st, (body.get("msg") if isinstance(body, dict) else None) or ""))
    else:
        actions.append("旅行中，无需派遣")

    return "state=%s | %s" % (state, "；".join(actions) if actions else "无操作")


def main():
    # 密钥自愈：解 token 信封要用「当前有效」的 at-rest 密钥。
    # supervisor 会在主任务失败时直接补跑本脚本（不经过 travel_auto.py），
    # 所以自愈必须在这里也做一次，否则客户端轮换密钥后单独补跑会解密失败。
    try:
        if _HERE not in sys.path:
            sys.path.insert(0, _HERE)
        import key_sync
        _ok, msg = key_sync.sync(quiet=True)
        if not _ok:
            log("多账号旅行：密钥自愈失败 —— %s" % msg)
    except Exception as exc:  # noqa: BLE001
        log("多账号旅行：密钥自愈异常 %r（继续尝试运行）" % (exc,))

    accounts, source = _load_accounts()
    if not accounts:
        log("多账号旅行：账号库为空（vault.json 不存在或没有账号），跳过")
        return 0
    log("多账号旅行：凭据来源=%s，共 %d 个账号" % (source, len(accounts)))

    now_ms = time.time() * 1000
    rc = 0
    for acc in accounts:
        nickname = acc.get("nickname") or "?"
        try:
            if _is_enterprise(acc):
                log("多账号 [%s]：企业账号无旅行机制，跳过" % nickname)
                continue
            if source == "vault":
                try:
                    import vault
                    before = acc.get("access_token")
                    acc = vault.ensure_fresh(acc)
                    if acc.get("access_token") != before:
                        log("多账号 [%s]：已自动刷新 token（RT 剩余 %s 天）"
                            % (nickname, vault.days_left(acc.get("refresh_expires_at"))))
                except Exception as exc:  # noqa: BLE001
                    log("多账号 [%s]：刷新异常 %r（继续用现有 token）" % (nickname, exc))
            raw = acc.get("access_token") or (acc.get("auth_raw") or {}).get("accessToken")
            token = _unwrap_token(raw)
            if not token:
                log("多账号 [%s]：缺少可用 token，跳过" % nickname)
                rc = rc or 1
                continue
            exp = acc.get("expiresAt") or acc.get("expires_at")
            if exp and exp < now_ms:
                log("多账号 [%s]：token 已过期且刷新失败（%s），需重新扫码"
                    % (nickname, acc.get("last_error") or "未刷新"))
                rc = rc or 1
                continue
            log("多账号 [%s]：%s" % (nickname, travel_auto_for_account(
                nickname, token, acc.get("domain") or None)))
        except Exception as exc:  # noqa: BLE001
            log("多账号 [%s]：异常 %r（继续下一个）" % (nickname, exc))
            rc = rc or 1
    return rc


if __name__ == "__main__":
    sys.exit(main())
