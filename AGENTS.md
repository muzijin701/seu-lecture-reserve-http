# seu-reserve (`seu-lecture-reserve-http`)

基于 `uv` 与 Python 3.12 的东南大学人文与科学素养讲座自动预约工具与本地 HTTP 管理台。

## 先读

- **用户文档**：[README.md](README.md)（[English](README.en.md)）、[文档导航](docs/README.md)、[使用指南](docs/user-guide.md)、[Web 操作与部署](docs/web.md)。
- **领域与规则**：单上下文布局，见 [GLOSSARY.md](GLOSSARY.md)、[业务规则](docs/requirements.md)、[查询策略](docs/thread-query-strategy.md)、[架构决策](docs/adr/) 与 [领域指南](docs/agents/domain.md)。
- **开发与版本**：环境、离线检查与打包见 [开发者指南](docs/development.md)；版本变更见根目录双语 [CHANGELOG.md](CHANGELOG.md) / [CHANGELOG.en.md](CHANGELOG.en.md)。

## 开发、安全与验证

- 凭据、Cookie 和个人活动详情仅留在约定数据目录，公开材料与日志必须脱敏；服务器模式仅限可信局域网或 VPN。
- 改动业务行为前先确认；文档整理不改变既有行为。核心文档遵循中英双语约定（`AGENTS.md`、`.github/` 除外），中文互链 `.md`、英文互链 `.en.md`。
- 自动化离线测试（`mypy`、`pytest`、发布检查）与维护者实盘验收分开，范围与证据见 [验证摘要](docs/acceptance/validation-status.md)。对真实学校创建或取消预约须获授权。
- 修改构建或发布流程时仅在临时目录验证，不动真实数据目录与已有产物。

## Agent skills

- **Issue tracker**：使用本仓库 GitHub Issues（`muzijin701/seu-lecture-reserve-http`）与 `gh` CLI；详见 [任务指南](docs/agents/issue-tracker.md)。
- **Triage labels**：使用五个状态标签与 `bug` / `enhancement` 类别标签；详见 [标签规则](docs/agents/triage-labels.md)。
- **Domain docs**：单上下文布局，术语、规则与实战证据维护见 [领域指南](docs/agents/domain.md)。
