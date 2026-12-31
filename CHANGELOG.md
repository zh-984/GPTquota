# 更新记录

## 1.6.6

- 界面细节优化：
  - 收紧模型表末行与底部分割线间距（`footer` 由 `margin-top: 16px; padding-top: 10px;` 调至 `margin-top: 6px; padding-top: 8px;`）。
  - 将 `.picker-menu` 滚动条样式提升为全局 `::-webkit-scrollbar`，收细至 `5px` 圆角胶囊（透明轨道、适配深浅色并隐藏上下箭头按钮），保持其余功能与布局不变。
- 版本号同步更新至 `1.6.6`（38 项单元测试）。

## 1.6.5

- 修复已安装新版但旧进程尚未重启时误弹「发现新版本」与重复安装问题：[updater.py](plugins/token-lens/updater.py) 新增带 `stat()` 缓存的磁盘 `.codex-plugin/plugin.json` 版本检查，按 `max(进程启动版本, 磁盘已安装版本)` 比较远端 Release；磁盘已升级时返回 `state='installed', prompt=False`（底部显示「已更新至 vX.Y.Z，重开生效」，不弹窗），手动检查会清空陈旧的 `latest`，`apply` 不再重复安装，同时保留本进程完成一键更新后的「知道了」确认提示与真正更高版本的提醒。
- 修复「全账号今日」在服务端 `dailyUsageBuckets` 尚未生成当天桶时误显示 `0 Tokens` 的问题：`parse_account_usage()` 区分缺桶（`today: None`）与真实 `0` 并携带 `lastDate`，界面显示「待同步 · 截至 MM/DD」并在底部说明注明数据截止日期及可能的延迟。
- 修复长会话跨账号续聊签名截断问题：`meter.py` 以按 `(plan_type, resets_at/60)` 去重且淘汰最早条目的有序字典 `unique_sigs`（上限 256）取代 `sig_samples[:512]`，避免超过 512 次调用的会话遗漏后续切号窗口。
- 优化 `install.ps1` 的 Appx `codex.exe` 探测顺序，优先匹配 `OpenAI.Codex` 主包而非 `OpenAI.CodexPrimaryRuntime*`，避免内置自更新回退到较旧的 `.plugin-appserver\codex.exe`。
- 版本号同步更新至 `1.6.5`（38 项单元测试）。

## 1.6.4

- 修复同一聊天内切换 ChatGPT 账号后「今天」显示 `0` 且主会话被误过滤的问题：Codex 的 `session_meta.creator_account_id` 仅在创建会话时写入且不会随切号更新，现结合会话家族（含子线程）账号哈希与每条 `token_count` 事件的 `rate_limits` 窗口签名 `(plan_type, window_minutes, resets_at)`（含 ±60 秒抖动容差）按调用归属过滤，先完成全线程累计 `calls()` 差值计算再按当前账号筛选，既恢复跨账号续聊的今日与历史用量，又避免串入其他账号记录；支持无子线程仅切换套餐时的兜底识别，并确保无自身 `creator_account_id` 的子线程/续接文件正确继承父会话归属。
- 补全 `gpt-5.6-luna` 与 `codex-auto-review` 标准短上下文参考单价 `($0.20, $0.02, $0.25, $1.20) / 1M`（`codex-auto-review` 底层路由至 `gpt-5.6-luna`，ChatGPT 订阅通常不计入主额度），解决自动审核子线程导致整页显示「未计价」及「用量明细」USD 列全部显示 `—` 的问题。
- 同步更新 `计价依据` 说明与版本号至 `1.6.4`（37 项单元测试）。

## 1.6.3

