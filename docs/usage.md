# 使用指南：配置、邮件与排错

[文档导航](README.md) · [Web 操作与部署](web.md) · [业务规则](requirements.md) · [查询策略](thread-query-strategy.md)

首次安装与启动管理台见[项目首页](../README.md#安装与启动)。本文供修改 `config.json` 配置、设置邮件、了解开抢流程和排查运行问题时使用；日常账号添加、短信认证、系统设置与启动停止均在管理台完成，操作说明见 [Web 操作与部署](web.md)。

## 短信认证和提交结果

需要短信时在管理台对应账号的认证弹框中发送短信并填写六位验证码；设备信任不保证免短信。

成功需提交回执同时满足 `code=0` 和 `datas=1`，接受对应字符串。其他回执在运行记录显示脱敏 `msg` 后下一轮继续；超时或回执不明也会继续，不额外查询补判成功。详细取舍见[状态与恢复](requirements.md#状态与恢复)。

## 配置

所有全局配置统一保存在**数据目录**下的 `config.json`（不再使用 `.env` 或环境变量，也不再兼容旧 `state/` 目录）。首次启动若尚无 `config.json` 会自动生成默认本机模式配置；程序严格校验字段类型并拒绝未知字段和重复键。

```json
{
  "version": 1,
  "mode": "local",
  "host": "127.0.0.1",
  "port": 8080,
  "vpn_ip": "121.249.14.2",
  "smtp": {
    "host": "",
    "port": 465,
    "username": "",
    "password": "",
    "mail_from": ""
  },
  "admins": {}
}
```

| 配置字段 | 说明 | 修改方式 |
| --- | --- | --- |
| `version` | 配置格式版本，固定为 `1` | 只读 |
| `mode` | 运行模式：`local`（本机模式，默认）或 `server`（服务器模式） | 编辑 `config.json`，重启生效 |
| `host` | 监听地址，省略时为 `127.0.0.1`。本机模式只允许环回地址。服务器模式需远程访问时，填入内网 IP 或 `0.0.0.0` | 编辑 `config.json`，重启生效 |
| `port` | 监听端口，默认 `8080`；本机模式端口冲突时自动顺延 | 网页“系统设置”或 `config.json`，重启生效 |
| `vpn_ip` | 首次认证的备用网关 IP；留空关闭，仍校验证书，不重放预约提交 | 网页“系统设置”（即时热生效）或 `config.json` |
| `smtp` | 可选公共 SMTP 发信配置（`host`、`port`、`username`、`password`、`mail_from`） | 网页“系统设置”（即时热生效）或 `config.json` |
| `admins` | 服务器模式管理员账号与密码（明文或 `pbkdf2_sha256$` 哈希）；服务器模式不能为空 | 编辑 `config.json`（可配合 `seu-reserve --hash-password`），重启生效 |

学校账号、密码、类别、校区和收信邮箱均在管理台维护。已登记账号统一不限标题，并自动开启设备信任、连接保活、开抢前预热（我的活动与验证码）和成功通知；收信邮箱留空则不发邮件。

任务状态版本为 3。仅从不兼容旧格式升级时需要在停服备份后处理旧数据；具体见[升级步骤](web.md#更新已有部署)。

## 邮件配置

1. 在「系统设置」填写发信邮箱与 SMTP 授权码。程序可自动识别 QQ、163、126 和 Gmail 的服务器。其他邮箱请在「高级选项」填写 SMTP 服务器、端口和发件人地址。
2. 在学校账号的配置里填写「收信邮箱」并保存。
3. 点「测试邮件」，到收件箱确认。

换授权码时点「更换」，输入新授权码后保存。停止通知时清空对应账号的「收信邮箱」。要移除公共发信配置，先清空各账号的收信邮箱，再停服，把 `config.json` 的 `smtp` 改为 `{}` 后重启。

## 开抢与失败恢复

开抢前只需核对三步：

1. **校对运行机器的时间**：在真正运行程序的电脑或服务器上同步系统时间（如开启 NTP）；浏览器在哪台设备上打开不影响开抢时刻。
2. **提前启动并过短信**：提前启动账号、完成短信认证，确认运行记录里能正常查出活动，再核对类别、线上／线下和线下校区勾选无误。
3. **不要重复运行同一账号**：不要在另一台机器或另一个数据目录同时挂同一个学校账号。

**开抢时程序会自动帮你做什么？（以 19:00 开放为例）**

1. **18:30:00–18:59:30（开放前 30 分钟至 30 秒）**：平时每 4–6 秒查一次活动列表；如有该时段将开放的待抢场次，后台每 25–35 秒（随机）自动轻触接口保持连接不断开，避免开抢时重新握手太慢。
2. **18:59:30–18:59:50**：停发新的保活请求，把网络空闲出来迎接开抢准备。
3. **18:59:50（开放前 10 秒）**：自动进入快抢期，立刻刷新“我的活动”、提前取好新验证码、预热提交连接，并加快查列表频率。
4. **19:00:00 到点后**：满足开放条件立刻提交；即使某次活动列表刷新失败，程序也会沿用刚拿到的列表直接提交，不会停下不交。如果因为刚建连就失败（请求确定还没发给学校），程序会保留这张没用掉的验证码，下一轮直接重试，不浪费时间重取。
5. **19:00:10 后**：自动放缓查询频率继续盯 5 分钟（19:05 后或目标全约到即恢复平时节奏）。如果中途掉线重登，会等重新查回“我的活动”后再恢复抢课。

完整线程分工、统一 10 秒单次超时和恢复细节见[预约查询策略](thread-query-strategy.md)。

更新代码后请重启管理服务，运行中的进程不会自动加载新代码。最新验证情况见[当前验证状态](acceptance/validation-status.md)。

## 排错

| 现象／错误码 | 怎么处理 |
| --- | --- |
| 管理台打不开 | 本机模式请点击终端打印的带 `?token=...` 启动链接（端口占用时会自动顺延）；服务器模式请用局域网／VPN 内的实际 IP；检查服务是否启动、端口和管理员配置是否正确 |
| `unknown_configuration_key` | 对照[配置说明](#配置)删掉 `config.json` 中未知或拼写错误的字段 |
| `local_mode_requires_loopback` | `mode` 为 `local` 时 `host` 只能为 `127.0.0.1`、`localhost` 或 `::1`；需要远程访问请改为 `"mode": "server"` 并配置 `admins` |
| `admin_configuration_invalid` | 服务器模式下 `config.json` 的 `admins` 不能为空且格式须合法 |
| `state_invalid` | 先备份整个数据目录，再确认是不是旧版本格式、文件损坏或账号不符；按[升级步骤](web.md#更新已有部署)处理，不要直接删文件绕过 |
| `state_in_use` | 说明这个账号状态正被其他进程占用；先停止占用进程后再操作，不要手动删除锁文件 |
| `configuration_conflict` | 配置或账号刚被更新；点“重新加载设置”或“重新加载配置”后再编辑保存 |
| `authentication_rejected` | 学校明确拒绝了账号或密码；检查密码和账号状态无误后，再手动点启动 |
| 需要短信 | 在对应账号的认证弹框里点发送并填六位验证码；其他账号不受影响 |
| 偶发 `connection_failure` | 无公网 IPv6 路由的机器会自动优先回退 IPv4；如果单次失败显示 `request_not_sent=true`，说明请求还没发出去，程序会保留原验证码并在下一轮自动恢复，通常不用干预 |
| 查询／取图超时 | 单次请求最长等待 10 秒；查运行记录确认失败在哪一步。定时查询会在下一轮自动重试，开抢准备最多试 3 次、用尽后等下一次事件触发 |
| 准备时刻明显偏早／偏晚 | 检查运行程序的机器系统时间是否准确，并核对学校页面公布的开放时间 |
| 提示预约成功，但活动列表里还没显示 | 本地已经记下成功结果，不会重复抢或约冲突场次，等后续同步即可 |
| 已预约清单或进度不是最新的 | “我的活动”只在登录、开抢前和预约成功后刷新；如果你在学校网页自己取消或改过预约，点一次停止再启动就能立刻同步 |
| 没收到邮件 | 确认账号里填了收信邮箱、系统设置或 `config.json` 的 SMTP 发信配置正确、先用测试邮件验证，并检查垃圾箱 |

校园直连失败时按规则回退网关，无需修改系统 DNS、路由或 TUN。

## 状态与日志

账号文件在 `<数据目录>/accounts/<id>/`。管理台运行记录直接展示本地状态；完整响应和个人活动信息属于私有数据，分享前须脱敏。

| 文件 | 内容 |
| --- | --- |
| `config.json` | 全局应用配置（运行模式、监听地址／端口、备用网关、SMTP 与管理员） |
| `task.json` | 版本 3；任务、快照、最近 50 条运行记录、四接口最近业务响应及回执确认的预约 |
| `task.lock` / `manager.lock` | 防止同一账号或管理服务被重复运行 |
| `runner.log` | 管理台托管工作进程的标准输出与错误流（含安全 `event=...` 行），超过 1 MiB 启动覆盖 `.prev` |
| `diagnostics.jsonl` | 账号私有诊断，含保活、预热、取码、提交、失败阶段及 `addReservation.do` 回执，超过 2 MiB 启动覆盖 `.prev` |
| `device-fingerprint` / `trust-cookies.json` | 设备信任材料；Cookie 等效登录凭据 |

四接口最近完整业务响应保存在 `task.json` 供管理台展示；`diagnostics.jsonl` 仅额外落盘 `addReservation.do` 提交回执，不再逐轮重复写三大读接口的整包响应（见 [ADR-0022](adr/0022-streamlined-logging-and-diagnostics.md)）。查询数组和验证码图片字符串保留，凭据与票据脱敏；正文未收全标记 `body_complete: false`。HEAD 无业务正文，只记预热结果，不覆盖最近业务响应。

| 你要确认什么 | 重点记录 |
| --- | --- |
| 我的活动刷新是否派发／完成 | `prewarm_history_requested`／`history_refreshed` |
| 主会话是否保活／预热 | `main_session_kept_alive`／`main_session_keepalive_failed` 与 `main_session_warmed`／`main_session_warm_failed`（另含 `history_session_kept_alive`、`captcha_session_kept_alive`），看耗时和 `connect_seconds`（null 表示复用连接） |
| 验证码是否及时就绪 | `captcha_prefetch_started`、`captcha_prefetched`、`captcha_refilled`；看 `lead_seconds`、网络／OCR 耗时和 `connect_seconds` |
| 何时提交、学校怎样回复 | `submission_started`／`submission_reply`；`submission_started.captcha_connect_seconds` 是取码会话建连，`submission_reply.connect_seconds` 是本次提交建连（null 表示复用连接）；正文看 `task.json` 或 `diagnostics.jsonl` 中 `addReservation.do` 的最近响应 |
| 本次是否成功 | `reservation_confirmed` 的来源为 `submission_reply`，并核对双字段条件 |
| 请求失败在哪一步 | `request_failed` 的 `reader`、`endpoint`、`stage`、`duration_seconds` 和各阶段耗时 |

运行记录摘要保留脱敏 `msg` 或固定说明；`request_not_sent` 表示传输层确定请求尚未发出。`suppressed` 是合并的重复次数，事件行数不等于学校请求次数。`diagnostics.jsonl` 超过 2 MiB、`runner.log` 超过 1 MiB 时在启动时各自覆盖单份 `.prev` 备份，运行中不轮转。

脱敏后的历次开抢时间线与实测结论归档在仓库内的[实战运行与开抢记录](acceptance/opening-runs.md)与[当前验证状态](acceptance/validation-status.md)。本机临时探针或原始证据可按日期放在已忽略的临时子目录；日常清理临时产物时保留 `config.json`、`accounts.sqlite3`、`accounts/`、锁和信任材料，若清空数据目录重新部署则以仓库内归档文档为准。

## 当前业务数据契约与限制

接口与字段见[学校接口](thread-query-strategy.md#学校接口)；已验证范围与实盘记录见[当前验证状态](acceptance/validation-status.md)及[实战运行与开抢记录](acceptance/opening-runs.md)。真实开抢流程与完整成功回执（`code=0`、`datas=1`）已通过 11 月 8 日、15 日、16 日与 24 日实盘验证；自然登录到期、开抢期连续查询故障及更多账号并发仍待后续场次取证。
