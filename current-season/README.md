# 当前赛季

按[统一协议](../PROTOCOL.md)读取 [STATUS.json](STATUS.json)，工程 Agent 由 next_task 确定唯一领取项。当前赛季 Chat 管理指令、决策与验收，当前赛季工程 Agent 负责回执。日检对业务系统始终只读。

- CURRENT 由 Futograma-data 的 main:current.json、production-reports:reports/production/latest.json、site:data/manifest.json、实际安装的两仓工作流和运行记录共同核查。区分 main 最新提交和实际变更指针的提交。
- INSTALL-2 是原有私仓交接定位符。在 codex/current-cup-audit-20261217 解析 reports/production/20261218/ordinary-update/installation/README.md，按需读取同目录阶段凭据并追踪后续交接。最新实际运行及指针优先。
- 恢复时参照 [普通软件更新规程](https://github.com/Strange-Noah/Futograma/blob/main/docs/ORDINARY_UPDATES.md)。正式报告、证据和恢复资产仍保存在原处。

[指令](instructions/) · [回执](receipts/) · [决策](decisions/)

## 每日监测

按所有者于 2026-12-19 批准的[日检通信指令](instructions/CUR-20261219-001.md)，原监测 Agent 仅按 STATUS.json 的 monitoring 读取指令。可追加一次接入回执和每日一份脱敏日报，免写共享索引。其他权限不变。此例外仅限本频道，优先于公共文档中关于日检不写通信回执的旧描述。

日报路径为 `receipts/daily/YYYY-MM-DD.md`，按北京时间的计划监测日定位。找最新日报时优先读取当天路径，尚未投递则按 communication 分支的 `current-season/receipts/daily` 最近一次变更定位，核对日期并注明缺报。历史更正在新日报列明。工程回执仍由 latest_receipt 定位。

## 当前赛季总体要求与在途日更

工程 Agent 接入时核对[总体要求](decisions/REQUIREMENTS.md)，未变更只核 blob。决策 Chat 将已批准且跨轮适用的要求合并到现行版，按任务引用，不重复堆叠。

本轮 next_task 仍为已注册日更 CUR-20261226-002。按其 next_action 定位人工补缺增量 CUR-20261226-003，核对 tasks 中该增量的版本、提交、批准依据及状态，按独立编号回执。仅经 002 入口接续，003 不替代或重复领取日更，禁止为切换工作而改写在用调度绑定。
