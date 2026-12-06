# 领域文档指南

[English](domain.en.md) · [文档导航](../README.md) · [项目约定](../../AGENTS.md)

本仓库采用单上下文领域布局。探索业务或调整行为前按序阅读 [GLOSSARY.md](../../GLOSSARY.md)、[业务规则](../requirements.md)、[查询策略](../thread-query-strategy.md) 与相关 [ADR](../adr/)；方案、Issue、测试和文档统一沿用规范术语。

## 归属与维护

- `GLOSSARY.md` 定义规范术语与禁用同义词，不写实现细节；业务规则归 `docs/requirements.md`，线程与重试预算归 `docs/thread-query-strategy.md`，用户排错归 `docs/user-guide.md`，部署与数据归 `docs/web.md`。
- 仅在稳定概念或难逆转架构取舍形成时更新术语表或新增 ADR；若新结论与既有 ADR 冲突，显式说明原因，不静默覆盖。
- 改动直接更新归属文档，核心文档同步维护中文 `.md` 与英文 `.en.md`。

## 实战证据

- 排查真实开抢问题先查阅 [验证状态](../acceptance/validation-status.md)，分清学校实际返回、程序状态与原因推断。
- 离线回归和受控探针不代表真实高峰开抢已验收；新增分支、等待或保护须有可观察证据，缺证据时保留待验证结论。
- 原始响应与个人信息仅留私有数据目录；公开文档只保留脱敏结论并标明版本与限制，不将历史记录改写为当前验收。
