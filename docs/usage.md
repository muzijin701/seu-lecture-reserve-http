# 使用指南：配置、命令行与排错

[文档导航](README.md) · [Web 操作与部署](web.md) · [业务规则](requirements.md) · [查询策略](thread-query-strategy.md)

首次安装看[项目首页](../README.md#安装与启动)。本文供查命令、改配置、设置邮箱和排查运行问题时使用。

## 入口与恢复

### 网页账号也能用 CLI

在项目目录运行，把“你的一卡通号”换成管理台已添加的账号；参数也接受内部 ID。

```bash
uv run --locked main.py --account 你的一卡通号 --status
uv run --locked main.py --account 你的一卡通号 --check
uv run --locked main.py --account 你的一卡通号
```

依次表示查看本地状态、检查真实学校链路、开始／继续预约。CLI 和网页共用账号配置与状态；运行 CLI 前先在网页停止该账号，避免争用锁。

### 常用选项

| 选项 | 用途与影响 |
| --- | --- |
| 无模式选项 | 开始或恢复预约；在原终端按 Ctrl+C 停止 |
| `--status` | 只查看本地状态，不请求学校 |
| `--check` | 真实登录、查询并取验证码；不预约、不发邮件、不创建任务或诊断日志；开启设备信任时仍更新信任文件 |
| `--test-mail` | 发一封真实测试邮件，不登录学校 |
| `--new-task` | 兼容保留的“已完成”状态，普通连续任务通常不使用 |
| `--config /绝对路径/.env` | 指定配置，可与账号和一种模式组合 |

所有预约 CLI 命令都必须带 `--account`，只操作已纳管账号。模式互斥；完整参数见 `--help`。一般失败返回 1，Ctrl+C／SIGTERM 停止返回 130。

### 短信认证和提交结果

网页按对应账号的认证弹框操作。CLI 提示需要短信时，输入 `send` 发送／重发，再输入六位验证码；认证始终在原终端完成。设备信任不保证免短信。

成功需提交回执同时满足 `code=0` 和 `datas=1`，接受对应字符串。其他回执显示脱敏 `msg` 后下一轮继续；超时或回执不明也会继续，不额外查询补判成功。详细取舍见[状态与恢复](requirements.md#状态与恢复)。

## 配置

复制 [.env.example](../.env.example) 为 `.env`。默认读当前目录的 `.env`，进程环境变量优先；相对数据路径以配置文件目录为基准。修改后重启对应进程生效，勿用 `source .env` 执行配置。

列表使用 JSON 并加单引号，例如 `'["九龙湖校区"]'`；布尔值只接受 `true`／`false`。密码含空格、`#`、`=`、`$` 时加引号；`${...}` 不会展开。

| 公共配置 | 说明 |
| --- | --- |
| `SEU_WEB_ADMINS` | 管理员账号和密码的 JSON 对象，支持已有密码哈希；为空则拒绝启动 |
| `SEU_WEB_HOST` / `SEU_WEB_PORT` | 监听地址／端口，默认 `0.0.0.0:8080`；仅部署于可信局域网或 VPN |
| `SEU_DATA_DIR` | 管理台和 CLI 的共同数据根；未设时依次使用 `SEU_STATE_DIR`、`state` |
| `SEU_VPN_IP` | 首次认证的备用网关 IP；留空关闭，仍校验证书，不重放预约提交 |

学校账号、密码、类别、校区和收信邮箱在管理台维护。纳管账号统一不限标题，并开启设备信任、我的活动预热、验证码预取和成功通知；收信邮箱留空仍不发邮件。旧的独立单账号环境变量不再作为预约入口。

任务状态版本为 3。仅从不兼容旧格式升级时需要在停服备份后处理旧数据；具体见[升级步骤](web.md#更新已有部署)。

## 邮件配置

不用邮件时，公共 SMTP 配置和账号收信邮箱都留空。需要时，在 `.env` 填发信邮箱及其授权码／应用专用密码：

```dotenv
SMTP_USERNAME=sender@qq.com
SMTP_PASSWORD=换成授权码
# 其他邮箱服务商按需补充：
# SMTP_HOST=smtp.example.com
# SMTP_PORT=465
# MAIL_FROM=sender@example.com
```

QQ、163、126、Gmail 可按域名选择主机；其他服务商指定 `SMTP_HOST`。使用校验证书的隐式 TLS，默认端口 465；邮箱需已开启 SMTP。

在管理台为每个学校账号填写收信邮箱。留空不发送，也不回退到公共 `MAIL_TO`；填写了邮箱但公共发信配置无效时，该账号不能启动。通知范围见[邮件与告警](requirements.md#邮件与告警)。

邮件主题为 `【东南大学讲座预约·<结果>】`，正文最多六行，回答“发生了什么、是否需要你操作、当前进度、下一步”。成功通知可含类别、讲座时间、已预约场次和类别缺口、账号别名；不写活动标题、活动 ID、完整一卡通号、密码、Cookie、验证码或诊断原文。旧版不再发送的邮件类型（目标达成、日报、恢复、预约待确认、短信发送失败）已删除；若旧状态记录过这些事件，会按不兼容旧状态处理。

网页可点“测试邮件”，CLI 可执行：

```bash
uv run --locked main.py --account 你的一卡通号 --test-mail
```

这会实际发送。显示服务器接受后，还需检查收件箱。

## 开抢与失败恢复

开抢前完成三件事：

1. 在实际运行任务的机器上同步时钟，并复查偏差。
2. 提前启动账号，处理短信，核对类别和线下校区。
3. 查看运行记录，确认查询正常；不要同时在另一数据根或机器运行同号任务。

以 19:00 开放为例，18:59:52 开始准备：后台刷新我的活动、预取验证码，主会话做 HEAD 连接预热。缺码或缺必要快照时跳过本轮提交；重新认证后须等新的我的活动快照。阶段间隔、三次预算和失败处理统一见[查询策略](thread-query-strategy.md)。

更新代码后重启 CLI 或管理服务，已有进程不会自动加载新策略。开抢效果与未确认项见[当前验证状态](acceptance/2026-11-05-prep-history-goal.md)。

## 排错

| 现象／错误码 | 建议操作 |
| --- | --- |
| 管理台打不开 | 本机用 `127.0.0.1`，服务器用可信网络内 IP；核对服务、端口和管理员配置 |
| `unknown_configuration_key` | 对照样例移除废弃配置，勿执行 `.env` |
| `state_invalid` | 先备份；核对是否旧格式、损坏或账号不符。按升级说明处理，勿直接删任务绕过 |
| `state_in_use` | 回到原网页或终端停止账号；锁文件存在不等于锁被占用，勿删锁文件 |
| `configuration_conflict` | 重新加载配置，再编辑保存 |
| `authentication_rejected` | 核对学校密码与账号状态，再手动启动 |
| 需要短信 | 网页在对应账号弹框处理，CLI 在原终端处理；其他账号继续运行 |
| 查询／取图超时 | 查看运行记录和私有诊断的失败阶段；周期请求等下一周期，事件任务用尽三次后等新事件 |
| 准备时刻明显偏早／偏晚 | 复测任务运行机器的时钟偏差，核对学校公布的开放时间 |
| 成功回执已保存，但查询暂未显示 | 本地成功事实已保留，仍参与去重和冲突检查 |
| 清单或进度较旧 | 我的活动按事件刷新；学校网页手动改过预约时，可停止再启动账号同步 |
| 没有邮件 | 核对账号收信邮箱、公共 SMTP 配置及发送结果，再查收件箱 |

校园直连失败时按规则回退网关，无需修改系统 DNS、路由或 TUN。

## 状态与日志

账号文件在 `<数据根>/accounts/<id>/`。管理台运行记录直接展示本地状态；完整响应和个人活动信息属于私有数据，分享前须脱敏。

| 文件 | 内容 |
| --- | --- |
| `task.json` | 版本 3；任务、快照、最近 50 条运行记录、四接口最近业务响应及回执确认的预约 |
| `task.lock` / `manager.lock` | 防止同一账号或管理服务被重复运行 |
| `events.log` / `runner.log` | 事件和进程输出，应无凭据或个人活动详情 |
| `diagnostics.jsonl` | 私有诊断，含完整业务响应、请求阶段、耗时和排查信息 |
| `device-fingerprint` / `trust-cookies.json` | 设备信任材料；Cookie 等效登录凭据 |

四接口正文写在 `school_response.response`；查询数组和验证码图片字符串保留，凭据与票据脱敏。正文未收全标记 `body_complete: false`。HEAD 无业务正文，只记预热结果，不覆盖最近业务响应。

| 你要确认什么 | 重点记录 |
| --- | --- |
| 我的活动刷新是否派发／完成 | `prewarm_history_requested`／`history_refreshed` |
| 主会话是否预热 | `main_session_warmed`／`main_session_warm_failed`，含尝试序号、耗时和 `connect_seconds`（null 表示复用连接） |
| 验证码是否及时就绪 | `captcha_prefetch_started`、`captcha_prefetched`、`captcha_refilled`；看 `lead_seconds`、网络／OCR 耗时和 `connect_seconds` |
| 何时提交、学校怎样回复 | `submission_started`／`submission_reply`；`submission_started.captcha_connect_seconds` 是取码会话建连，`submission_reply.connect_seconds` 是本次提交建连（null 表示复用连接）；正文看 `addReservation.do` 的最近响应 |
| 本次是否成功 | `reservation_confirmed` 的来源为 `submission_reply`，并核对双字段条件 |
| 请求失败在哪一步 | `request_failed` 的 `reader`、`endpoint`、`stage`、`duration_seconds` 和各阶段耗时 |

运行记录摘要保留脱敏 `msg` 或固定说明；`request_not_sent` 表示传输层确定请求尚未发出。`suppressed` 是合并的重复次数，事件行数不等于学校请求次数。诊断超过 8 MiB 时仅在启动时改名保留，运行中不轮转。

本机实战证据按日期放在 Git 忽略的 `state/evidence/YYYY-MM-DD/`。清理临时产物时，保留账号目录、数据库、任务、锁和信任材料。

## 当前业务数据契约与限制

接口与字段见[学校接口](thread-query-strategy.md#学校接口)；已验证范围和历史样本集中在[当前验证状态](acceptance/2026-11-05-prep-history-goal.md)。真实开抢、成功回执完整样本、自然到期与多账号稳定性仍须分别取证。

## 开发检查与真实学校测试

使用 Python 3.12、uv 和锁文件：

```bash
uv sync --locked
uv run --locked mypy seu_reserve
uv run --locked pytest -q
```

`mypy` 做静态检查，`pytest` 验证离线路径；预约行为以真实学校响应为准。`--check` 可验证登录、查询与取图；创建或取消预约须按授权执行。真实开抢验收记录验证码就绪、提交时刻、学校确认和故障恢复，证据边界见[领域指南](agents/domain.md#实战证据)。