- 确定本地计费最终口径为 CC Switch `model_pricing` 标准平价表（保留 `gpt-5.4-mini/nano/pro`、`gpt-5.5-pro`、`gpt-5.x-codex`、`codex-mini`、`gpt-6-*-healthcare` 与推理强度后缀归一化，不默认叠加 `>272K` 倍率），确保与本机实际账本在无倍率请求上精确一致（正式发布此前 `9622e71` 修复，取代误带 272K 倍率的 `v1.6.2` Release）。
- 当 `API 登录 · CC Switch` 账本总价与分项原价不同（即命中 `cost_multiplier` 倍率调整，如 `2×`）时，在底部直接提示「含 CC Switch 倍率调整（总价与分项/本地原价不同）。」，避免误判为计算误差。
- 版本号同步更新至 `1.6.3`（36 项单元测试）。

## 1.6.2

- 统一本地计费逻辑对齐 CC Switch 的 `model_pricing` 标准单价口径（覆盖「本地记录」「API 登录 · 本地」与「账号登录」全部本地估算路径）：
  - 补全 CC Switch `model_pricing` 中缺失的 `gpt-5.4-mini / nano / pro`、`gpt-5.5-pro`、`gpt-5.x-codex` 系列、`codex-mini` 与 `gpt-6-*-healthcare` 变体单价。
  - 新增 `normalize_model()` 剥离 `api/` 前缀与 `-minimal / -low / -medium / -high / -xhigh` 推理强度后缀匹配基础费率，并在 `计价依据` 中同步展示对应单价。
  - 保持与本机 CC Switch 账本一致的标准平价计费，不再额外叠加 `> 272K` 长上下文倍率（注：Codex 本地日志不含 `service_tier` / `cost_multiplier`，若 CC Switch 账本记录了倍率如 `2×`，对应单笔费用仍会有差额）。
- 更新 `计价依据` 说明与 README 口径，版本号保持 `1.6.2`（36 项单元测试）。

## 1.6.1

- 修复一键自更新 `HTTP 415` 下载失败：`download_release_zip()` 将 `Accept` 请求头由 `application/octet-stream` 改为 `application/vnd.github+json`，单次读取超时放宽至 `30s`，并补充「可能需数十秒」进度提示。
- 修复更新器多标签并发与状态同步问题：
  - 按 `token-lens-update.json` 的 `(st_size, st_mtime_ns)` 增量重载，多聊天标签共享检查与暂缓状态。
  - 状态文件写入改用 `NamedTemporaryFile` 生成唯一临时文件再原子替换，避免并发写入竞争丢状态。
  - 区分 `errorKind`（`check` / `apply` / `none`），避免手动检查失败错接「安装」重试，并修复首屏空数据丢弃手动检查响应及预览态无限重试问题。
  - 当天点过「稍后再说」后，手动点击「检查更新」若仍有新版本会重新弹窗提示。
- 加固归档解包校验：拦截子路径中的冒号（Windows NTFS ADS），并在流式写入时累加实际解压字节数以落实 `MAX_EXTRACT_BYTES` 上限。
- 修复液态滑块首次切换显示细节：`moveThumb()` 对尚未初始化宽度的滑块直接瞬时就位，避免 `#apiThumb` 从 `(0, 0)` 飞入。
- 版本号同步更新至 `1.6.1`，回归测试扩展至 36 项。

## 1.6.0

- 新增每日首次打开自动检查更新与安全一键自更新（[updater.py](plugins/token-lens/updater.py)）：
  - 在 `$CODEX_HOME/token-lens-update.json` 按北京时间记录检查与暂缓日期，多标签共享状态；**每天仅首次打开时**异步只读查询一次官方 GitHub `releases/latest` API，**无新版本或检查失败时完全静默、不弹窗**，未打开插件的日期不后台联网。
  - 检测到新版本时在面板居中弹出简洁浅透液态玻璃确认卡片（`稍后再说` / `立即更新`）；点「稍后再说」当天不再提示，底部「用量说明」内新增低调的「检查更新」入口。
  - 安装前严格校验官方 HTTPS 下载来源、防 zip-slip 路径穿越、校验关键文件与 `plugin.json` / `marketplace.json` 名称及版本号，完成后调用包内 `install.ps1` 自动备份旧版并重注册 Codex 缓存，提示重开面板或重启 Codex 生效；`-Offline` 纯离线模式完全禁用联网检查与更新。
