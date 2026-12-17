# 受控生产晋升方案 v2（开发方向已批，生产安装暂缓）

本分支包含离线审批校验、非生产接线、只读快照演练、普通增量对照及公开站点读回。没有安装生产监听器或生产签名者。当前保留既有生产路径。下述生产接线均为条件式设计。

## 决策摘要

- 最低维护方案复用两仓、已有 Actions、原发布程序和少量签名数据。单次 Work 确认要成为可执行授权，必须由独立于提交者的渠道向受保护验证器证明批准人、申请摘要、时限和唯一编号。当前没有可用的这类 Work 证明。Git 提交者、工作流 actor、提交说明、普通 CI、应用自填的批准字段均不得充当此证明。
- 保留 OpenSSH 接口以备已有签名渠道可用时接入。当前未接通独立签名者。每次至少一次外部审核及签名，现有连接器不能代替。GitHub 原生环境审批需要独立审核身份、禁止自审和可用的部署保护。对私仓的适用性受套餐限制。另建服务或把签名私钥放入发布工作流不在范围内。
- 保护能力和审批能力须同时满足。仅获得外部签名仍无法阻止有等价写权限的其他工作流。现阶段仅使用只读演练与候选，正式写入入口保持关闭。私有权限证据留在专用交接记录。
- [官方规则集说明](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets) · [部署审核限制](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/review-deployments) · [并发队列](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)。

## 共享写锁与生效记录

所有正式写入入口必须一起采用同一并发组及以下配置。仅关闭运行中取消仍会替换旧的等待项。不得混用默认单等待项模式。安装前清空在途旧配置，保留每日与 Pages 原有 cron。以下片段仅作审阅。

```yaml
concurrency:
  group: futograma-data-authority-and-recovery
  cancel-in-progress: false
  queue: max
```

按实际进入等待的顺序处理，最多 100 项等待。禁止批量提交。队列接近容量、状态不可见或存在其他发布时拒绝新申请。只读预检不占正式写锁。进入锁后重新读全部前置条件及受保护的已认领摘要集合 consumed。通过 plan 后以条件写入抢占唯一摘要，确认读回才允许第一步写入，未知状态转人工核对。审批过期或已认领的请求禁止重跑。一次发布只占一次锁。独立 Pages 继续使用自己的并发组。排队测试在不同于生产的临时并发组中完成。

生效记录为规范 JSON，含 request、signature 和 activated。读者从固定生效分支取记录，从真实正式提交读取指针和父级，调用 read_active。采集校验生效祖先和软件，Pages 另传 manifest 和 browser 原文，两个读者均不执行申请内的代码。部分失败时维持旧站，停止不匹配的写入。

## 非生产边界

- [只读演练](../ops/cloud/release_rehearsal.py) 在独立 runner 核验确切软件、CI、正式与验收资产、候选网站及读回。按需使用留存响应驱动正常增量，跳过真实名单与国家队网络刷新，禁止提供配对重验参数。
- [回归](../tests/cloud/test_controlled_release.py) 用合成数据库、一次性测试签名与 LocalStore 运行 release_ops 晋升、陈旧写入拒绝和 previous 回滚。真实远端原子切换、撤销渠道和正式签名仍需安装前验证。
- [公开读回](../ops/cloud/public_readback.py) 仅 GET 固定公开资源，检查 manifest、browser、六队数据引用和前端文件。应独立对照私仓指针，页面交互需另行验收。

## 当前路径及缺口

- 公开仓 push 仅跑回归。私仓正式发布只接收 workflow_dispatch，既有采集与 Pages 另有自然调度。连接器可读写 Git 对象、带预期旧值快进、读 Actions 及日志，缺少创建 dispatch 和写 Variables 的操作。重跑旧作业无法传入新父版、新候选与独立审批。保留现有入口直到新架构获批并通过演练。
- 既有 Pages 首次 checkout 和 health 都使用仓库变量或事件 SHA。两处须同时改成同一已验证输出。保留 Pages 启用开关、只读数据密钥及独立环境。
- 当前主分支响应未显示保护，私仓保护细节无法核实。不能把有权推代码等同于有权更改发布验证器。若现有设置或套餐无法满足以下隔离，保持停用，不升级套餐或扩大凭据。

