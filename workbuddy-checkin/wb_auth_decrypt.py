# -*- coding: utf-8 -*-
"""wb_auth_decrypt：解密 workbuddy-desktop.info 的 accessToken 信封。

原版位于 WorkBuddy 技能目录（totorosir-workbuddy-score/scripts），会被
WorkBuddy 更新连带清除，故重建并固定放在 wb_checkin.py 同目录。
unwrap({"$wbEncrypted":1,"envelope":"<b64 json>"}) -> 明文 accessToken 字符串。

解密逻辑与 decrypt_envelope.py 一致：AES-256-GCM，
key = sha256(protector.atRestSecretKey)，AAD 为 WB-AAD 帧格式。
"""
import base64
import hashlib
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROTECTOR = os.path.join(_HERE, 'protector.json')
if not os.path.exists(_PROTECTOR):
    # 不绑固定用户目录，按顺序找：环境变量 > 脚本所在目录 > 兄弟目录
    # （wb-checkin 与 workbuddy-travel 两份脚本共用同一份密钥，双向回退都支持）
    for _c in (os.environ.get('WB_PROTECTOR', ''),
               os.path.join(_HERE, '..', 'workbuddy-travel', 'protector.json'),
               os.path.join(_HERE, '..', 'workbuddy-checkin', 'protector.json')):
        if _c and os.path.exists(_c):
            _PROTECTOR = os.path.abspath(_c)
            break


def auth_dir():
    """跨平台定位 WorkBuddy auth 目录（与 wb_checkin.py、mem_scan.py 一致）。"""
    if sys.platform == 'win32':
        base = os.environ.get('LOCALAPPDATA') or os.path.expanduser(r'~\AppData\Local')
        return os.path.join(base, 'CodeBuddyExtension', 'Data', 'Public', 'auth')
    if sys.platform == 'darwin':
        return os.path.expanduser(
            '~/Library/Application Support/CodeBuddyExtension/Data/Public/auth')
    return os.path.expanduser('~/.config/CodeBuddyExtension/Data/Public/auth')


def _lp(s):
    b = s.encode('utf-8') if isinstance(s, str) else s
    return len(b).to_bytes(4, 'big') + b


def unwrap(value):
    """输入 accessToken 字段（dict 信封），返回明文 token 字符串。"""
    if isinstance(value, str):
        return value
    if not isinstance(value, dict) or not value.get('envelope'):
        raise RuntimeError('无法识别的 accessToken 类型: %s' % type(value).__name__)

    if not os.path.exists(_PROTECTOR):
        raise RuntimeError(
            '缺少解密密钥 protector.json（查找位置：%s）。\n'
            '  Windows：运行 install_windows.ps1，它会调用 mem_scan.py 自动提取；\n'
            '           也可单独执行 mem_scan.py（需客户端正在运行且已登录）。\n'
            '  macOS：mem_scan.py 是 Win32 实现无法运行，需手工提供该文件，\n'
            '         格式 {"atRestSecretKey": "<44 字符 base64>", "keyId": "<16 位 hex>"}。'
            % _PROTECTOR
        )

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        raise RuntimeError(
            '缺少依赖 cryptography，无法解密凭据。请安装后重试：\n'
            '  <python.exe> -m pip install --user cryptography'
        )

    with open(_PROTECTOR, 'r', encoding='utf-8') as f:
        secret = json.load(f)['atRestSecretKey']
    key = hashlib.sha256(secret.encode('utf-8')).digest()

    env = json.loads(base64.b64decode(value['envelope']))
    # AAD：ec + scheme version + lp(ef.field) + lp(scheme) + suite + lp(keyId)
    #      + eh.field + optional(sequence=undefined) + final(undefined)=0
    aad = (b"WB-AAD\x00" + b"\x01"
           + (5).to_bytes(4, 'big') + b"WBEV1"
           + (6).to_bytes(4, 'big') + b"sym-v1"
           + (env['suite']).to_bytes(4, 'big')
           + (16).to_bytes(4, 'big') + env['keyId'].encode()
           + b"\x02"
           + b"\x00"
           + b"\x00")

    nonce = base64.b64decode(env['nonce'])
    ct = base64.b64decode(env['ciphertext'])
    tag = base64.b64decode(env['authTag'])
    plain = AESGCM(key).decrypt(nonce, ct + tag, aad)
    text = plain.decode('utf-8', 'strict')
    # 信封明文直接就是 token 字符串（JWT）；兼容包一层 JSON 的情况
    if text.lstrip().startswith('{'):
        dec = json.loads(text)
        token = (dec.get('auth') or {}).get('accessToken') or dec.get('accessToken')
        if not token:
            raise RuntimeError('信封解密成功但未找到 accessToken')
        return token
    return text


if __name__ == '__main__':
    info = sys.argv[1] if len(sys.argv) > 1 else os.path.join(auth_dir(), 'workbuddy-desktop.info')
    if not os.path.exists(info):
        sys.exit('找不到 auth 文件：%s（请先在客户端登录）' % info)
    with open(info, encoding='utf-8') as f:
        d = json.load(f)
    try:
        tok = unwrap(d['auth']['accessToken'])
    except FileNotFoundError:
        sys.exit('缺少密钥文件 %s —— 先运行 mem_scan.py 提取 at-rest 密钥' % _PROTECTOR)
    print('protector:', _PROTECTOR)
    print('unwrap OK, token len =', len(tok), '| head:', tok[:12] + '...')
