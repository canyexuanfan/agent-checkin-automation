# -*- coding: utf-8 -*-
"""WorkBuddy 官方插件网关协议（登录 / 换 token / 刷新）。

协议来源：changexbc/workbuddy-switch 开源实现
  crates/wb-switch-core/src/modules/oauth.rs    —— 扫码登录三步
  crates/wb-switch-core/src/modules/refresh.rs  —— token 刷新
  crates/wb-switch-core/src/modules/config.rs   —— 端点与档位常量

三步登录（与官方客户端完全一致，不经过浏览器抓包）：
  1. POST /v2/plugin/auth/state?platform=workbuddy
     -> { state, authUrl }           # authUrl 形如 .../login?platform=workbuddy&state=xxx
  2. 在浏览器打开 authUrl，用户扫码
  3. GET  /v2/plugin/auth/token?state=<state>
     -> { code:0, data:{ accessToken, refreshToken, expiresIn, refreshExpiresIn, domain } }

刷新：
  POST /v2/plugin/auth/token/refresh
  必须同时带 X-Refresh-Token 与 X-Auth-Refresh-Source: plugin，
  否则网关按“另一个 client 来源”判 invalid_grant（正是之前踩的坑）。

因此本机**不需要** wb-switch，也不需要 Keycloak 直连。
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request

API_BASE = "https://www.codebuddy.cn"
API_PREFIX = "/v2/plugin"
PLATFORM = "workbuddy"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _request(path, method="GET", body=None, headers=None, timeout=25):
    url = API_BASE + API_PREFIX + path
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", UA)
    req.add_header("Origin", API_BASE)
    req.add_header("Referer", API_BASE + "/")
    for k, v in (headers or {}).items():
        if v:
            req.add_header(k, str(v))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", "replace")
            try:
                return r.status, json.loads(raw)
            except ValueError:
                return r.status, {"code": -1, "message": raw[:300]}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, {"code": exc.code, "message": raw[:300]}
    except Exception as exc:  # 网络层异常统一成 dict，调用方不必 try
        return -1, {"code": -1, "message": "网络错误: %r" % (exc,)}


def start_login(platform=PLATFORM):
    """申请一次性 state，返回 (state, auth_url)。"""
    status, d = _request("/auth/state?platform=" + urllib.parse.quote(platform),
                         method="POST", body={})
    data = (d or {}).get("data") or {}
    state = data.get("state") or ""
    auth_url = (data.get("authUrl") or data.get("auth_url")
                or (API_BASE + "/login?platform=%s&state=%s" % (platform, state)))
    if not state:
        raise RuntimeError("auth/state 未返回 state（HTTP %s：%s）"
                           % (status, str(d)[:200]))
    return state, auth_url


def poll_token(state):
    """查询一次 token。未扫码时返回 None；成功返回 data 字典。"""
    status, d = _request("/auth/token?state=" + urllib.parse.quote(state))
    if status != 200:
        return None
    code = (d or {}).get("code")
    if code not in (0, 200):
        return None
    data = (d or {}).get("data") or {}
    if not data.get("accessToken") and not data.get("access_token"):
        return None
    at = data.get("accessToken") or data.get("access_token")
    data["accessToken"] = at
    return data


def wait_token(state, timeout=300, interval=2.0, on_tick=None):
    """轮询直到扫码完成或超时。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = poll_token(state)
        if data:
            return data
        if on_tick:
            on_tick()
        time.sleep(interval)
    return None


def fetch_profile(state, access_token, domain=None):
    """扫码后拉账号信息（昵称 / uid / 企业标识）。失败返回 {}。"""
    headers = {"Authorization": "Bearer " + access_token}
    if domain:
        headers["X-Domain"] = domain
    _, d = _request("/login/account?state=" + urllib.parse.quote(state),
                    headers=headers)
    return (d or {}).get("data") or {}


def refresh(account):
    """用 refresh token 换新 token。

    成功返回 dict（accessToken / refreshToken / expiresIn / refreshExpiresIn / domain），
    失败返回 {"error": "..."}。
    """
    at = account.get("access_token") or ""
    rt = account.get("refresh_token") or ""
    if not rt:
        return {"error": "缺少 refresh_token"}
    headers = {
        "Authorization": "Bearer " + at,
        "X-Refresh-Token": rt,
        "X-Auth-Refresh-Source": "plugin",
        "X-Domain": account.get("domain") or "",
        "X-User-Id": account.get("uid") or "",
    }
    eid = account.get("enterprise_id")
    if eid:
        headers["X-Enterprise-Id"] = eid
        headers["X-Tenant-Id"] = eid
    status, d = _request("/auth/token/refresh", method="POST", body={},
                         headers=headers)
    code = (d or {}).get("code")
    data = (d or {}).get("data") or {}
    if status != 200 or code not in (0, 200) or not data.get("accessToken"):
        msg = (d or {}).get("message") or (d or {}).get("msg") or str(d)[:200]
        return {"error": "HTTP %s code=%s: %s" % (status, code, msg)}
    return data


if __name__ == "__main__":  # 快速自检：只申请 state，不打印 token
    st, u = start_login()
    print("state=", st)
    print("authUrl=", u)
