# 当前赛季

按[统一协议](../PROTOCOL.md)读取 [STATUS.json](STATUS.json)，工程 Agent 由 next_task 确定唯一领取项。当前赛季 Chat 管理指令、决策与验收，当前赛季工程 Agent 负责回执。日检对业务系统始终只读。

- CURRENT 由 Futograma-data 的 main:current.json、production-reports:reports/production/latest.json、site:data/manifest.json、实际安装的两仓工作流和运行记录共同核查。区分 main 最新提交和实际变更指针的提交。
- INSTALL-2 是原有私仓交接定位符。在 codex/current-cup-audit-20261217 解析 reports/production/20261218/ordinary-update/installation/README.md，按需读取同目录阶段凭据并追踪后续交接。最新实际运行及指针优先。
- 恢复时参照 [普通软件更新规程](https://github.com/Strange-Noah/Futograma/blob/main/docs/ORDINARY_UPDATES.md)。正式报告、证据和恢复资产仍保存在原处。

[指令](instructions/) · [回执](receipts/) · [决策](decisions/)

## 每日监测

按所有者于 2026-12-19 批准的[日检通信指令](instructions/CUR-20261219-001.md)，原监测 Agent 仅按 STATUS.json 的 monitoring 读取指令。可追加一次接入回执和每日一份脱敏日报，免写共享索引。其他权限不变。此例外仅限本频道，优先于公共文档中关于日检不写通信回执的旧描述。

日报路径为 `receipts/daily/YYYY-MM-DD.md`，按北京时间的计划监测日定位。找最新日报时优先读取当天路径，尚未投递则按 communication 分支的 `current-season/receipts/daily` 最近一次变更定位，核对日期并注明缺报。历史更正在新日报列明。工程回执仍由 latest_receipt 定位。

## 每轮维护总体要求

- 工程 Agent 每轮从索引进入，先核对[总体要求](decisions/REQUIREMENTS.md)。首次读现行版，之后按 blob 只读变化。沿普通入口核实本轮涉及的要求是否真正改变取件、入库、归属和交付。发现偏离，按既有授权修复并用真实输入重验，未生效的环节不得报完成。
- 发现跨轮适用的原则、遗漏或回退时，Agent 在最近一次检查点或回执中简记涉及的条款、证据及建议改法，重要变化及时回报。无变化不另交文档。Agent 按协议写回执和索引，决策 Chat 负责维护总体要求。
- 决策 Chat 在发令前、收到所有者纠偏时及验收时逐项复核。已经明确且长期适用的内容当场合并或替换，验收时核查前轮变化是否生效。新业务取舍经所有者确认后写入。现行版尽量控制在千字内，保留一份，数字、案例和单轮权限留在当轮记录。变更在途目标、交付或授权须按协议另发编号。
- 已注册日更期间保持 next_task、business_task 和原调度授权绑定。人工增量由该入口的 next_action 明确指向，核验独立指令、批准和状态后按各自编号回执。原任务的待验事项单独收尾，不重复领取或生产。
