---
status: accepted
---

# 三层日志收敛、诊断瘦身与单份覆盖轮转

[English](0022-streamlined-logging-and-diagnostics.en.md) · [文档导航](../README.md) · [术语表](../../GLOSSARY.md) · [状态与日志](../user-guide.md#状态与日志) · [Web 与部署](../web.md#本地数据与恢复)

2026 年 12 月 1 日实测服务器运行残留发现：单账号活跃 `diagnostics.jsonl`（19.90 MB）中 **98.7%（19.65 MB）来自单一事件 `school_response`**（每轮把 8–12 KB 的 `queryActivityList.do` 等只读接口整包 JSON 重复追加写盘）；已轮转旧诊断文件亦占 8.84 MB（其中 99.7% 为同源只读响应）。同时，`events.log` 虽仍在写入，但管理台前端已不再使用 `snapshot['events']`，内容亦与终端输出／`runner.log` 完全重复；而 `runner.log` 缺少轮转上限，`diagnostics.jsonl` 的时间戳归档则会无限累积。经架构复核，将单账号本地日志收敛为清晰的三层结构。

## 决策

- **收敛为三层输出并移除 `events.log`**：
  - **运行记录（`task.json`）**：保留最近 50 条脱敏业务摘要（`run_log`）及四个学校接口各自最近一笔完整业务响应（`school_responses`），专供管理台展示。
  - **进程日志（`runner.log`）**：保留管理台工作进程的标准输出与标准错误流；`record()` 与 `_state_event()` 只打印安全 `event=<name>` 行到标准输出，不再双写 `events.log`；`LocalLogs` 收紧为只允许写入 `diagnostics.jsonl`；管理台 `Manager.snapshot()` 移除每两秒读取 `events.log` 及无用的 `events` 返回字段。
  - **诊断日志（`diagnostics.jsonl`）**：专用于保存毫秒级排错与开抢复盘指标（保活、预热、取码、提交、失败阶段、异常降级与 `scan_timing`）。
- **解耦管理台响应展示与诊断落盘**：四个业务接口的最新完整响应仍照常通过内存更新写入 `task.json['school_responses']`；写入 `diagnostics.jsonl` 时**跳过**三个高频读接口（`queryActivityList.do`、`queryMyActivityList.do`、`vcode.do`）的整包 `school_response`，仅落盘 `addReservation.do` 的完整脱敏提交回执（便于开抢拒单、违约或限流复盘）。
- **单份 `.prev` 启动覆盖轮转**：以通用的安全启动轮转函数取代时间戳归档与无界追加。`diagnostics.jsonl` 启动超过 **2 MiB** 时原子覆盖 `diagnostics.jsonl.prev`；`runner.log` 启动超过 **1 MiB** 时原子覆盖 `runner.log.prev`；两者均拒绝替换或跟随符号链接，保证每账号日志文件数与磁盘占用恒定有界。

## 备选与舍弃

- **彻底删除 `diagnostics.jsonl` 与全部分阶段埋点**：虽可使代码最简，但项目仍需在后续实盘验证 `T+50ms` 成功回执、多账号高峰拥塞与故障恢复；去掉 `school_response` 大正文后单场开抢诊断不足 100 KB，保留精简诊断对线上排查性价比更高。
- **保留多份时间戳归档文件**：长期常驻重启仍会不断积累无人清理的历史 `.jsonl`；单份 `.prev` 既保留上一轮启动前现场，又防止磁盘缓慢膨胀。

## 验证边界

- 离线回归已覆盖：`LocalLogs` 拒绝 `events.log`、四接口最新响应继续保存在 `task.json` 且仅 `addReservation.do` 写入 `diagnostics.jsonl`、`Manager.snapshot()` 不再返回 `events`，以及 `diagnostics.jsonl.prev` / `runner.log.prev` 的单份覆盖轮转与符号链接防护。
- 真实服务器长期运行下的实际磁盘占用曲线待后续常驻场次继续观察。
