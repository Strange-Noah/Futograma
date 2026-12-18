# 当前赛季

按[统一协议](../PROTOCOL.md)读取 [STATUS.json](STATUS.json)，由 next_task 确定唯一领取项。当前赛季 Chat 管理指令、决策与验收，当前赛季工程 Agent 负责回执。日检始终只读。

- CURRENT 由 Futograma-data 的 main:current.json、production-reports:reports/production/latest.json、site:data/manifest.json、实际安装的两仓工作流和运行记录共同核查。区分 main 最新提交和实际变更指针的提交。
- INSTALL-2 是原有私仓交接定位符。在 codex/current-cup-audit-20261217 解析 reports/production/20261218/ordinary-update/installation/README.md，按需读取同目录阶段凭据并追踪后续交接。最新实际运行及指针优先。
- 恢复时参照 [普通软件更新规程](https://github.com/Strange-Noah/Futograma/blob/main/docs/ORDINARY_UPDATES.md)。正式报告、证据和恢复资产仍保存在原处。

[指令](instructions/) · [回执](receipts/) · [决策](decisions/)
