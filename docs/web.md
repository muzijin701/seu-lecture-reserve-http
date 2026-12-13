# Web 操作与 Linux 部署

[English](web.en.md) · [文档导航](README.md) · [README](../README.md) · [配置与排错](user-guide.md)

## 配置与启动

安装和启动命令见 [README](../README.md#安装)。

### 本机模式

首次启动默认使用本机模式，并在数据目录创建 `config.json`。点击终端中带随机令牌的启动链接即可进入管理台。也可以用 `seu-reserve --open` 自动打开浏览器。若端口 `8080` 被占用，程序会自动寻找空闲端口，按终端给出的地址访问即可。

### 服务器模式

1. 从终端的启动输出找到 `config.json`，停止程序后打开该文件。
2. 修改下面四个字段，保留文件中其他已有设置。把示例密码替换成你设定的管理员密码。也可以运行 `seu-reserve --hash-password` 生成哈希，把哈希填入 `admins`，再用原密码登录。

   ```json
   {
     "mode": "server",
     "host": "0.0.0.0",
     "port": 8080,
     "admins": {
       "admin": "替换成你设置的管理员密码"
     }
   }
   ```

3. 重新启动。`0.0.0.0` 会监听所有网卡，也可把 `host` 改为指定的内网或 VPN 地址。在浏览器打开服务器的实际地址，例如 `http://192.168.1.50:8080`，用 `admins` 中配置的账号登录。管理台使用 HTTP，请仅在可信局域网或 VPN 内开放。

管理员账号与学校账号不同。服务器模式下所有管理员共用同一组学校账号；增删管理员或改管理员密码后要重启服务，登录会话固定十二小时，退出登录不停止预约。

### 数据目录选址

所有持久数据（`config.json`、`accounts.sqlite3`、`manager.lock`、`accounts/`）统一存放在同一个**数据目录**。随时可用 `seu-reserve --paths`（或 `seu-reserve --data-dir <路径> --paths`）只读查看当前路径。

1. **默认目录**：免安装版、脚本安装版、Scoop/Homebrew 安装版和源码运行默认均使用当前用户的 `~/.seu-reserve/`。程序不再探测程序旁的 `data/`。
2. **单次覆盖**：需要隔离测试数据或服务器多开时，传入 `--data-dir <路径>`（不提供同类环境变量）。相对路径以发出命令时的工作目录为准。
3. **安全与权限**：正常启动时，目标路径必须是可写的普通目录或有可写的普通父目录；拒绝符号链接与 Windows 重解析点，校验失败直接报 `invalid_data_directory` 并退出，不静默回退到默认目录。macOS/Linux 按 `0700`/`0600` 创建并收紧应用自有敏感目录和文件；Windows 默认依赖用户主目录隔离权限，当 `--data-dir` 指向用户主目录之外时会在启动时提醒自查目录权限。
4. **重复启动保护**：同一数据目录同时只允许一个管理服务（操作系统级文件锁 `manager.lock`），重复启动时提示使用已运行实例并退出；使用 `--data-dir` 指定不同目录可同时运行多个独立服务。

本版本**不兼容旧 `.env` 文件与旧 `state/` 目录**，也不再提供 `--config`、`--server`、`--host` 或 `--port` 参数。

## 账号操作

### 第一次使用

1. **添加账号**：登录管理台后点击新增学校账号，填写显示名称、一卡通号和学校密码。
2. **设置筛选条件**：勾选想约的讲座类别、是否允许线上／线下，以及允许的线下校区。**没有选择校区就不会预约线下场次。**
3. **按需设置邮箱**：需要邮件提醒时填收信邮箱，留空则不发邮件（发信还需在左侧栏“系统设置”或 `config.json` 配好公共 SMTP，见[邮件配置](user-guide.md#邮件配置)）。
4. **保存并启动**：先点“保存”，再点“启动预约”（保存新账号不会自动启动）。
5. **完成短信认证并确认就绪**：如果弹出短信认证框，点击“发送／重发短信”，填入六位验证码提交；成功后弹框自动关闭（其他账号不受影响）。看到“运行记录”能正常查出活动，就说明已经挂机就绪。

### 日常操作

- 切换账号后，在「配置」修改设置，在「运行记录」看进度。更换学校密码时点「更换」，输入新密码后保存。
- 关闭网页或退出登录后任务会继续。要结束任务，请在对应账号点「停止」。停止或删除账号不会取消学校已有预约。
- 「活动」和「我的活动」展示最近查询结果。提交结果看「运行记录」，排错时可展开「接口响应」。
- 配置冲突时重新加载再编辑。同一账号只运行一份任务，遇到 `state_in_use` 时先停止占用它的进程。

服务重启后会恢复原本运行的账号。如需了解失败后的处理，见[配置与排错](user-guide.md)。

## systemd 常驻

适用于使用 systemd 的 Linux（x86-64 或 ARM64）服务器。按 [README](../README.md#安装) 安装后，以同一个有 `sudo` 权限的普通用户完成以下两步。示例使用 `~/.local/share/seu-reserve/seu-reserve`，请按实际位置填写程序的绝对路径。

### 1. 配置并验证登录

前台运行 `"$HOME/.local/share/seu-reserve/seu-reserve"`。等程序创建配置文件后按 `Ctrl+C`，按[服务器模式](#服务器模式)编辑 `~/.seu-reserve/config.json`。再次前台运行，确认能登录管理台后停止程序。

### 2. 启用开机自启

以下命令写入系统服务，并以当前普通用户身份运行程序。

```sh
sudo tee /etc/systemd/system/seu-reserve.service >/dev/null <<EOF
[Unit]
Description=SEU lecture HTTP console
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=60
StartLimitBurst=3

[Service]
Type=simple
User=$(id -un)
ExecStart="${HOME}/.local/share/seu-reserve/seu-reserve"
Restart=on-failure
RestartSec=5
KillMode=mixed
TimeoutStopSec=150
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
EOF
sudo systemctl daemon-reload
sudo systemctl enable --now seu-reserve.service
sudo systemctl status seu-reserve.service
```

再次登录管理台，确认账号和运行记录正常。开抢前请检查运行服务的机器是否已同步时间。 [运行前检查](user-guide.md#开抢与失败恢复)

### 查看日志、停止或启动服务

```sh
sudo systemctl status seu-reserve.service
sudo journalctl -u seu-reserve.service -n 100
sudo systemctl stop seu-reserve.service
sudo systemctl start seu-reserve.service
```

启动失败时先查 `config.json` 中的管理员配置、端口和数据目录；分享日志前检查是否含个人信息。

## 本地数据与恢复

配置和账号都在[数据目录](#数据目录选址)。备份和恢复前请先停服，复制整个目录。备份含凭据，请私下保存。

### 更新已有部署

1. 停服并备份完整数据目录。
2. 按 [README](../README.md#安装) 沿用原安装方式更新（免安装版直接解压新版覆盖或放到新目录），再用 `--version` / `-v` 核对版本。
3. 启动程序并登录，确认账号与运行记录正常。旧版合法的 `version: 1` `config.json` 会在首次正常启动时自动原地升级为 `version: 2`（不生成备份文件）。用 systemd 的部署可执行 `sudo systemctl start seu-reserve.service`。

普通更新保留账号数据。旧格式报 `state_invalid` 或需要恢复时，先保留备份再按[排错说明](user-guide.md#排错)核对。

#### 从旧版便携 `data/` 手动迁移

新版不再读取、扫描、搬移或删除旧版程序旁的 `data/`。若你此前使用旧版便携模式（数据位于旧程序目录或项目根目录下的 `data/`）：

1. 先停止旧版程序，并完整备份旧 `data/` 目录（其中 `config.json`、`accounts.sqlite3`、`accounts/` 均可沿用）。
2. 如果 `~/.seu-reserve/` 已有数据，先将其单独备份，避免覆盖。
3. 将旧 `data/` 中需要保留的文件复制到 `~/.seu-reserve/`（或你打算通过 `--data-dir` 使用的目录）。
4. 启动新版 `seu-reserve`，确认 `config.json` 升级成功且账号、运行记录正常后，再决定是否删除旧程序文件夹。

若是从旧源码部署切换至 systemd 常驻发布版，请用原服务用户安装发布版，按上述步骤迁入 `~/.seu-reserve/` 后更新 [systemd 服务](#systemd-常驻)，并停用不同名的旧服务。
