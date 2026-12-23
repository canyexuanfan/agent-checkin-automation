# -*- coding: utf-8 -*-
"""账号库：签到/旅行脚本自有的多账号凭据存储（vault.json）。

设计要点
--------
* 单一数据源：vault.json，按 uid 去重 upsert，不依赖任何外部程序。
* 每条账号带自己的浏览器 profile 路径（浏览器托管登录，见 account_login.py）。
* 写盘用「临时文件 + os.replace」，避免写一半断电把库写坏。
* 只提供脱敏摘要给日志，token 本体不出现在任何输出里。
"""
import datetime
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
VAULT = os.path.join(HERE, "vault.json")
PROFILE_ROOT = os.environ.get("WB_PROFILE_ROOT") or os.path.join(
    os.path.expanduser("~"), ".wb-profiles")
VERSION = 1


def _now_ms():
    return int(time.time() * 1000)


def load():
    """读账号库；不存在或损坏时返回空库（不抛异常，避免打断定时任务）。"""
    try:
        with open(VAULT, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError("vault 格式不是对象")
        d.setdefault("version", VERSION)
        d.setdefault("accounts", [])
        return d
    except FileNotFoundError:
        return {"version": VERSION, "accounts": []}
    except Exception as exc:
        bad = VAULT + ".bad-" + datetime.datetime.now().strftime("%Y%m%d%H%M%S")
        try:
            os.replace(VAULT, bad)
        except Exception:
            pass
        return {"version": VERSION, "accounts": [],
                "_recovered_from": str(exc), "_bad_copy": bad}


def save(d):
    tmp = VAULT + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    try:
        os.chmod(tmp, 0o600)
    except Exception:
        pass
    os.replace(tmp, VAULT)


def all_accounts():
    return load().get("accounts") or []


def find(uid=None, nickname=None):
    for a in all_accounts():
        if uid and a.get("uid") == uid:
            return a
        if nickname and a.get("nickname") == nickname:
            return a
    return None


def upsert(acc):
    """按 uid 合并写入（uid 缺失时按 nickname），返回最终记录。"""
    d = load()
    accounts = d.setdefault("accounts", [])
    key_uid, key_nick = acc.get("uid"), acc.get("nickname")
    for i, old in enumerate(accounts):
        same = (key_uid and old.get("uid") == key_uid) or (
            not key_uid and key_nick and old.get("nickname") == key_nick)
        if same:
            merged = dict(old)
            merged.update({k: v for k, v in acc.items() if v is not None})
            merged["updated_at"] = _now_ms()
            accounts[i] = merged
            save(d)
            return merged
    acc = dict(acc)
    acc.setdefault("added_at", _now_ms())
    acc["updated_at"] = _now_ms()
    accounts.append(acc)
    save(d)
    return acc


def remove(uid=None, nickname=None):
    d = load()
    before = len(d.get("accounts") or [])
    d["accounts"] = [
        a for a in (d.get("accounts") or [])
        if not ((uid and a.get("uid") == uid) or (nickname and a.get("nickname") == nickname))
    ]
    if len(d["accounts"]) != before:
        save(d)
    return before - len(d["accounts"])


def profile_dir(alias):
    """每个账号一个独立 Chrome profile，互不干扰登录态。"""
    d = os.path.join(PROFILE_ROOT, str(alias))
    os.makedirs(d, exist_ok=True)
    return d


def days_left(ms):
    if not ms:
        return None
    return round((ms / 1000.0 - time.time()) / 86400.0, 1)


def summarize(a):
    """脱敏摘要（给 CLI / 日志用），绝不输出 token 本体。"""
    return {
        "昵称": a.get("nickname"),
        "uid": (a.get("uid") or "")[:8],
        "域": a.get("domain"),
        "企业号": bool(a.get("enterprise_id")),
        "AT剩余(天)": days_left(a.get("expires_at")),
        "RT剩余(天)": days_left(a.get("refresh_expires_at")),
        "状态": a.get("status") or "unknown",
        "登录于": (datetime.datetime.fromtimestamp(a["last_login_at"] / 1000).strftime("%m-%d %H:%M")
                if a.get("last_login_at") else None),
        "profile": a.get("profile"),
    }


def token_of(acc):
    """取可用 AT；已过期返回 None。"""
    at = acc.get("access_token")
    if not at:
        return None
    exp = acc.get("expires_at")
    if exp and exp < _now_ms():
        return None
    return at


def ensure_fresh(acc, lazy_hours=24):
    """剩余有效期不足 lazy_hours 就刷新（官方 /auth/token/refresh）。

    刷新成功后新 AT/RT 立即落盘；失败只标记状态，不抛异常，避免打断批量任务。
    """
    import wb_api  # 延迟导入，vault 本身不依赖网络模块

    if acc.get("enterprise_id"):
        return acc  # 企业号没有签到/旅行机制，不消耗它的 refresh 会话
    rt = acc.get("refresh_token") or ""
    if not rt:
        return acc
    exp = acc.get("expires_at")
    fresh_enough = bool(exp) and (exp - _now_ms()) > lazy_hours * 3600 * 1000
    if fresh_enough and acc.get("status") == "ok":
        return acc

    r = wb_api.refresh(acc)
    if r.get("error"):
        acc["status"] = "needs_relogin"
        acc["last_error"] = r["error"]
        upsert(acc)
        return acc

    now = _now_ms()
    acc.update({
        "access_token": r.get("accessToken"),
        "refresh_token": r.get("refreshToken") or rt,
        "expires_at": now + int(r.get("expiresIn") or 0) * 1000,
        "refresh_expires_at": now + int(r.get("refreshExpiresIn") or 0) * 1000,
        "status": "ok",
        "last_refresh_at": now,
    })
    acc.pop("last_error", None)
    return upsert(acc)


def migrate_accounts_json(path):
    """把旧版 accounts.json 格式的账号文件一次性导入自有账号库（幂等，可重复执行）。"""
    import sys
    try:
        sys.path.insert(0, HERE)
        from wb_auth_decrypt import unwrap
    except Exception:
        unwrap = lambda v: v  # noqa: E731
    if not os.path.exists(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8") as f:
            src = json.load(f)
    except Exception:
        return 0
    n = 0
    for a in src if isinstance(src, list) else []:
        at = a.get("access_token")
        rt = (a.get("auth_raw") or {}).get("refreshToken") or a.get("refresh_token")
        at = unwrap(at) if isinstance(at, dict) else at
        rt = unwrap(rt) if isinstance(rt, dict) else rt
        if not at:
            continue
        rec = {
            "nickname": a.get("nickname"),
            "uid": a.get("uid") or "",
            "email": a.get("email") or "",
            "domain": a.get("domain") or "",
            "enterprise_id": a.get("enterpriseId") or a.get("enterprise_id") or None,
            "enterprise_name": a.get("enterpriseName") or None,
            "access_token": at,
            "refresh_token": rt or "",
            "expires_at": a.get("expiresAt"),
            "refresh_expires_at": a.get("refreshExpiresAt"),
            "last_login_at": a.get("refreshedAt"),
            "status": "ok" if rt else "no_refresh_token",
            "alias": (a.get("nickname") or ""),
            "imported_from": "legacy-accounts-json",
        }
        upsert(rec)
        n += 1
    return n
