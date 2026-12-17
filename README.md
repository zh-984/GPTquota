# GPTquota · Token Lens

在 Windows 版 Codex 侧栏查看 Token 消耗、美元费用和可选的 TrueSOTA 余额。面板可直接打开，不需要发消息。

## 安装

需要 Python 3.11+、支持 `codex plugin` 的 Codex 客户端和命令行。下载完整仓库，在项目目录中运行 PowerShell：

```powershell
.\install.ps1
```

默认只读本机记录。若使用 CC Switch 的 TrueSOTA 服务商，并希望读取当前 Key 的额度，请改用：

```powershell
.\install.ps1 -TrueSota
```

安装后在 Codex 侧栏选择 Token Lens。若旧聊天仍使用安装前的服务列表，完全退出再打开 Codex。更新时重复相应命令即可。安装位置为 `%LOCALAPPDATA%\TokenLens`，升级前备份到同级 `TokenLens-backups`。卸载用 `codex plugin remove token-lens@local-token-lens`，随后 `codex plugin marketplace remove local-token-lens`。

## 数据口径

- 启用 `-TrueSota` 后，插件仅在 CC Switch 当前 Codex 服务商配置的地址为 `https://true-sota.com` 或其 `/v1` 路径时，使用该连接现有的 Key 经 HTTPS 请求同一服务商的 `/v1/usage`。不接受界面传入的地址，不跟随重定向，不在项目、缓存文件或界面中保存或展示 Key。切换服务商时清除上一个账户的展示数据。
- 顶部进度条显示 `quota.used / quota.limit`，余额直接取 `quota.remaining`。预估剩余 Tokens = 剩余美元 × 服务商今日总 Tokens ÷ 今日实际费用；当日没有可用单价时采用历史均价。模型、缓存和倍率会影响结果。服务商的今日统计按其自身日界线和账户范围计算。
- 「今天」「近 7 天」「本月」按北京时间汇总 `~/.cc-switch/cc-switch.db` 中 `proxy_request_logs` 的 Codex 明细，包含有用量的辅助请求，采用记录的 `total_cost_usd`，不重复计算缓存和长上下文。统计包括本机不同上游；已清理的历史明细不计入。按聊天时用会话 ID 匹配，范围可能与当前 Key 不同。
- 「最近一轮」或没有对应明细时，用 `~/.codex/sessions` 主聊天的累计计数差值与本地费率表估算。只读日志用量和会话元数据，跳过未计价部分，不与 CC Switch 的金额相加。面板标明数据来源；真实扣费以服务商为准。
- 面板可见时每 5 秒刷新，余额查询按进程缓存 60 秒。网络异常时标明上次成功时间。源码不包含本机配置、密钥、数据库或账单。

## 本地开发

```powershell
python -B -m unittest discover -s tests -v
python -B plugins/token-lens/preview.py
```

开发预览仅监听 `127.0.0.1:43861`，闲置一小时退出。可选 `--truesota` 参数启用同一余额查询。原生插件使用标准输入输出通道，不需要运行预览。图标许可见 `plugins/token-lens/LUCIDE-LICENSE.txt`。
