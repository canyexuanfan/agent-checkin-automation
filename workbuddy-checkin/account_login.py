# -*- coding: utf-8 -*-
"""添加账号：走官方扫码登录协议，把凭据存进自有账号库。

与旧版本的区别：不再靠浏览器抓包 / 扫 localStorage。现在完全按官方协议走
（见 wb_api.py）：

    POST /v2/plugin/auth/state?platform=workbuddy   -> state + authUrl
    打开 authUrl，用户扫码
    GET  /v2/plugin/auth/token?state=                -> accessToken + refreshToken

因此只要扫一次码，之后靠 wb_api.refresh() 自动续期，无需任何外部凭据来源。

用法：
    python account_login.py --as 17          # 扫码添加/更新账号 17
    python account_login.py --as 95 --timeout 600
    python account_login.py --list
    python account_login.py --refresh         # 立即刷新全部账号（保活）
"""
import argparse
import datetime
import sys
import time
import webbrowser

import vault
import wb_api


def _mask(s, keep=6):
    s = s or ""
    return (s[:keep] + "…" + s[-4:]) if len(s) > keep + 4 else "—"


def cmd_login(alias, timeout, no_browser=False):
    state, url = wb_api.start_login()
    print("登录地址（%s）：" % alias)
    print("  " + url)
    print("有效期 %d 秒，扫码完成会自动收尾。\n" % timeout)
    if not no_browser:
        webbrowser.open(url)

    t0 = time.time()
    last = 0
    while time.time() - t0 < timeout:
        data = wb_api.poll_token(state)
        if data:
            return _save(alias, state, data)
        el = int(time.time() - t0)
        if el // 15 != last:  # 每 15 秒提示一次，别刷屏
            last = el // 15
            print("  等待扫码… %ds" % el, flush=True)
        time.sleep(2)
    print("超时：%d 秒内未完成扫码。" % timeout)
    return 2


def _save(alias, state, data):
    at = data.get("accessToken")
    rt = data.get("refreshToken") or ""
    dom = data.get("domain") or ""
    prof = wb_api.fetch_profile(state, at, dom) or {}
    now_ms = int(time.time() * 1000)
    exp_in = int(data.get("expiresIn") or 0)
    rt_in = int(data.get("refreshExpiresIn") or 0)
    acc = {
        "nickname": prof.get("nickname") or alias,
        "uid": prof.get("uid") or "",
        "email": prof.get("email") or "",
        "domain": dom or prof.get("domain") or "",
        "enterprise_id": prof.get("enterpriseId") or None,
        "enterprise_name": prof.get("enterpriseName") or None,
        "access_token": at,
        "refresh_token": rt,
        "token_type": data.get("tokenType") or "Bearer",
        "expires_at": now_ms + exp_in * 1000 if exp_in else None,
        "refresh_expires_at": now_ms + rt_in * 1000 if rt_in else None,
        "last_login_at": now_ms,
        "status": "ok" if rt else "no_refresh_token",
        "alias": alias,
    }
    saved = vault.upsert(acc)
    print("\n已入库：")
    for k, v in vault.summarize(saved).items():
        print("  %-10s %s" % (k, v))
    if not rt:
        print("\n⚠ 本次登录没有下发 refreshToken，只能用到过期为止。")
    return 0


def cmd_refresh():
    # 先把客户端当前登录账号的最新 token 回填进 vault（客户端是当前账号的权威来源）
    current_uid = None
    try:
        import client_auth_sync
        r = client_auth_sync.sync_to_vault(quiet=True)
        current_uid = client_auth_sync.current_uid()
        if r.get("changed"):
            print("[客户端同步] %s(%s) 最新 token 已回填 vault"
                  % (r.get("nickname") or "?", (r.get("uid") or "")[:8]))
        elif not r.get("ok"):
            print("[客户端同步] 跳过：%s" % r.get("reason"))
    except Exception as exc:  # noqa: BLE001
        print("[客户端同步] 异常（忽略）：%r" % (exc,))

    accounts = vault.all_accounts()
    if not accounts:
        print("账号库为空：先用 --as <别名> 扫码添加。")
        return 1
    ok = fail = skip = 0
    for a in accounts:
        if a.get("enterprise_id"):
            print("[%s] 企业号，跳过刷新" % a.get("nickname"))
            continue
        # 客户端当前登录账号：由客户端自己刷新，桥接器把新 token 回填 vault。
        # vault 不去消耗同一串 refreshToken，避免服务端轮换后把客户端踢下线。
        if current_uid and a.get("uid") == current_uid:
            print("[%s] 当前客户端登录账号：跳过刷新（由客户端自行刷新，桥接回填）" % a.get("nickname"))
            skip += 1
            continue
        r = wb_api.refresh(a)
        if r.get("error"):
            a["status"] = "needs_relogin"
            a["last_error"] = r["error"]
            vault.upsert(a)
            print("[%s] 刷新失败：%s" % (a.get("nickname"), r["error"]))
            fail += 1
            continue
        now_ms = int(time.time() * 1000)
        a.update({
            "access_token": r.get("accessToken"),
            "refresh_token": r.get("refreshToken") or a.get("refresh_token"),
            "expires_at": now_ms + int(r.get("expiresIn") or 0) * 1000,
            "refresh_expires_at": now_ms + int(r.get("refreshExpiresIn") or 0) * 1000,
            "status": "ok",
            "last_refresh_at": now_ms,
        })
        a.pop("last_error", None)
        vault.upsert(a)
        print("[%s] 刷新成功，AT=%s，RT剩余 %s 天"
              % (a.get("nickname"), _mask(r.get("accessToken")),
                 vault.days_left(a.get("refresh_expires_at"))))
        ok += 1
    print("\n完成：成功 %d，失败 %d，跳过当前客户端账号 %d" % (ok, fail, skip))
    return 0 if fail == 0 else 1


def cmd_list():
    accounts = vault.all_accounts()
    if not accounts:
        print("账号库为空（%s）" % vault.VAULT)
        return 1
    print("%-12s %-10s %-18s %-6s %-6s %-8s %s"
          % ("昵称", "uid", "域", "AT天", "RT天", "企业号", "状态"))
    for a in accounts:
        print("%-12s %-10s %-18s %-6s %-6s %-8s %s"
              % (a.get("nickname"), (a.get("uid") or "")[:8], a.get("domain"),
                 vault.days_left(a.get("expires_at")),
                 vault.days_left(a.get("refresh_expires_at")),
                 "是" if a.get("enterprise_id") else "否",
                 a.get("status")))
    return 0


def main():
    ap = argparse.ArgumentParser(description="WorkBuddy 账号库：扫码登录 / 刷新 / 查看")
    ap.add_argument("--as", dest="alias", help="账号别名（如 17 / 95）")
    ap.add_argument("--timeout", type=int, default=300, help="扫码等待秒数")
    ap.add_argument("--no-browser", action="store_true", help="只打印地址，不自动开浏览器")
    ap.add_argument("--refresh", action="store_true", help="立即刷新全部账号")
    ap.add_argument("--list", action="store_true", help="列出账号库")
    args = ap.parse_args()

    if args.list:
        return cmd_list()
    if args.refresh:
        return cmd_refresh()
    if args.alias:
        return cmd_login(args.alias, args.timeout, args.no_browser)
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
