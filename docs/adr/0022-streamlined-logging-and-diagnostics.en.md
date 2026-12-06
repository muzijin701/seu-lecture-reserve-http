---
status: accepted
---

# Three-Tier Logging, Lean Diagnostics, and Single-File Overwrite Rotation

[简体中文](0022-streamlined-logging-and-diagnostics.md) · [Documentation index](../README.en.md) · [Glossary](../../GLOSSARY.en.md) · [State and logs](../user-guide.en.md#state-and-logs) · [Web console and deployment](../web.en.md#local-data-and-recovery)

Inspection of live server artifacts on December 1, 2026 showed that **98.7% (19.65 MB)** of a single account's active `diagnostics.jsonl` (19.90 MB) came from one event type, `school_response`—repeatedly appending 8–12 KB full JSON payloads from read-only endpoints such as `queryActivityList.do` on every round—while rotated diagnostic archives consumed another 8.84 MB (99.7% from the same read responses). Meanwhile, `events.log` was still being written even though the console frontend no longer read `snapshot['events']` and its contents duplicated stdout/`runner.log`; `runner.log` lacked a rotation cap, and timestamped `diagnostics.jsonl` archives accumulated without bound. Architectural review consolidated per-account local logging into three clear tiers.

## Decision

- **Consolidate into three tiers and remove `events.log`**:
  - **Run Log (`task.json`)**: Retains the latest 50 redacted business summaries (`run_log`) and the latest complete business response for each of the four university endpoints (`school_responses`), dedicated to console display.
  - **Process log (`runner.log`)**: Retains stdout and stderr of the managed worker process; `record()` and `_state_event()` print safe `event=<name>` lines to stdout only and stop double-writing `events.log`; `LocalLogs` restricts writes solely to `diagnostics.jsonl`; `Manager.snapshot()` stops reading `events.log` every two seconds and drops the unused `events` field.
  - **Diagnostic log (`diagnostics.jsonl`)**: Dedicated to millisecond-level troubleshooting and opening postmortem metrics (keepalive, prewarm, captcha fetch, submission, failure stages, anomaly degradation, and `scan_timing`).
- **Decouple console response display from diagnostic persistence**: The latest complete responses of all four business endpoints still update `task.json['school_responses']` in memory; writing to `diagnostics.jsonl` **skips** full `school_response` payloads from the three high-frequency read endpoints (`queryActivityList.do`, `queryMyActivityList.do`, `vcode.do`), persisting only full redacted submission receipts from `addReservation.do` (for opening rejection, violation, and rate-limit postmortems).
- **Single `.prev` startup overwrite rotation**: Replace timestamped archives and unbounded appends with a shared safe startup rotation helper. On startup, `diagnostics.jsonl` over **2 MiB** atomically overwrites `diagnostics.jsonl.prev`, and `runner.log` over **1 MiB** atomically overwrites `runner.log.prev`; both refuse to replace or follow symlinks, keeping per-account file count and disk usage strictly bounded.

## Alternatives rejected

- **Delete `diagnostics.jsonl` and all staged instrumentation completely**: While maximally simple, the project still needs upcoming live runs to validate `T+50ms` success receipts, multi-account peak congestion, and failure recovery; without bulky `school_response` bodies, one live opening produces under 100 KB of diagnostics, offering far better troubleshooting value.
- **Keep multiple timestamped archive files**: Long-running servers restarting periodically would still accumulate uncleaned historical `.jsonl` files; a single `.prev` preserves the previous run's context while preventing slow disk growth.

## Validation boundaries

- Offline regressions cover: `LocalLogs` rejecting `events.log`, all four latest endpoint responses remaining in `task.json` while only `addReservation.do` writes to `diagnostics.jsonl`, `Manager.snapshot()` omitting `events`, and single-file overwrite rotation plus symlink protection for `diagnostics.jsonl.prev` / `runner.log.prev`.
- Real disk usage curves under long-running server deployments remain to be observed across subsequent persistent runs.
