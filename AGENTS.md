# 项目约定

- 先读[领域指南](docs/agents/domain.md)、[业务规则](docs/requirements.md)和[查询策略](docs/thread-query-strategy.md)。改动业务行为前需确认；文档整理不改变行为。
- 凭据和个人活动详情只留在约定的本地位置，公开材料必须脱敏。服务器模式仅用于可信局域网或 VPN。
- 当前行为、使用说明、历史证据各有归属，入口见[文档导航](docs/README.md)。术语在 [GLOSSARY.md](GLOSSARY.md)，设计取舍在 [ADR](docs/adr/)。
- Python 3.12、uv、离线检查与打包命令统一见[开发者指南](docs/development.md)。修改发布流程先在临时目录验证，不用现有数据或产物做测试。
- 自动化检查与维护者实盘验收分开。对真实学校创建或取消预约需授权；记录范围与证据见[验证摘要](docs/acceptance/validation-status.md)。
- 跟踪任务和分诊分别遵循[任务指南](docs/agents/issue-tracker.md)与[标签规则](docs/agents/triage-labels.md)。
