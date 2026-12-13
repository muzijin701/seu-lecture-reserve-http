# 更新日志

[English](CHANGELOG.en.md)

## [0.2.0] - 2026-12-13

### 破坏性变更

- **取消便携模式（`data/`）并统一数据目录为 `~/.seu-reserve/`**：免安装版、脚本安装版、Scoop/Homebrew 安装版和源码运行默认均使用 `~/.seu-reserve/`。发布包不再预置 `data/`，手动在程序旁创建 `data/` 也不会改变数据位置；如需多开或隔离数据，请改用 `--data-dir <路径>`。
  - **旧版便携数据手动迁移步骤**：原本已使用 `~/.seu-reserve/` 的用户无需搬动目录。若旧版数据保存在程序旁的 `data/`（含 `config.json`、`accounts.sqlite3`、`accounts/`），请先停止旧版程序并备份整个旧 `data/`（如 `~/.seu-reserve/` 已有数据请分别备份），再将需要保留的文件复制到 `~/.seu-reserve/`，启动新版确认账号与运行记录正常后再决定是否删除旧程序文件夹。新版不会自动扫描、搬移或删除旧 `data/`。
- **`config.json` 配置格式升级至 `version: 2`**：`version` 字段作为独立整数配置格式版本，与软件发布版本号解耦。首次正常启动时，合法的旧版 `version: 1` 会自动在内存中转换并原地原子替换为 `version: 2`（不生成备份文件）；`version: 2` 正常读取不重写；更高未知版本（`> 2`）将拒绝覆盖并提示使用更新版本软件。
- **构建脚本原子替换整个 `dist/`**：本地重新执行 `scripts/build_release.py` 会先在暂存目录构建校验再原子替换整个 `dist/`，不再保留旧 `dist/` 中的便携数据；如曾在 `dist/` 内保存数据，请先备份到 `dist/` 之外。

### 新增与改进

- **CLI 选项与只读查询**：新增 `--data-dir <路径>`（相对路径基于当前工作目录，拒绝符号链接与 Windows 重解析点，失败不回退）、`--paths`（输出程序目录、数据目录、配置文件与日志路径，首次运行前或配置损坏时同样可用）与 `-v` 简写；`--help`/`-h`、`--version`/`-v`、`--paths` 均不创建目录/文件、不获取实例锁、不升级配置也不修改权限。
- **新增 Linux ARM64 发布包**：发布矩阵新增 `linux-arm64.tar.gz`，与 `windows-x86_64.zip`、`macos-arm64.tar.gz`、`linux-x86_64.tar.gz` 一并校验并附带构建来源证明。
- **权限加固与安全修复**：修复 `open_nofollow` 文件创建权限从 `0o666` 收紧至 `0o600`；macOS/Linux 按 `0o700`/`0o600` 创建并在正常启动时收紧数据目录与敏感文件（不跟随符号链接）；Windows 通过 `--data-dir` 指向用户主目录之外时在启动时提示自查目录权限。
- **运行期 1 MiB 日志轮换**：`diagnostics.jsonl`（由 2 MiB 调整为 1 MiB）与 `runner.log` 统一在运行期间达到 1 MiB 时原子轮换为单份 `.prev` 备份，并拒绝符号链接与 Windows 重解析点；`task.json` 中的已确认预约记录保持不变。
- **安装脚本、工作流与文档对齐**：`install.ps1` 统一为 LF 换行，并在 Windows ARM64 原生包缺失且系统支持 x64 模拟时提示并回退到 `windows-x86_64.zip`；`install.ps1` 与 `install.sh` 均移除旧 `data/` 删除步骤并在安装完成后打印程序目录、数据目录与运行示例；CI 与 Release 工作流固定 runner 版本与第三方 Action 完整提交 SHA，并在 Release `guard` 阶段前置校验 `__version__` 一致性与双语 `CHANGELOG` 提取。
- **其他整理**：补齐用户文档与核心文档的中英双语版本，将 `docs/usage*.md` 统一重命名为 `docs/user-guide*.md`，清理未脱敏本地截图，补充 `.gitattributes`、带脱敏提醒的缺陷报告模板与 `pyproject.toml` 中的 `license = "MIT"`。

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
