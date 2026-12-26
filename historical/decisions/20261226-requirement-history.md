# 历史生产要求与版本回退复核

2026-12-26T11:49:28+08:00 · HIST-20261224-002 · 所有者已采纳[需求与生产收益审查](20261226-demand-review.md)的全部问题。本决定保留修复方向，不派工，不新增外部采集或写库授权。

- [12 月 21 日 003](../instructions/HIST-20261221-003.md) 已要求拆分身份、名单、出场与分钟，按实际管理期计入。[12 月 23 日 001](../instructions/HIST-20261223-001.md) 明确外部同期经历按日降频，当时只要求提出动作。[该轮回执](../receipts/HIST-20261223-001-v1-002.md) 报告 267/276 降频，并说明实际节省档案请求为零。
- [12 月 23 日 002](../instructions/HIST-20261223-002.md) 明确要求计划控制实际调用，并按物理人场扣除原有事实。[当时的 apply](https://github.com/Strange-Noah/Futograma/blob/fdc0b67763706e2ba7037866ae570e02fe468eee/ops/cloud/historical_workload/engine.py#L551-L562) 传入 dated、收集低频项，用 planned 过滤传给 collect 的队列。该证据证明局部接通，不能证明所有来源都受控。
- [002 到 003](https://github.com/Strange-Noah/Futograma/compare/fdc0b67763706e2ba7037866ae570e02fe468eee...2da497d4f1be2cd690d24e0a7941fd6e5b3a3915) 统一执行器时，apply 不再传递 dated 给 destinations，低频列表置空。[003 到 004](https://github.com/Strange-Noah/Futograma/compare/2da497d4f1be2cd690d24e0a7941fd6e5b3a3915...9a518682f13a14b5da88b44bd0ddfbe02c7115e4) 将动作筛选改为 live=list(queue)，acquire_histories 移除 demands 和 walk 调用。归档全量扫描与有限联网验证可以有不同取件范围，但后续普通入口没有恢复按证据分流的行为。第 143 代仍继承这些变化。
- [正式测试](https://github.com/Strange-Noah/Futograma/blob/d35212856c45c5f531f2b8a1a75228d176fa20d2/tests/cloud/test_historical_workload.py#L621-L660) 手工调用 trace_scope 后验证降频、单独检查 recommend 输出。这些测试不经过实际断点。[时钟测试](https://github.com/Strange-Noah/Futograma/blob/d35212856c45c5f531f2b8a1a75228d176fa20d2/tests/cloud/test_historical_workload.py#L1007-L1015) 则明确要求 44/45 分钟均退出计入。原要求禁止任意选值，但未细化冲突期间如何保留已证出场与既有可靠值。出场、分钟和计入须分别裁决，禁止按容差自动接受。
- 决策侧责任在于把局部调用、样例恢复和成功发布当作旧要求仍生效的充分依据。后续直接在普通入口核对业务结果。只改一项上游证据，检查取件集合、归属和累计是否相应变化。修正偏差由执行者当场完成。复用现有测试与交付记录，不增加平行实现。
