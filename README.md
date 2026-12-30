# GPTquota · Token Lens

**Token Lens 是一个 Windows 版 Codex 侧栏插件。** 打开面板就能看今天用了多少 Token、花了多少美元，还能按聊天查看用量和各模型的费用明细。查看时不用发送聊天消息。

**没有 CC Switch 也能使用全部核心功能。** 顶部 **`Token Lens ⌄`** 菜单支持在 **本地记录**（本机全部日志，含账号与 API）、**API 登录**（仅 API 数据与余额，内置 **`CC Switch | 本地`** 二选一开关）与 **账号登录**（仅当前 ChatGPT 账号本机数据与周额度）三种模式之间随时切换：API 模式独立读取 CC Switch 账本或纯 API 本地日志并查询多服务商余额（**TrueSOTA / Sub2API 白名单站点、OpenRouter、DeepSeek、SiliconFlow（硅基流动）、StepFun（阶跃星辰）、Novita AI、Xiaomi MiMo 与 88API**，**OpenAI 官方 API Key 或未接入/未加入白名单的中转站不支持凭 Key 查余额**）；**账号登录模式**通过本机 Codex 官方 `app-server` 的 `account/rateLimits/read` 实时读取 **周额度 / 5 小时额度 / 月额度** 已用百分比与重置时间（未登录或离线时自动回退至近 31 天本地日志快照），下方照常显示本地 Token 用量与按标准单价折算的参考价值。

## 界面预览

| API 登录：液态切换与右对齐费用（浅色） | 顶部三模式菜单：深色展开态 | 账号登录：周额度与全账号本月 |
| :---: | :---: | :---: |
| <img src="docs/images/api-light-v1.5.1.png" width="240" alt="API 登录模式，液态玻璃日期栏与迷你来源切换，费用右对齐"> | <img src="docs/images/menu-dark-v1.5.0.png" width="240" alt="顶部 Token Lens 圆角菜单深色展开态，包含本地记录、API 登录与账号登录三项"> | <img src="docs/images/account-light-v1.4.2.png" width="240" alt="账号登录模式，展示周额度、5 小时额度、全账号本月与本机当前账号 Token 用量"> |

截图使用虚构的项目名和账单数据（v1.5.1 将日期栏与 `API 来源` 切换升级为浅透液态玻璃滑动胶囊并右对齐费用，深色 API 态见 [api-dark-v1.5.1.png](docs/images/api-dark-v1.5.1.png)，浅色菜单展开态见 [menu-light-v1.5.0.png](docs/images/menu-light-v1.5.0.png)）。**顶部始终显示当前模式对应的额度**，切换聊天或日期只会改变下方统计。底部「用量说明」默认收起，展开后可查看统计范围、数据来源，以及服务商今日扣费、剩余 Token 换算或账号 Credits 余额说明。

在 **顶部 `Token Lens ⌄` 标题菜单**中选择「本地记录」「API 登录」或「账号登录」，所有日期页签都使用所选模式，板块间距保持一致。浏览器允许本地存储时会记住主模式与 `API 来源` 子选择（旧版保存的 `cc` 会自动迁移至 `API 登录 → CC Switch`）。第一次打开时若检测到 `auth.json` 为 `chatgpt` 登录态且未配置自定义第三方 `model_provider`，自动选为「账号登录」；否则进入「API 登录」（已安装 CC Switch 默认选中 `CC Switch`，**未安装时自动切至 `本地` 并提示「未检测到 CC Switch，已切至本地 API 记录。」**）。三种模式严格区分统计范围：
- **本地记录**（`local`）：扫描近 31 天 `~/.codex/sessions` 全部日志（**包含 ChatGPT 账号与 API 会话**），不读 `cc-switch.db` 账本；顶部额度跟随本机当前实际登录态显示对应周额度或 API 余额。
- **API 登录**（`api` / `cc` / `api_local`）：**仅统计 API 会话数据**（自动排除 ChatGPT 订阅账号会话，聊天列表同步过滤）；在日期切换栏下方内置紧凑的 **`API 来源 · [CC Switch | 本地]`** 开关，可随时在 CC Switch `proxy_request_logs` 账本与本地纯 API 日志之间切换（两路绝不混算）。切到 `本地` 时优先从本机 Codex 配置（`config.toml` 与 `auth.json` 或环境变量）识别服务商余额；仅当配置指向本地回环代理（如 `127.0.0.1`）且存在 `cc-switch.db` 时才借读代理背后的当前服务商 Key。未安装 CC Switch 时若手动切到 `CC Switch`，顶部状态与提示区会明确提示并引导切至 `本地`。
- **账号登录**（`account`）：不打开 `cc-switch.db`，直接通过本机 `codex app-server` 的 `account/rateLimits/read` 读取实时账号限额（未登录或纯离线时回退至近 31 天本地 `rate_limits` 日志快照），并在同一会话顺带只读调用 `account/usage/read` 汇总近 31 天 / 本月的全账号 Token（不查超过一个月的终身累计，查不到时自动隐藏）；下方本地 Token 统计自动排除第三方 API 会话（如 `custom`）与非当前账号的 `creator_account_id` 记录（`accountId` 仅在内存中哈希比对，绝不输出到前端或磁盘），仅显示本机当前账号近 31 天的用量与按标准单价折算的参考美元价值。

