# CUR-20261226-005 · 普通生产的证据与负荷循环

所有者采纳[004 阶段验收](20261226-workload-priorities-review.md)的三项判断，要求决策端先写伪代码自测，再由原生产工程 Agent 实现。批准本轮普通路径开发与真实隔离验证，沿用 004 已批准的开发、定向取证、私仓脱敏交接边界。004 的第二批 Release 和软件安装仍待独立决定。本文为接口及行为约定，不是可部署脚本。

## 一、数据结构与主循环

- 物理场次 M 用权威比赛键。球队场次 S=(赛事域,M,球队)，人场 K=(S,稳定球员键)。国家队另按比赛日关联受管理俱乐部，保留代表队。未定身份的原始观察用来源实体定位，确认后映射，禁止仅按姓名归并。ID 全程无损。
- Need=(对象,字段,依赖摘要,原因,受影响K集合,首次待核日)。管理任务可跨场聚合到球员与待证日期区间，回写仍逐日。Offer=(能力,来源,实体或目录,定位,证据版本,可覆盖Need集合)。同一原件只取一次，可解析多种能力。观察保留原件摘要、定位、采集时间、生效区间与逐项结论。
- 在现有 batch 内将 update.run 拆为一次初始化、反复推进、一次结算。保持 (parent,run,mode) 的 wl_phase 幂等语义。不能循环调用已有 run 或伪造多个 run 绕过 prior。

```text
推进(范围, 库, 来源接口)
    已完成同一阶段则返回已存结果
    起点 ← 业务快照、未决键、固定基准日与当日名单
    启动 ← 日常目录/阵容/国家队窗口/到期刷新 + 已存待办
    待重算 ← 启动涉及对象及其关联人场
    循环
        对待重算对象重算管理日历、归属和分项审计
        需求 ← 合并(启动, 事实缺项, 审计动作, 上轮未决)
        索引 ← 关联存量(需求, 已绑名单, 原件, 已证身份, 目录)
        候选 ← 展开(需求, 索引, 已发现链接, 失败历史, 来源权限)
        批次 ← 先选可重判存量，否则选可执行的独立来源
        无批次则持久化剩余原因及重开条件，退出
        观察 ← 取件或复用、验证目标、记录原文定位、提取字段
        变化 ← 按字段裁决并通过共用接口写事实/修订/管理事件
        反馈 ← 新定位、错场、局部隔离、缺字段、重试时点
        待重算 ← 变化和反馈影响的全部人场、区间、球队及窗口
        消费已完成的启动动作，记下实际尝试及依赖版本
    核验最终事实，重建覆盖和剩余任务，按起点计算一次净差集
    沿现有身份筛查、结算与投影交付，筛查撤回必须同步重算
```

同一输入无新增事实也可能找到新目录或替代定位，继续推进。按定位、能力、目标和实质依赖去重，不以运行号或当前时间制造新机会。无收益转下一来源。所有方向无可执行项或现有预算用尽时安全接续。网络耗尽仍处理存量。未发请求不计失败，重试只影响相应路径。本轮新发现的证据不应等下一自然日。来源接口在离线时按请求回放，不能将全包直接灌给解析器作为自动取证证明。

## 二、三个决策函数

**负荷与管理。** 由现有原始人场反查实际管理区间。先重判已证外队区间及存量；未正式确认的范围外单列，不能直接删账。对未决按球员合并证据需求，按唯一人场并集计算可能受影响的已知分钟。高影响归属、重复风险、已出场缺分钟优先，主力优先并兼顾等待时间、新比赛和低频队列。未知分钟不得按零收益饿死。用目录、稳定实体及日期发现注册、转会、租借、归队、俱乐部征召总结和逐场报告。生效区间用左闭右开，单日证明仅覆盖当日。对同一球员同时复算俱乐部及国家队，冲突保留并重开。范围外不增加六队负荷。