## 安装前提与信任边界

1. 先在两仓核实写入者、默认分支、Actions 能执行的来源、工作流目录、受保护引用及部署环境。仓库外的所有者审核控制必须能阻止普通写入者改写正式工作流、信任锚、生产引用或通过另一工作流取得等价写入能力。禁止强推、删除、绕过及未审查的接收器更新。仅允许经过审核的写入者前移控制分支。生产指针、生效记录和传输只允许既有受信写入路径。仅有路径过滤、CODEOWNERS 文件或作业内的条件判断均不够。无法证明该边界则不启用。
2. 独立指定审批人，在受保护的接收器固定校验工具的不可变 SHA、OpenSSH allowed_signers 文件摘要与公开验证材料。仅允许独立 release-owner 身份和 futograma-release-v1 命名空间。签名私钥始终由审批方保管，工作流、连接器、申请提交者均无签名能力。使用现有合规签名途径。若没有，保持待批。此方案不把会话中的批准自动转换为密码学签名。
3. 控制分支预置审定的最小接收器及固定动作 SHA。验证器从独立可信提交加载，绝不运行申请树里的程序。审查旧 dispatch 入口，使其关闭或同样强制验签，消除旁路。撤销或换钥单独审批，先冻结入口，审阅现行版本和恢复记录后重新绑定。保留旧公开材料供审计。
4. 仅复用现有短时托管作业。预检 contents:read、actions:read。仅预检通过后，写入阶段使用现有 contents:write、actions:read 上限，禁止新增令牌、跨仓写权及 secrets。沿用现有覆盖范围、时限及预算。任何授权条件不足即停。

## 一次申请

在私仓独立 release-control 上仅允许一次单父快进同时变更 release/request.json、release/request.sig。申请须先在私有范围向审批人展示完整字段与验收报告。以下结构由 [校验模块](../ops/cloud/controlled_release.py) 的 parse 和 canonical 定义。

| 字段 | 约束 |
| --- | --- |
| schema、repo、ref、before | 命名空间、精确数据仓、控制引用、旧控制提交 |
| issued、expires、operation | UTC 整秒，最长一小时。promote、rollback、site 三选一 |
| production、base_sqlite、site_before、active_before | 正式 HEAD、在用 SQLite SHA-256、传输和生效分支的旧 HEAD |
| source、source_head、sqlite | 晋升只接受已审查的 acceptance/ 单级引用。回滚只取正式 previous。site 只取正式 current |
| software、tree、ci、pages_code | 完整软件提交、树、精确成功 CI ID、同一 Pages 软件提交 |

固定排序的紧凑 ASCII JSON 加单个 LF。审批人签署完整字节，拒绝重复键、未知字段、短 SHA 和不同命名空间。用申请 SHA-256 与控制提交定位审计记录。签名授权绑定旧控制 HEAD，不能在后续提交移植。使用连接器在检查父版后一次提交签名和正文。申请中没有脚本、工作流文本、密钥、站点地址或命令行片段。

## 接收及切换顺序

