# WorkBuddy 每日积分签到 —— Windows 一键安装
# 对齐「本机已跑通」的配置：pythonw 直跑、每天 00:05、--verbose、任务名不变
#
# 用法：
#   powershell -ExecutionPolicy Bypass -File install_windows.ps1
#   powershell -ExecutionPolicy Bypass -File install_windows.ps1 -Time 00:05
#   powershell -ExecutionPolicy Bypass -File install_windows.ps1 -SkipTestRun
#   powershell -ExecutionPolicy Bypass -File install_windows.ps1 -Remove
param(
    [switch]$Remove,
    [string]$Time = "00:05",
    [switch]$SkipTestRun
)

$ErrorActionPreference = "Stop"
$TaskName = "WorkBuddy每日积分签到"
$Dir      = Split-Path -Parent $MyInvocation.MyCommand.Path
$Script   = Join-Path $Dir "wb_checkin.py"
$Decrypt  = Join-Path $Dir "wb_auth_decrypt.py"
$MemScan  = Join-Path $Dir "mem_scan.py"
$Protector= Join-Path $Dir "protector.json"
$Log      = Join-Path $Dir "checkin.log"

function Info($m) { Write-Host "[install] $m" }
function Warn($m) { Write-Host "[install] 警告：$m" -ForegroundColor Yellow }
function Fail($m) { Write-Host "[install] 失败：$m" -ForegroundColor Red; exit 1 }

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Info "已卸载计划任务：$TaskName"
    exit 0
}

# ---------- 1. 定位解释器：优先 WorkBuddy 自带 python ----------
function Resolve-Python {
    $c = @()
    $verRoot = Join-Path $env:USERPROFILE ".workbuddy\binaries\python\versions"
    # a) versions\current 指针（本机就是这条路：3.13.12 -> vendor\python）
    $cur = Join-Path $verRoot "current"
    if (Test-Path $cur) {
        $v = (Get-Content $cur -Raw).Trim()
        if ($v) { $c += (Join-Path $verRoot (Join-Path $v "python.exe")) }
    }
    # b) versions 下任意版本目录（新机首次运行后可能只有具体目录）
    if (Test-Path $verRoot) {
        Get-ChildItem $verRoot -Directory -ErrorAction SilentlyContinue |
            Sort-Object Name -Descending |
            ForEach-Object { $c += (Join-Path $_.FullName "python.exe") }
    }
    # c) WorkBuddy 安装目录自带的 python（安装盘不固定，从卸载注册项取位置）
    foreach ($k in @(
        "HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*",
        "HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*")) {
        Get-ItemProperty $k -ErrorAction SilentlyContinue |
            Where-Object { $_.DisplayName -like "*WorkBuddy*" -and $_.InstallLocation } |
            ForEach-Object {
                # 注册表里可能带引号（"E:\Program\WorkBuddy"），先剥掉再拼
                $loc = ($_.InstallLocation -replace '^\s*"|"\s*$', '').Trim()
                if ($loc) { $c += (Join-Path $loc "resources\vendor\python\python.exe") }
            }
    }
    # d) 系统 python
    foreach ($n in @("python", "python3")) {
        $g = Get-Command $n -ErrorAction SilentlyContinue
        if ($g) { $c += $g.Source }
    }
    foreach ($p in $c) {
        if ($p -and (Test-Path $p)) { return (Resolve-Path $p).Path }
    }
    return $null
}

if (-not (Test-Path $Script)) { Fail "找不到 $Script" }
$Py = Resolve-Python
if (-not $Py) { Fail "找不到 python。请先打开一次 WorkBuddy 客户端（它会释放自带解释器），或安装 Python 3。" }
$PyW = $Py -replace '(?i)python\.exe$', 'pythonw.exe'
if (-not (Test-Path $PyW)) { $PyW = $Py }
Info "解释器：$Py"

