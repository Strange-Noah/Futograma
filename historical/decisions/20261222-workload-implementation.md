# HIST-20261221-003 · 四项实现决定与可复现回归

2026-12-22T01:29:05+08:00 · 历史决策 Chat · [正式指令](../instructions/HIST-20261221-003.md) · [第五批恢复点、交接顺序和差集](20261222-workload-checkpoint.md)

按所有者要求确定 003 内的编写方式。目标、权限和交付范围不变。先按恢复点核实实际新进度，再用仍未解决的部分接续。旧版本不重跑，不另开全库审查。

对照[第五批代码](https://github.com/Strange-Noah/Futograma/commit/b6cd987fb9d33ab41b0c10739b58621447150f6f)与[通过 915 项 CI 的开发头](https://github.com/Strange-Noah/Futograma/commit/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5)。复核依据为[第五批私仓交接](https://github.com/Strange-Noah/Futograma-data/blob/db81d1da9138289977f4bcefc6306d95188946d2/historical-handoff.json)、24 份工作视图、五批逐键差集、485 个队列项、回归文件和 12 片共 28,650 条观察。以下最小复现使用原函数、模拟数据、内存 SQLite 和假传输，不是新生产结果。开发头尚未在第五批执行。

## 主流程决定

保留 player-v1 入口和已有四个模块。先写下列失败用例，再沿实际调用链逐项修复。函数名为推荐接口。不要再建第二套数据库、总调度器或全局完整性门。

```python
snapshots = load_verified_units(store, handoff)
inputs = load_current_inputs(candidate, snapshots, verified_spells)
views0 = project(inputs, previous, policy_version)
tasks = reconcile_tasks(schedule(views0), saved_ledger, changed_inputs)
for batch in runnable_batches(tasks, budget):
    captures, outcomes = resolve_and_fetch(batch, retained, transport)
    evidence = parse_observations(captures, parser_version)
    delta = reconcile_facts(candidate, evidence, batch.targets)
    changed = project_affected(inputs, delta, batch, snapshots)
    settle_and_enqueue(tasks, outcomes, changed)
    checkpoint(candidate, tasks, changed)
```

只用旧 baseline 做回归对照和历史证据索引。队列从当前视图重建，旧队列只恢复相同任务与相同依赖的进度。先读新注册和履历再排单，新增线索本批消费或明确持久化到下一批。网络操作不占用数据库长写事务，事实、任务状态和恢复摘要按同一批次一致落盘。沿用原有单写入者、预算和访问规则。

## 1　已验快照与工作视图

**根因。** [engine.snapshot](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/engine.py#L34)只返回摘要。[view.views](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/view.py#L99)只从共享库找人和比赛。[engine.apply](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/engine.py#L242)的 SCOPE 只查字典键。用两个已验单元、非空冻结人数和空共享表调用原 views，再执行 SCOPE，两份空名单仍然通过。国米四期是实际反例。

**实现。** 由 snapshot 返回校验摘要及只读数据句柄。按[原导出结构](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_static.py#L135)验证 unit、原库、冻结指纹、球员集合和事实摘要。把 frozen_roster.player_ids、facts 中俱乐部与国家队比赛和人场、management、eligibility 适配为与共享库一致的输入。若管理日期或所需字段未随快照导出，针对该期只读恢复原验收资产，无法取得时标明该字段待核。不得凭名单在列推定整期管理。

每个单元分别提供冻结基准、动态差集与可查询结果。七份冻结基准精确还原，候选新增独立显示。按规范比赛键与球员键去重，禁止把共享库同场再加一遍，禁止写回已验快照。冻结缺失或校验失败只阻止对应基准声明通过，其他已证工作继续。依赖摘要纳入快照、管理证据、算法版本与窗口。输出区分有效空集合、缺少输入、证据待核。

**验收。** 国米冻结名单按时间顺序 30、45、37、38 人。七期分别比对球员键、双方人场键、角色、分钟和可证明的日期归属，不能只比人数。工作视图可多出合理动态成员。核对共享库为空、仅一人、同场重叠、同人新增比赛和快照损坏。对 17 个未验单元在候选提交后、写矩阵前沿用或等价实现 [refresh_matrix](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_batch.py#L262)，明确空单元，刷新工作统计，不能用旧值代替。本批基准下 knownClub 为 490,941，旧矩阵为 485,661。计入负荷的 Club 另算。达到验收条件才送原 R1–R6 和静态交付，不改既有验收结论。

## 2　目标人群、管理期与人场去向

**根因。** [facts.replay](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/facts.py#L682)使用全库姓名和历史代表队集合，写入后才由 [views](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/view.py#L139)按俱乐部名单筛选。原函数复现，只有国家队出场而无俱乐部线索的球员不进入工作名单，这本身合理。问题是缺少逐键去向和补查任务。另有单场代表队记录被写成无结束日的线索，进入单元后按整期赛历展开。模拟 9 月唯一一次出场，7 月和下一年 4 月比赛均成为 possible。这是调查机会，尚不能算确定缺项。

**实现。** 在 view 建立 player_id → 按有效区间排序的俱乐部与单元反向索引，来源含七份快照、有效注册、租借、名单和可验证履历。区分单日观察、已证区间、候选线索。每次按比赛实际日期查归属，允许从球员侧反查管理线索。单场代表队记录只作单日证据，其他日期可保留为发现线索，不能直接当全期必补任务。生成按实体和有效日期约束的目标集合，指导取证顺序。整场材料照常保留，不以是否已在目标名单里阻止新球员发现。

每个变更键记录 domain、match_id、player_id、比赛日、候选单元、最终去向、原因、证据与后续任务。正式纳入、归属待核、补充观察、已证范围外、身份待核、缺目标名单等结果互斥归账。未知不得归为范围外。先校正快照，再重分第五批末版未投影的 269 条国家队人场。186 条的球员未出现在任何工作名单。另 83 条中 65 条可由详情日对出其他半季，18 条缺本次关联使用的详情日，直接查候选库 international_matches.madrid_date。16 条待归属及俱乐部 1 条 120 分钟单独跟进。不得强制归属或清理库外事实。

**验收。** 同一输入下 336 条国家队、80 条俱乐部新增键全部有去向，负荷按转会日、租借生效及到期、冲突、半季边界、主力与新援复核。每个球员同一比赛只计一次。按实际新增计入、旧事实重归属、撤回及净变化分列。当前 Top 11 只是一种调度近似，避免用范围外国家队分钟抬高目标排名。保留探索机会。

## 3　实时队列必须能驱动采集

**根因与复现。** [第五批 collect](https://github.com/Strange-Noah/Futograma/blob/b6cd987fb9d33ab41b0c10739b58621447150f6f/ops/cloud/historical_workload/collect.py#L21)和[开发版 collect](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/collect.py#L77)都用 base['missing'] 构造 required。开发版增加履历派生目录，未消除旧名单依赖。314 个 lineup 比赛键中 216 个不在旧名单及分钟样本，涉及 492 个请求关系，其中 93 场涉及至少一个当前单元前 11。此数表示旧表覆盖不到的范围，不能推断 216 场均无其他路径。

对两个版本固定同一成年队比赛、可用 Sky 详情 URL、空缓存、相同 schedule 输出和假传输。只有新 lineup 任务时均为 0 次请求、waiting=0。仅加入旧 CALLUP_OR_COMPLETE_SHEET 记录后均发起 1 次请求。把此对照固化在 tests/cloud/test_historical_workload.py，修复后两组都应取 1 次，重复请求共享同一正文，命中缓存为 0 次联网且仍解析。

**实现。** [engine.schedule](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/engine.py#L129)保留排序，但每项携带类型、实体、球员与日期目标、依赖摘要及来源线索。collect 按类型显式分派。按比赛 ID 贯穿，日期和双方只辅助消歧，禁止丢掉同日比赛区分。共用已验证 URL、正文、来源限流、去重与缓存。任务与请求是多对多关系。

| 类型 | 消费与回填 |
|---|---|
| calendar | 有效队属和窗口 → 目录 → 比赛候选及名单任务 |
| lineup | 实时比赛键 → 已绑定详情或可追溯目录链接 → 按目标球员回查整场，覆盖俱乐部与国家队 |
| minutes | 人场键 → 统计或换人、纪律证据 → 补值或冲突复核，已有行照查 |
| management | 球员与日期 → 注册、租借、管理事件、跨队履历 → 受影响区间重投影 |
| history | 球员 → 已存或可追踪履历 → 队属、赛历、管理期线索 |

俱乐部缺赛候选由当前目录差集生成，不能固定为 baseline.club 的五场。每个任务记录缓存命中、实际请求、完成、部分完成、缺来源、冲突、预算延后或可重试，写明原因、证据及重开条件。历史失败不能永久屏蔽变更后的输入。已成功且依赖未变的任务不重取。waiting 只统计未取 URL 时须另报队列未结与可执行数。

**验收。** 五类均做实际分派测试。覆盖同日多赛、重定向、已缓存、可重试失败、预算用尽、履历新发现、原清单之外的新比赛和中断恢复。真实挑两条旧表外任务，举证从生成到缓存或请求、解析、归账和再调度。不得用请求数量代替事实收益。

## 4　按证据接纳，并按义务验收

**根因。** [facts.replay](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/facts.py#L657)仍调用旧 [historical_detail](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_national.py#L1541)。赛事及计时缺证会使详情失去规范比赛键，后续即使读到球员也难以复用。28,650 条观察中 4,448 条为 TEAM_LABEL，其中 3,920 条来自没有比赛键的 11v11 记录。22,225 条 UNRESOLVED_IDENTITY 中 22,048 条没有精确姓名候选，只有 129 条至少有一个当前名单候选。不能据此把两万余条都排成目标身份任务。

**实现。** 先按来源原生比赛号和摘要保留双方、名单、原生球员号、已证事件和各自缺项，再独立解析比赛、身份、状态和分钟。将 56 个 DETAIL_CUP 和 10 个 DETAIL_CLOCK 的受影响材料定向重放。未证赛制不得默认 90 分钟。区分无匹配、多匹配、球队冲突、时间冲突及来源字段不可用。身份优先采用有来源的稳定编号映射及日期有效的独立证据，单名或别名可另证。旧代表队集合只能帮助召回，不能独自证明跨期队属。无歧义的局部正面证据可单独保存，缺分钟保留未知，未用和落选需独立证明。

[engine.samples](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/engine.py#L58)只要行存在就写 FACT，内存测试中首发分钟 NULL 同样返回 FACT。52 个 NO_ROUTE 里 34 个在 11v11 有同场观察，尚不能证明目标人场。按义务分别判断 found、resolved、reason、evidence。名单核人和队、日期及参与状态，分钟再核数值、角色、计时证据及矛盾，赛历核有效窗口、覆盖边界及实际差集。11 项分钟义务按原证据重判，不能用存在记录消项。分开统计来源有材料、目标人未识别、明确缺席和未派单。

缓存仅存与上下文无关的解析结果，键至少含来源、正文摘要和解析版本。比赛绑定、队属、场地时区、别名与管理变化触发对应重算。旧 parse-v1 和固定视图版本不可无条件沿用。候选库摘要变化可能只来自缓存或队列，单列业务增量。

## 交付

在最新实际开发祖先上实现，更新 [historical_delivery 模块绑定](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_delivery.py#L2151)，跑原指令的同提交 CI、登记和隔离验证。检查点重启须用新进程重新打开持久化结果，比较冷启动、热缓存和断点恢复，不能只在同一连接内二次调用。每次交接简报只列快照投影差异、目标负荷净变化、任务实际去向、按义务重判结果与恢复点。按 003 继续有效扩批。