**来源与裁决。** 先按需求选能证明该字段的来源，再从独立目录定位。核正文比赛号、双方顺序、赛事和开球，跨来源按已证映射。错场拒收并切换目录、替代详情、官方报告或个人履历；新证据或更晚正确绑定方可解除相应错场。禁止盲改 URL。人工与安全限制覆盖所有路径。解析故障及单一身份争议局部隔离。取到名单的一名球员冲突不阻止其余人场。正面出场可先入且分钟为 NULL。未列名单不能置零，明确缺阵、未用替补分别保留依据。可解析的连续缺阵声明需核两端、比赛范围和完整赛历，逐场排除反证。不能自动裁决时保留原文定位与具体缺证项。

**审计反馈。** 将分项变为带目标的任务，禁止只保留 actions 字符串。身份冲突查稳定身份与同场重复，时长缺证查赛制和终场事件，分钟差异查红牌和换人时钟，已出场缺分钟查统计或履历，管理缺口查任期，参与缺证查名单和明确缺席。每个任务绑定受影响键、能力和重开条件。全队总量吻合不自动关闭个人项。冻结集合逐键追踪，执行日集合按当日窗口独立重建，未补证而滚出的键单列。

### 接口伪代码

下列为前述函数的实现约定。按仓库类型调整名字。重算和合并要覆盖新键及因修订失效的旧键。

```text
derive(state, as_of, changed):
    needs = existing_open_with_current_dependencies(state)
    for S in affected_sides(changed):
        d = dimensions.compare(S, as_of)
        for (field, subject, keys) in actionable_fields(d):
            needs.upsert(subject, field, digest(relevant_proof), keys)
    for K in affected_appearances(changed):
        if played(K) and minutes(K) is NULL: needs.add(K, minutes)
        if unresolved_term(K): needs.add((player(K), interval(K)), service, {K})
    return invalidate_only_resolved_or_superseded(needs)

plan(needs, inventory, attempts):
    jobs = map()
    for n in needs:
        for o in discover(n.field, n.subject, inventory):
            if forbidden(o) or same_attempt(o, n, attempts): continue
            if remote(o) and not due(o, n): continue
            jobs[artifact_or_request(o)].attach(o.parser, n, n.keys)
    for j in jobs:
        j.impact = sum_known_minutes(distinct(j.affected_keys))
    return choose_local_then_remote(jobs, risk, impact_desc, age, daily_reserve)

step(job, raw, state):
    for parser, targets in job.bindings:
        obs = parse_and_locate(raw, parser)
        save_provenance(obs)
        for target in targets:
            if wrong_target(obs, target):
                emit_failure(target, job, returned_id)
                enqueue_alternatives(target, independently_verified_catalogs)
                continue
            for field in independently_supported_fields(obs, target):
                if disputed(field): hold(field)
                else: changed |= accept_or_revise(field)
            emit_discovered_links(obs, target)
    return changed | dependency_changes | newly_reachable_targets
```

同一任务在同一证据版本、解析版本和有效依赖下至多消费一次；外部访问另按物理请求去重。共享原件的不同解析器分别判定，不允许先失败的解析器遮蔽其他解析器。已决定范围外、未知和已计入分别保存，排队时不能重复累加同一人场。测试与实现分离。

## 三、决策端自测及边界

内存简化模型通过 16 项行为断言，覆盖日期边界、跨场归属、冲突重开、错场换源、目录续查、共享名单、隔离、未知与零、优先级、审计触发、中断接续和重复输入。模型以模拟来源和结构化观察验证调度与归属语义，未运行真实网页解析、生产事务或发布。

用正式第 39 代摘要 6194e459 的只读副本及私仓 004 审计输入独立对账。第一版按 M 存审计，漏一方，已改为 S。148 个球队场次对应 142 场物理比赛，15 个球队场次待核时长或事件，仅涉及 14 个物理场次。账面 3379 分钟中 2044 有范围外候选证据，余 1335 需查证，不预设全部可计入。第二批隔离对照在 26 日固定范围 79 → 69，模拟 27 日动态范围 70 → 60。两者实际补证均为 10，另外 9 项为滚动范围变化。以上仅为交叉核验，禁止硬编码样本、数值或通过条件。
