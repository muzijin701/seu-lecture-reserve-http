---
status: accepted
---

# 便携优先目录选址、`config.json` 与双运行模式

[English](0024-portable-config-and-dual-mode-console.en.md) · [文档导航](../README.md) · [术语表](../../GLOSSARY.md) · [配置与排错](../user-guide.md) · [Web 与部署](../web.md)

数据目录的链接与选址失败处理已由 [ADR-0025](0025-strict-portable-lock-and-guarded-release.md) 修订。

此前版本依赖工作目录下的 `.env`、`state/` 目录、`seu-reserve-web` 入口及强制管理员登录，既不利于零配置单机使用，也使全球命令安装与网页修改全局配置（SMTP、备用网关、端口）缺少统一载体。本次适配确立**便携优先的统一数据目录、`config.json` 单一配置源、本机／服务器双运行模式**与精简后的 **`seu-reserve`** 唯一命令入口。

## 决策

- **显式双运行模式与安全护栏**：
  - **`local`（本机模式，默认）**：面向单机用户，强制仅监听环回地址（`127.0.0.1`、`localhost` 或 `::1`，非环回地址直接拒绝启动），隐藏登录页与退出按钮。启动时生成进程级随机令牌并输出可点击**启动链接**（`http://127.0.0.1:<port>/?token=<token>`）；浏览器访问后换取 `HttpOnly; SameSite=Strict` 会话 Cookie 并 `303` 跳转至 `/`，同时校验 `Host` 头仅允许环回主机以防 DNS Rebinding；若默认端口被占用则自动顺延寻找空闲端口。
  - **`server`（服务器模式）**：面向可信局域网或 VPN 部署，默认监听 `0.0.0.0` 并严格绑定配置端口，强制要求 `admins` 非空且合法，缺少管理员配置时直接报错退出（fail-closed），绝不静默降级为免登录。
- **两级数据目录选址与程序／数据分离（不开放显式 `--data-dir` 参数）**：
  - 所有本地持久化内容（`config.json`、`accounts.sqlite3`、`manager.lock`、`accounts/<id>/`）统一收拢于同一**数据目录**，按以下顺序选址（取消系统标准目录兜底，两级均不可写时报错停止）：
    1. **便携目录**：程序所在目录旁存在可写的 `data/` 目录（仅通过 GitHub Releases 便携压缩包下载并解压、或源码根目录手动保留 `data/` 时启用）。
    2. **用户目录**：主目录下 `~/.seu-reserve`（不存在且主目录可写，或已存在且可写）。
  - 除 GitHub Releases 便携压缩包外，Scoop、Homebrew 与一键安装脚本均采用**程序目录与数据目录分离**：程序安置于各自包管理器或系统用户程序目录（Windows `%LOCALAPPDATA%\Programs\seu-reserve`、macOS/Linux `~/.local/share/seu-reserve`）并移除解压出的 `data/`，统一把用户数据写入 `~/.seu-reserve`，避免升级覆盖或包管理器管理边界混淆。
  - 明确**不兼容旧 `.env` 与旧 `state/` 目录**，不做自动读取或迁移；同时取消 `uv tool` 安装渠道。
- **`config.json` 单一事实源与网页同步**：
  - 彻底废除 `.env`、业务环境变量及 `python-dotenv` 依赖，首次启动自动生成版本 1 的 `config.json` 并严格校验（拒绝未知字段与重复键）。
  - 左侧栏新增“系统设置”弹框，可查看只读运行模式与数据目录路径，并在线修改 `smtp`、`vpn_ip`、`port` 原子写回 `config.json`（带摘要防覆盖冲突检测）；`smtp`／`vpn_ip` 保存后立即热更新内存并安全重启受影响的运行中账号，`port` 提示重启生效；`mode`、`host`、`admins` 仅允许手改 `config.json`（配合 `--hash-password`）变更，防止网页误操作将无登录实例暴露到远程网络。
- **精简 CLI 入口与冻结多进程支持**：
  - 唯一命令收敛为 **`seu-reserve`**（取代 `seu-reserve-web`），仅保留 `--help`、`--version`、`--open`、`--hash-password` 四个标准辅助开关，取消 `--config`、`--data-dir`、`--server`、`--host`、`--port`，避免命令行参数与 `config.json` 双轨冲突；入口调用 `multiprocessing.freeze_support()` 提前适配独立包多进程。

## 备选与舍弃

- **完全不设启动令牌的纯免鉴权本机模式**：虽允许直接手敲地址访问，但同机恶意网页或本地脚本可通过 DNS Rebinding 与无凭证请求读取个人活动快照；改用启动链接换 Cookie 在不增加用户任何操作成本的前提下守住本地隐私边界。
- **保留 `--data-dir` / `--server` / `--host` / `--port` 命令行覆盖**：会使全局配置出现“CLI 覆盖 vs 网页写回 `config.json`”的双重事实源冲突，故统一收口到 `config.json`。
- **继续保留 `.env` 或环境变量回退**：会与网页在线修改 `config.json` 互相掩盖，且多一层部署心智负担。

## 验证边界

- 离线回归覆盖：两级数据目录选址（含便携符号链接／目录连接、`~/.seu-reserve`、无兜底直接报 `invalid_data_directory`）、`config.json` 校验与版本冲突、本机令牌换 Cookie 与 DNS Rebinding `Host` 拦截、端口冲突顺延、`GET`/`PUT /api/settings` 热重启与密码不回显、以及精简 CLI 参数校验。
- 各平台独立压缩包打包、Scoop / Homebrew 发布清单将在下一阶段完成后真机验证。
