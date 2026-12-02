# 领域文档维护

[文档导航](../README.md) · [项目约定](../../AGENTS.md)

项目采用单领域：术语放在根目录 [GLOSSARY.md](../../GLOSSARY.md)，设计取舍放在 [docs/adr/](../adr/)，产品规则放在[业务规则](../requirements.md)。

## 读取与使用

1. 探索业务前读术语表，再按任务读取规则和 ADR；方案、Issue 和测试沿用相同术语。
2. 调整线程、查询、预热或重试时，核对[查询策略](../thread-query-strategy.md)、[ADR-0016](../adr/0016-school-compatible-automatic-client.md)、[ADR-0017](../adr/0017-main-prewarm-and-authentication-signal.md)、[ADR-0020](../adr/0020-head-keepalive-and-ten-second-budgets.md)和[ADR-0022](../adr/0022-streamlined-logging-and-diagnostics.md)。
3. 发现代码与已确认规则不一致时，分别写清规则、实现和证据；产品变化先取得确认。

## 写到哪里

| 内容 | 归属 |
| --- | --- |
| 概念含义与规范名称 | `GLOSSARY.md`，不写实现细节或业务流程 |
| 筛选、计数、冲突、结果和通知规则 | `docs/requirements.md` |
| 线程职责、时序、预算和恢复 | `docs/thread-query-strategy.md` |
| 配置、命令、排错、日志 | `docs/usage.md` |
| 网页操作、部署、升级和备份 | `docs/web.md` |
| 需要解释原因的架构取舍 | 对应 ADR；常规修复不新增 ADR |
| 当前验证范围与待验证项 | [验证状态](../acceptance/validation-status.md) |

修改直接更新归属文档，其他文档链接到它。当前策略保持一份清楚说明，历史版本通过 Git 和实战记录追溯。

## 实战证据

- 先从[验证状态](../acceptance/validation-status.md)找到相关场次，围绕真实学校响应、运行记录或可复现问题调查，优先复用项目入口和真实只读探针。
- 分清学校实际返回、程序状态和原因推断。离线回归验证程序路径，受控 Cookie 或时间预算探针不代表自然过期或高峰拥塞已验收。
- 新分支、等待或保护需要实际问题与可观察证据；缺少证据时保留待验证结论。
- 原始响应和个人信息只留私有状态目录。公开文档保留少量脱敏结论，标明版本和限制；历史记录不改写成当前验收。

## 旧结构

若发现 `CONTEXT.md`／`CONTEXT-MAP.md`，先核对内容与引用，再按授权迁移为 `GLOSSARY.md`／`GLOSSARY-MAP.md`，保留已有修改。当前不需要多领域地图；只有确实出现多领域结构时再设计拆分。
