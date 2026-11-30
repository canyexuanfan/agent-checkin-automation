# -*- coding: utf-8 -*-
"""扫描 WorkBuddy 进程内存，提取 at-rest 加密的 bootstrap 密钥。

只读操作：OpenProcess(PROCESS_VM_READ|PROCESS_QUERY_LIMITED_INFORMATION) + VirtualQueryEx + ReadProcessMemory。
候选 = 内存中 `"atRestSecretKey":"<base64>"` 模式。

校验方式（无硬编码，换机 / 换安装路径 / 换账号都能直接跑）：
  1. 从本机 auth 目录现有 *.info 的 $wbEncrypted 信封里读出 keyId —— 客户端加密时实际用的那个
  2. 用候选密钥派生 keyId 与之比对
  3. 再用 AES-256-GCM 真实解一次 accessToken 做二次确认（cryptography 可用时）
  4. 万一本机还没有信封（未登录），退化为「唯一候选直接采用并提示未校验」
"""
import argparse
import base64
import ctypes
import hashlib
import json
import os
import re
import sys
from ctypes import wintypes

k32 = ctypes.windll.kernel32
psapi = ctypes.windll.psapi

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MAX_PATH = 260


def list_target_processes():
    arr = (wintypes.DWORD * 4096)()
    cb = wintypes.DWORD()
    psapi.EnumProcesses(ctypes.byref(arr), ctypes.sizeof(arr), ctypes.byref(cb))
    n = cb.value // ctypes.sizeof(wintypes.DWORD)
    hits = []
    for i in range(n):
        pid = arr[i]
        if not pid:
            continue
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            continue
        try:
            buf = ctypes.create_unicode_buffer(MAX_PATH)
            size = wintypes.DWORD(MAX_PATH)
            if psapi.GetModuleFileNameExW(h, None, buf, ctypes.byref(size)):
                p = buf.value.lower().replace("/", "\\")
                name = p.rsplit("\\", 1)[-1]
                # 只看主程序自身的文件名，不绑安装路径；
                # 避免把 ..\.workbuddy\binaries\node.exe、sandbox-cli.exe 这类同路径字样的进程也扫进来
                if name.endswith(".exe") and ("workbuddy" in name or "codebuddy" in name):
                    hits.append((pid, buf.value))
        finally:
            k32.CloseHandle(h)
    return hits


class MINFO(ctypes.Structure):
    _fields_ = [("BaseAddress", ctypes.c_void_p), ("AllocationBase", ctypes.c_void_p),
                ("AllocationProtect", wintypes.DWORD), ("RegionSize", ctypes.c_size_t),
                ("State", wintypes.DWORD), ("Protect", wintypes.DWORD), ("Type", wintypes.DWORD)]


MEM_COMMIT = 0x1000
PAGE_READABLE = {0x02, 0x04, 0x20, 0x40}  # READONLY, READWRITE, EXECUTE_READ, EXECUTE_READWRITE


def scan_process(pid, patterns):
    h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return None, "OpenProcess failed err=%d" % k32.GetLastError()
    found = []
    addr = 0
    addrtype = type(addr)
    mbi = MINFO()
    size = ctypes.sizeof(mbi)
    total = 0
    try:
        while True:
            if not k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), size):
                break
            base = mbi.BaseAddress or 0
            rsize = mbi.RegionSize or 0
            if mbi.State == MEM_COMMIT and mbi.Protect in PAGE_READABLE and rsize < (1 << 30):
                buf = ctypes.create_string_buffer(rsize)
                read = ctypes.c_size_t(0)
                if k32.ReadProcessMemory(h, ctypes.c_void_p(base), buf, rsize, ctypes.byref(read)):
                    data = buf.raw[:read.value]
                    total += read.value
                    for pat in patterns:
                        for m in re.finditer(pat, data):
                            found.append(m.group(1))
            addr = base + rsize
            if addr >= (1 << 47) or rsize == 0:
                break
    finally:
        k32.CloseHandle(h)
    return found, "scanned %.1f MB" % (total / 1048576.0)


def auth_dir():
    """跨平台定位 WorkBuddy auth 目录（与 wb_checkin.py 的 auth_dir() 保持一致）。"""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
        return os.path.join(base, "CodeBuddyExtension", "Data", "Public", "auth")
    if sys.platform == "darwin":
        return os.path.expanduser(
            "~/Library/Application Support/CodeBuddyExtension/Data/Public/auth"
        )
    return os.path.expanduser("~/.config/CodeBuddyExtension/Data/Public/auth")


