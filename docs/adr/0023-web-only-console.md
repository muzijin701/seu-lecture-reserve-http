---
status: accepted
---

# 收敛为纯 Web 管理台入口（移除预约 CLI 模式）

[English](0023-web-only-console.en.md) · [文档导航](../README.md) · [术语表](../../GLOSSARY.md) · [配置与排错](../user-guide.md) · [Web 与部署](../web.md)

多账号 HTTP 管理台已成为实际唯一常用入口；此前保留的预约命令行入口 `seu-reserve`（`seu_reserve/cli.py`）及其 `--account`、`--check`、`--status`、`--test-mail`、`--new-task` 模式，以及 `.env` 中 14 个早期单账号配置键，既与管理台的运行模型和排错界面长期重复，又在执行引擎 `app.run()` 内留下多处只读测试与兼容分支。经用户确认，项目收敛为纯 Web 管理台入口。

## 决策

- **移除 `seu-reserve` CLI 与 `seu_reserve/cli.py`**：
  - 删除 `pyproject.toml` 中的 `seu-reserve` 脚本入口及整个 `seu_reserve/cli.py` 模块，保留 `seu-reserve-web`（支持 `--config` 与 `--hash-password`）作为唯一命令入口，保证既有 Linux `systemd` 服务与管理员密码哈希生成习惯不变。
  - 将共享 `.env` 解析函数 `configuration_from()` 与数据根解析函数 `data_root_from()` 迁入 `seu_reserve/web.py`，并直接返回共享环境字典；将 OCR 加载函数 `load_recognizer()` 提升至 `seu_reserve/app.py` 顶层供 `manager.py` 与引擎复用。
- **清理 `app.run()` 中的 CLI 专用分支**：
  - 删除 `check_only` 与 `new_task` 参数及相关分支；状态查看、测试邮件与只读观测统一由管理台页面与工作进程承担。
  - 保留底层文件锁保护（`manager.lock`、`task.lock` 与 `state_in_use` / `external_running` 检测），防止多进程并发写入同一数据目录或账号状态；将前端界面与日志注释中的“CLI 正在运行”改为通用的“其他进程占用中”表述。
- **收紧 `.env` 允许键白名单并删除 `SEU_STATE_DIR` 回退**：
  - `.env` 允许键严格收敛为原 `.env.example` 中的 10 个管理台与公共配置键：`SEU_WEB_ADMINS`、`SEU_WEB_HOST`、`SEU_WEB_PORT`、`SEU_DATA_DIR`、`SMTP_HOST`、`SMTP_PORT`、`SMTP_USERNAME`、`SMTP_PASSWORD`、`MAIL_FROM`、`SEU_VPN_IP`。
  - 移除 14 个旧单账号与调度环境变量（`SEU_CARD_NUMBER`、`SEU_USERNAME`、`SEU_PASSWORD`、`SEU_PREFERRED_LECTURES`、`SEU_REQUIRED_CATEGORIES`、`SEU_PREFERRED_CAMPUS`、`SEU_ENABLE_ONLINE`、`SEU_ENABLE_OFFLINE`、`SEU_STATE_DIR`、`SEU_MAIL_SUCCESS`、`MAIL_TO`、`SEU_CAPTCHA_PREFETCH`、`SEU_PREWARM`、`SEU_TRUST_DEVICE`），未在白名单内的配置键一律按 `unknown_configuration_key` 拒绝；`data_root_from()` 默认使用 `SEU_DATA_DIR`（未设置时为 `state`），不再回退 `SEU_STATE_DIR`。
- **统一术语并保留文档职责分工**：
  - 在 [术语表](../../GLOSSARY.md) 中删除过渡术语“纳管学校账号”，统一称“学校账号”。
  - 保留 [使用指南](../user-guide.md) 与 [Web 与部署](../web.md) 的两篇文档分工，只清理其中残留的预约 CLI 用法与旧变量说明，避免一次性重排带来断链。

## 备选与舍弃

- **继续保留 `--check` 与 `--status` 作为只读排错工具**：虽可在不启动 Web 时在终端跑一次只读检查，但实际排错已有管理台「运行记录」「活动」「我的活动」「接口响应」及 `task.json` / `diagnostics.jsonl` / `runner.log`，继续保留会让 `app.run()` 维护两套生命周期路径，且容易与正在运行的工作进程发生体验割裂。
- **把 `--hash-password` 一并移除**：`systemd` 部署仍常见在 `.env` 中写入密码哈希的诉求，保留在 `seu-reserve-web --hash-password` 成本极低，不引入额外预约逻辑。

## 验证边界

- 离线检查覆盖：`mypy` 静态类型检查覆盖收敛后的 12 个模块；测试集校验 10 键配置白名单与旧单账号键拒绝、Web 管理进程启动与 `load_recognizer` 调用、隐私不外泄及并发锁释放回归（原 `test_cli.py` 中仍有效的配置与时区测试已迁入 `tests/test_web.py`）。
- 历史上针对已删除 CLI 命令的旧开抢验收描述仍保留在历史记录中，仅反映当时版本。
- **后续演进**：`.env` 与 `seu-reserve-web` 入口已由 [ADR-0024](0024-portable-config-and-dual-mode-console.md) 进一步演进为 `config.json`、便携优先数据目录、双运行模式及唯一命令 `seu-reserve`。
