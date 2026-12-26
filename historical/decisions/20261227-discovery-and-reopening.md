# 历史建设决定 · 发现比赛、管理期复用与条件重开

2026-12-27 · 所有者同意三个方向。承接 [HIST-20261226-003 验收](20261226-minute-yield-review.md) 和[总体要求](REQUIREMENTS.md)。下文为实施设计，函数名中包含拟增接口。无新任务或采集授权。

## 一份计划贯穿两批

保留 historical_local.run_batch → [engine.apply](https://github.com/Strange-Noah/Futograma/blob/0b25307b7964d5550574a7bedbda3f23f46b0a23/ops/cloud/historical_workload/engine.py#L419-L505) → Journal。当前 [broker](https://github.com/Strange-Noah/Futograma/blob/0b25307b7964d5550574a7bedbda3f23f46b0a23/ops/cloud/historical_feed.py#L142-L161) 先从上批库选件，随后本批才解析并生成新队列。因此在事务末生成下一批的可取材料，避免 [online.offers](https://github.com/Strange-Noah/Futograma/blob/0b25307b7964d5550574a7bedbda3f23f46b0a23/ops/cloud/historical_workload/online.py#L40-L146) 重做一次业务筛选。首次升级先经普通离线批迁移旧账并生成计划。

```text
# engine.apply 末尾，沿用同一 SQLite 事务
views, diff = 原有裁决与联合投影()
account(本轮固定基线, 历次已计事实, views, diff)
queue, catalogue = plan.batch_plan(..., views, ...)
edges = routes.enumerate_routes(..., queue, ...) + 绑定的目录与区间材料
plan = 按规范材料键归并(未解决问题, edges, 反向依赖, 尝试历史)
原子保存(views, queue, plan, ledger, 原件引用)
# 提交后
replay_checkpoint 校验原有项及 plan、ledger 的摘要和引用

# 下批 historical_feed.broker 只读
核验(库摘要, 会话绑定, 已提交计划, 剩余授权与预算)
chosen = choose(门控后仍有效的材料, 剩余预算)
仅执行 chosen，逐次复核访问限制；回执绑定计划摘要与尝试序号
receive → overlay → cycle.prepare / reuse_index / run → 原有裁决与联合投影
```

计划保留 question、material、版本依据、可解锁人场集合、依赖与估算成本。库摘要由外层检查点绑定，避免自引用。库存可解的问题先本地重判，提交新计划后再取件。离线与联网共用需求生成和裁决。

## 1. 赛历可以先于比赛键出现

复用 [historical_catalogue](https://github.com/Strange-Noah/Futograma/blob/0b25307b7964d5550574a7bedbda3f23f46b0a23/ops/cloud/historical_catalogue.py#L25-L47) 的赛事范围、球队绑定及官方赛历适配器。联赛未定时从已核球队赛季入口反查。对手入口限已核对阵关联。冻结单元只参与对照。

```text
for scope in 尚在建设的球队 × 赛季 × 赛事窗口:
    若覆盖未证且有具体缺口或独立线索:
        合并赛事、球队、对手可用页面，库存先解析，缺页才提取件
    for clue in 库内场次 ∪ 独立赛历线索 ∪ 已核履历线索:
        game = 既有物理场次解析(clue, 有序双方, 赛事, 时间, 比分等)
        若匹配歧义: 保留原键，提出定向辨认问题，继续下一条
        若未入库: 按来源原生标识挂赛报线索，禁止凭线索建立出场，继续下一条
        gaps = 按场次及目标队核对(首发, 替补使用, 身份, 出场, 分钟)
        若缺阵容或有未解字段: 绑定能补该字段的材料
```

联动修改 demand.club_routes、plan.batch_plan 和 online.offers。已入库的普通比赛键也可绑定材料。删除“同队同日有一行即跳过”和“同人同日有国家队值即跳过”。同日仅供检索。完整性依据名单和事件证据，不能按固定人数或分钟总数推断。新增目录类型同步接入 resource/key、Feed 校验、overlay 的分类库存和 demand.calendars，严格绑定许可来源、赛季及主体。

## 2. 区间用于选件，归属逐日判

```text
paid = 冻结与动态联合已知值 ∪ 历次已计记录 ∪ 已识别纠错
for r in views.unattributed:
    k = 已核球员 × 已核物理比赛
    若键未定或冲突: 转相应核验，禁止重复估值
    若非正值或 k 已在 paid: 跳过本项分钟估值
    span = 所在管理段 ∩ 半季 ∩ 转会、租借、资格及内外证据切分段
    若该日低频: 保留依赖，暂缓
    候选[球员, 球队, span][k] = 已裁决分钟
for material in 可证实任职范围的材料:
    targets = 对其可覆盖的所有区间取人场并集
    证据到达或撤回后，按反向索引重算相关日期、归属及滚动窗口
```

沿用 [view.person](https://github.com/Strange-Noah/Futograma/blob/0b25307b7964d5550574a7bedbda3f23f46b0a23/ops/cloud/historical_workload/view.py#L48-L96) 和 demand.partition。按左闭右开区间切分，冲突和边界保留复核。单日锚点仅证明该日，租借到期不自动推定回归。未知分钟另走补值问题。74 个区间是上轮观察结果，不写成常量或配额。

## 3. 区分问题、材料和尝试

问题键按业务事实，材料键按提供方、资源类型、原生标识和有效版本，尝试记录追加序号。镜像、任务名和刷新时刻不产生新机会。保留旧 attempts、原件及撤证链，改造 receive 对重复键的一律拒绝，仅接收当前计划许可的下一次尝试，拒绝重复回执。

```text
依赖未变且已解决 → 关闭
有可用原件且相关依赖改变 → 本地重判，不重取
访问禁止、挑战或权限不足 → 按限制范围停取，不用别名绕行
同一暂时性失败 → 到期且仍有价值、次数和预算允许才重试，否则暂缓
相同失败无变化、原件已用尽 → 暂缓
新独立材料、有效新版本或关键依赖改变 → 仅重评受影响问题
```

去掉按整条 route 连续两批无直接收益就封停的规则。低收益在同问题、同类材料和相同依赖内降频。规则限制优先于收益。重启复用已落盘回执，未结请求先核账。

```text
while 剩余请求和秒数均为正且有可行材料:
    E = Σ 未被本批其他材料覆盖的人场(可信分钟估计 × 首次计入概率)
    cost = max(预计请求 / 剩余请求, 预计秒数 / 剩余秒数)
    跳过 E 为零或成本超预算者；无候选则退出
    按 E / cost 选一项，近似同分优先主力
    扣减预算并移除重复收益，重排；依赖前件的后件留待下批
```

成本含规则页、跳转和等待。历史不足时用相似材料保守估计，取件概率、身份、出场和归属不能当作已证。无比赛键的目录按未覆盖范围及同类页面产出估值，限量探查，出现具体场次后换成逐场估值，二者不叠加。选件用的 paid 与本轮计功账分开。固定轮前联合基线和历史已计键，按同一物理别名映射对齐前后键。期末有效正值排除基线已知、历史已计和纠错，未知首次补实单列。本轮新增撤回即扣除，再恢复最多保留一笔。跨批归因沿证据链记录，不能多处累加。无可行项或边际收益极低即换路；从范围反查无值得继续的路径即停。

## 独立验算

设计阶段以内存模型完成 281 项断言，含 256 种日期子集。覆盖同日两赛、单侧残阵、跨区间复用、重启、重开和重复计功。尚未验证工程接入。实现验算以预先手列的缺口、独立请求记录、原件和前后计入差集为准，检查无比赛键能否发现、无变化能否零取件、局部变化能否只重开相关项。重启一致仅验证恢复。
