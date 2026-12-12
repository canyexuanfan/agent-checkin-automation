# 自动领取 workBuddy 积分的脚本

每天自动调 WorkBuddy 的签到接口把积分领了，不用手动打开客户端。
Windows 和 Mac 都能用，**同一份脚本**，装的方式不一样（Windows 用计划任务，Mac 用 launchd）。

- Windows：2026-09-08 在阿may 本机实测跑通（首次签到 +100 积分，连续 6 天）
- macOS：脚本路径逻辑已按 Mac 写好，安装脚本已备；**本机是 Windows，Mac 那半边没实机验证过**，第一次在 Mac 上装完请看一眼有没有报错

---

## 零、你拿到这份，先做三件事

1. **确认你电脑上装了 WorkBuddy 客户端，而且是登录状态**——脚本是借用客户端已经存在本机的登录凭据去签到的，没装没登录它什么也做不了。
2. **把整个文件夹复制到本地磁盘**再用（比如 `C:\tools\wb-checkin\`，Mac 放 `~/tools/wb-checkin/`）。别直接在 OneDrive 共享盘里跑，会同步冲突。
3. **跑一次对应平台的安装脚本**（下面第二、第三节），它会自动装好定时、并立刻试跑一次给你看结果。

安装脚本认的是「它自己所在的文件夹」，所以你放哪个目录都行，不用改任何路径。

---

## 一、文件清单

九个文件放同一个目录即可（下文命令里的 `C:\tools\wb-checkin` 是示例，换成你自己放的路径）：

| 文件 | 干什么的 |
|------|---------|
| `wb_checkin.py` | 主脚本，双平台通用，自动认平台找凭据；多账号时优先读自有账号库 |
| `wb_auth_decrypt.py` | 解密助手：新版客户端把 token 存成加密信封，主脚本靠它解出明文。**必需，缺了会直接报错** |
| `wb_api.py` | 官方插件网关协议封装：扫码登录三步 + token 刷新（详见 5.2） |
| `vault.py` | 自有账号库：多账号凭据存储、到期自动续期、旧数据迁移 |
| `account_login.py` | 命令行：`--as 别名` 扫码加账号、`--refresh` 刷新全部、`--list` 查看 |
| `keepalive_refresh.py` | 计划任务入口（pythonw 无控制台，输出写 `vault_refresh.log`） |
| `mem_scan.py` | 首次安装时从客户端进程内存提取解密密钥（Windows 专用，见下） |
| `install_windows.ps1` | Windows 一键装：解解释器、装依赖、取密钥、注册任务、试跑验证，可重复跑 |
| `install_macos.sh` | Mac 一键装 launchd 定时 |
| `protector.json` | **自动生成**，解密密钥（等同密码，别外传、别提交仓库） |
| `vault.json` | **自动生成**，多账号凭据库（含 AT/RT，等同密码，已在 `.gitignore`） |
| `checkin.log` | 运行日志，每次跑都记一笔（第一次跑之后才有） |

> 为什么建议放 `C:\tools` 这类本地目录、不放 OneDrive：日志天天在变，放同步盘会一直触发同步、也会污染知识库的 git 快照。

### 关于 `protector.json`（新版客户端才有）

2026-10 之后 WorkBuddy 客户端把 auth 文件里的 token 改成了加密信封（`{"$wbEncrypted":1,...}`）。解它需要一个本机密钥，而这个密钥**不落盘**、只存在于客户端进程内存里，所以：

- **Windows**：`install_windows.ps1` 会自动调用 `mem_scan.py` 扫一次内存（约 20–30 秒），生成 `protector.json`。已经能解开就跳过，不会每次都扫。
- **macOS**：`mem_scan.py` 用的是 Win32 API，Mac 上跑不了。目前需要手工提供 `protector.json`（格式 `{"atRestSecretKey": "<44 字符 base64>", "keyId": "<16 位 hex>"}`），否则脚本会明确报「凭据解密失败」而不是静默漏签。
- **密钥会变**：如果哪天日志出现「凭据解密失败」，说明客户端换了密钥，重跑一次 `install_windows.ps1` 即可（它会自动重扫）。

旧版客户端（auth 是明文 JWT）不需要这些，脚本会直接读明文。

---

## 二、Windows 怎么用

### 装（阿may 本机已装好；换电脑、任务被删、或你是新拿到这份的人，跑这一句）

```
powershell -ExecutionPolicy Bypass -File C:\tools\wb-checkin\install_windows.ps1
```

装完会立刻试跑一次，看到「签到成功」或「今天已签到过了」就是通的。

- 想换时间：`... install_windows.ps1 -Time "08:30"`
- 想卸载：`... install_windows.ps1 -Remove`

### 手动跑一次

```
python C:\tools\wb-checkin\wb_checkin.py --verbose
```

### 现在装的是什么

- 计划任务名：**WorkBuddy每日积分签到**，每天 **00:05**（跨零点就签，签到只依赖 token 有效性、不要求客户端开着；想换时间用 `-Time 08:30`）
- 勾了「错过了就补跑」（StartWhenAvailable），关机或没到点开机第二天开机会补上
- 走 `wscript //B` 启动，**不弹黑框**
- 只在你登录 Windows 后跑（要读你账号下的凭据，这是必须的）