# ---------- 2. 依赖：cryptography（幂等） ----------
& $Py -c "import cryptography" 2>$null
if ($LASTEXITCODE -ne 0) {
    Info "安装依赖 cryptography ..."
    # 优先 --user：不写进客户端自带的 python 目录，避免客户端升级时被覆盖或校验失败
    & $Py -m pip install --user --disable-pip-version-check --no-input cryptography
    if ($LASTEXITCODE -ne 0) {
        Info "--user 安装失败，尝试直接安装 ..."
        & $Py -m pip install --disable-pip-version-check --no-input cryptography
    }
    & $Py -c "import cryptography" 2>$null
    if ($LASTEXITCODE -ne 0) { Fail "cryptography 安装失败，请检查网络/代理后重试" }
    Info "依赖已安装"
} else {
    Info "依赖 OK：cryptography"
}

# ---------- 3. 凭据文件 ----------
$Auth = Join-Path $env:LOCALAPPDATA "CodeBuddyExtension\Data\Public\auth\workbuddy-desktop.info"
if (-not (Test-Path $Auth)) {
    Fail "没找到凭据文件 $Auth 。请先打开 WorkBuddy 客户端并登录，然后重跑本脚本。"
}
Info "凭据文件存在"

# ---------- 4. at-rest 密钥（幂等：能解开就跳过） ----------
$needKey = $true
if (Test-Path $Protector) {
    & $Py $Decrypt 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) { $needKey = $false; Info "protector.json 可用，跳过密钥提取" }
}
if ($needKey) {
    if (-not (Test-Path $MemScan)) { Fail "缺少 mem_scan.py，无法提取密钥" }
    Info "提取 at-rest 密钥（客户端需在运行，约 20~30 秒）..."
    & $Py $MemScan --out $Protector
    if ($LASTEXITCODE -ne 0) { Fail "密钥提取失败：确认 WorkBuddy 客户端正在运行且已登录" }
}
& $Py $Decrypt
if ($LASTEXITCODE -ne 0) { Fail "token 解密校验失败，protector.json 与当前客户端不匹配" }

# ---------- 5. 注册计划任务（pythonw 直跑，与本机一致） ----------
$action = New-ScheduledTaskAction -Execute $PyW -Argument "`"$Script`" --verbose" -WorkingDirectory $Dir
$trigger = New-ScheduledTaskTrigger -Daily -At $Time
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force `
    -Description "每天 $Time 自动领取 WorkBuddy 积分。脚本 $Script，日志 checkin.log" | Out-Null
Info "已注册计划任务：$TaskName（每天 $Time）"

# ---------- 6. 试跑并判定 ----------
if ($SkipTestRun) {
    Info "已跳过试跑（-SkipTestRun）"
} else {
    $before = 0
    if (Test-Path $Log) { $before = @(Get-Content $Log -Encoding UTF8).Count }
    Info "试跑一次 ..."
    & $PyW $Script --verbose
    Start-Sleep -Seconds 2
    $after = 0
    if (Test-Path $Log) { $after = @(Get-Content $Log -Encoding UTF8).Count }
    if ($after -gt $before) {
        $tail = @(Get-Content $Log -Encoding UTF8 -Tail 15)
        if ($tail -match "签到成功|已签到|视为成功") {
            Info "试跑通过：日志已记录签到结果"
        } else {
            Warn "日志有新增但没看到「签到成功/已签到」，请检查 $Log"
        }
    } else {
        Warn "试跑后日志没有新增，请检查 $Log 与客户端登录状态"
    }
}

# ---------- 摘要 ----------
Info "完成。任务名：$TaskName（每天 $Time）"
Info "日志：$Log"
$WbSwitch = Join-Path $env:USERPROFILE ".wb-switch\accounts.json"
if (Test-Path $WbSwitch) {
    Info "多账号：已检测到 wb-switch 凭据，将同时签多个账号"
} else {
    Warn "未检测到 ~\.wb-switch\accounts.json，本次只签客户端当前登录账号（多账号需另装 wb-switch 并登录各账号）"
}
