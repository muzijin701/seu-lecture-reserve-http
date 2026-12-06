# 验证摘要

[English](validation-status.en.md) · [文档导航](../README.md) · [历次实战和只读检查](opening-runs.md) · [查询策略](../thread-query-strategy.md)

## 自动化检查

离线测试、类型检查和发布包启动／升级检查覆盖代码与分发，不使用真实账号，也不代替实盘。运行方式见[开发者指南](../development.md#检查与独立打包)。

## 维护者实盘

- [12 月 1 日](opening-runs.md#2026-12-01)：新版首笔请求通过学校开放检查，但该账号因违约限制未获成功回执。后续限制处理见 [ADR-0021](../adr/0021-submission-restriction-and-rate-limit.md)。
- [11 月 24 日](opening-runs.md#2026-11-24)：当时版本的单账号两场预约取得完整成功回执。
- [11 月 7 日只读检查](opening-runs.md#2026-11-07-只读检查)和 [11 月 21 日只读对照](opening-runs.md#2026-11-21-只读对照)记录受控故障和恢复，不代表真实提交或自然登录到期。预约成功判据与证据见 [ADR-0018](../adr/0018-opening-gate-and-reservation-signals.md)。

下一次经授权的实盘，优先记录新版完整回执、收尾退出、自然到期恢复及多账号并发。当学校拒绝服务时记录响应与本地处理，不绕过限制。升级与备份见 [Web 指南](../web.md#更新已有部署)。
