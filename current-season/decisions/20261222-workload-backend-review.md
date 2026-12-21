# CUR-20261221-002 · 后端阶段验收

2026-12-22，北京时间。核对[回执 004](../receipts/CUR-20261221-002-v1-004.md)、[应用 4d7aa8ef](https://github.com/Strange-Noah/Futograma/tree/4d7aa8ef283a834b57c558690eafae755e254ed4/squad_pipeline/workload)、[主线 CI](https://github.com/Strange-Noah/Futograma/actions/runs/50873902339)、CURRENT 和 INSTALL-2 中 workload-002 同版实网副本与逐项证据。认可新引擎、逐人接纳和隔离双阶段运行，暂不验收完整后端。保留 CHECKPOINT。此记录不新增指令或撤销既有授权。

## 已证实

- 675 项通过，双固定和单次计划已安装。正式入口接入同一 run。禁用旧业务接纳、恢复入口的真实副本完成补录与日更。既有事实无删除、无修订。补录新增俱乐部 14 人场 45 分钟、国家队 18 人场 1,109 分钟，合计 17 次登场和 15 条未用替补。日更有实网访问，净增 0。未计入正式库。
- 新路径逐人保存、允许未知分钟、完整性审计后置。第 31 代回放仍只复现 203/241 条逐人同值，23 条角色、13 条零值及 2 条时钟未复现。旧库原值保留与独立复现应分开验收。

## 影响架构验收的差异

1. [audit.coverage](https://github.com/Strange-Noah/Futograma/blob/4d7aa8ef283a834b57c558690eafae755e254ed4/squad_pipeline/workload/audit.py#L78-L124) 统计主力待核机会，没有转成持久化事实任务。[Evidence](https://github.com/Strange-Noah/Futograma/blob/4d7aa8ef283a834b57c558690eafae755e254ed4/squad_pipeline/workload/evidence.py#L182-L203) 对旧场次按同队同日已有任一行跳过详情，国家队也可能按已绑定比赛跳过。显式循环仅重试 fetch。副本最终 35 名主力共 84 项待核，按比赛、球队、球员核对，730 个开放项中直接对应 0 项，抓取失败项 0。资料刷新可能偶然补到，尚无按实缺定向恢复证明。待核项不等于漏掉的出场。
2. 半赛季覆盖以 matches 为分母，合计 145 侧、143,334 分钟。正式登记 147 侧，原俱乐部总分钟加副本增量应有 145,314 分钟。两个口径相差 2 侧与 1,980 分钟，具体范围尚待逐键解释，不能认定底表丢失。catalog_total、complete、运行 PARTIAL 和旧队列终态仍有固定值或无条件分支。国家队资料阅览不能证明窗口已覆盖。
3. [任期模块](https://github.com/Strange-Noah/Futograma/blob/4d7aa8ef283a834b57c558690eafae755e254ed4/squad_pipeline/workload/membership.py#L53-L69) 能消费已有离队、租借、回归事件，自动观察仅新增一线队快照。还缺新事件端到端维护。国家队出现大量比赛日管理待核，需区分真实缺证与不在管理范围。
4. 当前独立前端 644fd46d 校验不接受 APPEARED，候选有 16 条该状态；已计划独立切换，仍需用实际选定前端验证。常规自然运行只走日更，父版变化后旧手动计划不再匹配。正式派发、晋升、传输和公网验证均未发生。

建议优先核清分母与主力待核的跨日恢复、归属变化和新旧版本兼容性。保留局部接纳，不以整场完整作为逐人入库条件。未调整生产指针、调度或监测。
