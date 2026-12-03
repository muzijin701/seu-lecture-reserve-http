# 东南大学素养讲座预约控制台

[English](README.en.md) · [详细文档](docs/README.md)

在中文网页里管理多个学校账号，按条件筛选讲座、检查时间冲突并自动预约。

![讲座预约控制台界面](docs/images/appearance-redacted.png)

## 支持的平台

Windows x86-64、macOS Apple 芯片（ARM64）、Linux x86-64。发布包自带 Python，无需另外安装。

<a name="安装与启动"></a>

## 安装

**1. 包管理器（推荐）**

Windows（Scoop）：

```powershell
scoop bucket add muzijin701 https://github.com/muzijin701/scoop-bucket
scoop install muzijin701/seu-reserve
```

macOS／Linux（Homebrew）：

```sh
brew tap muzijin701/tap
brew install seu-reserve
```

**2. 手动下载（便携模式）**

到 [GitHub Releases](https://github.com/muzijin701/seu-lecture-reserve-http/releases/latest) 选对应平台的压缩包，完整解压到新目录，保留自带的 `data/`。

**3. 一键脚本（没有包管理器时）**

Windows PowerShell：

```powershell
irm https://raw.githubusercontent.com/muzijin701/seu-lecture-reserve-http/main/install.ps1 | iex
```

macOS／Linux：

```sh
curl -fsSL https://raw.githubusercontent.com/muzijin701/seu-lecture-reserve-http/main/install.sh | sh
```

## 第一次使用

1. 安装后运行 `seu-reserve`。便携版在解压目录运行 Windows 的 `.\seu-reserve.exe` 或 macOS／Linux 的 `./seu-reserve`。
2. 点击终端里的启动链接打开管理台（也可加 `--open`）。添加学校账号，选择讲座类别；要预约线下场次须选校区。
3. 点「保存」，再点「启动预约」。如有短信验证，按弹框提示完成，然后到「运行记录」确认活动查询正常。关闭网页不会停止任务，要结束请点「停止」或退出程序。

## 数据与升级

- 便携版把数据放在程序旁的 `data/`；包管理器和脚本安装版使用 `~/.seu-reserve`。
- 更新前停止程序并备份整个数据目录。安装版沿用原安装方式；便携版解压到新目录后复制旧 `data/`。旧版 `.env` 和 `state/` 不兼容，不会自动迁移。
- 数据目录内含明文学校密码和 Cookie，勿公开分享。详见[备份与更新](docs/web.md#本地数据与恢复)。

## 常见问题

- **找不到命令或打不开网页？** 重开终端，或用安装器提示的完整路径启动；按终端输出的链接访问。更多错误见[排错](docs/usage.md#排错)。
- **需要远程访问或开机启动？** 默认只监听本机。远程访问请配置[服务器模式](docs/web.md#服务器模式)，通过管理员登录，仅在可信局域网或 VPN 开放。Linux 可用 [systemd 常驻](docs/web.md#systemd-常驻)。

[开发与打包](docs/development.md) · [验证状态](docs/acceptance/validation-status.md) · [许可证](LICENSE)
