# 分诊角色与标签

[文档导航](../README.md) · [Issue tracker](issue-tracker.md)

以下角色名就是仓库标签名，技能提到角色时使用对应标签。

| 标签 | 含义 |
| --- | --- |
| `needs-triage` | 等待维护者评估 |
| `needs-info` | 缺少复现条件、学校结果或验收条件，需要补充信息 |
| `ready-for-agent` | 规格完整，可交给 Agent 执行 |
| `ready-for-human` | 需要人工实施 |
| `wontfix` | 不予实施 |

先读真实故障的脱敏证据，再分诊；等待判断用 `needs-triage`，缺信息用 `needs-info`。

## 标签维护

按[跟踪器指南](issue-tracker.md#仓库校验)校验仓库，在已授权的初始化或维护中执行：

```bash
gh api --paginate 'repos/MuZiJin701/seu-lecture-reserve-http/labels?per_page=100' --jq '.[].name'
```

只创建表内已配置且远程缺失的标签：

```bash
gh label create "<标签名>" --repo MuZiJin701/seu-lecture-reserve-http --description "<含义>"
```

保留已有名称、颜色和说明。完成后重读远程核对；更名先改映射，避免创建同义标签。
