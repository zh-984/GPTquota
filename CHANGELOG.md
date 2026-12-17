# 更新记录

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
