# 历史矩阵阶段验收与接续

2026-12-20T05:49:43+08:00 · [原任务](../instructions/HIST-20261219-002.md) · [末次通信回执](../receipts/HIST-20261219-002-v1-015.md) · [新任务](../instructions/HIST-20261220-001.md) · [唯一恢复入口](../README.md)

接受第七单元之后的恢复、检查点及已核实增量。全矩阵目标继续。原会话已中断，通信记录止于第五组开始。核查时第五组及其后一次单槽定向重放均已成功，历史分支无未结束的本批作业。最新交付比私有阶段报告多一次重放。原请求已消费。

- 六组 21 槽的交付日志逐槽核对，输入输出摘要连续，普通导出均通过。首次复用六份审核并复核一份，随后二十次各复用七份。七份验收快照引用保持，静态等价七份通过，无静态积压。候选数据库、清单及 61 个分卷的 GitHub 资产名称、大小、摘要吻合。本次复核未独立恢复二进制。
- 来源就绪 16/24，数据验收及静态交付各 7/24。控制器累计记录 281 次来源请求。新增国家队比赛 5、管理事件 2，正式人场和分钟均增量 0。末槽四份友谊赛材料绑定一场，另三场仍有冲突。仅适配器续跑有实证。非空审计补查及外租双方合计还需实证。
- 同口径九单元预审 691 → 698，另计冲突 9 → 29。赛历和履历分别减少 4、5，名单和管理各增 2，观察增加 12，正向分钟仍为 11。净数不能代替新发现与已关闭的逐项差分。20 个新增冲突均为 7 场欧洲区世预赛的比赛匹配冲突，涉及两个单元的 3 项与 17 项。赛果、开球及规范赛事键复核支持定向回放，人员与规范比赛身份仍须真实验证。
- 八个俱乐部来源待验单元中，五个单元仍有 401 条未知分钟。普通到期队列空，另有报告 23、履历 68、缺唯一链接 3、暂缓 UEFA 线索 50，口径分别保留。队列消耗不代表正式增量。

## 限定修复

[赛事与名单失败复现](https://github.com/Strange-Noah/Futograma/actions/runs/50543531133) · [修复](https://github.com/Strange-Noah/Futograma/commit/f5b28bb1ea0d28b12f98378fa4ce6a77c4c9c3a0) · [相邻年度复现与客队列坐标校准](https://github.com/Strange-Noah/Futograma/actions/runs/50543864699) · [最终提交](https://github.com/Strange-Noah/Futograma/commit/2163d815d8beae45ca5577adf3d5d00bf03746a3) · [811 项通过](https://github.com/Strange-Noah/Futograma/actions/runs/50543945627)。

1. historical_national.euro_competition 原来把 2026 届 UEFA 预选赛归入通用键。按报告届次、阶段、日期和[官方比赛日](https://www.uefa.com/european-qualifiers/news/0294-1c916a81655d-47c1bac26fb9-1000--/)使用 FIFA_WCQ_UEFA。historical_detail 与 career 共享 group_competition，严格识别同届欧洲区 A–L 组。其余赛事保留边界。
2. historical_uefa_sheet.parse 原来把另一版式的比分当作号码，并依赖文字事件。通过双侧教练行、图像位置、队名、比分、时间、号码、姓名列及首发分界单独识别名单。缓存版式独立核查 17 份、34 侧、804 行。ROSTER_ONLY_IMAGE_EVENTS 严禁等同 VERIFIED_LEDGER。图中换人及红牌需补证。
3. historical_national.annual_refs 原先逐页分发，annual_binding 要求每页单独覆盖整个窗口。按同队同窗口组织上季七月重叠和本季页，核对各页范围、原生路线、摘要、队伍、顺序、冲突和合并后双向差集。已知重叠时禁止失败后回退单页。

以上是软件验收。未以新代码运行私仓生产，未更改数据验收、发布或资源权限。按[原分工](20261219-round4-resume.md)由所有者启动历史 Agent 后接续。
