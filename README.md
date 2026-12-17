# GPTquota · Token Lens

**Token Lens 是一个 Windows 版 Codex 侧栏插件。** 打开面板就能看今天用了多少 Token、花了多少美元，还能按聊天查看用量和各模型的费用明细。查看时不用发送聊天消息。

只用 Codex 就能查看本地用量估算。安装了 CC Switch，可以按请求记录对账。通过 CC Switch 使用 TrueSOTA 美元限额 Key，还能查看服务商返回的余额、已用比例和预计剩余 Token。**余额查询是可选功能，目前只支持 TrueSOTA，不适用于所有 API Key 或 ChatGPT 订阅。**

## 界面预览（v1.1.1）

| 今天：展开用量说明 | 聊天：回看旧会话 |
| :---: | :---: |
| <img src="docs/images/today-v1.1.1.png" width="360" alt="浅色面板：已用金额和总额字号加大，底部展开用量说明"> | <img src="docs/images/history-v1.1.1.png" width="360" alt="深色面板：查看旧聊天，底部的用量说明和计价依据均已收起"> |

截图使用虚构的项目名和账单数据。**顶部始终显示当前 Key 的额度**，切换聊天或日期只会改变下方统计。底部「用量说明」默认收起，展开后可查看统计范围、数据来源，以及启用余额查询后的服务商今日扣费和剩余 Token 换算说明。

## 安装

需要 Windows、Python 3.11 或更高版本（仅使用标准库）、支持插件面板的 Codex 桌面版，以及可在 PowerShell 中运行的 `python.exe` 和 `codex.exe`。可先执行 `python --version` 和 `codex plugin --help` 检查环境。

下载并解压仓库 ZIP，进入含有 `install.ps1` 的目录，或用 Git 获取源码：

```powershell
git clone https://github.com/zh-984/GPTquota.git
cd GPTquota
```

**选一种模式安装**。只需要本机 Token 与费用统计：

```powershell
.\install.ps1
```

若还要查询余额，先在 CC Switch 中将当前 Codex 服务商切换到 TrueSOTA，然后使用：

```powershell
.\install.ps1 -TrueSota
```

安装后，在 Codex 侧栏打开 **Token Lens**，也可在聊天右侧的「+」中选择它。默认展示「今天」。

**你可以把 Token Lens 置顶在 Codex 侧边栏。点击「打开」右侧的「…」，再点击 Token Lens 右侧的图钉，如下图所示。**

<img src="docs/images/pin-sidebar.png" width="560" alt="Codex 侧边栏的打开菜单，第一行 Token Lens 右侧是置顶图钉">

## 怎么查看旧会话？

**可以查安装前的聊天，不需要复制历史消息或新发一条消息。** 只要这台电脑还保留对应的 Codex 主聊天用量记录，就可以从新版面板中选它。

1. 点击「聊天」，展开下拉框。按项目名、最近记录时间和末尾的四位短标识区分会话。默认项是最近有活动的聊天，不一定是当前窗口里的聊天。
2. 选择旧聊天，下方显示这条聊天的累计用量和费用。点击「最近一轮」查看所选聊天最后有用量记录的那一轮；正在生成的回复会继续累计。
3. 切到「今天」「近 7 天」或「本月」可看本机跨聊天统计。按北京时间划分自然日，近 7 天包含今天，本月从 1 日开始。

**为什么新聊天显示新版，旧聊天却还是旧版？** 已打开的聊天可能仍连接升级前的插件进程。面板右上角刷新按钮只更新数据，不会重载插件。先关闭旧的 Token Lens 标签再打开；若仍显示旧界面或「未能显示」，等运行中的任务结束后，完全退出 Codex，再打开原聊天。也可以直接从已加载新版的面板选择旧聊天。若列表没有某条聊天，请检查本机是否还保留对应日志；插件不会从云端拉取已删除、仅在其他设备上或已移出会话目录的记录。

## 费用和余额是怎么算的？

| 面板显示 | 依据 | 使用范围 |
| --- | --- | --- |
| API 额度、已用比例 | 服务商返回的 `quota.remaining`、`quota.used / quota.limit` | 当前 TrueSOTA Key 的美元额度周期，不随下方日期变化 |
| 服务商今日扣费 | `usage.today.actual_cost` | 服务商自己的统计日和账户范围 |
| CC Switch · 记录费用 | 本机 `proxy_request_logs` 中 Codex 请求的 `total_cost_usd` 之和 | 聊天按会话 ID 匹配；按日期时包含本机不同上游和辅助请求 |
| Codex 日志 · 本地估算 | 主聊天的累计计数差值 × [内置模型费率](plugins/token-lens/meter.py) | 最近一轮，或所选范围没有可用的 CC Switch 记录时 |

**预计剩余 Token = 剩余美元 × 服务商今日 Token 数 ÷ 今日实际扣费。** 例如左图中，今天用 2,010,000 Token 花了 $5，剩余 $12.50 按相同用法约可使用 5,025,000 Token。如果今天没有可用单价，则采用历史平均值；两者都不可用时不显示估算。模型、缓存命中率、输入输出比例和折扣变化都会改变实际可用量。

**如何对账？** 先展开底部的「用量说明」查看数据来源，再展开下方的「计价依据」查看计算方式。CC Switch 已记录费用时，插件直接加总，不再叠加长上下文倍率，也不把同一范围的本地估算加进去。只保留了部分明细时，结果也只覆盖这部分。普通输入、缓存读取、缓存写入和输出分列展示；推理已含在输出中。内置费率是静态快照，可对照 [OpenAI API 定价](https://developers.openai.com/api/docs/pricing/)；实际扣费以服务商为准。

## 刷新与隐私

- 启用 `-TrueSota` 后，插件仅在 CC Switch 当前 Codex 服务商配置的地址为 `https://true-sota.com` 或其 `/v1` 路径时，使用该连接现有的 Key 经 HTTPS 请求同一服务商的 `/v1/usage`。不接受界面传入的地址，不跟随重定向，不在项目、缓存文件或界面中保存或展示 Key。切换服务商时清除上一个账户的展示数据。
- 本地读取 `$CODEX_HOME/sessions`（默认 `~/.codex/sessions`）和 `~/.cc-switch/cc-switch.db`。面板会显示项目文件夹名、时间、会话短标识和汇总数据，不展示对话内容。公开截图前请检查项目名和余额。
- 面板可见时每 5 秒刷新。余额按进程缓存 60 秒，失败后约 20 秒重试。有历史值时标注上次成功时间，未获取到余额时不会显示成 $0。

## 更新与卸载

更新时获取新版源码，再执行与首次安装相同的命令。需要余额功能请保留 `-TrueSota`。安装位置为 `%LOCALAPPDATA%\TokenLens`，升级前备份到同级 `TokenLens-backups`。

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
