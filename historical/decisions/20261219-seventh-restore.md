# HIST-20261219-002 · 第七单元验收与恢复修复

2026-12-19T21:39:00+08:00 · [原指令 v1](../instructions/HIST-20261219-002.md) · [全矩阵执行要求](20261219-continuation-review.md) · [阶段回执](../receipts/HIST-20261219-002-v1-007.md) · [唯一历史交接](../README.md)

## 复核结果

接受巴黎 2024/25 H2 独立验收与静态交付。首槽发布回读有效，次槽在写入前恢复失败，原六份快照和第七份均保留。来源就绪 16/24，数据验收和静态交付均 7/24。巴黎俱乐部 39 场、798 人场。正式国家队 76 人场、4,143 分钟，对应 45 个比赛与代表队组合，按比赛 ID 为 42 场。补充观察 6 场、6 人场、327 分钟，静态合计 48 场、82 人场。后续分别报告两种计数。此次无新增足球事实。非空补查、仅适配器接续和外租双方滚动合计仍待实证。

## 已提交修复

- [恢复失败复现](https://github.com/Strange-Noah/Futograma/actions/runs/50493421942) · [恢复与矩阵修复](https://github.com/Strange-Noah/Futograma/commit/3492d60ed0551bfec5ec7a13873c3a3d17e0b04b)。verify_historical_handoff.verify 与 historical_controller.refresh_exclusions 共用 historical_layers.review_partition。按单元匹配已交付状态、审核版本、快照摘要、审核明细和静态等价。流式校验旧项，落盘复核新增与失效项。候选和共享路径优先满足实际读取要求，传输包与归档试验独立选择。即使整层可流式处理仍核验分卷、层和成员。完整恢复模式保留。独立验收后同步矩阵描述、保留原审计，并按匹配的验收凭据纠正旧待验收描述。
- [来源复现](https://github.com/Strange-Noah/Futograma/actions/runs/50493767041) · [来源修复](https://github.com/Strange-Noah/Futograma/commit/84e4f67bc2c2b018acfd26868bbf3b2de3906503)。historical_national.itinerary 按 PDF 重放的阶段、日期与赛事届次区分已验证欧洲杯淘汰赛和预选赛。historical_uefa_sheet 支持两种开球时间分隔符。historical_detail 核对欧国联联赛与小组字母。historical_national_sheet.bind 单名排除必须有唯一身份、有效期内的正式别名证明、双方完整名单、同队正向记录与队友印证，可能命中或冲突仍待核。
- [最终执行候选 d6536b958384d3d7dcaae97a34a846d99df33aee](https://github.com/Strange-Noah/Futograma/commit/d6536b958384d3d7dcaae97a34a846d99df33aee) · [精确 CI](https://github.com/Strange-Noah/Futograma/actions/runs/50494032219) 804 项通过，含混合分卷提取、别名、重新打包、下一次复用和完整恢复。隔离运行器上的真实续建尚未验证。

## 下一次领取

1. 仍按原任务和现有资源权限执行。所有者启动后先固定最新真实交接、候选、证据、矩阵及软件版本。核对在途作业、锁、父提交、祖先和精确 CI。保留原交接 code_commit 与 restore_commit 作为基准。按原登记机制核准上方执行提交并重算全部验收指纹与执行选择。现行工作流在 execution-code 运行 historical_delivery，stage 调用执行版 verify，handoff-code 供旧版本核验和恢复输入使用。请从登记完成后的最新父提交生成全新有界 AUTONOMOUS 请求。禁止重跑已消费请求、预改恢复指针或重新晋级巴黎。
2. 首槽核查 restore-done、实际流式及落盘清单、磁盘余量、七份独立摘要。预期复用六份审核、重放新增一份。核对 snapshot_review_counts、review_hold、pending_snapshot_review、exclusion_review、frozen_challenges，巴黎静态等价与七份原引用，矩阵新旧审计溯源。若无新增单元，下一次应可复用七份。若仅控制检查点，按实际交接和矩阵覆盖层核对，不得用旧交付或旧控制回执覆盖。不得手填排除复核结果。
3. 成功后直接继续[原全矩阵安排](20261219-continuation-review.md)。普通待办 4、报告 40、履历 93 分开对账，复用私仓最新报告分组和四份新摘录。八场欧洲杯涉及 26 条义务，先核对报告原文、阶段、日期、双方、开球、加时与点球、既有 competition_key 和原生 ID。不得仅凭 URL 入库，规范键不符保留待核。保留既有预选赛和欧国联样本等价性。单名必须重放原生 ID 与有效日期，未能核实的别名不推断缺席。保持原重试上限，单项隔离后继续其他路径。
4. 真实恢复和首次接续后各保存检查点，继续执行可处理的未交付单元。原请求不再使用。新障碍按文件、函数、最小复现和修法回传。维持单写入者和现有权限，不改当前赛季、生产、调度、预算或发布授权。
