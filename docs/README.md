# 文档导航

[返回项目首页](../README.md) · [English](../README.en.md)

## 按你要做的事查阅

| 你想了解什么 | 文档 |
| --- | --- |
| 安装并启动管理台 | [项目首页](../README.md#安装与启动) |
| 添加账号、完成短信认证、停止或恢复任务 | [Web 操作与部署](web.md#账号操作) |
| 使用 CLI、修改配置、设置邮箱、处理报错 | [使用指南](usage.md) |
| 程序何时查询、怎样保活与预热、失败后如何恢复 | [预约查询策略](thread-query-strategy.md) |
| 哪些活动会被预约、如何计数和检查冲突 | [业务规则](requirements.md) |
| Linux 常驻、备份和升级 | [部署指南](web.md#systemd-常驻) |
| 当前已验证什么、哪些还没验证 | [验证状态](acceptance/2026-11-05-prep-history-goal.md) |
| 名词含义 | [术语表](../GLOSSARY.md) |

业务规则说明“程序应该做什么”，查询策略说明“怎样执行”，使用指南说明“你怎样操作”。当前规则以这些文档为准；历史记录只描述当时版本。

## 架构决策

| 决策 | 记录的取舍 |
| --- | --- |
| [ADR-0010](adr/0010-configured-admin-login.md) | 可信网络中的管理员与本地数据 |
| [ADR-0012](adr/0012-query-owners-and-mail-worker.md) | 每账号独立进程、各线程独立会话和快照分工 |
| [ADR-0015](adr/0015-opening-prep-event-history-and-reference-goal.md) | 开放前准备、我的活动按事件刷新、参考目标 |
| [ADR-0016](adr/0016-school-compatible-automatic-client.md) | 提交回执确认、管理台形态、状态版本 3 |
| [ADR-0017](adr/0017-main-prewarm-and-authentication-signal.md) | HEAD 预热、三次预算和认证恢复职责 |
| [ADR-0018](adr/0018-opening-gate-and-reservation-signals.md) | 开放门槛与“是否预约”判断对齐学校前端 |
| [ADR-0019](adr/0019-input-ownership-without-age-expiry.md) | 输入结果由所有者刷新，主线程不按年龄淘汰 |
| [ADR-0020](adr/0020-head-keepalive-and-ten-second-budgets.md) | 开放前分线程 HEAD 保活、三阶段与统一十秒预算 |

## 历史实战

| 日期 | 主要证据 |
| --- | --- |
| [10 月 29 日](acceptance/2026-10-29-live-run.md) | 本机预约成功；之后登录过期，再次要求短信 |
| [10 月 30 日](acceptance/2026-10-30-device-trust.md) | 设备信任与 Cookie 静默登录的单账号样本 |
| [11 月 1 日](acceptance/2026-11-01-live-run.md) | 服务器预约成功；之后出现网络超时并恢复 |
| [11 月 3 日](acceptance/2026-11-03-opening-recovery.md) | 开抢查询超时；后续剩余名额预约成功 |
| [11 月 4 日](acceptance/2026-11-04-live-opening.md) | 双账号取图／查询失败，均未提交 |
| [11 月 5 日](acceptance/2026-11-05-live-opening.md) | 双实例一成一败；验证码有效期和跨客户端会话探针 |
| [11 月 8 日](acceptance/2026-11-08-live-opening.md) | 双账号线上场均成功；SFKSYY 实测晚于开放；2 Mbps 带宽与提交连接复用 |
| [11 月 11 日](acceptance/server-opening-runs.md#2026-11-11) | 四笔一成，另有验证码拒绝、列表超时及已满回执 |
| [11 月 15 日](acceptance/server-opening-runs.md#2026-11-15) | 双账号各连约两场，四笔首发成功，均复用连接 |
| [11 月 16 日](acceptance/server-opening-runs.md#2026-11-16) | `5e4c82e` 双账号同场首发成功 |
| [11 月 19 日](acceptance/server-opening-runs.md#2026-11-19) | `5e4c82e` 双账号预热超时，唯一一次提交未发出 |
| [11 月 24 日](acceptance/server-opening-runs.md#2026-11-24) | `f616985` 单账号两场首发命中，全程复用连接，0 次冷建连 |

[11 月 21 日只读对照](acceptance/server-opening-runs.md#2026-11-21-只读对照)记录两版在原服务器直连学校的复测。

旧版重试次数、待确认核对和限流等待不代表当前行为。旧宣传素材见[素材说明](promo/usage.md)。

## 维护者与 Agent

修改项目前读 [AGENTS.md](../AGENTS.md)。领域文档的维护方法见[领域指南](agents/domain.md)，任务与规格见 [Issue tracker 指南](agents/issue-tracker.md)，分诊标签见[标签规则](agents/triage-labels.md)。
