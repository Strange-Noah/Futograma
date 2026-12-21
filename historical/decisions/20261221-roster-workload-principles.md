# 历史建设目标与完整性检查的适用范围

2026-12-21 · 历史决策 Chat · 关联 [HIST-20261221-002](../instructions/HIST-20261221-002.md) 和[系统性复核](20261221-systemic-conversion-review.md)。本记录明确所有者目标，后文架构建议供讨论。未改变 002、验收规则、已验快照或写入权限。

## 所有者明确的目标

建立六家俱乐部各四个半赛季共 24 个单元的大名单，呈现俱乐部实际掌管期间的球员负荷。优先覆盖主力球员。完整性要求不能过早进入生产过程。保留 24/24 最终验收和静态交付目标。

## 从产出反查现状

按[该次交接矩阵](https://github.com/Strange-Noah/Futograma-data/blob/48a82e6e17dcdcfbe32f9afbfb21938776a3fbe1/HISTORICAL_UNIT_MATRIX.json)逐单元汇总，17 个未验单元已有 10,125 条俱乐部人场，全部分钟非空。其中 8 个未就绪单元有 5,136 条。该分母只含已入库行，包含有依据的未用零分钟，不能证明比赛、球员或总负荷完整。[常规名单预审](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_controller.py#L710)与[依赖计算](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_autonomy.py#L121)需要来源就绪，部分其他路径仍可运行。

[名单初始化](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/squad_pipeline/roster_initialization.py#L54)已经能积累部分名单，但历史冻结口径是实际比赛日名单并集。与当前未验单元冻结指纹相符的三份[基础名单](https://github.com/Strange-Noah/Futograma-data/blob/48a82e6e17dcdcfbe32f9afbfb21938776a3fbe1/historical-foundation-freezes.json)共 98 个球员单元，均未搜索从未进入名单者。仅据此无法判断有多少受管理球员未入过比赛名单。管理期另有[按日判断](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_national.py#L1098)。[个人负荷查询](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/squad_pipeline/personal_workload.py#L78)已有已知分钟与完整分钟分列的做法，可复用其语义，尚未证明其数据库可直接用作历史交付。

## 简化建议，尚未下达

只维护两组核心事实，沿用现有来源证据、身份、比赛和审计。其一为球员、俱乐部、管理状态及有效日期，其二为球员、比赛、代表队、出场状态与分钟。大名单、按期负荷和缺项从这些事实计算，24 个单元是汇总与最终验收范围。比赛只解析一次，同一人场跨来源去重。管理期改变只重算受影响的归属与窗口。

- 汇合本期注册、转会租借、比赛名单与既有履历线索。分清已证管理、仅有比赛观察、未定与排除，避免用一个比赛日外推整个半季，也避免按未登场推定离队。租借以有效期及实际掌管方为准。保留 FIRST_TEAM、YOUTH、UNKNOWN 及既有资格与 Club、Total、滚动窗口口径。
- 发现按可追溯线索进行。落库只检查目标事实需要的证据。不能确定球员身份的材料留在观察层。已证出场可先保留，分钟未知不置零，管理期未知不抢先归属。未入选等否定判断须有足以证明该结论的完整证据。完整性按所声称的范围检查，最终交付仍走 R1–R6。
- 优先处理影响主力负荷的缺口。以本期首发、分钟、近期使用和缺失风险排序，兼顾新援、伤停与未知球员，避免现有缺数压低优先级。主力仅影响调度。分列已确认管理范围、有效分钟、已证出场待补分钟、归属待定与可能漏赛，按球员和单元追踪。请求数、入库行数和整单元验收数分别说明成本、规模和最终交付。
- 建议先以现有候选只读生成 24 单元工作视图，复核已验七单元的对应冻结快照，比较其余十七单元当前可用负荷和未知范围，再确定最少需要调整的依赖。复用同一数据库与任务调度，避免复制生产链路。