---

## 三、Mac 怎么用

### 装

把整个文件夹拷到 Mac 上任意目录（比如 `~/tools/wb-checkin/`），然后：

```
bash ~/tools/wb-checkin/install_macos.sh
```

装完会立刻试跑一次验证。

- 卸载：`bash install_macos.sh remove`
- 换时间：编辑脚本里 `<key>Hour</key><integer>9</integer>` 那两行，改完重跑一次安装

### 手动跑一次

```
python3 ~/tools/wb-checkin/wb_checkin.py --verbose
```

### 装的是什么

- launchd 任务：`~/Library/LaunchAgents/com.tongchengniu.wbcheckin.plist`
- 每天 09:05；Mac 那会儿在睡眠的话，launchd 会在**唤醒后补跑一次**（这点比 cron 强，cron 错过就是错过了）
- 额外日志：同目录 `launchd.out.log` / `launchd.err.log`（launchd 自己的输出，排错时看）

### Mac 上可能卡住的地方

`~/Library/Application Support/` 在新版 macOS 属于受保护目录。如果日志报「Auth 文件不存在」但文件明明在，去 **系统设置 → 隐私与安全性 → 完全磁盘访问权限**，把终端（或 Python）加进去。

---

## 四、脚本干了什么（接口说明）

两个接口，都是 POST，请求体是空的 `{}`：

| 用途 | 地址 |
|------|------|
| 查签到状态 | `https://copilot.tencent.com/v2/billing/meter/checkin-activity-status` |
| 执行签到 | `https://copilot.tencent.com/billing/meter/daily-checkin` |

> 状态接口只认带 `/v2/` 的那个。旧的 `/billing/meter/checkin-status` 已废弃，仍会回 200 + `code:0`，但数据是 `active:false` / 全 0 的占位值（详见第六节第 2 条）。签到接口新旧前缀都能用，保持旧路径。

请求头三个：

```
Authorization: Bearer {accessToken}
Content-Type: application/json
X-User-Id: {uid}
```

签到成功返回：

```json
{"code": 0, "msg": "OK", "data": {"credit": 100, "streak_days": 6, "is_streak_day": false}}
```

今天已经签过返回（注意 HTTP 是 400 不是 200）：

```json
{"code": 10001, "msg": "今天已签到，请明天再来", "data": null}
```

---

## 五、凭据在哪（两个平台不一样）

脚本自动按平台找，不用手配。凭据是 WorkBuddy 客户端自己存的明文 JSON：

| 平台 | 路径 |
|------|------|
| Windows | `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\workbuddy-desktop.info` |
| macOS | `~/Library/Application Support/CodeBuddyExtension/Data/Public/auth/workbuddy-desktop.info` |

同目录下如果出现 `workbuddy-desktop.info.logged-out` 这个文件，说明客户端已登出，脚本会直接报错提醒，不会瞎试。

**token 有效期约 28 天**。过期不用做别的，打开一次 WorkBuddy 客户端它自己会刷新写回文件。脚本在剩不到 7 天时会在日志里提醒你。

脚本只在本地读这个文件，不往任何地方上传。

### 五之二、多账号：自带账号库

