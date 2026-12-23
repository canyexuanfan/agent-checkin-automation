# Agent 签到自动化套件

一组纯 Python 标准库实现的「每日积分/算力」自动签到脚本：读取本机客户端已有的登录凭据，调用官方接口完成签到，无需抓包、无需常驻浏览器，配合 Windows 计划任务 + 巡检兜底实现全自动。

> 仅用于学习与个人效率自动化，请遵守各平台服务条款；脚本只读本机凭据、只调官方接口，不上传任何数据。

## 支持的平台

| 目录 | 平台 | 奖励 | 凭据来源 |
|------|------|------|----------|
| `workbuddy-checkin/` | WorkBuddy（CodeBuddy） | 每日积分 | 自有账号库 `vault.json`（扫码登录 + 自动续期），回退客户端本地 auth 文件 |
| `minimax-checkin/` | MiniMax Code | 每日积分 | `%APPDATA%\MiniMax` 配置/auth store |
| `dumate-checkin/` | 百度搭子 DuMate | 每日积分 | `%APPDATA%\qianfan-desktop-app` 加密 cookie（本地解密） |
| `workbuddy-travel/` | WorkBuddy 宠物旅行 | 派出/领取 | 自有账号库 `vault.json`（与签到共用同一份） |
| `ima-checkin/` | 腾讯 ima | 每日 50 算力 | ima 客户端扩展 Cookie（`extract_credentials.py` 提取） |
| `qoder-checkin/` | Qoder CN | 每日 100 Credits | `%APPDATA%\com.qodercn.app.stable\auth.v1.dat`（DPAPI+AES-GCM 本地解密）+ 客户端 `runtime-info.exe` 设备头 |
| `supervisor/` | 签到补跑巡检 | — | 无（兜底调度器） |

## 多账号：自带登录与续期

`workbuddy-checkin/` 内置一套完整的账号管理（扫码登录 + 凭据保存 + 自动续期），**不读、不写、不依赖任何外部程序的凭据文件**：

```bash
python workbuddy-checkin/account_login.py --as 17      # 扫码添加账号（个人号通道）
python workbuddy-checkin/account_login.py --list       # 查看账号库（脱敏）
python workbuddy-checkin/account_login.py --refresh    # 刷新全部账号
```

