# 东南大学素养讲座预约控制台

[English](README.en.md) · [文档导航](docs/README.md)

用中文网页管理多个学校账号，自动筛选讲座、检查时间冲突并预约；需要短信认证时在网页弹框中完成。

默认以**本机模式**启动，只监听 `127.0.0.1`，点击终端中的启动链接即可进入控制台。远程部署可启用**服务器模式**，通过管理员账号登录，适用于可信局域网或 VPN。学校密码和 Cookie 明文保存在本地数据目录，访问学校使用校验证书的 HTTPS。

![讲座预约控制台界面](docs/images/appearance-redacted.png)

## 安装与启动

支持 Windows、macOS 和 Linux。任选下面一种方式安装，发布包已包含 Python 运行环境。Linux x86-64 服务器请按常驻指南安装并启用开机自启。 [Linux 服务器部署](docs/web.md#systemd-常驻)

### 1. 包管理器（推荐）

- **Windows (Scoop)**（程序与数据目录分离，数据统一存入 `~/.seu-reserve`）：
  ```powershell
  scoop bucket add muzijin701 https://github.com/muzijin701/scoop-bucket
  scoop install muzijin701/seu-reserve
  ```
- **macOS / Linux (Homebrew)**：
  ```sh
  brew tap muzijin701/tap
  brew install seu-reserve
  ```

### 2. 一键安装脚本

- **Windows (PowerShell)**：
  ```powershell
  irm https://raw.githubusercontent.com/MuZiJin701/seu-lecture-reserve-http/main/install.ps1 | iex
  ```
- **macOS / Linux**：
  ```sh
  curl -fsSL https://raw.githubusercontent.com/MuZiJin701/seu-lecture-reserve-http/main/install.sh | sh
  ```

### 3. GitHub Releases 便携压缩包

从 [Releases](https://github.com/MuZiJin701/seu-lecture-reserve-http/releases) 下载对应平台压缩包（`windows-x86_64`、`linux-x86_64`、`macos-arm64`）并解压即可运行。压缩包内置空 `data/` 目录，默认直接命中**便携目录**，可整包随拷随走。

### 启动与目录说明

通过包管理器或脚本安装后，在终端运行 `seu-reserve`。如果找不到命令，请使用安装器提示的完整路径或将安装器提示的目录加入 `PATH`。

使用便携包时，在解压目录的终端运行程序。Windows PowerShell 用 `.\seu-reserve.exe`，macOS 和 Linux 用 `./seu-reserve`。本机模式可在命令后加 `--open` 自动打开浏览器。

首次启动会在数据目录自动生成 `config.json`。终端会输出本机访问链接（例如 `http://127.0.0.1:8080/?token=...`），点击链接即可直接进入主界面；需要远程访问与管理员登录时，在 `config.json` 中切换为服务器模式并配置管理员账号（见 [Web 操作与部署](docs/web.md#配置与启动)）。

所有配置和本地数据（`config.json`、`accounts.sqlite3`、`manager.lock`、`accounts/`）统一存放在同一个**数据目录**。

1. **便携模式**使用程序旁的 `data/`。便携压缩包自带该目录。若目录不可用，启动会报 `invalid_data_directory`。
2. **安装模式**使用当前用户主目录下的 `~/.seu-reserve`。Scoop、Homebrew 和一键安装脚本默认采用此布局。 [数据目录选址](docs/web.md#数据目录选址)

> [!NOTE]
> 本版本统一使用 `config.json` 与上述数据目录结构，**不兼容旧的 `.env` 配置文件及旧 `state/` 目录**，也不做自动迁移。

## 使用

1. 打开启动链接。服务器模式用管理员账号登录。
2. 添加学校账号，选择讲座类别和校区，再保存。线下场次需要选择校区。
3. 点「启动预约」。弹出短信认证时，按提示完成验证。
4. 在「运行记录」确认活动查询正常。关闭网页后，任务会继续运行，直到点「停止」或退出程序。

[网页操作与升级](docs/web.md) · [邮件与排错](docs/usage.md) · [文档导航](docs/README.md)

## 开发与验证

[开发者指南](docs/development.md) · [术语表](GLOSSARY.md) · [实战验证状态](docs/acceptance/validation-status.md)