def scan_envelopes():
    """只读收集 auth 目录下所有 *.info 里的 accessToken 信封 -> [(文件名, 信封dict)]。"""
    out = []
    d = auth_dir()
    if not os.path.isdir(d):
        return out
    for fn in sorted(os.listdir(d)):
        if not fn.endswith(".info"):
            continue
        try:
            with open(os.path.join(d, fn), encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        raw = [(data.get("auth") or {}).get("accessToken")]
        for acc in data.get("accounts") or []:
            if isinstance(acc, dict):
                raw.append((acc.get("auth") or {}).get("accessToken"))
        for v in raw:
            if isinstance(v, dict) and v.get("envelope"):
                try:
                    out.append((fn, json.loads(base64.b64decode(v["envelope"]))))
                except Exception:
                    pass
    return out


def _aad(env):
    """复刻客户端 AAD 帧（WB-AAD v1），用于真实解密验证。"""
    return (
        b"WB-AAD\x00" + b"\x01"
        + (5).to_bytes(4, "big") + b"WBEV1"
        + (6).to_bytes(4, "big") + b"sym-v1"
        + (env["suite"]).to_bytes(4, "big")
        + (16).to_bytes(4, "big") + env["keyId"].encode()
        + b"\x02"
        + b"\x00"
        + b"\x00"
    )


def can_decrypt(secret, env):
    """用候选密钥真实解一次信封。True=解开 / False=解不开 / None=没有 cryptography 无法判断。"""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except Exception:
        return None
    try:
        key = hashlib.sha256(secret.encode("utf-8")).digest()
        AESGCM(key).decrypt(
            base64.b64decode(env["nonce"]),
            base64.b64decode(env["ciphertext"]) + base64.b64decode(env["authTag"]),
            _aad(env),
        )
        return True
    except Exception:
        return False


def verify_candidate(cand, expected, envelopes):
    """返回 (是否采用, 说明)。真实解密优先，keyId 比对兜底。"""
    key = hashlib.sha256(cand.encode("utf-8")).digest()
    kid = hashlib.sha256(key).hexdigest()[:16]

    dec_ok = None
    for _, env in envelopes:
        r = can_decrypt(cand, env)
        if r is None:          # 缺 cryptography：放弃解密验证
            dec_ok = None
            break
        if r:                  # 任一信封能解开即可
            dec_ok = True
            break
        dec_ok = False
    if dec_ok:
        return True, "keyId=%s 且真实解密通过" % kid
    if dec_ok is False:
        return False, "keyId=%s 解密校验失败" % kid
    if expected:
        if kid in expected:
            return True, "keyId=%s 命中信封期望值（未做解密验证）" % kid
        return False, "keyId=%s 不在期望集合 %s 内" % (kid, sorted(expected))
    return False, "keyId=%s 无法校验（无信封）" % kid


def main():
    ap = argparse.ArgumentParser(
        description="从 WorkBuddy 进程内存提取 at-rest 密钥（只读，不修改客户端）"
    )
    ap.add_argument("pid", nargs="?", type=int, help="只扫指定进程 PID（可选，扫单个更快）")
    ap.add_argument("--out", default=None, help="输出路径，默认脚本同目录 protector.json")
    ap.add_argument("--dry-run", action="store_true", help="只校验并报告，不写文件")
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    out_path = args.out or os.path.join(here, "protector.json")

    envelopes = scan_envelopes()
    expected = {env.get("keyId") for _, env in envelopes if env.get("keyId")}
    print("auth 目录:", auth_dir())
    print("信封数: %d | 期望 keyId: %s" % (len(envelopes), ", ".join(sorted(expected)) or "(无)"))

    pat = re.compile(rb'"atRestSecretKey"\s*:\s*"([A-Za-z0-9+/=]{40,60})"')
    targets = list_target_processes()
    if args.pid:
        targets = [t for t in targets if t[0] == args.pid]
    if not targets:
        print("未找到 WorkBuddy / CodeBuddy 进程（客户端需处于运行状态）")
        return 1

    print("目标进程:")
    for pid, path in targets:
        print(" ", pid, path)

    results = []
    for pid, path in targets:
        found, info = scan_process(pid, [pat])
        print("pid", pid, "->", info, "| candidates:", len(found) if found else 0)
        if found:
            results.extend(found)

    cands = set()
    for c in results:
        if isinstance(c, bytes):
            c = c.decode("ascii", "ignore")
        if c:
            cands.add(c)

    ok = []
    for cand in sorted(cands):
        good, note = verify_candidate(cand, expected, envelopes)
        print("  候选 len=%d -> %s%s" % (len(cand), note, "  [采用]" if good else ""))
        if good:
            ok.append((cand, note))

    # 本机还没登录、拿不到信封时：唯一候选直接采用，但明确标注未校验
    if not ok and len(cands) == 1 and not envelopes:
        only = next(iter(cands))
        ok.append((only, "无信封可校验，采用唯一候选（未验证）"))

    if not ok:
        print("NO MATCH —— 未取到可用密钥。确认客户端已登录并在运行后重试。")
        return 1

    cand, note = ok[0]
    kid = hashlib.sha256(hashlib.sha256(cand.encode("utf-8")).digest()).hexdigest()[:16]
    if args.dry_run:
        print("DRY-RUN：校验通过（%s），未写入 %s" % (note, out_path))
        return 0
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"atRestSecretKey": cand, "keyId": kid}, f)
    print("SUCCESS -> %s（%s）" % (out_path, note))
    return 0


if __name__ == "__main__":
    sys.exit(main())
