# HIST-20261227-002 独立验收

historical · v1 · 2026-12-27T03:33:55+08:00 · ACCEPTED · HISTORICAL_HANDOFF

接受第 27 步的隔离修复、收益重述与真实续采。三组重复已从负荷中剔除，续采首次增加 2 人场、170 分钟，未发现真实旧值损失。保留第 143 代。未晋升，不代表 24 单元 DATA-ACCEPTED，无新执行授权。

[指令](https://github.com/Strange-Noah/Futograma/blob/a2c5d95f59fabdadaabc5be151a8e7871bdc2eda/historical/instructions/HIST-20261227-002.md) · [回执 003](https://github.com/Strange-Noah/Futograma/blob/66c635b970d3172de202a955e0c01403617cfbec/historical/receipts/HIST-20261227-002-v1-003.md) · [前轮复核](20261227-integrated-acquisition-review.md) · [私仓恢复索引](https://github.com/Strange-Noah/Futograma-data/blob/4aa6645b0625655fbfb7bc3f7857f7a7e3349518/reports/historical/20261227/HIST-20261227-002/index.json)

## 固定版本与独立方法

核对 instruction_commit `a2c5d95f59fabdadaabc5be151a8e7871bdc2eda` 的祖先关系与正文。第 23 步[修复提交](https://github.com/Strange-Noah/Futograma/commit/6e7af1d4771a473f855a5999e000d694af42501c)树 `05057deec5207e49bdc56ac2b6f0f88a5feb9c6e`，其后[交付提交](https://github.com/Strange-Noah/Futograma/commit/dced9a1c819aa108212a2f0fb98e950cb4e46c72)树 `b1bed2c0bd05f4b497e373b1a45112debaef1f05`。私仓固定 `4aa6645b0625655fbfb7bc3f7857f7a7e3349518`。核对版本证明、父链、分片和库摘要，从第 143 代及历轮增量还原至第 27 步，末库 SHA-256 为 `bfa97e805a2b672fbb5d0a34867fe369901a14eb783dc3567d4908f02a097fe3`。

直接读取候选库的 24 个单元、889 份球员视图。先按人、比赛日及邻日反查，再核对阵容、角色和换人，差集独立于生产物理键与收益名单。逐人按日期累加核算修复 924、续采 56 个球员日的 7、14、28 日窗口，2,940 个结果一致。七份冻结对照保持。

## 三项结果

1. [时间比较](https://github.com/Strange-Noah/Futograma/blob/dced9a1c819aa108212a2f0fb98e950cb4e46c72/ops/cloud/historical_discovery.py#L8-L67)按明确时区比较原精度。独立对调输入验证 10 组样例，恰好 30 分钟相容，多一微秒超窗，无时区或仅日期为未知。两场俱乐部相差 5、15 分钟，复用已验原件结论，逐行查到各 16 人场、990 分钟同人同角色同分钟的保留行。另有早期国家队两条记录相差一小时，回看两份留存来源解析观察，45 个姓名和 11 组换下人及时点吻合，74 分钟只计一次。该项自第 143 代即存在，同步重述两端。
2. [迁移](https://github.com/Strange-Noah/Futograma/blob/dced9a1c819aa108212a2f0fb98e950cb4e46c72/ops/cloud/historical_workload/physical.py#L142-L225)与[计功](https://github.com/Strange-Noah/Futograma/blob/dced9a1c819aa108212a2f0fb98e950cb4e46c72/ops/cloud/historical_workload/online.py#L189-L254)均已反映冲销。第 22 步原账 16,266 人场、815,322 分钟。冲销 33 人场、2,054 分钟，每条均有对应保留行。末版未再发现同域同人邻日正分钟重叠。重述后 001 比 003 净增 1,162 分钟，首次 33 人场、1,161 分钟，含固定主力 242，按来源分为存量 1,009、新取证 152。另有旧值纠错 +1。两场重复收益归零，原 73 次请求成本保留。
3. 对照提交计划、实际消费与原件，3 批共 19 次 HTTP，含规则 3、赛历 6、赛报 10。经对手赛历找到一场国家队比赛，独立查原始赛报名单和换人，两名首发分别计 90、80 分钟。管理期有效，对照冻结、动态及历史已计未见旧值。三批首次依次为 0、170、0，固定主力新增、存量新增、未知补实和真实损失均为零。

| 统一口径 | 人场 | 分钟 |
| --- | ---: | ---: |
| 003 重述 | 16,200 | 812,106 |
| 001 重述，续采起点 | 16,233 | 813,268 |
| 002 第 27 步 | 16,235 | 813,438 |

## 停止判断及未证范围

回执的 114 条正分钟待定管理期、12 条国家队出场待补分钟和 670 条可能参赛均可按球员记录排除冻结项复现。全视图分别为 154、14、846。按已计及同场扣重后，计划覆盖中 93 条降频，另 49 条分布在 27 段。原始分钟不能视为可新增收益。末计划无可派发材料，认可当下停采。联网首次由上轮 152 增至 170，集中在一场，尚无持续扩量证据。

- [对手赛历补查](https://github.com/Strange-Noah/Futograma/blob/dced9a1c819aa108212a2f0fb98e950cb4e46c72/ops/cloud/historical_workload/routes.py#L259-L329)见任一首发即按整场标记已有名单，对单侧残阵可能提前跳过这条路径。未证实本轮因此漏计，其他路径仍可选。空计划不能证明所有机会耗尽。
- 独立反查能发现换键及部分重放，后续取原件判案仍依赖特定来源组合。未验证所有新来源或撤证重开的端到端行为。未重新执行整套测试、重启和联网，早期国家队未重新解读两份最初网页。以上边界未计作已发生的负荷错误。

总体要求已覆盖时间宽容、逐队残阵和独立验算，本轮不改。保留原回执、旧账和恢复链。
