# -*- coding: utf-8 -*-
"""密钥自愈：让旅行链路始终用上「当前有效」的 at-rest 密钥（2026-12-12）。

问题背景
--------
旅行链路有两条读密钥的路径，互不相通：
  * buddy_station.py  -> ~\\.workbuddy\\scripts\\atrest.key（单行明文 secret）
  * multi_travel.py   -> workbuddy-travel\\protector.json（经 wb_auth_decrypt）
客户端升级会轮换 at-rest 密钥（keyId 变），任何一处落后就解密失败 / 401；
而签到脚本用的是 wb-checkin\\protector.json，可能已经是最新的 —— 于是出现
「签到一直正常、旅行悄悄全断」的假象（2026-12-03~12-11 连续 8 天）。

本模块的做法
------------
不信任任何单一文件：拿当前客户端 auth 文件里的 accessToken 信封当试纸，
逐个候选密钥试解，能解开的才是「现在就有效」的密钥，再同步到三处。
全部解不开时不覆盖任何文件（避免把能用的写坏），只回报原因并提示重跑 mem_scan。
密钥本身不打印、不进日志，只记来源、keyId 与指纹前 8 位。
"""
import base64
import datetime
import hashlib
import json
import os
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
WB_CHECKIN_KEY = r"C:\tools\wb-checkin\protector.json"
TRAVEL_KEY = os.path.join(HERE, "protector.json")
ATREST_KEY = os.path.expanduser(r"~\.workbuddy\scripts\atrest.key")
LOG = os.path.join(HERE, "key_sync.log")

# auth 文件位置与 wb_checkin.py / wb_auth_decrypt.py 保持一致
_BASE = os.environ.get("LOCALAPPDATA") or os.path.expanduser(r"~\AppData\Local")
AUTH_FILE = os.path.join(_BASE, "CodeBuddyExtension", "Data", "Public", "auth",
                         "workbuddy-desktop.info")


def _log(msg):
    ts = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (ts, msg))
    except Exception:
        pass


def _read_protector(path):
    """返回 (secret, keyId)；文件缺失或格式不对返回 None。"""
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        secret = (d.get("atRestSecretKey") or "").strip()
        if not secret:
            return None
        return secret, (d.get("keyId") or "")
    except Exception:
        return None


def _read_atrest():
    try:
        with open(ATREST_KEY, "r", encoding="utf-8") as f:
            s = f.read().strip()
        return s or None
    except Exception:
        return None


def _fingerprint(secret):
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()[:8]


def _try_decrypt(secret, envelope_b64):
    """用指定 secret 试解 auth 信封。成功返回 True，失败返回 False。

    算法与 wb_auth_decrypt.unwrap 完全一致（AES-256-GCM，key=sha256(secret)，
    AAD 为 WB-AAD 帧）。这里只做「能不能解开」的判定，不返回明文。
    """
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        return None  # 依赖缺失：调用方按「无法判定」处理，不动任何文件
    try:
        env = json.loads(base64.b64decode(envelope_b64))
        key = hashlib.sha256(secret.encode("utf-8")).digest()
        aad = (b"WB-AAD\x00" + b"\x01"
               + (5).to_bytes(4, "big") + b"WBEV1"
               + (6).to_bytes(4, "big") + b"sym-v1"
               + int(env["suite"]).to_bytes(4, "big")
               + (16).to_bytes(4, "big") + env["keyId"].encode()
               + b"\x02" + b"\x00" + b"\x00")
        AESGCM(key).decrypt(
            base64.b64decode(env["nonce"]),
            base64.b64decode(env["ciphertext"]) + base64.b64decode(env["authTag"]),
            aad,
        )
        return True
    except Exception:
        return False


