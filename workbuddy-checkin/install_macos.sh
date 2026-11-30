#!/bin/bash
# WorkBuddy 每日积分签到 —— macOS 一键安装（launchd 每天 09:05）
# 用法：bash install_macos.sh        安装/重装
#      bash install_macos.sh remove 卸载
set -e

LABEL="com.tongchengniu.wbcheckin"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DIR="$(cd "$(dirname "$0")" && pwd)"
SCRIPT="$DIR/wb_checkin.py"

if [ "$1" = "remove" ]; then
    launchctl unload "$PLIST" 2>/dev/null || true
    rm -f "$PLIST"
    echo "已卸载：$LABEL"
    exit 0
fi

PY="$(command -v python3 || true)"
[ -z "$PY" ] && { echo "找不到 python3，请先装 Python 3"; exit 1; }
[ -f "$SCRIPT" ] && echo "脚本：$SCRIPT" || { echo "找不到 $SCRIPT"; exit 1; }

AUTH_DIR="$HOME/Library/Application Support/CodeBuddyExtension/Data/Public/auth"
AUTH_PRIMARY="$AUTH_DIR/workbuddy-desktop.info"
AUTH_AI="$AUTH_DIR/workbuddy-desktop-ai.info"
[ -f "$AUTH_PRIMARY" ] || [ -f "$AUTH_AI" ] || echo "提醒：没找到凭据文件，请先打开一次 WorkBuddy 客户端登录"

# --- 凭据格式检测 ---------------------------------------------------------
# 新版客户端的 accessToken 是 {"$wbEncrypted":1,"envelope":...} 信封，必须解密；
# 旧版是明文 JWT。这里只做检测，不在 macOS 上假装能提取密钥。
need_decrypt=0
for f in "$AUTH_PRIMARY" "$AUTH_AI"; do
    [ -f "$f" ] || continue
    if grep -q 'wbEncrypted' "$f" 2>/dev/null; then need_decrypt=1; fi
done

if [ "$need_decrypt" = "1" ]; then
    echo "凭据为加密格式（\$wbEncrypted 信封），需要解密助手与 at-rest 密钥："
    [ -f "$DIR/wb_auth_decrypt.py" ] || {
        echo "  [X] 缺少 wb_auth_decrypt.py，请从仓库复制到 $DIR"
        exit 1
    }
    if [ ! -f "$DIR/protector.json" ]; then
        echo "  [X] 缺少 protector.json（at-rest 主密钥）"
        echo "      macOS 密钥提取尚未实现：mem_scan.py 依赖 Win32 API"
        echo "      (OpenProcess / VirtualQueryEx / ReadProcessMemory)，macOS 无法运行。"
        echo "      需另行从 Keychain 或进程内存取得，文件格式："
        echo '      {"atRestSecretKey":"<44 字符 base64>","keyId":"<16 位 hex>"}'
        echo "      拿到后放到 $DIR/protector.json 再重跑本脚本。"
        exit 1
    fi
    echo "  [OK] wb_auth_decrypt.py + protector.json 均存在"
    if ! "$PY" -c "import cryptography" 2>/dev/null; then
        echo "  安装依赖 cryptography ..."
        "$PY" -m pip install --user --disable-pip-version-check --quiet cryptography \
            || { echo "  [X] cryptography 安装失败，请检查网络/代理"; exit 1; }
    fi
    echo "  [OK] cryptography 可用"
else
    echo "  [OK] 凭据为明文格式，无需解密助手"
fi

mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$LABEL</string>
    <key>ProgramArguments</key>
    <array>
        <string>$PY</string>
        <string>$SCRIPT</string>
        <string>--verbose</string>
    </array>
    <key>WorkingDirectory</key>
    <string>$DIR</string>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key><integer>9</integer>
        <key>Minute</key><integer>5</integer>
    </dict>
    <key>StandardOutPath</key>
    <string>$DIR/launchd.out.log</string>
    <key>StandardErrorPath</key>
    <string>$DIR/launchd.err.log</string>
    <key>RunAtLoad</key>
    <false/>
</dict>
</plist>
EOF

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"

echo "已安装：$PLIST（每天 09:05 自动签到）"
echo "--- 立即试跑一次验证（要看到「签到成功 / 已签到」才算通过）---"
set +e
OUT="$("$PY" "$SCRIPT" --verbose 2>&1)"
RC=$?
set -e
echo "$OUT"
if echo "$OUT" | grep -qE "签到成功|已签到|领取成功"; then
    echo "[OK] 试跑通过"
else
    echo "[X] 试跑未出现成功标记（退出码 $RC）"
    echo "    任务已注册，但请先按上面的输出排查，否则每天都会静默失败。"
    exit 1
fi
