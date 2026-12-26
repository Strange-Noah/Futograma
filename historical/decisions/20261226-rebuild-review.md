# HIST-20261226-001 · 历史主路径独立验收

2026-12-26T19:49:31+08:00 · historical · v1 · **未通过，BLOCKED**。保留第 143 代和原始 [回执 002](../receipts/HIST-20261226-001-v1-002.md)，无新任务、采集或晋升授权。整单元没有变化本身不构成失败。沿用[总体要求](REQUIREMENTS.md)，无新增业务规则。

[指令](https://github.com/Strange-Noah/Futograma/blob/19461828622ac228fe4d4a432311a5bf3e136e41/historical/instructions/HIST-20261226-001.md) 与索引、祖先和文件一致。[代码](https://github.com/Strange-Noah/Futograma/commit/12f63b2fd9ac4ef9530a43b5a2ca976234980314) 的树为 9d1ef366ebe513aac44c54937cdda5a06013eea6，与登记、证明和两批绑定一致。[私仓交付](https://github.com/Strange-Noah/Futograma-data/tree/fafafa18a237d8345c733242ea52131027355868/reports/historical/20261226/HIST-20261226-001) 的父版、清单、交接、矩阵及两批摘要链已核。本次对照[需求复核](20261226-demand-review.md)和[历史要求](20261226-requirement-history.md)，未运行生产。

## 逐键复算

- 从 24 份旧视图的冻结与动态联合计入集出发，按交付别名对齐物理场次，应用 63 个差异键，两端完整负荷摘要均吻合。889 名单人次，7 份冻结名单核对一致。已验 7/24、来源就绪 16/24，均未增加。
- 无新增比赛。国家队表增加 77 条，其中 50 条有值共 3,151 分钟。31 条原已计入，39 条未计入，仅 7 条首次计入且分钟全空。32 条出自存量履历，有同人同份证据跨场复用。
- 计入行 16,094 → 16,130。首次计入 41 条，8 条未知，旧重叠和冻结事实分别恢复 742、791 分钟。旧空值补齐 0，8 条改值净零。9 条保留出场但撤回 756 分钟，另有 5 条未上场零值转复核。已知分钟 806,542 → 807,319，主力净增 329，未知 1 → 18。按差异复算 3,282 个球员日，7/14/28 日变化 331/653/1,297。以上是候选账面差额。

## 未通过的依据

1. [裁决](https://github.com/Strange-Noah/Futograma/blob/12f63b2fd9ac4ef9530a43b5a2ca976234980314/ops/cloud/historical_workload/adjudicate.py#L65-L86) 仍调用[五分钟策略](https://github.com/Strange-Noah/Futograma/blob/12f63b2fd9ac4ef9530a43b5a2ca976234980314/squad_pipeline/minute_policy.py#L7-L17)。173 组中 158 组按此接受，157 组差 1 分钟、1 组差 2 分钟。全部 33 条首次有值均经过该规则。8 组同一来源类别的冲突全部取小，其中 6 条俱乐部恢复 267 分钟。排序没有核对计时事件，不能把 1,533 分钟整体认定为已验证收益。其余 10 组分钟争议和 5 组出场冲突已分开处理。
2. [管理期](https://github.com/Strange-Noah/Futograma/blob/12f63b2fd9ac4ef9530a43b5a2ca976234980314/ops/cloud/historical_workload/view.py#L476-L501) 标记低频的本批 35 条中有 3 条为 MANAGEMENT_PENDING。[排程](https://github.com/Strange-Noah/Futograma/blob/12f63b2fd9ac4ef9530a43b5a2ca976234980314/ops/cloud/historical_workload/plan.py#L37-L80) 先因未归属生成整段需求，低频筛选只处理另两类，不约束这 3 条。90 条低频记录不代表减少了 90 次取件。
3. 普通批次确实按计划筛选材料，重开后执行 191 项、重判 67 份、原件新解析和业务增量均为零。但 [cycle](https://github.com/Strange-Noah/Futograma/blob/12f63b2fd9ac4ef9530a43b5a2ca976234980314/ops/cloud/historical_workload/cycle.py#L13-L19) 仍把全局代码与材料摘要带入每项派发。目录仍依赖工作树的 .cloud，缺目录返回空。档案需求仍按分页状态判断覆盖，预测与实际取件筛选范围不同。539 项 REUSE 只能说明当前输入下计划停止，不能证明存量全部用尽。

## 已见改善与未证范围

出场候选分层和原件缓存已接入普通事务。旧主力 possible 复得 242 项，同类非主力也有恢复。未发现针对样本或预期数值的生产旁路。目录测试替换了目录函数，不能证明真实目录可达。未逐一复证旧重解析目标、全部别名及原始计时口径，未独立重建完整数据库、扰动上游后重跑或验证联网取件。上述未证项不作失败计数。