本目录自带一套完整的账号管理：**扫码登录 + 凭据保存 + 自动续期**。所有凭据只存在于本目录的 `vault.json`，读写的只有本目录的脚本，端点与参数与官方客户端一致（协议实现参考开源项目 [changexbc/workbuddy-switch](https://github.com/changexbc/workbuddy-switch)，仅作协议出处）。

**扫码添加账号**

```bash
python account_login.py --as 17        # 别名随便起，扫码后会用真实昵称入库
python account_login.py --list         # 查看账号库（脱敏）
python account_login.py --refresh      # 立刻刷新全部账号
```

执行 `--as` 会打印一个**个人号登录地址**并自动打开浏览器，扫码（微信 / QQ）完成后自动入库。每个账号只需要扫一次。

**它到底调了什么**（三步，和官方客户端同一套）

```
1) POST {endpoint}/v2/plugin/auth/state?platform=workbuddy
   -> { state, authUrl }               authUrl = .../login?platform=workbuddy&state=xxx
2) 浏览器打开 authUrl，用户扫码
3) GET  {endpoint}/v2/plugin/auth/token?state=<state>
   -> { accessToken, refreshToken, expiresIn, refreshExpiresIn, domain }
```

续期走 `POST {endpoint}/v2/plugin/auth/token/refresh`，请求头必须带 `X-Refresh-Token` 与 **`X-Auth-Refresh-Source: plugin`**（缺这个头网关会按「别的 client 来源」判 `invalid_grant`）。端点前缀国内版是 `https://www.codebuddy.cn/v2/plugin`，国际版是 `https://www.workbuddy.ai/v2/plugin` + `platform=workbuddy-ai`。

**自动续期**

- `wb_checkin.py` / `workbuddy-travel/multi_travel.py` 每次运行前都会对账号做一次 `ensure_fresh()`：剩余不足 24 小时就刷新，新 AT/RT 立即落盘。
- 额外注册一个保活任务，避免服务端清理闲置 refresh 会话（闲置数天后会返回 `invalid_grant`，只能重扫）：

```powershell
$py = "<python 路径>\pythonw.exe"
$act = New-ScheduledTaskAction -Execute $py -Argument '"<本目录>\keepalive_refresh.py"' -WorkingDirectory '<本目录>'
$t1 = New-ScheduledTaskTrigger -Daily -At '12:30'
$t2 = New-ScheduledTaskTrigger -AtLogOn
Register-ScheduledTask -TaskName 'WorkBuddy账号保活' -Action $act -Trigger $t1,$t2 `
  -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew) `
  -Description '账号库 token 自动刷新' -Force
```

日志写在 `vault_refresh.log`。

**从旧格式 accounts.json 迁移**（可选，一次性）

```python
import vault, os
vault.migrate_accounts_json(r"D:\path\to\accounts.json")
```

迁移后 `vault.json` 就是**唯一**凭据来源：程序不再读取任何外部工具的文件，每个账号由自己续期，来源文件失效与否都不影响签到。

**企业账号**：没有签到/旅行机制，脚本会自动跳过（也不消耗它的 refresh 会话）。


---

## 六、踩过的坑（都是实测出来的，别再踩一遍）

**1. 网上的手册是 Mac 路径，Windows 完全对不上**
Windows 没有 `~/Library/Application Support`，实际在 `%LOCALAPPDATA%\CodeBuddyExtension`。照抄 Mac 路径会一直报「Auth 文件不存在」。

**2. 状态接口有新旧两个，旧的已废弃（2026-12-12 更正）**
旧 `checkin-status` 现在对**任何**账号都返回 `today_checked_in: false`、`total_credits: 0`、`streak_days: 0`——连签 72/74 天的老号也一样，HTTP 还是 200、业务码还是 0，所以看上去完全正常，只是数据是假的。真数据只在 `/v2/billing/meter/checkin-activity-status`（三个域 copilot.tencent.com / www.codebuddy.cn / www.workbuddy.cn 实测返回一致）。
早先这里记的是「活动 `active:false` 时字段不回填，所以脚本不看状态」——那个结论是错的，实际是接口漂移，不是活动状态问题。现在脚本优先打新接口，新接口不通才回退旧接口，并在日志里写明「该接口返回占位数据，仅供参考」。

**为什么这条值得记**：假数据不会报错，只会让日志每天写一句「今日已签到=False 总积分=0」，看起来像没签到、实际签了；反过来若有天真漏签，也照样看不出异常。

**3. 重复签到返回的是 HTTP 400，不是 200**
业务码 10001「今天已签到」。写脚本时如果只处理 2xx，这里会当成失败报错。脚本对 400 也解析 JSON，把 10001 当成功。

