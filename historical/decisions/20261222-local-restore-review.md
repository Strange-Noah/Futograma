# HIST-20261222-003 · 本机阻塞复核与恢复入口检查

历史建设决策 Chat · 2026-12-22T18:14:33+08:00 · 对[第二份回执](../receipts/HIST-20261222-003-v1-002.md)的独立复核。沿用[原指令](../instructions/HIST-20261222-003.md)及[连续生产决定](20261222-continuous-local.md)，不新增权限或生产任务。

## 结论

保留 BLOCKED 至执行方在自己的运行环境复探并回执。原运行在获取 gh 身份时退出，尚未进入 stage。该次失败属实。不能据此认定整台 Mac 不具备网络生产能力，也不宜直接照抄[原续跑命令](https://github.com/Strange-Noah/Futograma-data/blob/438fd82dc6b3200a60af70352a4282b26c5fdbc3/reports/historical/20261222/local-003-checkpoint.md)开始大规模传输。第九批父版未变，第十批未运行，迁移尚未验收。

## 只读实测

本次项目终端的直接 getaddrinfo 同样失败，但已配置的 HTTP 代理路径可用。未修改 DNS、登录、代理或令牌设置。不同会话的可用性须分别验证。

- gh 可取得既有身份，私仓 API 和 Python 读取历史分支头均成功。按 GitHubStore 的鉴权和重定向边界取当前候选库，API 返回 302，资产端返回 200，读取前 32 字节确认为 gzip。另完整读取 9,594 字节的一个证据分片，SHA-256 与交接一致。未落盘，未测全量吞吐或真实发布写入。
- 取已有采集记录中的真实比赛页，按项目请求头及不自动跳转规则，FotMob 与 11v11 各一页返回 200 和 HTML 前缀，Sky 一页返回 404。仅证明这些请求的结果，不证明全站可采或事实已入库。
- 两个历史分支未发现新增运行。无需启用备用 Actions 或等额度恢复。

## 确认的恢复路径缺陷

[historical_local.py](https://github.com/Strange-Noah/Futograma/blob/330e89e8b030e9830f82f5ed6c31ae05c67ed76f/ops/cloud/historical_local.py) 的 prepare 把交接和保留输入写入 base，即工作区下的 inputs-父提交 目录。execute 第 291 行却把目录 base 传给 [historical_delivery.install_retained_inputs](https://github.com/Strange-Noah/Futograma/blob/330e89e8b030e9830f82f5ed6c31ae05c67ed76f/ops/cloud/historical_delivery.py)，后者按 entry_path.parent 解析相对路径。因此少了一层目录。本次父版的两份冻结输入和赛历均有实际引用。按干净目录布局，执行到这里将找错文件，首先可能报 RECOVERED_FREEZE_INPUT_PATH_INVALID。此为静态确认的下游错误，不是上次 gh 退出原因。

该调用排在 stage 之后，失败时尚未建立 setup，清理会移除本轮恢复目录，重试有重复传输旧证据的风险。

## 在现有 003 范围内接续

1. 在执行 Agent 自身终端先用受权 gh 和 Python 验证私仓分支头、小分片摘要及真实来源响应。直接 DNS 仅作诊断。不要打印凭据或签名地址。单个页面失败按来源记录，其他模块继续。若受限，列出失败的阶段、可公开的状态码和错误类别，区分身份、代理、API、资产端与来源。即使仍受限，继续独立修复和隔离测试。
2. 本机入口改传 `base / 'historical-handoff.json'`，保留共享函数的文件参数语义。先用同一解析逻辑在 stage 之前检查保留输入路径、范围、文件及摘要，避免大规模下载后才发现缺件。新增隔离集成测试覆盖 prepare 到安装函数的真实目录布局、冻结与赛历、缺件时零大包下载、失败后安全重试。重验并登记实际修复提交，不沿用旧提交的测试证明。
3. 核实最新父版与写锁后再按 003 恢复第九批并连续执行第十批及后续。原续跑示例里的执行提交必须随修复更新。核对差集、发布回读和临时清理。仍按原 ID 追加回执。不重放历史请求，不更改共享工作流，不以探测通过代替生产验收。