- 登录与刷新都走官方插件网关（`/v2/plugin/auth/state` → 扫码 → `/v2/plugin/auth/token`；续期走 `/v2/plugin/auth/token/refresh`），协议与官方客户端一致，协议实现参考开源项目 [changexbc/workbuddy-switch](https://github.com/changexbc/workbuddy-switch)（★2.1k）。
- 凭据落在 `workbuddy-checkin/vault.json`（已 `.gitignore`），每次运行前自动续期；另有 `keepalive_refresh.py` 供计划任务每日保活，避免服务端清理闲置 refresh 会话。
- 从其它工具导出的旧格式 `accounts.json` 可一次性迁移：`vault.migrate_accounts_json(path)`（迁完即与来源无关）。
- 企业账号没有签到/旅行机制，自动跳过。

## 共同设计原则

1. **幂等安全**：先只读查询状态，"已签到/不可签"绝不发写请求；只在可领取时才签到
2. **失败不重试**：签到请求失败立即收手，交给巡检在下一个触发点补跑（防风控的关键纪律）
3. **零依赖**：全部使用 Python 标准库（个别脚本需要 `cryptography` 做本地解密）
4. **本地凭据不出门**：所有凭据文件都在 `.gitignore` 中，脚本只在本机读取
5. **接口漂移防护**：状态类接口一律走统一入口（先新端点、失败才回退旧端点，并在日志标明数据来源）。废弃接口最危险的形态是「HTTP 200 + 业务码 0 + 全部字段为 0」——看起来完全正常，实际是占位数据（WorkBuddy 的 `/billing/meter/checkin-status` 就是这样，2026-12-12 已改用 `/v2/billing/meter/checkin-activity-status`）

## 一键部署 Skill（推荐新用户）

配套的 WorkBuddy Skill `agent-checkin-setup` 收录在 [17-Skills](https://github.com/canyexuanfan/17-Skills) 仓库的 `skills/agent-checkin-setup/`，把「拉取部署 → 识别本机客户端与登录凭据 → 询问每日签到/宠物旅行时间 → 开启自动签到 → 校验」串成固定流程，操作全部由其中的 `scripts/checkin_setup.py` 完成：

1. 从 17-Skills 获取该 Skill，复制到 `~/.workbuddy/skills/agent-checkin-setup/`（或执行 17-Skills 的 `./install.ps1 -Skill agent-checkin-setup`）
2. 对 WorkBuddy 说「帮我部署自动签到项目」或「配置自动签到」
3. 按提示确认部署目录、选择每日签到时间（默认推荐 00:05 / 08:00 / 12:00 / 22:00，支持自定义）；检测到 WorkBuddy 且宠物旅行可用时再询问宠物旅行时间（默认推荐 00:05 和 12:05）
4. 脚本自动执行 `git clone`、检测 WorkBuddy / MiniMax / DuMate / ima / Qoder CN 客户端与登录态、注册 Windows 计划任务，并用 `--probe` 做只读校验

也可以不经 Skill 直接运行脚本（下文 `<SETUP>` 指 17-Skills 中该 Skill 的 `scripts/checkin_setup.py`）：

```bash
python "<SETUP>" deploy  --root "<部署目录>"
python "<SETUP>" detect  --root "<部署目录>"
python "<SETUP>" install --root "<部署目录>" --time 00:05 --qoder-time 10:05 --travel-times "00:05,12:05"
python "<SETUP>" verify  --root "<部署目录>" --probe
```

- 自定义：`--time HH:MM`（所有签到）、`--qoder-time HH:MM`（不得早于 10:05）、`--travel-times "HH:MM,HH:MM"`、`--platforms`、`--no-travel`；先加 `--dry-run` 可预览任务表。
- `install` 写入 `supervisor/supervisor_schedule.json`（已 gitignore）：巡检据此跳过本机未启用的平台与各自设定时间之前未到点的任务。
- 升级或改时间：重复执行 `deploy` → `detect` → `install` 即可；`git pull --ff-only` 不会覆盖 `vault.json`、`credentials.json` 与日志。
- 卸载：`checkin_setup.py uninstall --root "<部署目录>"` 仅删除 Skill 注册的计划任务，不动部署目录与账号库。

## 快速开始

```bash
git clone https://github.com/canyexuanfan/agent-checkin-automation.git
cd agent-checkin-automation
```

每个子目录是一个独立工具，各自的使用说明见 `docs/deploy-guide.md` 与脚本头部注释。典型部署：

1. 安装 Python 3.10+（`pip install -r requirements.txt` 装上 `cryptography`，按需）
2. 按指南准备各平台的本地凭据文件
3. 手动跑一次确认成功：`python ima-checkin/ima_checkin.py`
4. 用 `docs/task.example.xml` 注册 Windows 计划任务（每日 00:05~00:07 错峰触发）
5. 注册 `supervisor` 巡检任务（00:45 / 08:30 / 12:45），失败自动补跑

## 目录结构

```
├── supervisor/            # 巡检兜底：检查当天日志，失败自动补跑
├── workbuddy-checkin/     # WorkBuddy 每日积分（含安装脚本与详细文档）
├── minimax-checkin/       # MiniMax 每日积分（含 token 自愈守卫）
├── dumate-checkin/        # 百度搭子每日积分
├── workbuddy-travel/      # 宠物旅行多账号闭环（先领后派）
├── ima-checkin/           # ima 每日算力（含凭据提取）
├── qoder-checkin/         # Qoder CN 每日 100 Credits（10:00 窗口，本地凭据 + 设备头）
└── docs/                  # 部署指南与计划任务模板
```

## 许可

- 除 `workbuddy-checkin/` 外，本项目代码以 MIT 许可发布（见 [LICENSE](LICENSE)）
- `workbuddy-checkin/` 沿用上游作者（同城牛 · 阿may）的许可：仅供个人自用、禁止商用，详见该目录下的 [LICENSE.md](workbuddy-checkin/LICENSE.md)

> 说明：豆包工作台签到模块未随本仓库发布（其凭据与设备参数强依赖个人客户端环境，且尚未经作者完整验证），**且已从自动巡检中移除**——实证表明其只读探测同样会被服务端计入「打开面板」行为，高频调用与活动撤场强相关。本仓库仅收录已验证可用的模块。

## 免责声明

本项目仅供学习交流与个人自动化使用，与所涉平台官方无关。请自行承担使用风险，勿用于商业用途或高频滥用（所有脚本均已内置防风控限流纪律）。
