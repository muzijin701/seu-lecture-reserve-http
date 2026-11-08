# GitHub 任务与规格

[文档导航](../README.md) · [分诊标签](triage-labels.md)

任务和规格使用 [MuZiJin701/seu-lecture-reserve-http 的 Issues](https://github.com/MuZiJin701/seu-lecture-reserve-http/issues)。以下命令在仓库根目录执行，写操作限于当前任务已授权范围；PR 用于交付变更，不作为新任务入口。

## 仓库校验

首次访问前核对 `git remote -v`，再执行：

```bash
gh repo view --json nameWithOwner,url,hasIssuesEnabled,viewerPermission
```

确认仓库为 `MuZiJin701/seu-lecture-reserve-http`、Issues 已启用，且当前权限足以执行相应操作。访问失败、目标不符或权限不足时报告原因，停止受影响操作。写命令显式指定仓库。

## 常用操作

| 操作 | 命令 |
| --- | --- |
| 创建 | `gh issue create --repo MuZiJin701/seu-lecture-reserve-http --title "..." --body-file <正文文件>` |
| 读取 | `gh issue view <编号> --repo MuZiJin701/seu-lecture-reserve-http --json number,title,body,labels,comments` |
| 列表 | `gh issue list --repo MuZiJin701/seu-lecture-reserve-http --state open --limit 100 --json number,title,body,labels,comments` |
| 更新正文 | `gh issue edit <编号> --repo MuZiJin701/seu-lecture-reserve-http --body-file <正文文件>` |
| 评论 | `gh issue comment <编号> --repo MuZiJin701/seu-lecture-reserve-http --body-file <正文文件>` |
| 标签 | `gh issue edit <编号> --repo MuZiJin701/seu-lecture-reserve-http --add-label "..." --remove-label "..."` |

达到列表上限时继续分页。多行正文通过文件传递，保留真实换行。关闭前先单独评论结论，再运行 `gh issue close <编号> --repo MuZiJin701/seu-lecture-reserve-http`；已关闭任务的结论也单独评论。

预约故障应写明实战版本、脱敏时间线、实际结果、待证实项和真实学校验收条件。技能要求“发布到 tracker”时以 Issue 承载，要求“读取 ticket”时读相应 Issue。

## 任务关系

优先使用 GitHub 原生父子关系和阻塞依赖。先查本地 `gh --help` 及对应子命令帮助，确认支持后使用：

- 创建子任务加 `--parent <父编号>`；关联已有任务用 `gh issue edit <父编号> --repo MuZiJin701/seu-lecture-reserve-http --add-sub-issue <子编号>`。
- 创建阻塞加 `--blocked-by <编号>,<编号>`；关联已有阻塞用 `gh issue edit <被阻塞编号> --repo MuZiJin701/seu-lecture-reserve-http --add-blocked-by <阻塞编号>`。
- 查询未关闭阻塞数：`gh api repos/MuZiJin701/seu-lecture-reserve-http/issues/<编号> --jq .issue_dependencies_summary.blocked_by`。阻塞未关闭时不开始；字段缺失或请求失败不能按零处理。

CLI 或仓库不支持时，回退到正文链接：子任务写 `Part of #<父编号>`，父任务保留带链接清单，被阻塞任务写 `Blocked by: #<编号>`。迁移旧关系前仍须核对未关闭阻塞。
