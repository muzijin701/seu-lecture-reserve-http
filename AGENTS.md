# 项目约定

[文档导航](docs/README.md) · [业务规则](docs/requirements.md) · [查询策略](docs/thread-query-strategy.md) · [配置与排错](docs/usage.md) · [Web 与部署](docs/web.md)

## 阅读与判断

- 探索业务或排查实战前，按[领域指南](docs/agents/domain.md)读取术语、规则和相关 ADR。
- 修改提交、保活、预热或调度前，读[状态与恢复](docs/requirements.md#状态与恢复)、[ADR-0016](docs/adr/0016-school-compatible-automatic-client.md)、[ADR-0017](docs/adr/0017-main-prewarm-and-authentication-signal.md)、[ADR-0018](docs/adr/0018-opening-gate-and-reservation-signals.md)和[ADR-0020](docs/adr/0020-head-keepalive-and-ten-second-budgets.md)，核对[实战证据](docs/acceptance/validation-status.md)。优先解决取图、提交、确认和恢复问题。
- 实现与真实验收分开。产品行为改变先取得用户确认；已有确认不重复询问。发现规则与代码不符时明确记录差异，不以文档整理为名改动业务。

## 开发边界

- 学校请求使用校验证书的 HTTPS。HTTP 管理台默认运行**本机模式**（仅监听环回地址，通过随机**启动链接**免管理员登录直进）；**服务器模式**仅部署于可信局域网或 VPN 并强制管理员登录。应用配置统一保存在**数据目录**（便携 `data/` → `~/.seu-reserve`）的 `config.json` 中（不再使用 `.env`、`state/` 或环境变量），其中端口、SMTP 与网关可在左侧栏“系统设置”弹框同步写回。
- 学校密码和 Cookie 本地明文保存；凭据、票据不进入仓库、终端、邮件或日志。个人活动详情（标题、活动 ID、完整账号）仅用于授权界面、本地状态和私有 `diagnostics.jsonl`；邮件只含类别、时间、场次计数等安全汇总，不进入公共事件。
- 主线程轮首检查一次本地停止和认证状态，每轮最多提交一次。成功需 `code=0` 且 `datas=1`，接受对应字符串；收到违约禁约拒单（`violation_restricted`）立即停止当前账号任务且不自动重启；提交限流（`rate_limited`）仅归类记录、不做退避；其他业务失败显示脱敏消息，下一轮继续。
- 输入线程只发布成功结果并自行维护，主线程不按结果年龄淘汰；验证码仍按固定间隔或使用后换码，提交在建连阶段未发出（`request_not_sent=true`）时保留原验证码复用，输入发布不唤醒主线程。仅活动列表线程和主线程设置登录态失效标记；重新认证后作废旧验证码，新的我的活动就绪后才提交。
- 周期请求失败等下一周期／轮次；事件准备最多三次，用尽等下一事件，不自动重派。所有线程单次请求预算统一为 10 秒，T−10 秒主会话 HEAD 预热最迟到 T 结束；T−30 分钟至 T−30 秒内分线程每 25–35 秒随机 HEAD 保活。429 按普通失败处理，不等待 `Retry-After`。完整规则见[查询策略](docs/thread-query-strategy.md)。
- 管理台为单页：左侧固定账号侧栏，右侧配置、运行记录、活动、我的活动、接口响应五个固定高度区域；活动／我的活动只读，各区域内部滚动，页面整体也可滚动。接口响应展开后自动刷新不关闭。任务状态为版本 3，拒绝不兼容旧数据，不写迁移或自动清库逻辑。邮件类型按[业务规则](docs/requirements.md#邮件与告警)，不增加日报或未确认通知；已删除的旧邮件事件不再兼容旧状态。

## 文档与任务

- 当前规则、操作和证据各放归属文档，通过链接关联；历史方案用 Git 追溯，不逐轮新建验收报告。学校接口或线程变更同步[查询策略](docs/thread-query-strategy.md)。
- 术语只定义概念，ADR 记录真实取舍；维护方法见[领域指南](docs/agents/domain.md)。
- 访问或维护 GitHub Issue、任务关系前按[跟踪器指南](docs/agents/issue-tracker.md)校验仓库；分诊与维护标签前读[标签规则](docs/agents/triage-labels.md)。

## 验证

使用 Python 3.12、uv 和锁文件。代码修改后运行 `uv run --locked mypy seu_reserve`，并保留最小有效回归，继续检查凭据保护、回执判断、持久化和账号隔离。

预约行为以真实学校服务器和运行记录为准，优先复用项目入口与已有探针。真实只读检查及不会产生预约的探针可直接执行；创建、取消预约等学校状态变更按已有授权执行。开抢验收记录验证码就绪、提交时刻、学校确认及恢复；没有场次或证据不足时标明待验证。
