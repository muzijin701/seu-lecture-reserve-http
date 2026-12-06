# 分诊标签规则

[English](triage-labels.en.md) · [文档导航](../README.md) · [任务指南](issue-tracker.md)

`muzijin701/seu-lecture-reserve-http` 使用五个状态标签与两个类别标签（`bug`、`enhancement`）：

| 状态标签 | 含义 |
| --- | --- |
| `needs-triage` | 等待维护者评估 |
| `needs-info` | 缺少复现条件、学校返回或验收条件，等待补充信息 |
| `ready-for-agent` | 规格明确，可由 Agent 实施 |
| `ready-for-human` | 需要人工实施或真实学校实盘验收 |
| `wontfix` | 关闭，无后续计划 |

- 分诊前先核对真实故障的脱敏证据；已分诊的 Issue 应带一个状态标签和一个类别标签。
- 切换状态时替换原状态标签并保留类别标签与其他无关标签；如发现状态标签冲突，先向维护者确认。
- 初始化或维护标签前按 [任务指南](issue-tracker.md) 校验仓库，只创建远端缺失标签，不覆盖已有名称、颜色和说明。
