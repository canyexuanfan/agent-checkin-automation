# -*- coding: utf-8 -*-
"""计划任务入口：刷新账号库并写日志（pythonw 无控制台，必须自己接管输出）。

由「WorkBuddy账号保活」计划任务每天调用；也可手动 `python keepalive_refresh.py`。
"""
import datetime
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "vault_refresh.log")
MAX_BYTES = 512 * 1024


def _rotate():
    try:
        if os.path.getsize(LOG) > MAX_BYTES:
            os.replace(LOG, LOG + ".1")
    except OSError:
        pass


def main():
    _rotate()
    f = open(LOG, "a", encoding="utf-8", buffering=1)
    sys.stdout = f
    sys.stderr = f
    print("\n===== %s =====" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    # 兜底：确保 wb-switch 切换桥看门狗常驻（2026-12-17，脱离 job 拉起；失败不影响刷新）
    try:
        import subprocess
        _ens = os.path.join(os.environ.get("CHECKIN_ROOT") or r"C:\tools",
                            "wb-switch-sync", "ensure_running.py")
        if os.path.exists(_ens):
            r = subprocess.run([sys.executable, _ens], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=40,
                               creationflags=0x08000000)
            print("切换桥看门狗兜底：exit=%s" % r.returncode)
    except Exception as exc:  # noqa: BLE001
        print("切换桥看门狗兜底异常（忽略）：%r" % (exc,))
    try:
        import account_login
        rc = account_login.cmd_refresh()
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        rc = 1
    print("exit=%s" % rc)
    f.flush()
    return rc


if __name__ == "__main__":
    sys.exit(main())
