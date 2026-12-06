# Issue 跟踪规则

[English](issue-tracker.en.md) · [文档导航](../README.md) · [标签规则](triage-labels.md)

本仓库使用 GitHub Issues（`muzijin701/seu-lecture-reserve-http`）跟踪任务与规格，统一通过 `gh` CLI 操作；写操作须在已授权范围内执行并显式指定 `--repo muzijin701/seu-lecture-reserve-http`。

## 常用约定

- **核对目标仓库**：首次读写前用 `gh repo view --json nameWithOwner,hasIssuesEnabled,viewerPermission` 确认指向 `muzijin701/seu-lecture-reserve-http` 且权限充足。
- **创建 / 查看 / 列表**：`gh issue create --repo muzijin701/seu-lecture-reserve-http --title "..." --body-file <文件>`、`gh issue view <编号> --repo muzijin701/seu-lecture-reserve-http --json number,title,body,labels,comments`、`gh issue list --repo muzijin701/seu-lecture-reserve-http --state open`。
- **父子与阻塞关系**：优先使用 GitHub 原生 sub-issue（`--parent` / `--add-sub-issue`）与阻塞依赖（`--blocked-by` / `--add-blocked-by`）；阻塞未清零前不开工，不可用时在正文顶部写 `Part of #<父编号>` 或 `Blocked by: #<编号>`。
- **评论、标签与关闭**：先 `gh issue comment` 记录结论，再 `gh issue close`；标签调整见 [标签规则](triage-labels.md)。
- **预约故障与 PR**：开抢故障 Issue 须含版本、脱敏时间线、实际结果与真机验收条件；本仓库不将外部 PR 作为默认需求分诊入口（PRs as a request surface: no）。
