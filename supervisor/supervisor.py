# -*- coding: utf-8 -*-
"""签到补跑巡检（supervisor）：检查当天各签到任务是否成功，失败的自动补跑。

背景：主任务 00:05（DuMate 00:07）运行，遇临时断网/网络抖动会失败且无人补跑。
本脚本由计划任务在 00:45 / 08:30 / 12:45 触发，作为兜底：

判定规则（每个任务）：
  1) 先扫当天日志里的成功标记（幂等脚本重跑无副作用，但能不跑就不跑）
  2) 没有成功标记 → 运行脚本，退出码 0 = 成功（wb/minimax/dumate）
  3) travel 特殊：退出码不反映网络失败，改看日志——
     当天有成功标记(已派出/旅行中/已达上限/领取旅行奖励)且无失败标记 → 成功；
     否则补跑，并只评估补跑新增的日志段（旧失败行不重复计）
状态记录：supervisor_state.json（按天） + supervisor.log

用法：python supervisor.py            # 巡检+补跑
      python supervisor.py --dry-run  # 只检查不补跑
"""
import json
import os
import re
import subprocess
import sys
import datetime

def _resolve_py():
    """解析子进程解释器，不再写死用户名与版本号。

    优先级：环境变量 CHECKIN_PY > 当前解释器（计划任务用 pythonw.exe 启动，值即 pythonw.exe）
    若当前是 python.exe（手动运行），优先切到同目录 pythonw.exe，避免每个子任务弹控制台。
    """
    env = os.environ.get("CHECKIN_PY")
    if env and os.path.exists(env):
        return env
    exe = sys.executable
    if os.path.basename(exe).lower() == "python.exe":
        cand = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.exists(cand):
            return cand
    return exe


DIR = os.path.dirname(os.path.abspath(__file__))
PY = _resolve_py()


def _detect_root():
    """部署根目录：环境变量 CHECKIN_ROOT 优先；否则若上级目录含签到模块
    （仓库布局 workbuddy-checkin/ 或旧部署布局 wb-checkin/），直接用上级目录；
    最后才回退旧版固定的 C:\\tools。这样 clone 到任意目录即可直接运行。"""
    env = os.environ.get("CHECKIN_ROOT")
    if env:
        return env
    parent = os.path.dirname(DIR)
    for name in ("workbuddy-checkin", "wb-checkin"):
        if os.path.isdir(os.path.join(parent, name)):
            return parent
    return r"C:\tools"


# 各签到工具的根目录（自动探测，见 _detect_root）
ROOT = _detect_root()
STATE_PATH = os.path.join(DIR, "supervisor_state.json")
SLOG = os.path.join(DIR, "supervisor.log")
# 安装时写入的每日任务时间（{"wb": "08:00", ...}），巡检在各任务时间到达前跳过该任务
SCHEDULE_PATH = os.path.join(DIR, "supervisor_schedule.json")
PASSES = 3          # 最多巡检轮数（首轮 + 2 轮补跑）
PASS_SLEEP = 180    # 轮间等待（秒），给网络恢复留时间
CHILD_TIMEOUT = 900

TRAVEL_OK_RE = re.compile(r"已派出|旅行中|已达上限|领取旅行奖励")
TRAVEL_BAD_RE = re.compile(r"查询旅行状态失败|派遣失败|领取失败|token 已过期|缺少可用 token")

_SUBDIR_ALIASES = {
    "wb-checkin": ("wb-checkin", "workbuddy-checkin"),
    "workbuddy-checkin": ("workbuddy-checkin", "wb-checkin"),
}


def _module_dir(sub):
    """解析模块目录：兼容仓库布局（workbuddy-checkin）与旧部署布局（wb-checkin）。"""
    for name in _SUBDIR_ALIASES.get(sub, (sub,)):
        cand = os.path.join(ROOT, name)
        if os.path.isdir(cand):
            return cand
    return os.path.join(ROOT, sub)


