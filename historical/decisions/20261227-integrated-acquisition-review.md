# HIST-20261227-001 · 三项改造与真实续采独立验收

2026-12-27T02:14:43+08:00 · historical · v1 · **BLOCKED，验收未通过**。第 22 个隔离检查点可复核，但重复计入影响候选、计功和选路。保留原回执与证据，不晋升、不重领。第 143 代不变，无新执行授权。

[指令](https://github.com/Strange-Noah/Futograma/blob/cc3bbd70d8eee306dcdb2f718c18c63715f1f8fe/historical/instructions/HIST-20261227-001.md) · [回执 002](https://github.com/Strange-Noah/Futograma/blob/1cae91a0046303f6b7c2ecbdb5e32da5bda7c2ce/historical/receipts/HIST-20261227-001-v1-002.md) · [前轮验收](20261226-minute-yield-review.md) · [联网版](https://github.com/Strange-Noah/Futograma/commit/ee846a193c92c9b17dd37334493ea5ff08d7d093) · [末版](https://github.com/Strange-Noah/Futograma/commit/a7e389531b5bea485ef1f6a8caa2f495d4049c4b) · [私仓证据](https://github.com/Strange-Noah/Futograma-data/tree/f733dfd887dc32329e5f27386ac0db18eb817da5/reports/historical/20261227/HIST-20261227-001)

## 核算结论

从前后 24 份联合视图独立取差集。16,201 → 16,266 人场，812,180 → 815,322 分钟。按记录键多 65 条 3,141 分钟，另有旧值 12 → 13，未见旧行退出。再按球员、业务日与球队反查重合，回到原库赛历、原件和完整出场分布核实。

| 项目 | 人场 | 分钟 |
| --- | ---: | ---: |
| 两场重复的俱乐部记录，剔除 | 32 | 1,980 |
| 上轮待归属的存量首次计入 | 31 | 1,009 |
| 新取国家队赛报首次计入 | 2 | 152 |
| 去重后本轮首次计入 | 33 | 1,161 |

16 名球员、31 个场次键，固定主力首次 242 分钟。旧值纠错 +1 单列，无原未知首次补实。仅冲销本轮重复后应净增 1,162，合计 813,342 分钟、16,234 人场。此为相对 003 的复算，未改库。上轮首次 3,597，其中新取 3,312，本轮分别约为其 32.3% 和 4.6%。

## 否决依据

两个旧场次在第 143 代已有完整记录，003 已计入。两组分别同赛事、同日、有序双方和比分一致，每组 11 名首发和 5 名实际替补的身份、角色及逐人分钟全部吻合。开球记录分别差 15 分钟、5 分钟。每场同侧由 990 被累加至 1,980 分钟，重复占回执首次分钟的 63.0%。这是比赛身份问题，与个人分钟的五分钟容差无关。

[目录匹配](https://github.com/Strange-Noah/Futograma/blob/a7e389531b5bea485ef1f6a8caa2f495d4049c4b/ops/cloud/historical_workload/demand.py#L210-L253) 在精确时刻外仅补同分钟匹配。[跨源归并](https://github.com/Strange-Noah/Futograma/blob/a7e389531b5bea485ef1f6a8caa2f495d4049c4b/ops/cloud/historical_workload/view.py#L196-L222) 先按开球时刻分组，[计功](https://github.com/Strange-Noah/Futograma/blob/a7e389531b5bea485ef1f6a8caa2f495d4049c4b/ops/cloud/historical_workload/online.py#L182-L215) 与私仓 audit.py 的俱乐部键又依赖精确时刻。两条检验路径共同漏掉时间偏移。另扫前后全量同人同日正值，存量另有一组国家队各 74 分钟，物理身份未定，不从本轮扣减。

验收缺口为跨时间偏移的物理场次识别及独立反查。时间仅作线索，结合赛事、双方、比分和完整阵容辨认，歧义保留。须同时核对取件、联合投影、首次账、负荷和路径收益，保留同日不同场的反例。只改报告数字不能消除库内重复。

## 已验部分与边界

- 31 条均逐键命中 003 待归属原值，核对了 14 名球员的缓存履历、逐日管理证据和一队锚点。俱乐部 688，国家队 321。其中 251 分钟来自冻结视图既有事实的归属变化，七份冻结名单与基线内容前后一致。两笔新国家队记录核对了 62 分钟统计和 90 分钟对应的首发记录，后者的完整换人链未独立复演。新目录派生 9 份赛报，90 分钟只计一次。
- 普通入口已接通提交计划、边际扣重及条件重试。7 批 56 次材料尝试，44 份有效原件，12 次 404，含规则与跳转共 73 次请求。逐批对照已选计划、实取和原件摘要。末计划可派发 0，94 条降频、49 条分布在 27 段。未证明来源穷尽。官方赛历分支仅保存结果，未见直接进入同一线索表；[已有材料过滤](https://github.com/Strange-Noah/Futograma/blob/a7e389531b5bea485ef1f6a8caa2f495d4049c4b/ops/cloud/historical_workload/routes.py#L204-L218) 先于版本比较，同键新版本重开缺少实证。
- 已核两版提交、树、登记和证明，核对九笔阶段绑定及本轮五片 102 项。用 GitHub 第 143 代原库和两轮增量在内存重算，003 及本轮候选 SHA-256 均与索引一致。未重跑生产、完整测试或外部取件，未逐份复核所有历史来源。上述未证项与已证重复分列。
