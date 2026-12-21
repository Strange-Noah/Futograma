# HIST-20261221-001 · 七批增量与生产瓶颈复核

2026-12-21 · 历史决策 Chat · CHECKPOINT · 仅记录审查，未下发新任务。

[原决定](20261221-matrix-production.md) · [回执 010](../receipts/HIST-20261221-001-v1-010.md) · [起点](https://github.com/Strange-Noah/Futograma-data/blob/11bb21928f0360ea5ab17c38010f88debd13aeae/historical-handoff.json) · [终点](https://github.com/Strange-Noah/Futograma-data/blob/48a82e6e17dcdcfbe32f9afbfb21938776a3fbe1/historical-handoff.json) · [七批汇总](https://github.com/Strange-Noah/Futograma-data/blob/48a82e6e17dcdcfbe32f9afbfb21938776a3fbe1/reports/historical/20261221/matrix-001-b7-50762905937.md) · [执行版本](https://github.com/Strange-Noah/Futograma/commit/5b8ffd8d635ca9311dd08eb17fe535a0be595933)

## 结论

当前采集队列的边际收益已很低，暂停合理。限制规模的首要可干预因素是从赛历到名单、从原文到可用事实的转化。部分来源确实缺少完整材料，现有记录不足以证明外部来源已普遍耗尽。重复投递同一批请求没有依据。

## 核对范围与实际增长

核对七批 13 个候选交接的输入输出摘要衔接、导出状态、前后矩阵、九单元逐键差集、末次路由及实际执行代码。未重新下载 Release 数据库逐行审计，未重跑生产，未对每份原文重新判定。七份既有验收快照保持，静态队列完成。来源就绪 16/24，验收并交付 7/24。

- 未就绪八单元原有 262 条未知分钟清零，96 次出场、166 条明确未用，补 6,263 分钟。俱乐部新比赛和新人场均为零。此口径不含原已验单元在共享矩阵中的一条未知。
- 国家队增 26 场、7 人场。7 条分布在两场，分别为 6 和 1，含 4 次出场共 209 分钟。管理事件增 68。第 3 批以后无人场新增，第 4 批以后无比赛新增。七批控制器采集请求依次为 149、105、33、0、17、0、0。
- 九个来源就绪未验单元未决 417 → 382，移除 62、新增 27，另计冲突 23 → 12。管理日期 96 → 48，剔除此项后其余未决合计 321 → 334。其中名单 171 → 184，履历 73 → 70，独立赛历 47 → 45，观察复核 19 → 24，正向出场分钟 11 → 11。
- 移除的 7 项名单义务与新增的 7 条人场逐键一致。新增 20 项全部关联本轮完成 11v11 绑定的 18 场，来源绑定也可能对应已有比赛。记录新增义务有必要，增长慢的症结是后续名单处理未跟上。

## 实际损耗点

1. **名单已取到原文，仍停在核验。** 按末次缺项中的比赛与球员键关联 Sky 任务和复核结果，184 项涉及 106 场。65 场 120 项有原文。其中 87 项卡在个人识别或佐证，包括队友佐证 27、疑似名单人选 21、姓名歧义 19、在列但身份未解 19、球队范围 1。另 33 项卡在时长 13、球队方向证书 10、首发或完整替补不足 6、球队不一致 4。[在列识别](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_sky_replay.py#L302)依赖姓名唯一、FotMob 映射、同队其他比赛正分钟和队友或联合佐证，对初次出现的球员尤其不利。原文可读不代表足以确认人场或缺席。
2. **没有详情和没有任务须分开统计。** 28 场 51 项缺 Sky 正文，但均有对应月份的目录记录，27 场连详情引用都没有。另 13 场 13 项没有生成 Sky 任务。[任务入口](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_sky_replay.py#L49)限制赛事和时长，[目录发现](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_sky_replay.py#L152)提前要求双边球队标识、队名方向、赛事文字及日期，部分异常直接跳过。无法据此推断所有缺页均为站点没有发布。需要把候选发现、抓取失败和最终事实核验分别计数。
3. **赛历数据格式错配已复现。** [缺项生成](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_coverage.py#L288)可给出两字段或附原因的三字段。[排序](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_national.py#L1440)可使用两种格式，[控制器](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_controller.py#L739)传入上次范围后，[直接关联](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_national.py#L1623)只处理两字段。以末次 45 项真实缺项结构、匹配的球队键和模拟有效窗口逐项调用原函数，命中 1 项，去掉原因字段后命中 45 项。其他关联路径仍会尝试。末次 26 场 NO_FROZEN_TEAM_LINK 中，20 场经目录摘要、详情链接和单元窗口可对应到五项三字段缺口。需核实实际球队键、日期、比赛冲突和每批基线。20 是复核范围，44 是格式影响范围，均不能计为预期新增。赛历关联只支持比赛级处理。
4. **已有事实的复核与新增应分开。** 11 项正向分钟待核均有既有记录，10 项分钟非空，其中 6 项为未用、2 项替补出场记零、2 项首发有分钟。还有 1 项首发分钟为空。[Sky 回放](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_sky_replay.py#L468)跳过已有人场。此类事项需要对照主张、换人计时及已接纳事实，不能统一当成空值补采。70 项履历中 67 项已有调查摘要，也需区分有线索、无后续任务和证据本身不足。
5. **俱乐部新增比赛受既有记录依赖和原文质量双重约束。** 八单元目录另有 23 项冲突、6 项未核、39 项未匹配，不可相加作缺赛数。五场目录缺赛均取得详情，四场名单、身份或分钟未闭合，一场格式异常。五场在正式接纳均报 NO_CANONICAL_SOURCE_AT_KICKOFF。[普通路径](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_catalogue.py#L458)要求库中有相同开球时刻的规范来源，[另有已核赛果组合及特定赛事例外](https://github.com/Strange-Noah/Futograma/blob/5b8ffd8d635ca9311dd08eb17fe535a0be595933/ops/cloud/historical_catalogue.py#L515)。应评估独立赛果与时间证据能否先建立比赛，名单缺项单列保留。

## 待所有者讨论

优先比较同一冻结输入下的实际转化。先把已取名单按比赛整场核验，允许稳定外部球员编号、可追溯别名及明确队属提供独立识别路径。再修正赛历字段兼容性、详情发现与最终准入的耦合，补足无路由原因。俱乐部独立评估从表外证据新增比赛的路径。发现阶段可以扩大候选，仍需保留身份冲突、未确认出场和未知分钟，不凭模糊姓名推定缺席。

建议按既有缺项消除、新增义务、净新增比赛、人场、实际出场和分钟分别计量。原文确实缺失、残缺或矛盾的条目转向其他来源。保持原检查点，不领取旧请求，不改变验收标准。本记录不构成执行授权。