def _tool(sub, script, log_name=None):
    """拼出单个工具脚本与日志的绝对路径（相对 ROOT），避免把 C:\\tools 写死。"""
    base = _module_dir(sub)
    return (
        os.path.join(base, script),
        os.path.join(base, log_name or (script[:-3] + ".log")),
    )


def load_schedule():
    """读取本机安装配置：{"enabled": ["wb", ...], "times": {"wb": "08:00", ...}}。
    文件不存在或损坏时返回空 dict：所有任务视为启用、无额外时间限制（兼容旧部署）。"""
    try:
        with open(SCHEDULE_PATH, "r", encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def task_enabled(task_name, schedule):
    """安装配置里未列出的任务直接跳过（例如本机没装 MiniMax 就不必每天补跑它）。"""
    enabled = (schedule or {}).get("enabled")
    return True if not isinstance(enabled, list) else task_name in enabled


def not_before_of(task, schedule):
    """任务的生效"最早可运行时间"= 代码内固定值 与 安装配置 两者取晚。"""
    times = (schedule or {}).get("times")
    times = times if isinstance(times, dict) else {}
    vals = []
    for v in (task.get("not_before"), times.get(task["name"])):
        if isinstance(v, str) and re.match(r"^([01]\d|2[0-3]):[0-5]\d$", v):
            vals.append(v)
    return max(vals) if vals else None


_WB_SCRIPT, _WB_LOG = _tool("wb-checkin", "wb_checkin.py", "checkin.log")
_MM_SCRIPT, _MM_LOG = _tool("minimax-checkin", "minimax_checkin.py", "minimax-checkin.log")
_DM_SCRIPT, _DM_LOG = _tool("dumate-checkin", "dumate_checkin.py", "dumate-checkin.log")
_TV_SCRIPT, _TV_LOG = _tool("workbuddy-travel", "multi_travel.py", "multi_travel.log")
_IM_SCRIPT, _IM_LOG = _tool("ima-checkin", "ima_checkin.py", "ima-checkin.log")
_QD_SCRIPT, _QD_LOG = _tool("qoder-checkin", "qoder_checkin.py", "qoder-checkin.log")

TASKS = [
    # 「今日已签到=False」是状态行的字面值，不是成功证据。
    # 旧写法 r"签到成功|已签到" 会命中它，让漏签在巡检里显示为成功（2026-12-12 修）。
    # 负向断言只放行「已签到过了/已签到，视为成功/已签到=True」这类真结论。
    {"name": "wb", "script": _WB_SCRIPT, "args": ["--verbose"],
     "log": _WB_LOG, "mode": "exit",
     "ok_re": re.compile(r"签到成功|已签到(?!\s*[=:]\s*(?:False|false|0\b|否))")},
    {"name": "minimax", "script": _MM_SCRIPT, "args": [],
     "log": _MM_LOG, "mode": "exit",
     "ok_re": re.compile(r"签到成功|已签到")},
    {"name": "dumate", "script": _DM_SCRIPT, "args": [],
     "log": _DM_LOG, "mode": "exit",
     "ok_re": re.compile(r"签到成功")},
    {"name": "travel", "script": _TV_SCRIPT, "args": [],
     "log": _TV_LOG, "mode": "travel"},
    # 豆包工作：已从自动巡检移除（2026-11-02）。
    # 原因：实证表明 landing/get 只读探测并非零风险——服务端会统计"打开面板"
    # 行为，高频调用（含多次探测实验）与活动撤场强相关（10-23/10-26/11-02 三次）。
    # 今后豆包只在用户明确要求时手动运行 dw_checkin.py，自动化不再触碰其接口。
    # ima 每日登录福利：脚本内部先只读查询，状态=已领取时不发签到请求
    {"name": "ima", "script": _IM_SCRIPT, "args": [],
     "log": _IM_LOG, "mode": "exit",
     "ok_re": re.compile(r"签到成功|已签到|领取成功")},
    # Qoder CN 每日 100 Credits：10:00（UTC+8）开放领取，主任务 10:05 跑；
    # 10:05 前巡检跳过，避免 00:45/08:30 轮次空跑（活动未下发时返回 2）。
    {"name": "qoder", "script": _QD_SCRIPT, "args": [],
     "log": _QD_LOG, "mode": "exit", "not_before": "10:05",
     "ok_re": re.compile(r"签到成功|今日已领取")},
]


SLOG_MAX_BYTES = 2 * 1024 * 1024  # 单文件上限 2MB，超出滚动为 .1（只留一代）


def _rotate_slog():
    try:
        if not os.path.exists(SLOG) or os.path.getsize(SLOG) <= SLOG_MAX_BYTES:
            return
        bak = SLOG + ".1"
        if os.path.exists(bak):
            os.remove(bak)
        os.replace(SLOG, bak)
    except Exception:
        pass


def slog(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    _rotate_slog()
    with open(SLOG, "a", encoding="utf-8") as f:
        f.write("[%s] %s\n" % (ts, msg))
    try:
        print("[%s] %s" % (ts, msg))
    except Exception:
        pass


def today():
    return datetime.date.today().isoformat()


def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st):
    # 只保留最近 14 天，防止无限膨胀
    keys = sorted(st.keys())[-14:]
    trimmed = {k: st[k] for k in keys}
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(trimmed, f, ensure_ascii=False, indent=1)


def today_log_text(path):
    """返回日志中属于今天的行拼接文本。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except Exception:
        return ""
    prefix = "[%s " % today()
    return "".join(ln for ln in lines if ln.startswith(prefix))


def log_size(path):
    try:
        return os.path.getsize(path)
    except Exception:
        return 0


def log_tail(path, offset):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            f.seek(offset)
            return f.read()
    except Exception:
        return ""


def run_script(task):
    """运行签到脚本（无窗口），返回退出码。脚本自带日志与幂等。"""
    cmd = [PY, task["script"]] + task.get("args", [])
    try:
        p = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=CHILD_TIMEOUT, creationflags=0x08000000)
        return p.returncode
    except Exception as exc:
        slog("  运行异常：%r" % exc)
        return -1


def _eval_travel(text):
    """逐账号判定：每个非企业账号「今天最后一条结果」都成功，才算整体成功。

    旧实现是「按时间顺序找最后一条匹配行」决定整体（2026-12-03~12-11 的教训）：
    multi_travel.log 里某账号每轮都写「今日派遣已达上限」= 成功，把另一账号持续的
    「查询旅行状态失败（HTTP 401）」压掉了，于是 supervisor 从不补跑，
    另一账号的旅行奖励连挂 8 天也没人管 —— 只看整体等于看不见单账号故障。
    """
    latest = {}
    for ln in text.splitlines():
        m = re.search(r"多账号 \[([^\]]+)\]：(.*)", ln)
        if not m:
            continue
        nick, msg = m.group(1).strip(), m.group(2)
        if "企业账号" in msg:
            latest[nick] = True          # 企业号本身没有旅行机制，不阻塞整体
        elif TRAVEL_BAD_RE.search(msg):
            latest[nick] = False
        elif TRAVEL_OK_RE.search(msg):
            latest[nick] = True
        # 「token 剩余 x 天」这类诊断行不改变判定
    if not latest:
        return False
    bad = [n for n, ok in latest.items() if not ok]
    if bad:
        slog("travel：账号 %s 今天未成功，需要补跑" % "、".join(bad))
        return False
    return True


def eval_task(task, extra_text=""):
    """评估任务当天是否已成功。extra_text 用于 travel 只看新增段。"""
    t = today_log_text(task["log"]) + extra_text
    if task["mode"] == "travel":
        return _eval_travel(t)
    if task.get("settled_re") and task["settled_re"].search(t):
        # 无活动投放/今日已尝试 → 视为已处理（脚本内部有每日1次硬限制，安全）
        return True
    return bool(task["ok_re"].search(t))


def process(task, state, dry=False, schedule=None):
    """处理单个任务。返回 True=当天已成功。"""
    name = task["name"]
    day_state = state.setdefault(today(), {})

    # -1) 本机安装配置里未启用的任务跳过（没有对应客户端/凭据，不需要补跑）
    if not task_enabled(name, schedule):
        slog("%s：本机未启用（supervisor_schedule.json），跳过" % name)
        return True

    # 0) 本次巡检会话里已确认成功
    if day_state.get(name) == "ok":
        slog("%s：状态记录=成功，跳过" % name)
        return True

    # 固定开放时间/本机设定的任务时间之前不补跑（如 Qoder CN 每日 10:00 才放开领取窗口）
    nb = not_before_of(task, schedule)
    if nb and datetime.datetime.now().strftime("%H:%M") < nb:
        slog("%s：未到 %s，本轮巡检跳过" % (name, nb))
        return True

    # 1) 扫当天日志（主任务 00:05 成功的记录）
    if eval_task(task):
        slog("%s：当天日志有成功记录，跳过补跑" % name)
        day_state[name] = "ok"
        save_state(state)
        return True

    if dry:
        slog("%s：未发现成功记录（dry-run，不补跑）" % name)
        return False

    # 2) 补跑（travel 记录日志偏移，只看新增段）
    offset = log_size(task["log"]) if task["mode"] == "travel" else 0
    slog("%s：未成功，开始补跑 ..." % name)
    rc = run_script(task)
    if task["mode"] == "exit":
        ok = (rc == 0)
    else:
        ok = eval_task(task, extra_text=log_tail(task["log"], offset))
    if ok:
        slog("%s：补跑成功（exit=%s）" % (name, rc))
        day_state[name] = "ok"
        save_state(state)
        return True
    slog("%s：补跑失败（exit=%s），留给下一轮/下一触发点" % (name, rc))
    day_state[name] = "fail@%s" % datetime.datetime.now().strftime("%H:%M")
    save_state(state)
    return False


def sync_client_creds():
    """把客户端当前账号最新 token 回填进 vault（独立于 wb-switch）。"""
    sync = os.path.join(_module_dir("wb-checkin"), "client_auth_sync.py")
    if not os.path.exists(sync):
        return
    try:
        r = subprocess.run([PY, sync, "--quiet"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=60,
                           creationflags=0x08000000)
        slog("客户端凭据同步：exit=%s" % r.returncode)
    except Exception as exc:
        slog("客户端凭据同步：调用异常（忽略）：%r" % (exc,))


def ensure_switch_bridge():
    """兜底：确保 wb-switch 切换桥的看门狗常驻（2026-12-17）。

    看门狗/桥必须跑在脱离 job 的进程里；这里经 ensure_running.py（带
    CREATE_BREAKAWAY_FROM_JOB）拉起，计划任务每次巡检顺手保活一次。
    """
    script = os.path.join(ROOT, "wb-switch-sync", "ensure_running.py")
    if not os.path.exists(script):
        return
    try:
        r = subprocess.run([PY, script], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=40,
                           creationflags=0x08000000)
        slog("切换桥看门狗兜底：exit=%s" % r.returncode)
    except Exception as exc:
        slog("切换桥看门狗兜底：调用异常（忽略）：%r" % (exc,))


def main():
    dry = "--dry-run" in sys.argv
    slog("=== 巡检开始%s ===" % ("（dry-run）" if dry else ""))
    ensure_switch_bridge()
    sync_client_creds()
    schedule = load_schedule()
    state = load_state()
    # 清掉非今天的记录视图（save 时会裁剪）
    pending = list(TASKS)
    for i in range(1 if dry else PASSES):
        if i > 0:
            slog("--- 第 %d 轮补跑（等待 %ds 后开始）---" % (i + 1, PASS_SLEEP))
            import time
            time.sleep(PASS_SLEEP)
        still = []
        for task in pending:
            if not process(task, state, dry, schedule):
                still.append(task)
        pending = still
        if not pending:
            break
    for task in pending:
        slog("警告：%s 当天仍未成功，请人工检查日志 %s" % (task["name"], task["log"]))
    slog("=== 巡检结束：成功 %d/%d ===" % (len(TASKS) - len(pending), len(TASKS)))
    return 0 if not pending else 1


if __name__ == "__main__":
    sys.exit(main())
