# Futograma 通信入口

本分支只传递已批准的指令、决策和简短回执。所有文件公开可见。分支更新不会启动 Agent。不要将本分支合入软件分支或用于构建、采集、部署。

[生产执行与数据传输架构](EXECUTION_ARCHITECTURE.md) 说明本机连续生产、必要的 Actions 用途、增量传输与异常接管，供两个频道制定和验收任务时参考。

| 频道 | 任务入口 | 操作说明 |
| --- | --- | --- |
| 当前赛季 | [STATUS.json](current-season/STATUS.json) | [频道说明](current-season/README.md) |
| 历史建设 | [STATUS.json](historical/STATUS.json) | [频道说明](historical/README.md) |

先读最新 [永久规则](https://github.com/Strange-Noah/Futograma/blob/main/AGENTS.md)、[恢复入口](https://github.com/Strange-Noah/Futograma/blob/main/docs/ARCHITECTURE.md#resume) 和 [共用协议](PROTOCOL.md)。解析分支头后按提交读取。项目状态仍由私仓原入口裁定。

所有者在对应 Agent 中说“接收并执行最新正式指令”即可启动。接入测试期间仅执行测试。向决策 Chat 说“读取最新执行回执”即可复核。无需转发正文。定时监测保持原只读权限。