1. 唯一新触发条件为私仓 release-control 的 push，限定上述路径。只读阶段核实事件仓库、分支、首次尝试、非创建、非删除、非强推、实际 HEAD 及唯一父级。read_control_objects 从独立获取的 Git 对象读取完整前后树，验证两份普通文件的字节，拒绝夹带变更、符号链接或额外提交。验签后才使用规范字段。拒绝历史库，审批时核对来源为当季验收分支及资产。
2. 先检查计划采集、正在排队的写入及 Pages 部署，避开冲突窗口。只在通过预检后加入现有 futograma-data-authority-and-recovery 互斥组，cancel-in-progress 保持 false。禁止并发排多笔申请或替换已排队的自然作业。进入锁后重新取证，任何漂移都终止，签发新的申请。写入前再检查时限、授权撤销、父版及所有相关引用。已用申请留在受保护的只追加回执中，拒绝重复运行或自动重试。
3. 用固定可信工具读取源库、正式库、激活分支 release-active 和 site。比对 previous 与正式 current 整体元数据、代次、精确来源 HEAD 及目标 SQLite。重新读取软件提交及树、完整 CI 历史，核对受信 CI 定义与 Python 3.14。plan 调用现有 require_ci，拒绝不完整、失败、过期不可见或运行中的证明。push 事件不得冒充 main 的定时或手动事件，禁止套用旧 REVIEWED_SOFTWARE。对已签版本的干净 checkout 再跑 phase3_ci_gate 的实时路径。
4. 仅成功后由可信适配器在内存内设置现有 release_ops 所需的操作常量与确切代码 SHA，执行 plan 的固定参数向量。常量仅表达意图。复用已有源和回滚快照还原、SQLite 完整性与外键、压缩资产回下载、单父非强制提交、previous 保留及发布后回读。verify_transition 再核对父级、代次、恢复指针与散列。回滚要求恢复软件也通过精确 CI 和工具兼容性门禁。不得合并候选或修改 SQLite。site 操作没有发布命令，禁止改变正式指针。
5. 在同一写锁内单独运行现有 production_entry 的 site 模式，在发布传输前重新校验正式版本、site 父提交和软件 SHA，使用非强制更新并回读。保留当前名册时区、六队普通导出。按实际修改 current.json 的提交调用 build_pages 门禁。校验通过才从预期 active_before 单父快进私仓 release-active，内容只含原签名、规范申请和实际已发布指针提交。写后回读。申请与生效配置均不写入数据 main。日常采集读取该受保护记录，验证签名、真实生产祖先、已批准软件及当前指针匹配后再 checkout，采集与报告固定值同步切换。切换期间无法匹配时停止写入并出具回执。
6. Pages 继续独立按北京时间 16:30、17:30、18:30 调度，采集保持 16:00。Pages 预检用原私仓只读通路取得生效记录、正式历史及传输，固定的可信引导程序从正式 Git 历史构造 activation，核验签名、祖先、当前版本和 browser 哈希，pages_pin 输出唯一 SHA。仅将此值传给发布与 health 的 checkout，不回退到变量或最新主线。继续执行 build_pages、制品可见性检查、部署及 verify_pages。部署前再次核对各引用，部署后按公开 manifest、browser 字节和六队页面验收。配置固定软件，允许同软件后续自然采集产生新数据。批准时限用于准入，长期读取只认已完成且未撤销的受保护生效记录。
7. 发布、传输、部署分别出具回执。写锁只在数据与传输操作期间持有，不等待 Pages。每日监测继续独立只读，手动及不可归属运行不计自然成功。

## 失败与恢复

- 指针未变时保留旧组合和失败记录。指针动作结果不明时先重读 current、previous、资产、传输和激活记录，禁止盲目重发。
- 已发布而传输或激活中断时，保留有效数据库，旧站继续服务。用新签名 site 申请仅修复传输与激活。已激活但部署失败时独立恢复 Pages，禁止重跑采集。
- 需撤回数据时，先核对之后是否已有新增事实。只有明确获批且恢复目标仍为正式 previous 时，使用新签名 rollback 走同一验证流程，生成新提交并保留失败快照。否则从最新正式库构建纠正候选。禁止重置引用。软件、传输和网站按恢复版本重新对齐。
- 回执在独立私有报告范围记录签名摘要、控制提交、各阶段前后引用、CI、操作 ID、资产校验及错误步骤。正式接线前另审接收器、锁内适配器、激活读写与撤销流程。先做隔离演练，包括冲突及断点恢复，再决定安装。

[非生产测试](../tests/cloud/test_controlled_release.py) 只使用合成快照、临时签名与临时 Git 仓。生产端写入、权限隔离与部署均未通过本原型执行。