正式安装包和版本说明见 [GitHub Releases](https://github.com/zh-984/GPTquota/releases) 与 [更新记录](CHANGELOG.md)。下载源码或安装包后解压，再运行安装脚本。

## 安装

需要 Windows、Python 3.11 或更高版本（仅使用标准库；读取 Codex 自动压缩的 `.jsonl.zst` 归档日志需 Python 3.14+）、支持插件面板的 Codex 桌面版，以及可在 PowerShell 中运行的 `python.exe`（若 `codex.exe` 不在 `PATH` 中，安装脚本也会自动探测本机 Codex 桌面版自带的 `codex.exe`）。可先执行 `python --version` 检查环境。

下载并解压仓库 ZIP，进入含有 `install.ps1` 的目录，或用 Git 获取源码：

```powershell
git clone https://github.com/zh-984/GPTquota.git
cd GPTquota
```

**直接运行安装脚本**。默认启用本地用量统计与多服务商余额自动识别（仅当当前激活的服务商命中内置余额适配器或本机 Sub2API 白名单域名时才会发起只读余额查询；使用官方 API、ChatGPT 订阅或未加入白名单的中转站时不会发送任何外部请求）：

```powershell
.\install.ps1
```

若要为自定义 Sub2API 协议中转站放开白名单，可在安装时传入 `-TrustedHosts`（也可随时编辑 `$CODEX_HOME/token-lens-hosts.txt`，每行一个 HTTPS 域名，或设置 `TOKEN_LENS_TRUSTED_HOSTS` 环境变量；CC Switch 中已启用 `sub2api` 模板的站点也会自动放行）：

```powershell
.\install.ps1 -TrustedHosts "relay.example.com"
```

若需要严格纯离线模式（完全禁止联网查询余额），可改用 `-Offline`；旧版使用的 `-TrueSota` 参数仍保持兼容：

```powershell
.\install.ps1 -Offline
```

安装后，在 Codex 侧栏打开 **Token Lens**，也可在聊天右侧的「+」中选择它。默认展示「今天」。

**你可以把 Token Lens 置顶在 Codex 侧边栏。点击「打开」右侧的「…」，再点击 Token Lens 右侧的图钉，如下图所示。**

<img src="docs/images/pin-sidebar.png" width="560" alt="Codex 侧边栏的打开菜单，第一行 Token Lens 右侧是置顶图钉">

## 怎么查看旧会话？

**可以查近 31 天内活跃过的聊天，不需要复制历史消息或新发一条消息。** 只要这台电脑最近 31 天内还保留对应的 Codex 主聊天用量记录（包括未压缩的 `.jsonl` 与 Codex 迁移压缩后的 `.jsonl.zst`），就可以从新版面板中选它。

1. 点击「聊天」，展开带滚动条的滑窗下拉列表。最多列出近 31 天内最近有消耗的 **30** 条主聊天，按最近聊天时间从上到下排序，右侧始终保留时间与末尾四位短标识。若超过一个月的老会话今天重新恢复聊天，它会立刻回到列表最上方，但「聊天」页签仅展示其近 31 天内新产生的消耗。
2. 选择聊天，下方显示这条聊天近 31 天内的累计用量和费用。点击「最近一轮」查看所选聊天最后有用量记录的那一轮；正在生成的回复会继续累计。
3. 切到「今天」「近 7 天」或「本月」可看本机跨聊天统计（汇总近 31 天内的全部活跃会话，不受 30 条下拉展示上限截断）。按北京时间划分自然日，近 7 天包含今天，本月从 1 日开始至当前/月底最后一天。

**为什么新聊天显示新版，旧聊天却还是旧版？** 已打开的聊天可能仍连接升级前的插件进程。面板右上角刷新按钮只更新数据，不会重载插件。先关闭旧的 Token Lens 标签再打开；若仍显示旧界面或「未能显示」，等运行中的任务结束后，完全退出 Codex，再打开原聊天。也可以直接从已加载新版的面板选择旧聊天。若列表没有某条聊天，请检查本机是否还保留对应日志；插件不会从云端拉取已删除、仅在其他设备上或已移出会话目录的记录。

## 费用和余额是怎么算的？

| 面板显示 | 依据 | 使用范围 |
| --- | --- | --- |
| API 额度、已用比例 | 服务商余额接口返回的剩余金额、已用与总额（如适用） | 当前激活服务商的账户/Key 额度，不随下方日期变化 |
| 服务商今日扣费 | `usage.today.actual_cost` | 服务商自己的统计日和账户范围 |
| CC Switch · 记录费用 | 本机 `proxy_request_logs` 中 Codex 请求的 `total_cost_usd` 之和 | 选择 CC Switch 时，所有页签均使用此来源；最近一轮按当前主聊天轮次起点匹配 |
| 本地记录 · 估算费用 | 可用的主聊天及辅助日志累计计数差值 × [内置模型费率](plugins/token-lens/meter.py) | 选择本地记录时独立计算，不用 CC Switch 的费用或单价 |

### 本地计算如何接近实际费用？

- 续接文件按同一个聊天的累计量去重，重复刷新不重复累加。缓存 Token 先从普通输入中扣除，推理输出不重复计费。使用十进制定点计算金额再输出。
- 日期统计包括可读的辅助会话日志；有父聊天 ID 时，将子代理与审核辅助会话归到对应聊天，避免只算主聊天造成漏记。没有父聊天 ID 的辅助记录仅纳入日期统计。
- 按调用时的模型对齐 CC Switch 最新开源计价规则（`v4.0.59+`）：补全 `gpt-5.4-mini/nano/pro`、`gpt-5.5-pro`、`gpt-5.x-codex`、`gpt-6-*-healthcare` 等单价并支持 `-minimal / -low / -medium / -high / -xhigh` 推理强度后缀归一化；对 `gpt-6*`、`gpt-5.4` 与 `gpt-5.5` 单次输入（含缓存）超过 **272K** 时按输入/缓存 **×2**、输出 **×1.5** 计算长上下文倍率。Codex 本地日志不记录 `service_tier`，因此无法自动恢复 `Fast 2×` 档位倍率；若本机 CC Switch 为旧版未开启 272K 阶梯价，对账时超 272K 请求会产生预期差额。
- 缺失的历史片段标成未计价，不按当前模型猜算。日志中没有保存的代理请求、其他电脑上的请求和额外服务费无法从本地记录恢复。未知模型保留 Token 数，显示未计价。

**本地费用是估算，不能保证与 CC Switch 或服务商账单完全一致。** CC Switch 可能记录日志中缺失的请求，其费率也可以被修改。对账时应使用同一时间、同一范围和相同模型价格。本地模式不会请求 CC Switch 或服务商来补造费用数据。

**预计剩余 Token = 剩余美元 × 服务商今日 Token 数 ÷ 今日实际扣费。** 例如左图中，今天用 2,010,000 Token 花了 $5，剩余 $12.50 按相同用法约可使用 5,025,000 Token。如果今天没有可用单价，则采用历史平均值；两者都不可用时不显示估算。模型、缓存命中率、输入输出比例和折扣变化都会改变实际可用量。

**如何对账？** 先展开底部的「用量说明」查看数据来源，再展开下方的「计价依据」查看计算方式。选择 CC Switch 时直接加总记录，不再叠加缓存或长上下文系数，也不混加本地估算。只保留了部分明细时，结果也只覆盖这部分。普通输入、缓存读取、缓存写入和输出分列展示；推理已含在输出中。内置费率是静态快照，可对照 [OpenAI API 定价](https://developers.openai.com/api/docs/pricing/)；实际扣费以服务商为准。

## 刷新与隐私

- 默认安装（未传 `-Offline`）时，插件仅在当前激活的 Codex 服务商命中内置安全域名（`true-sota.com`、`api.deepseek.com`、`openrouter.ai`、`api.siliconflow.cn/.com`、`api.stepfun.com/.ai`、`api.novita.ai`、`api.xiaomimimo.com`、`88api.ai/.net`）或本机 Sub2API 白名单（`$CODEX_HOME/token-lens-hosts.txt`、`TOKEN_LENS_TRUSTED_HOSTS` 环境变量、或 CC Switch 中已启用的 `sub2api` 模板，均仅限合法 HTTPS 域名且拒绝 IP/localhost）时，才使用现有 Key 经 HTTPS 查询对应余额接口。其中「本地记录」路线支持 `$CODEX_HOME/config.toml`（含 `model_providers.<id>.base_url`、`openai_base_url` 及 UTF-8 BOM）与对应的 `experimental_bearer_token`、`env_key` 环境变量、`$CODEX_HOME/auth.json`（排除 `chatgpt` 等非 API Key 登录态）及 `OPENAI_BASE_URL` / `OPENAI_API_KEY` 环境变量；仅当配置指向本地代理且存在 `cc-switch.db` 时回退读取 CC Switch 中的服务商 Key，无 CC Switch 时完全不打开数据库。「CC Switch」路线仅从 `~/.cc-switch/cc-switch.db` 读取当前服务商配置。插件不接受界面传入的地址，不跟随重定向，不在项目、缓存文件或界面中保存或展示 Key。切换服务商时清除上一个账户的展示数据。
- 本地仅扫描 `$CODEX_HOME/sessions`（默认 `~/.codex/sessions`，覆盖最近 31 天内的 `.jsonl` 与 `.jsonl.zst`）及 `~/.cc-switch/cc-switch.db` 最近 31 天内的记录。面板会显示项目文件夹名、时间、会话短标识和汇总数据，不展示对话内容。公开截图前请检查项目名和余额。
- 面板可见时每 5 秒刷新。余额按进程缓存 30 秒，失败后约 20 秒重试；点击右上角刷新按钮可绕过 30 秒缓存立即重查（含 5 秒防抖）。有历史值时标注上次成功时间，未获取到余额时不会显示成 $0。

## 更新与卸载

插件默认（非 `-Offline` 安装）会在**每天首次打开面板时**（北京时间）异步只读检查一次 GitHub 最新 Release；**没有新版本或检查失败时完全静默、不弹窗**，当天未打开也不后台检查。检测到新版本时会在面板居中弹出简洁确认卡片（见 [update-light-v1.6.0.png](docs/images/update-light-v1.6.0.png) / [update-dark-v1.6.0.png](docs/images/update-dark-v1.6.0.png)），点「稍后再说」当天不再提醒，点「立即更新」则仅从官方 GitHub 仓库 HTTPS 下载源码包、校验路径与版本后自动备份旧版并重装（`-Offline` 纯离线模式完全禁用联网检查；底部「用量说明」内也保留低干扰的手动「检查更新」入口）。

手动更新时获取新版源码，再执行与首次安装相同的命令（若希望保持纯离线模式，请保留 `-Offline`）。安装位置为 `%LOCALAPPDATA%\TokenLens`，升级前备份到同级 `TokenLens-backups`。

```powershell
codex plugin remove token-lens@local-token-lens
codex plugin marketplace remove local-token-lens
```

## 本地开发

```powershell
python -B -m unittest discover -s tests -v
python -B plugins/token-lens/preview.py
```

开发预览仅监听 `127.0.0.1:43861`，闲置一小时退出。可选 `--truesota` 参数启用同一余额查询。原生插件使用标准输入输出通道，不需要运行预览。

项目使用 [MIT 许可证](LICENSE)。Lucide 图标的许可见 [LUCIDE-LICENSE.txt](plugins/token-lens/LUCIDE-LICENSE.txt)。