- 保持原有极简布局不变（核对 OpenAI 官方定价，内置 GPT-6.3 / 6.2 / 6.1 / 6 系列 Standard 短上下文单价均已与官方一致）。
- `lens.py` 新增 `update_action` 工具（`check` / `dismiss` / `apply`），`preview.py` 支持 `check` / `dismiss` 并禁止预览态自动安装；`install.ps1` 同步拷贝 `updater.py`。
- 版本号同步更新至 `1.6.0`，新增 5 项更新器单元测试（共 33 项），更新 README 与浅/深色更新弹窗演示截图。

## 1.5.1

- 界面液态化与排版微调：
  - 将「聊天 / 最近一轮 / 今天 / 近 7 天 / 本月」与 `API 来源` 的 **`CC Switch | 本地`** 升级为同款浅透磨砂液态玻璃胶囊与弹性滑动高光滑块（支持深浅色、缩放重定位与 `prefers-reduced-motion`），并调浅轨道背景与顶部内阴影。
  - 将 `CC Switch | 本地` 切换按钮缩小约 2 号字号（`10px` / 窄屏 `9.5px`），日期栏与 `API 来源` 行间距按 `1 : 1.5` 增至 `9px`。
  - 将 `.metrics` 右侧费用区块（`记录费用 / 估算费用 / 折算价值` 及其美元数值）改为右对齐贴边，与 `总额` 及表格 `USD` 列对齐。
- 修复跨模式分类边界 Bug：发版前审计发现子代理/辅助日志或 `_resume` 续接文件在缺少 `rate_limits` 与 `creator_account_id` 时可能被误归入 `API 登录` 并从 `账号登录` 漏算；现改为按 `thread_id` 合并多文件元数据并沿 `parent_thread_id` 链继承父会话归属，消除串算漏算。
- 同步 `quota.py` `clientInfo.version` 与插件版本号至 `1.5.1`，回归测试扩展至 28 项，并更新 README 与脱敏浅/深色演示截图。

## 1.5.0

- 重构三大模式语义并保持原有紧凑布局与 `Token Lens ⌄` 固定三角标：
  - **`本地记录`**（`local`）：统计本机近 31 天全部 Codex 日志（**含 ChatGPT 账号与 API 会话**），不读 `cc-switch.db` 账本；顶部额度栏跟随本机当前实际登录态显示对应周额度或 API 余额。
  - **`API 登录`**（`api` / `cc` / `api_local`）：**仅统计 API 会话数据**（自动排除 ChatGPT 订阅账号会话，聊天列表同步过滤），并在日期切换栏下方新增仅在 API 模式下显示的紧凑 **`API 来源 · [CC Switch | 本地]`** 分段开关，可随时在 CC Switch 代理账本与本地纯 API 日志之间切换且互不混算；未安装 CC Switch 时自动回退至 `本地` 并提示「未检测到 CC Switch，已切至本地 API 记录。」。
  - **`账号登录`**（`account`）：保持仅统计当前 ChatGPT 账号本机数据与实时周/5h 额度及可选全账号本月/近 7 天/今日汇总。
- 兼容迁移：旧版 `localStorage` 中保存的 `cc` 自动迁移为 `API 登录 → CC Switch`；`lens.py` / `ledger.py` / `preview.py` 扩展支持 `api`、`api_local` 并保留 `cc` 兼容。
- 回归测试扩展至 27 项（新增三模式混合日志隔离与 `local` 顶部额度跟随测试）；版本号同步更新至 `1.5.0`，更新 README 与脱敏深浅色演示截图。

## 1.4.2

- 将登录方式与数据来源切换移至顶部 **`Token Lens ⌄`** 标题右侧，改为仿 Codex 原生的圆角药丸触发器与全宽圆角卡片菜单（含标题、说明与右侧选中细勾），标题固定因此角标位置在所有模式和厂商间零偏移，并与聊天下拉互斥收起。
- 移除原额度栏右侧拥挤的 `<select>`，让服务商/套餐名称与更新状态时间两端对齐更清爽；同时修复窄屏媒体查询的 CSS 覆盖顺序问题，并调整菜单标题为清爽常规字重。
- 版本号同步更新至 `1.4.2`，更新 README 与脱敏演示截图。

