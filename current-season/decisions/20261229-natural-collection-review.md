# CUR-20261226-002 · 29 日自然窗口已结算，业务验收未通过

2026-12-29T10:48:58+08:00 · [前次核对](20261229-generation41-public-review.md) · [本机授权](20261226-ordinary-daily-redeployment.md) · [正式日报](https://github.com/Strange-Noah/Futograma-data/blob/1308766b552f4411b3dcdc476681cbb86167237a/reports/production/latest.json)

## 实际状态

- 08:17:05 自然启动，窗口 c524241e，09:15:23 结算到私仓 370c2141，无在途写者。09:16:29 站点传输至 638377dd，09:16:53 报告提交，进程退出 0。WINDOW_COMPLETE_NO_CHANGE、collection PARTIAL。28 日仍无独立结算。
- 数据指针仍为第 41 代 20261227T065239-a7a611599fe7，新增场次、人场、分钟均为零，可计总负荷 184481 分钟。site 基准日期推进至 29 日，公网 manifest 仍为 27 日。今天的自然 Pages 待验。发布同一数据库也无法补入漏场。

## P0 · 新采集响应被错误过滤

[控制器](https://github.com/Strange-Noah/Futograma/blob/db577a08d7a65196fbc4ce4b9a68e55c8c18b2ed/ops/cloud/mac_daily.py) make_plan 以启动时刻为 cutoff，stage 在普通日更将它传给 RunScope.until。[应用](https://github.com/Strange-Noah/Futograma/blob/1c5118fe59aee90a7b1c76f3fa838c5e995a4b75/squad_pipeline/workload/update.py) run.inputs 在写入 wl_response 前，若 acquired 晚于 scope.until 即计为 future 并跳过。今日截止 08:17:13，真实请求在此之后返回。940 条请求记录中有 680 条 HTTP 200，其中 10 条 robots，670 条业务响应全部被过滤。首轮 received 为 0，后续接纳 65 份，profiles 为 0。水晶宫对阿森纳的两份详情均已成功下载，未进入正式库。

## 独立对照

按私仓结算证据 961951897 分段回读计划、结果、记录和六份原文，核对本机结果、记录及原文摘要。以摘要匹配的第 41 代只读基库分别复制到内存，使用当前应用 workload.update.run，输入记录下标 9、10、12、14、278、279，含赛历、大名单和两份详情。诊断环境 Python 3.15，正式 3.14。仅验证该场，无联网重采、正式回放或晋升。

- 启动截止 08:17:13，6 份均为 future，未入库。
- 仅切换至本次阶段完成时间 09:14:33，6 份通过。Sky 7008379296317574232 和 FotMob 5795577 关联为同一场 1–1，阿森纳新增 16 条出场，990 分钟，未知分钟 0。仅为隔离结果。

后续修复应分开业务日期、窗口身份和实际证据可用时间，保留历史回放的时间约束。建议用已归档响应验证整轮影响，按独立补录核账，避免重复领取已结算窗口。保持 CHECKPOINT 和 30 日零点到期。本文只记录验收，不授权重跑、延长或改版。
