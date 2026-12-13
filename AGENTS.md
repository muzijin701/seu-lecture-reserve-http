# seu-reserve (`seu-lecture-reserve-http`)

基于 `uv` 与 Python 3.12 的东南大学人文与科学素养讲座自动预约工具与本地 HTTP 管理台。

## 先读

- **用户文档**：[README.md](README.md)（[English](README.en.md)）、[文档导航](docs/README.md)、[使用指南](docs/user-guide.md)、[Web 操作与部署](docs/web.md)。
- **领域与规则**：单上下文布局，见 [GLOSSARY.md](GLOSSARY.md)、[业务规则](docs/requirements.md)、[查询策略](docs/thread-query-strategy.md)、[架构决策](docs/adr/) 与 [领域指南](docs/agents/domain.md)。
- **开发与版本**：环境、离线检查与打包见 [开发者指南](docs/development.md)；版本变更见根目录双语 [CHANGELOG.md](CHANGELOG.md) / [CHANGELOG.en.md](CHANGELOG.en.md)。

## 运行、数据与发布约定

- **单一数据目录**：所有运行方式默认统一使用 `~/.seu-reserve/`，不再支持程序旁 `data/` 便携模式；仅通过 `--data-dir <路径>` 为单次运行覆盖（相对路径锚定当前工作目录，拒绝符号链接与 Windows 重解析点，校验失败直接退出且不回退）。
- **只读查询**：`--help`/`-h`、`--version`/`-v`、`--paths`（可配 `--data-dir`）直接输出到终端后退出，不创建目录/配置/数据库/日志/探测文件，不获取实例锁，不触发配置升级或权限修改。
- **配置与版本**：软件版本号单一事实源为 `pyproject.toml` 与 `seu_reserve/__init__.py` 的 `__version__`（发布前门禁核对一致）。`config.json` 使用独立整数配置格式版本（当前 `version: 2`）；正常启动自动将合法 `version: 1` 原地原子升级为 `2`（无备份文件），`version: 2` 不重写，`> 2` 拒绝覆盖并停止启动。
- **权限与日志**：macOS/Linux 按 `0o700`/`0o600` 创建并在正常启动时收紧应用自有敏感目录和文件（不跟随链接）；Windows 当 `--data-dir` 位于用户主目录之外时给出权限自查提醒。`runner.log` 与 `diagnostics.jsonl` 统一在运行期间按 1 MiB 原子轮换为单份 `.prev`；`confirmed_reservations` 始终保留。
- **打包与发布**：发布包不含 `data/`，覆盖 Windows `x86_64`、macOS `arm64`、Linux `x86_64` / `arm64`。`build_release.py` 先在暂存目录构建校验再原子替换整个 `dist/`，不再保留旧 `dist/` 内数据。Workflow 全部固定 runner 版本与第三方 Action 完整 40 位提交 SHA。

## 开发、安全与验证

- 凭据、Cookie 和个人活动详情仅留在约定数据目录，公开材料与日志必须脱敏；服务器模式仅限可信局域网或 VPN。
- 改动业务行为前先确认；文档整理不改变既有行为。核心文档遵循中英双语约定（`AGENTS.md`、`.github/` 除外），中文互链 `.md`、英文互链 `.en.md`。
- 自动化离线测试（`mypy`、`pytest`、发布检查）与维护者实盘验收分开，范围与证据见 [验证摘要](docs/acceptance/validation-status.md)。对真实学校创建或取消预约须获授权。
- 修改构建或发布流程时仅在临时目录验证，不动真实数据目录与已有产物。

## Agent skills

- **Issue tracker**：使用本仓库 GitHub Issues（`muzijin701/seu-lecture-reserve-http`）与 `gh` CLI；详见 [任务指南](docs/agents/issue-tracker.md)。
- **Triage labels**：使用五个状态标签与 `bug` / `enhancement` 类别标签；详见 [标签规则](docs/agents/triage-labels.md)。
- **Domain docs**：单上下文布局，术语、规则与实战证据维护见 [领域指南](docs/agents/domain.md)。