## 1.4.1

- 账号模式新增「全账号本月 / 近 7 天 / 今日」汇总：在同一次 `codex app-server` 会话内顺带调用只读 `account/usage/read`，仅汇总 `dailyUsageBuckets` 中近 31 天 / 当月的全账号 Token（不显示超过一个月的终身累计）；查不到或接口不支持时自动隐藏，仅展示本机当前账号自己的 Token 用量。
- `account/usage/read` 独立使用 3 秒子超时并容错，不影响 `account/rateLimits/read` 实时周额度读取。
- 版本号同步更新至 `1.4.1`，回归测试扩展至 26 项，更新 README 与脱敏演示截图。

## 1.4.0

- 新增「账号登录」模式与周额度监控：顶部模式下拉框扩展为 `API · 本地记录`、`API · CC Switch` 与 `账号登录` 三项；首次打开若检测到 `auth.json` 为 `chatgpt` 且未配置自定义 `model_provider`，自动选为「账号登录」。
- 实时账号限额查询与日志快照回退：通过本机官方 `codex app-server` 的 `account/rateLimits/read` 只读获取订阅套餐名称（如 ChatGPT Plus / Pro / Team 等）、周额度 / 5 小时额度 / 月额度已用百分比、进度条、北京时间重置时间及 Credits 余额（不读取或返回 `email` / `accountId`）；未登录、离线或读取失败时自动回退至近 31 天本地 rollout 日志中的 `rate_limits` 快照并明确标注「日志快照」与「已过重置时间」，完全不读取 `cc-switch.db`。
- 账号模式 Token 与参考价值展示：仅统计本机当前 ChatGPT 账号的近 31 天本地日志（自动排除第三方 API 会话与非当前 `accountId` 记录，`accountId` 仅在内存中做哈希比对）；下方五个时间范围照常显示 Token 用量与按模型分布，右侧金额标签调整为「折算价值 · USD」，避免误导订阅用户认为按 Token 实际扣美元。
- `install.ps1` 向 `lens.py` 传入检测到的 `--codex` 路径以兼容 Appx 安装场景；`AccountQuotaCache` 登出即清旧数据，子进程使用 `CREATE_NO_WINDOW` 避免 Windows 控制台闪烁。
- 版本号同步更新至 `1.4.0`，修复 2 项午夜跨天边界测试并新增 3 项账号模式单元测试（共 25 项），更新 README 与脱敏演示截图。

## 1.3.1

- 新增近 31 天统计窗口与 30 条聊天滑窗上限：`meter.py` 改用 `os.scandir` 按修改时间过滤近 31 天日志、跳过并淘汰更早历史；「聊天」下拉列表只展示最近 31 天内按最近聊天时间倒序排列的最多 30 条主聊天，且「聊天」页签仅统计近 31 天内消耗（跨月恢复的老会话会回到顶部并仅计算新消耗，「今天 / 近 7 天 / 本月」仍汇总近 31 天内全部聊天）；`ledger.py` CC Switch SQL 同步取消全表 `session_id` 历史扫描，限定近 31 天查询。
- 兼容 Codex 压缩归档日志 `.jsonl.zst` 并修复重启计数器去重：`Rollout.update` 原生使用 Python 3.14+ 标准库 `compression.zstd` 流式读取 `.jsonl.zst`（低版本或损坏文件安全计入跳过提示），同时在 `calls()` 中处理同一会话多文件续接时累计计数器从 `0` 重启的边界，消除归档漏算与错误差值。
- 优化「聊天」滑窗选择交互：`panel.html` 保持原紧凑间距与字号，将原生 `<select>` 替换为自适应深浅色、固定高度带平滑滚动条的自定义滑窗下拉组件，长项目名左侧省略而右侧时间与四位短标识完整保留。
- 版本号同步更新至 `1.3.1`，回归测试扩展至 22 项，并更新 README 与脱敏演示截图。

