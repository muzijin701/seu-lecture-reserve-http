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

所有持久数据（`config.json`、`accounts.sqlite3`、`manager.lock`、`accounts/`）统一存放在同一个**数据目录**。

1. **便携模式**使用可执行文件旁的 `data/`。发现 `data/` 即锁定便携模式。符号链接（含断链）、Windows 目录连接、非目录条目、不可写目录或权限导致的检查失败都会报 `invalid_data_directory` 并停止启动。
2. **安装模式**在程序旁没有 `data/` 时使用 `~/.seu-reserve`。该目录已存在时必须是普通可写目录。尚未创建时，用户主目录必须是普通可写目录。符号链接、Windows 目录连接等无效位置也会使启动失败。Scoop、Homebrew 和一键安装脚本默认采用此布局。

遇到 `invalid_data_directory` 时，检查所选目录的类型和写权限。便携模式出错时需修复 `data/` 后重启。只有移走该条目才会改用 `~/.seu-reserve`。

本版本**不兼容旧 `.env` 文件与旧 `state/` 目录**，也不再提供 `--config` 或目录覆盖参数。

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

适用于使用 systemd 的 Linux x86-64 服务器。按 [README](../README.md#安装) 安装后，以同一个有 `sudo` 权限的普通用户完成以下两步。示例使用 `~/.local/share/seu-reserve/seu-reserve`，请按实际位置填写程序的绝对路径。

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
2. 按 [README](../README.md#安装) 沿用原安装方式更新，再用 `--version` 核对版本。便携模式需把备份的 `data/` 复制到新程序旁。
3. 启动程序并登录，确认账号与运行记录正常。用 systemd 的部署可执行 `sudo systemctl start seu-reserve.service`。

普通更新保留账号数据。旧格式报 `state_invalid` 或需要恢复时，先保留备份再按[排错说明](user-guide.md#排错)核对。

#### 从旧源码部署切换

先停掉旧服务并备份。用原服务用户安装发布版。原数据若在项目内的 `data/`，把兼容的完整备份复制到该用户的 `~/.seu-reserve`。若该位置已有数据，先分别备份，再选一套恢复。最后按[常驻步骤](#systemd-常驻)更新服务，取消不同名旧服务的开机自启。