**4. Windows 计划任务直接跑 python 会弹黑框**
用 `pythonw.exe`（同目录的无控制台版本）即可，不需要 vbs 包装。早先用过 `wscript //B` + `run_silent.vbs`，但 `sh.Run ..., 0, False` 不等待、**退出码被丢弃**，任务永远显示成功、补跑逻辑也判断不出真实结果，已弃用。现在计划任务里直接写 `pythonw.exe wb_checkin.py --verbose`，退出码能正常传回。

**5. PowerShell 5.1 读 UTF-8 无 BOM 的 .ps1 会乱码**
`install_windows.ps1` 里有中文，存成无 BOM 的 UTF-8 时中文变乱码，还会连带把引号配对搞乱导致语法报错。**必须存成 UTF-8 with BOM。**（`install_macos.sh` 反过来，bash 不吃 BOM，得存无 BOM。）

**6. 计划任务的 WorkingDirectory 必须设**
不设的话目录一动就静默死（错误码 -2147024629），这个坑之前吃过一次。

---

## 七、出问题了怎么查

**第一步永远是看日志**：`checkin.log`，Mac 上还可以看 `launchd.err.log`。

| 日志里写的 | 什么原因 | 怎么办 |
|-----------|---------|--------|
| Auth 文件不存在 | 没登录，或路径不对 | 打开 WorkBuddy 客户端登录；Mac 上还要给终端「完全磁盘访问权限」 |
| 检测到 logout marker | 已登出 | 打开客户端重新登录 |
| Token 已过期 | 超过 60 天没开客户端 | 打开一次 WorkBuddy 客户端，会自动刷新 |
| 今天已签到过了 | 今天领过了 | 正常，不是错误，退出码是 0 |
| HTTP 401 / 403 | token 失效 | 重新登录 WorkBuddy |
| 凭据解密失败 / 缺少 `wb_auth_decrypt.py` | 客户端换了密钥，或解密助手没跟着拷过来 | 重跑 `install_windows.ps1`（自动重扫密钥）；确认 `wb_auth_decrypt.py` 与主脚本同目录 |
| 解密失败，已停止（不回退到其它身份） | 主身份的密钥不对/缺失 | 修密钥即可，**不会**偷偷用另一个账号去签。这是故意的：避免签成 `.ai` 那个号而主号漏签 |
| 没有可用的 auth 凭据（逐项列出原因） | 两个 info 文件都不可用 | 看括号里写的原因：不存在就登录、已过期就让客户端刷新、解析失败就查密钥 |
| 已有另一个签到实例在运行 | 计划任务与补跑撞上了 | 正常，本次会跳过，不会重复签到 |
| 主身份不可用，回退使用 workbuddy-desktop-ai.info | 主身份挂了，用了 .ai 身份的 token | 注意这两个可能是**不同账号**；想签回主号就打开客户端重新登录 |
| 日志里压根没新记录 | 定时没触发 | Windows：任务计划程序看「上次运行结果」是不是 0；Mac：`launchctl list \| grep wbcheckin` |

**确认定时任务还活着：**

```
# Windows
Get-ScheduledTaskInfo -TaskName "WorkBuddy每日积分签到"

# Mac
launchctl list | grep wbcheckin
```

---

## 八、还没做的

- **积分余额查询**：`/billing/meter/get-user-resource` 这个接口没试过。
- **签到成功推个通知**：现在只写日志，没主动告诉你。

> token 自动刷新已经做了：`vault.py` + `wb_api.py` 会在每次运行前把快过期的账号续上（见第五节之二），不再需要手动开客户端。

---

---

## 九、版权与使用范围

本工具及本手册由**同城牛 · 阿may** 出品，免费提供给同城牛联盟成员、内部团队与学员**个人自用**。

- 可以自己用、可以在团队内传、可以照着改成自己顺手的样子
- **禁止任何形式的商用**：不得售卖、不得打包进付费产品或付费课程、不得作为对外收费服务的一部分
- 转发时请保留本说明与出处

脚本只在你自己电脑上读取 WorkBuddy 客户端已有的登录凭据，用来调用官方签到接口，**不上传、不外发你的任何数据**，也不碰你的密码。凭据文件是 WorkBuddy 客户端自己以明文存在本机的，本工具只读不写。

---

*2026-09-08 建成，Windows 实测通过 · 同城牛 · 阿may*
