# HIST-20261221-003 · 第五批独立复核与新执行 Agent 接续

2026-12-22T01:20:12+08:00 · 历史决策 Chat · CHECKPOINT · 沿用 [003 v1](../instructions/HIST-20261221-003.md) 及[原批准决定](20261221-workload-pipeline.md)。所有者要求在上个会话达到上限后交接。目标、交付与权限不变。本记录为阶段复核，未验收整个重构。

## 真实恢复点

[通信回执 006](../receipts/HIST-20261221-003-v1-006.md) 和私仓工作记录只写到第 4 批。[唯一历史交接](https://github.com/Strange-Noah/Futograma-data/blob/codex/historical-cloud-handoff-20261125/historical-handoff.json)已到[第 5 批快照](https://github.com/Strange-Noah/Futograma-data/blob/db81d1da9138289977f4bcefc6306d95188946d2/historical-handoff.json)。[运行 50830789559](https://github.com/Strange-Noah/Futograma-data/actions/runs/50830789559) 成功。最近一次请求已消费。候选 20261221T151742-732ec52d85ec 由 [b6cd987](https://github.com/Strange-Noah/Futograma/commit/b6cd987fb9d33ab41b0c10739b58621447150f6f) 产生。第 3 批作业失败状态保留，已落盘的版本被后续核对和接续，禁止重发。复核时该历史分支无运行中或排队作业。

[开发头 898c3f4](https://github.com/Strange-Noah/Futograma/commit/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5) 的[同提交 CI](https://github.com/Strange-Noah/Futograma/actions/runs/50832927885) 通过 915 项，包含新履历、目录发现与身份改动。该提交尚未登记或在本交接真实运行。不得把开发头的功能当作第五批已实现收益。

## 验收证据和不符合预期之处

逐批核对 5 份差集、就绪标记与下一批输入数据库摘要，核对末版指针、Release 资产摘要、模块绑定、普通导出与运行。读取 24 份工作视图，复算 721 个球员单元记录的已纳入分钟和期末 7/14/28 天窗口，未发现加总差异。未另行下载 SQLite、重跑生产或逐场重判原文。视图一致性不证明范围完整。

- 已真实接入 player-v1。五批俱乐部新增 5 场、80 人场、5,280 分钟，国家队新增 27 场、336 人场、24,334 分钟。按比赛和球员键回查末版，俱乐部 79 条 5,160 分钟计入，另 1 条 120 分钟待归属。国家队 51 条 3,968 分钟计入、16 条 1,009 分钟待归属、269 条 19,357 分钟未在当期工作视图找到。后者中 186 条的球员在所有工作名单均未出现，83 条在其他单元出现。可能包含范围外球员、期间差异或名单缺漏，不得直接归为损失或误录。计入的 51 条中 46 条属于尚未验收的单元。此处只统计新增键流向，不代表负荷净变化。
- **七份原快照通过单独校验，但未成为工作视图的实际输入。** [snapshot](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/engine.py#L34)只返回摘要，[views](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/view.py#L99)从共享候选读取。[引擎](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/engine.py#L242)只检查单元键。国米四期按时间顺序为 0、0、1、1 人，原快照为 30、45、37、38 人，工作视图俱乐部分钟均为零。已验资产未见被改写。另三份已验动态名单也与冻结人数不同，需要按口径拆分比对。共享旧矩阵中 17 个未验单元俱乐部分钟仍为 485,661，新视图 knownClub 为 490,941，差额正是五批增量。旧矩阵不能代表实时产出。
- **排队与采集尚未闭合。** [schedule](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/engine.py#L129)生成 485 项，其中名单 314、管理 79、赛历 47、履历 44、分钟 1。第五批新增请求为零。[collect](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/collect.py#L22)只直接使用队列中的赛历权重，名单和分钟的主要目标仍由旧 baseline.missing 生成。履历另有独立逻辑，俱乐部回放主要依赖起始五场。队列数不等于可抓取页面数，也不能据空闲判断全局耗尽。
- **旧条件仍会截断部分证据。** [详情解析](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/facts.py#L657)仍经过旧 historical_detail，第五批记录 56 次 DETAIL_CUP 和 10 次 DETAIL_CLOCK。身份匹配仍有全局唯一姓名和同队历史等路径限制。新版本给部分人提供履历替代，效果待测。原 184 项名单按现有键回查有 11 项找到人场，其中有正文的 120 项中仅 1 项。26 场原冻结关联失败均已绑定。原 11 项分钟复核全部被 [samples](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_workload/engine.py#L70) 标为 FACT，仍有一项分钟为空。行存在不能替代逐项解决证明。
- [交付入口](https://github.com/Strange-Noah/Futograma/blob/898c3f4c207133e44cfd7fab1c91ffd5cfde14b5/ops/cloud/historical_delivery.py#L2151)把工作负荷生产和旧自动验收分开。就绪 16/24、验收交付 7/24 沿用原值。只有通过原验收引擎及静态回读才计晋级，不能因工作视图有值修改已验状态。

## 新 Agent 从此接续 003

1. 按协议固定最新头并复核写入者、锁、请求、提交、候选与交接。无更新时从第 5 批恢复，按下一个空闲序号（当前 007）追加本人接续回执并同步两级索引，补记已独立核实的第五批私仓检查点。不得代签前任回执或重新执行旧请求。保留已通过 CI 的开发增量，在其上修改，登记最终通过同提交 CI 的版本。无需从头审查或重做 001、002。
2. 优先修复快照投影。将 7 个已验单元的原始冻结名单和事实实际投影为只读基准，按人场键、角色、分钟、管理期、归属及窗口复核。新增候选独立展示差集，不覆盖原件。国米四期须消除空视图和单人视图。对 17 个未验单元同步可追溯的工作统计，向原验收流程传递达到条件的变化，不让完整性审查回到发现阶段。
3. 让五类实时任务均有消费与可解释结局，旧样本只作回归。用两条真实新任务证明不依赖旧名单即可从发现跟进到证据、处理结果和再排队。按目标管理期、主力实际负荷收益及多人复用排序。先逐键分流 269 条和待归属记录，核对漏人、注册租借、跨期和范围外球员，禁止盲目纳入、删掉或反复采集。复用原文并定向拓展来源，保留可独立确认的部分事实。阶段、时长未定时不要推定 90 分钟。纠正按存在行记完成的统计。
4. 用同一输入复验并保留可复制命令。比对新版本实际覆盖、已计入分钟净变化、主力及全员缺口、冲突、重放和恢复。新请求沿用 003 和真实 player-v1 入口。对已有及新证据均验证增量，按原授权持续扩批。按批写私仓报告及通信回执。区分范围外、证据不足、待归属、程序未处理和已证实，严控上下文。执行边界与暂停条件见原指令。
