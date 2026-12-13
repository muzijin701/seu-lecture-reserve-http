---
status: accepted
---

# 统一单一用户数据目录、配置自动升级、权限加固与 Linux ARM64 发布

[English](0027-single-user-data-directory-and-release-alignment.en.md) · [文档导航](../README.md) · [术语表](../../GLOSSARY.md) · [数据目录选址](../web.md#数据目录选址)

本决策替代 [ADR-0024](0024-portable-config-and-dual-mode-console.md) 与 [ADR-0025](0025-strict-portable-lock-and-guarded-release.md) 中的便携目录选址和构建保护规则，并修订 [ADR-0022](0022-streamlined-logging-and-diagnostics.md) 的日志轮换阈值与时机。

此前免安装压缩包预置空 `data/`，导致用户从解压运行切换到 Scoop、Homebrew 或脚本安装后读取到不同数据目录，且各工具的 CLI 选项、权限模型与日志轮换阈值不一致。

## 决策

- **取消便携模式，默认统一使用 `~/.seu-reserve/`**：免安装版、脚本安装版、Scoop/Homebrew 安装版和源码运行默认均使用 `~/.seu-reserve/`。发布包不再预置 `data/`，程序不再探测程序旁 `data/` 或 `pyproject.toml`/`site-packages`，并移除 `DataSource` 双轨状态。旧版便携 `data/` 由用户按文档手动备份并迁移，程序不自动扫描或搬移。
- **显式 `--data-dir` 与只读查询**：仅通过 `--data-dir <路径>` 为单次运行覆盖数据目录（不提供同类环境变量），相对路径以启动命令时的工作目录为准；拒绝符号链接与 Windows 重解析点，校验失败直接退出而不回退到默认目录。支持 `--help`/`-h`、`--version`/`-v`（从 `seu_reserve.__version__` 单一事实源读取）和 `--paths`；只读查询直接输出到终端后退出，不创建目录/配置/数据库/日志/探测文件，不获取实例锁，不升级配置也不修改权限。
- **`config.json` 配置格式版本 `2` 与原地原子升级**：`version` 为独立整数配置格式版本。缺失时生成 `version: 2`；正常启动遇到合法 `version: 1` 时在内存中校验并转换为 `version: 2`，校验通过后原地原子替换（不生成备份文件）；`version: 2` 正常读取不重写；未知更高版本（`> 2`）拒绝覆盖并提示使用更新版本软件；读取或校验失败保留原文件并输出文件路径、行列或键名与恢复指引。
- **操作系统账号隔离与 `0o700`/`0o600` 权限**：修复 `open_nofollow` 默认权限为 `0o600`。macOS/Linux 按 `0o700` 创建数据目录及账号子目录，按 `0o600` 写入配置、账号库、登录态、锁和日志，并在正常启动时收紧已有应用敏感文件的过宽权限（不跟随链接）。Windows 默认依赖用户主目录隔离；`--data-dir` 指向用户主目录之外时在正常启动时给出权限自查提醒。
- **运行期 1 MiB 统一日志轮换**：`diagnostics.jsonl` 与 `runner.log` 均在运行期间达到 1 MiB 时原子轮换为单份 `.prev` 备份，拒绝符号链接与 Windows 重解析点；`task.json` 中的已确认预约记录保持不变。
- **共享无 `data/` 发布包与 Linux ARM64**：新增 `linux-arm64`（`ubuntu-24.04-arm`）目标；`build_release.py` 暂存校验后原子替换 `dist/`；`install.ps1` 统一为 LF 换行并支持 Windows ARM64 原生包缺失时的 x64 模拟回退；CI/Release 工作流固定 runner 版本与第三方 Action 完整 40 位提交 SHA，并在 Release `guard` 中前置校验 `__version__` 与双语 `CHANGELOG` 提取。

## 取舍

- 取消便携模式后，直接拷贝程序文件夹到移动存储不会自动携带数据；需要隔离环境或多开实例时统一使用 `--data-dir <路径>`，换来安装渠道间数据完全一致与更低的心智负担。
- 不对旧 `data/` 自动搬迁，避免覆盖 `~/.seu-reserve/` 中已有账号配置；由用户在停服备份后显式迁移更安全。
