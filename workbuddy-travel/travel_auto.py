# -*- coding: utf-8 -*-
"""WorkBuddy 宠物旅行每日闭环：先领后派（只调旅行接口，绝不碰签到接口）。

由计划任务「WorkBuddy宠物旅行闭环」每日 00:05 用 pythonw.exe 静默运行。
调用 totorosir-workbuddy-score skill 的 buddy_station.py --travel-auto：
  - state=arrived -> 先领旅行积分
  - state=idle 且未达每日上限 -> 派出（随机地点）
  - 达上限 / 旅行中 -> 跳过（服务端保护）
输出追加写入本目录 travel.log（--json 模式，不弹通知不推送）。
"""
import subprocess
import sys
import datetime
import os

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.environ.get("WB_PYTHON") or sys.executable
# WorkBuddy 宠物旅行 skill 的自动化脚本（默认在用户目录下的 skill 安装位置）
SCRIPT = os.environ.get("WB_SCORE_SCRIPT") or os.path.join(
    os.path.expanduser("~"), ".workbuddy", "skills", "totorosir-workbuddy-score",
    "scripts", "buddy_station.py")
MULTI = os.path.join(HERE, "multi_travel.py")
LOG = os.path.join(HERE, "travel.log")

# Windows 下 python 子进程写管道时 stdout 默认用 locale 编码（这里是 cp936/GBK），
# 而 buddy_station.py 的 --json 报告里带 ✅ 等 emoji，print 到最后一行就
# UnicodeEncodeError 整个崩掉 —— 业务动作其实已经做完，只是报告打不出来，
# 日志一片红（2026-12-12 12:05 实测：报错在 main 的 print(json.dumps) 处）。
# 强制子进程 IO 走 UTF-8，与这里 encoding="utf-8" 的解码方式对齐。
CHILD_ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")

# 这些字样出现在 stderr = 凭据/密钥类失败（不是网络抖动），先自愈再重试一次
CRED_HINTS = ("凭据", "atRestSecretKey", "通道", "accessToken")


def run_buddy():
    """跑一次主账号闭环，返回 (stdout, stderr)。"""
    r = subprocess.run(
        [PY, SCRIPT, "--travel-auto", "--json", "--no-toast", "--no-push"],
        capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=300, env=CHILD_ENV,
    )
    return (r.stdout or "").strip(), (r.stderr or "").strip()


def sync_client_creds():
    """把客户端当前账号最新 token 回填进 vault（独立于 wb-switch）。

    常驻桥接守护可能被杀，这里每次旅行前补一次，避免 vault 拿着被吊销的
    旧 token 让账号静默 401（某账号全天失败的教训）。
    """
    cands = []
    if os.environ.get("WB_CLIENT_SYNC"):
        cands.append(os.environ["WB_CLIENT_SYNC"])
    # 仓库布局（../workbuddy-checkin）与部署布局（../wb-checkin）都支持
    cands += [os.path.join(HERE, os.pardir, "workbuddy-checkin", "client_auth_sync.py"),
              os.path.join(HERE, os.pardir, "wb-checkin", "client_auth_sync.py")]
    sync = next((os.path.normpath(p) for p in cands if os.path.exists(p)), "")
    if not sync:
        return ""
    try:
        r = subprocess.run([PY, sync, "--quiet"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60, env=CHILD_ENV)
        return "[客户端凭据同步] exit=%s" % r.returncode
    except Exception as exc:
        return "[客户端凭据同步] 异常：%r" % (exc,)


def main():
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    head = ""
    _bridge_msg = sync_client_creds()
    if _bridge_msg:
        head = _bridge_msg + "\n"
    # 0) 密钥自愈：客户端升级会轮换 at-rest 密钥，而三处读密钥的路径
    #    （atrest.key / travel/protector.json / wb-checkin/protector.json）互不相通。
    #    这里用当前 auth 信封试解，把三处统一到能解开的那一把；解不开就不动任何文件。
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import key_sync
        ok, msg = key_sync.sync(quiet=True)
        head = "[密钥自愈] %s：%s\n" % ("OK" if ok else "FAIL", msg)
    except Exception as exc:
        head = "[密钥自愈] 异常：%r\n" % (exc,)

    try:
        out, err = run_buddy()
        # 凭据类失败：自愈可能刚好补上了落后的 atrest.key，补完重试一次
        if any(h in err for h in CRED_HINTS):
            try:
                import key_sync
                _ok2, msg2 = key_sync.sync(quiet=True)
                head += "[密钥自愈·重试前] %s\n" % msg2
            except Exception as exc:
                head += "[密钥自愈·重试前] 异常：%r\n" % (exc,)
            out2, err2 = run_buddy()
            if out2 or not err2:
                out, err = out2, err2
            else:
                out = (out + "\n[重试 stderr] " + err2).strip()
        if err:
            out += "\n[stderr] " + err
        # 提取关键字段摘要，方便扫日志
        summary = ""
        try:
            import json
            d = json.loads(out.split("[stderr]")[0])
            t = d.get("travel") or {}
            summary = " | state=%s reward=%s limit_reached=%s auto_log=%s" % (
                t.get("state"), t.get("reward_credit"),
                t.get("daily_limit_reached"), t.get("auto_log"))
        except Exception:
            pass
        out = out[:4000] + summary
    except Exception as e:
        out = "EXCEPTION: %r" % (e,)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write("\n===== %s =====\n%s%s\n" % (ts, head, out))
    # 第二步：账号库中全部个人账号的旅行闭环（先领后派，企业号自动跳过）
    # 主账号重复跑一次是幂等的（旅行中/达上限会被跳过），保证不漏任何账号。
    try:
        subprocess.run([PY, MULTI], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=300,
                       env=CHILD_ENV)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
