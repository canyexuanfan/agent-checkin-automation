# 部署指南

## 0. 环境

- Windows 10/11，Python 3.10+
- `pip install -r requirements.txt`（或 `pip install cryptography`；ima / dumate / qoder 的本地凭据解密需要）
- 建议把整个仓库放到固定目录（下文以 `%USERPROFILE%\agent-checkin-automation` 为例）
- **推荐新用户直接用配套部署 Skill** `agent-checkin-setup`（收录在 [17-Skills](https://github.com/canyexuanfan/17-Skills) 的 `skills/agent-checkin-setup/`，见 README「一键部署 Skill」）：
  自动完成拉取部署、客户端与凭据识别、时间询问（含自定义）、计划任务注册与只读校验，无需手工执行下文步骤。

## 1. 各平台凭据准备

### WorkBuddy（workbuddy-checkin/）
无需准备：脚本自动定位本机 WorkBuddy（CodeBuddy）客户端的 auth 文件。
多账号用自带的账号库：`python account_login.py --as 别名` 扫码添加，详见目录内文档。

### MiniMax（minimax-checkin/）
无需准备：脚本从 `%APPDATA%\MiniMax\minimax-agent-cn-config.json` 与
`mcode-public/auth.json` 读取登录态；token 失效时 `token_guard.py` 会尝试无头刷新。

### 百度搭子 DuMate（dumate-checkin/）
无需准备：脚本解密 `%APPDATA%\qianfan-desktop-app\auth.json` 里的加密 cookie
（密钥在同目录 `.cookie-key`），需本机登录过 DuMate 桌面端。

### 宠物旅行（workbuddy-travel/）
多账号直接复用 `workbuddy-checkin/vault.json`（同一个账号库，无需另外准备）；
只有明文 token 的账号也能跑，加密信封 token 需自备 `wb_auth_decrypt.py` 助手放同目录。

`travel_auto.py`（主账号闭环，一般由计划任务调用）额外需要本机装有 WorkBuddy
`totorosir-workbuddy-score` skill 的 `buddy_station.py`，默认路径
`~/.workbuddy/skills/totorosir-workbuddy-score/scripts/buddy_station.py`，装在其他位置时
设环境变量 `WB_SCORE_SCRIPT` 指向它；Python 解释器默认用当前运行它的解释器，需要指定时
设 `WB_PYTHON`。`multi_travel.py` 只依赖账号库，可独立运行。

### 腾讯 ima（ima-checkin/）
1. 本机 ima 客户端保持登录
2. `python extract_credentials.py` → 生成 `credentials.json`（已 gitignore；等同账号钥匙勿外传）
3. `python ima_checkin.py` 验证；refresh_token 失效时重开 ima 后重新提取

### Qoder CN（qoder-checkin/）
无需手动准备：脚本自动解密 `%APPDATA%\com.qodercn.app.stable\auth.v1.dat`
（DPAPI + AES-256-GCM，只读），并调用客户端安装目录下的
`resources\umid\runtime-info.exe --account-stdin` 获取 `Cosy-*` 设备头。
要求：本机 Qoder CN 客户端已登录、且用同一 Windows 用户运行计划任务。
每日领取窗口为 10:00（UTC+8）开放，主任务安排在 10:05；`python qoder_checkin.py --status`
可只读查看当日活动，`--dry-run` 只列出可领活动不发 POST。

## 2. 计划任务（Windows）

每日主签到建议错峰排布（示例）：

| 时间 | 任务 |
|------|------|
| 00:05 | workbuddy / minimax |
| 00:06 | ima |
| 00:07 | dumate |
| 10:05 | qoder（Qoder CN 每日 100 Credits） |
| 00:45 / 08:30 / 12:45 | supervisor 巡检兜底（qoder 在 10:05 前的轮次自动跳过） |

以上是手工部署的默认示例时间。用 `agent-checkin-setup` Skill 安装时可自选签到时间与宠物旅行时间：
脚本会写 `supervisor/supervisor_schedule.json`（启用平台 + 每任务时间），巡检据此跳过未启用平台，
并在各任务设定时间之前跳过该任务；巡检触发点由脚本按所有任务时间自动推导（每项 +45 分钟，最晚项 +3 小时）。

注册方式（管理员不需要，当前用户即可）：

```powershell
$action  = New-ScheduledTaskAction -Execute "pythonw.exe" -Argument "C:\path\to\agent-checkin-automation\ima-checkin\ima_checkin.py"
$trigger = New-ScheduledTaskTrigger -Daily -At "00:06"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 1)
Register-ScheduledTask -TaskName "ima每日算力签到" -Action $action -Trigger $trigger -Settings $settings
```

巡检任务可直接导入 `docs/task.example.xml`（先改里面的脚本路径），它每天三个时点运行
`supervisor/supervisor.py`：扫描当天日志，未成功的任务自动补跑，最多 3 轮。

## 3. 判定规则

每个脚本把结果追加写到同目录 `*.log`（UTF-8，`[时间] 内容` 格式），
supervisor 用"成功标记 + 退出码"判定当天是否成功：
- 成功标记：`签到成功 / 已签到 / 领取成功 / 已派出 / 今日已领取` 等
- ima 有"只读探测"前置：今日已领时视为已处理，不发任何签到请求
- qoder 有固定开放时间：supervisor 的 `not_before: "10:05"` 会在 10:05 前跳过该任务；
  10:05 后未成功由 12:45 轮次补跑

## 4. 安全注意事项

- 所有 `credentials.json / token.json / cookies*.json / device.json` 已在 `.gitignore`，请勿分享
- 脚本失败不会自动重试，这是防风控的刻意设计；连续失败先看日志再人工处理
- 请遵守各平台用户协议，脚本仅供个人学习与效率自动化