def _write_protector(path, secret, key_id):
    """写 protector.json，写前按天备份一次。"""
    if os.path.exists(path):
        bak = path + ".bak-keysync-" + datetime.datetime.now().strftime("%Y%m%d")
        if not os.path.exists(bak):
            shutil.copy2(path, bak)
    d = {"atRestSecretKey": secret}
    if key_id:
        d["keyId"] = key_id
    with open(path, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def sync(quiet=False):
    """确保三处密钥都是当前有效的那把。返回 (ok, message)。

    ok=False 只表示「拿不到能用的密钥」，此时一个文件都不改，交给人工 / mem_scan。
    """
    try:
        with open(AUTH_FILE, "r", encoding="utf-8") as f:
            auth = json.load(f).get("auth") or {}
    except Exception as exc:
        msg = "读 auth 文件失败：%s: %s" % (type(exc).__name__, exc)
        _log(msg)
        return False, msg

    at = auth.get("accessToken")
    if isinstance(at, str) and at:
        msg = "客户端 token 为明文，没有可试解的信封（跳过自愈）"
        _log(msg)
        return True, msg
    envelope = at.get("envelope") if isinstance(at, dict) else None
    if not envelope:
        msg = "auth 文件里没有 accessToken 信封，无法判定密钥有效性"
        _log(msg)
        return False, msg

    cands = []
    for name, path in (("wb-checkin", WB_CHECKIN_KEY), ("workbuddy-travel", TRAVEL_KEY)):
        got = _read_protector(path)
        if got:
            cands.append((name, got[0], got[1]))
    raw = _read_atrest()
    if raw:
        cands.append(("atrest.key", raw, ""))

    if not cands:
        msg = "三处都没有密钥文件 → 请运行 C:\\tools\\wb-checkin\\mem_scan.py 提取"
        _log(msg)
        return False, msg

    winner = None
    unknown = 0
    for name, secret, kid in cands:
        verdict = _try_decrypt(secret, envelope)
        if verdict is True:
            winner = (name, secret, kid)
            break
        if verdict is None:
            unknown += 1

    if winner is None:
        if unknown == len(cands):
            msg = "缺少 cryptography，无法判定密钥（未改动任何文件）"
        else:
            msg = ("%d 个候选密钥都解不开 %s 的信封（客户端可能刚轮换 at-rest 密钥）"
                   " → 请重跑 C:\\tools\\wb-checkin\\mem_scan.py 后再运行"
                   % (len(cands), os.path.basename(AUTH_FILE)))
        _log(msg)
        return False, msg

    name, secret, kid = winner
    changed = []

    if _read_atrest() != secret:
        try:
            os.makedirs(os.path.dirname(ATREST_KEY), exist_ok=True)
            with open(ATREST_KEY, "w", encoding="utf-8") as f:
                f.write(secret + "\n")
            try:
                os.chmod(ATREST_KEY, 0o600)
            except Exception:
                pass
            changed.append("atrest.key")
        except Exception as exc:
            _log("写 atrest.key 失败：%s" % exc)

    cur = _read_protector(TRAVEL_KEY)
    if not cur or cur[0] != secret:
        try:
            _write_protector(TRAVEL_KEY, secret, kid or (cur[1] if cur else ""))
            changed.append("workbuddy-travel/protector.json")
        except Exception as exc:
            _log("写 workbuddy-travel/protector.json 失败：%s" % exc)

    # wb-checkin 是签到侧真源：只有它自己那把确实解不开时才覆盖
    cur2 = _read_protector(WB_CHECKIN_KEY)
    if not cur2 or _try_decrypt(cur2[0], envelope) is not True:
        try:
            _write_protector(WB_CHECKIN_KEY, secret, kid or (cur2[1] if cur2 else ""))
            changed.append("wb-checkin/protector.json")
        except Exception as exc:
            _log("写 wb-checkin/protector.json 失败：%s" % exc)

    msg = ("有效密钥来自 %s（指纹 %s%s）；%s"
           % (name, _fingerprint(secret),
              ("，keyId " + kid) if kid else "",
              ("已同步 " + "、".join(changed)) if changed else "三处已一致，无需写入"))
    _log(msg)
    if not quiet:
        print(msg)
    return True, msg


if __name__ == "__main__":
    print(sync()[1])
