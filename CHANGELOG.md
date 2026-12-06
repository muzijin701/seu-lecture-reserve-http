# 更新日志

[English](CHANGELOG.en.md)

## [Unreleased]

- 补齐用户文档与核心文档的中英双语版本，将 `docs/usage*.md` 统一重命名为 `docs/user-guide*.md`，并清理未脱敏本地截图。
- 加固 `install.sh` 与 `install.ps1`，校验符号链接与目录冲突，并对安装回滚失败显式报错。
- 新增跨平台 `.gitattributes`、带脱敏提醒的缺陷报告模板与跨平台 `ci.yml` 工作流，在 `pyproject.toml` 中补充 `license = "MIT"`。
- 升级 `release.yml`：从双语 `CHANGELOG` 自动提取对应版本生成先中后英的发布说明，并统一 Release 标题为 `seu-reserve v<版本>`。

## [v0.1.1] (2026-12-03)

### 破坏性变更

- 程序旁存在 `data/` 时严格锁定便携模式；若该路径为符号链接、Windows 目录连接、非目录或不可写，启动将返回 `invalid_data_directory` 并退出，不再静默回退到 `~/.seu-reserve`。升级前请停止程序并备份整个数据目录，确保便携版 `data/` 为普通可写目录；如需改用安装模式，请先移走 `data/`。

### 修复与改进

- 保持 Windows 控制台输出重定向时的 UTF-8 编码，修复启动日志在非 UTF-8 代码页下的输出异常。
- 本地构建先在同级暂存目录完成打包与校验后再替换 `dist/`，并拒绝覆盖非空便携 `data/` 目录。
- 新增 `scripts/check_release.py` 验证独立发布包的便携启动、安装、覆盖升级与多平台 SHA-256 汇总，并在发布流程中加入标签/提交校验与构建来源证明。
- 优化管理台界面与文档，补充脱敏后的界面截图，并移除仓库内冗余的 Scoop/Homebrew 模板文件。

## [v0.1.0] (2026-12-02)

- 首次发布 `seu-reserve` 独立版本，提供本机模式与服务器模式双模式 Web 管理台，支持多账号并发管理、自动筛选讲座、避开时间冲突与开抢预热提交。
- 统一全局配置为数据目录下的 `config.json`（取代旧版 `.env` 与 `state/` 目录），支持便捷的便携模式（`data/`）与安装模式（`~/.seu-reserve`）。
- 提供 Windows x86-64、macOS Apple 芯片与 Linux x86-64 独立发布包、一键安装脚本与 Scoop/Homebrew 安装方式。
- 修复跨平台静态资源 JS MIME 类型识别与测试可移植性问题。