## 1.3.0

- 新增多商家余额适配：除 TrueSOTA 外，支持 OpenRouter、DeepSeek、SiliconFlow（中/国际站）、StepFun、Novita AI、Xiaomi MiMo 与 88API，自动识别人民币（`¥`）与美元（`$`）单位，纯钱包余额自动隐藏额度进度条。
- 放开 Sub2API 白名单：支持通过 `$CODEX_HOME/token-lens-hosts.txt`、`TOKEN_LENS_TRUSTED_HOSTS` 环境变量或 `.\install.ps1 -TrustedHosts` 添加自定义 Sub2API HTTPS 域名（拒绝非 HTTPS、IP 与回环地址），同时兼容 CC Switch 中已启用的 `sub2api` 模板。
- 优化缺失 CC Switch 与状态提示：顶部标题随识别到的服务商动态显示（默认 `API 额度`）；无 CC Switch 用户首次打开提示「未检测到 CC Switch，已切至本地记录。」；手动点击「CC Switch」时明确提示「未安装 CC Switch」并说明无法读取账本与额度的原因；区分未加入白名单、不支持、缺 Key 与 401/403 鉴权失败等提示。
- 保持原有紧凑间距与字号不变，版本号更新至 `1.3.0`，回归测试扩展至 19 项。

## 1.2.1

- 首次打开未检测到 CC Switch 时自动切换为「本地记录」，并在提示区展示「未检测到 CC Switch，已为您切换至本地记录。」。
- 补全 Codex 原生配置兼容：支持顶层 `openai_base_url`、`OPENAI_BASE_URL` / `OPENAI_API_KEY` 环境变量及带 UTF-8 BOM 的 `config.toml` / `auth.json`。
- 兼容 CC Switch 本地回环代理模式（如 `127.0.0.1`）：当切至「本地记录」查看本地日志费用且 `config.toml` 指向本地代理时，顶部余额可回退读取 CC Switch 中对应的 TrueSOTA Key，同时下方费用仍与账本严格隔离。
- 保持原有界面布局与字号不变，版本号更新至 `1.2.1`，单元测试扩展至 16 项。

## 1.2.0

- 「本地记录」与「CC Switch」彻底独立：无 CC Switch 且直接修改 Codex 原生配置文件（`$CODEX_HOME/config.toml` 与 `auth.json`、`env_key` 或 `experimental_bearer_token`）时也可自动识别并查询 TrueSOTA 实时余额；选择「本地记录」时不读取 `cc-switch.db`。
- `.\install.ps1` 默认启用 TrueSOTA 余额自动识别（仅在当前激活服务商为 `https://true-sota.com` 时发请求），保留 `-TrueSota` 兼容参数并新增 `-Offline` 纯离线安装开关。
- 余额缓存由 60 秒调整为 30 秒，点击面板刷新按钮可绕过缓存立即查询（含 5 秒防抖），并修复切换 Key 时的并发等待及首屏 `loading` 快速跟进刷新。
- 保持原有紧凑布局与字体大小不变，版本号同步至 `1.2.0`，回归测试扩展至 15 项。

## 1.1.3

- TrueSOTA 旁增加费用来源下拉框，可选本地记录或 CC Switch，保留 1.1.2 的板块间距。
- 无 CC Switch 也可独立统计本地费用；补计可用辅助会话，按父聊天归属，续接文件去重，金额使用 Decimal。
- 本地估算采用标准短上下文基准价；移除对模型别名统一套用的长上下文加价。缺失价格或历史分段明确标示。
- 显式选择 CC Switch 时所有范围仅使用请求账本，不混入本地费用；不可用时给出提示。
- 更新演示截图、文档、10 项回归测试，发布带源码安装包的 GitHub Release。

余额功能仍是可选的 TrueSOTA 查询；无 CC Switch 模式的美元值是估算，实际扣费以服务商账单为准。
