# HIST-20261219-001 v1 · 第六份回执复核

2026-12-19T18:49:10+08:00 · historical · CHECKPOINT

[正式指令](../instructions/HIST-20261219-001.md) · [上次阶段决定](../decisions/20261219-round4-checkpoint-review.md) · [本次回执](../receipts/HIST-20261219-001-v1-006.md) · [权威交接入口](../README.md)

已核对两次作业的候选输入输出、导出回执及交接矩阵。新增一条有完整名单依据的国家队未入名单记录，无新增比赛或分钟。最近单元缺项从 5 降到 4。十个单元合计从 711 变为 710，冲突仍为 9。既有六份验收快照和静态引用保持一致。诊断没有非空补查，整单元目标仍未达成，沿用原任务和资源边界。

## 换人列复验

[旧版复现](https://github.com/Strange-Noah/Futograma/actions/runs/50478030508) · [定向修复](https://github.com/Strange-Noah/Futograma/commit/9abb1b398727636fd4a7105d94700602d7ba0921) · [778 项回归通过](https://github.com/Strange-Noah/Futograma/actions/runs/50478077043)

historical_uefa_sheet.event_name 遇到紧邻统计列的长姓名时，增加相邻两行右对齐、行距及字段间隔检查。保留号码、姓名和歧义拒绝条件。留存坐标独立复算通过，尚未使用新版本重跑原始 PDF 或更新历史候选。

仅在所有者启动且既有资源可用时，按原指令核验最新父提交、写入者、软件登记与 CI。保留恢复版本，验证修复版对原始报告的回放及两份已通过报告的等价性。沿用原任务处理已登记场地映射、两份友谊赛名单、两份履历及阿森纳范围和阵容。已达上限或缺少尝试历史的来源不得直接重试。未新增执行授权或调度。
