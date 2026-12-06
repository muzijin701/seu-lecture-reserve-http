---
status: accepted
---

# Align Opening Gate and Reservation Signals with the University Frontend

[简体中文](0018-opening-gate-and-reservation-signals.md) · [Documentation index](../README.en.md) · [Query strategy](../thread-query-strategy.en.md) · [Business rules](../requirements.en.md) · [Nov 8 live run](../acceptance/opening-runs.en.md#2026-11-08)

On November 8, 2026, the user requested retaining the `SFKSYY` check while aligning "already reserved" detection with the official university frontend. That evening's live opening provided two decisive facts: `SFKSYY` did not flip from `0` to `1` until **`T+203.8s`**, whereas both submissions succeeded at **`T+0.13s`** via the local `T+100ms` fallback; and the university frontend determines booking status strictly from non-empty `YY_WID` (activity list) or `HD_WID` (My Activities), recognizes cancellation only from `FBZT == '-1'`, and never uses `YYZT`.

## Opening gate

Continue OR-ing three signals: **university-returned current time `xtdqsj` has reached `YYKSSJ`**, **host clock has reached `T+50ms`**, or **`SFKSYY` is true**. The first two match the university frontend; `SFKSYY` is retained without depending on it. Live observations show it flips minutes after opening, so it acts only as a secondary signal; university time has whole-second granularity, and all three signals evaluate near `T`.

On November 12, 2026, the user confirmed tightening the local fallback from `T+100ms` to `T+90ms` while leaving the other signals unchanged. This reduces margin by 10 ms, though because the main thread scans in rounds it does not guarantee firing 10 ms earlier every time; if rejected early by the university, the client still discards that captcha and replenishes. The November 15 19:00 live run validated the `T+90ms` fallback (both accounts selected candidates at `T+0.110s` / `0.125s` ahead of university whole-second time, submitted at `T+0.119s` / `0.134s`, and received `code=0`, `datas=1`, while `SFKSYY` flipped at `T+221.16s`).

On December 1, 2026, the user requested advancing the local fallback further from `T+90ms` to `T+50ms` for the December 1 19:00 live opening test; the parallel signals remained unchanged, and early rejections continue discarding and replenishing the captcha.

## Reservation detection

- My Activities: non-empty `HD_WID` means a recorded reservation; activity list: non-empty `YY_WID` means already reserved.
- Only `FBZT == '-1'` denotes cancellation; `SFWY == '1'` denotes violation; `SFDK == '1'` denotes attendance check-in only—it is neither required nor treated as cancellation.
- Missing or unknown `FBZT` no longer invalidates the entire My Activities snapshot: it is conservatively treated as booked for deduplication and conflict checks, displayed as "Status pending confirmation", and excluded from the reference goal.
- Single-row field anomalies or contradictory rows for the same activity ID cause that row/activity to be skipped and logged to diagnostics rather than invalidating the entire activity list.
- The client reads only native fields actually returned by the university (`JZMC`, `JZXL_DISPLAY`, `JZSJ`, `HDJSSJ`, `FBZT`, `SFKSYY`, `YY_WID`, `HD_WID`, etc.); compatibility branches for legacy adapter fields such as `YYZT` were removed on November 9, and test fixtures migrated to native fields.

## Trade-offs and evidence

- **No millisecond-exact wakeup at `T+50ms`**: Re-verified after the November 24 live run, the main thread continues letting its `50–100 ms` randomized polling cross the local fallback threshold naturally (previously `T+90ms`, now `T+50ms`), intentionally avoiding an exact wakeup boundary to keep traffic randomized and avoid clustering requests on the exact same millisecond. Three live runs—November 15 (`T+0.119s` / `0.134s`), November 16 (`T+0.129s` / `0.130s`), and November 24 (`T+0.150s`)—all hit on the first attempt crossing `T+90ms` via randomized polling; with popular lectures taking 7–21 s to fill, `0–100 ms` of polling overshoot is an acceptable trade-off.
- My Activities is primary for the current reservation list, with activity-list markers secondary: `YY_WID` also appears after booking succeeds (observed on Nov 8 at `T+0.47s` / `0.91s`), but My Activities records are more complete; the submission receipt remains the sole authority for whether the current submission succeeded.
- `appiontCheck.do` was not added to the main flow: a read-only probe against a full lecture returned `code=0` in 0.027 s without gating capacity, offering insufficient value.
- The user accepted the risk that treating unknown `FBZT` conservatively as booked might over-count one row in exchange for never discarding the entire list over a single anomalous record.
