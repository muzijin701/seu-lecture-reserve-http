# Issue Tracker Rules

[简体中文](issue-tracker.md) · [Documentation index](../README.en.md) · [Triage labels](triage-labels.en.md)

This repository tracks tasks and specs in GitHub Issues (`muzijin701/seu-lecture-reserve-http`) via the `gh` CLI. Keep write operations within authorized scope and always pass `--repo muzijin701/seu-lecture-reserve-http`.

## Conventions

- **Verify target repo**: Before reading or writing, run `gh repo view --json nameWithOwner,hasIssuesEnabled,viewerPermission` to confirm `muzijin701/seu-lecture-reserve-http` and sufficient permissions.
- **Create / view / list**: Use `gh issue create --repo muzijin701/seu-lecture-reserve-http --title "..." --body-file <file>`, `gh issue view <number> --repo muzijin701/seu-lecture-reserve-http --json number,title,body,labels,comments`, and `gh issue list --repo muzijin701/seu-lecture-reserve-http --state open`.
- **Hierarchy and blocking**: Prefer native GitHub sub-issues (`--parent` / `--add-sub-issue`) and dependencies (`--blocked-by` / `--add-blocked-by`). Do not start blocked work; fall back to `Part of #<parent>` or `Blocked by: #<n>` at the top of the body if unavailable.
- **Comment, label, and close**: Post the outcome via `gh issue comment` before calling `gh issue close`; manage labels per [Triage labels](triage-labels.en.md).
- **Live bugs and PRs**: Opening-run failure issues should record version, redacted timeline, observed outcome, and live acceptance criteria. PRs as a request surface: no.
