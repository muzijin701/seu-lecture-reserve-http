# Reservation Query Strategy

[简体中文](thread-query-strategy.md) · [Documentation index](README.en.md) · [Business rules](requirements.en.md) · [User guide](user-guide.en.md) · [Validation status](acceptance/validation-status.en.md)

This document uses timelines and responsibility tables to explain how the app polls normally, keeps connections alive and prewarms ahead of opening time, and recovers from errors or session expiration. For account operations see the [user guide](user-guide.en.md); for filtering, conflicts, and goal-counting rules see the [business rules](requirements.en.md).

## How the threads work together

Each university account runs independently with **three background threads** and **one main thread**: background threads each maintain their latest successful data, while each round of the main thread first checks stop and authentication state, then reads the latest data directly to filter and submit at most once per round.

```mermaid
flowchart TD
    A["Activity list thread"] --> L["Latest activity list"]
    B["My Activities thread"] --> H["Personal reservation list"]
    C["Captcha thread"] --> V["Unused captcha"]
    L --> M["Main thread: filter and check conflicts"]
    H --> M
    V --> M
    M --> S["Submit one activity when ready"]
    S --> R["Record university reply, continue next round"]
```

Three core rules govern coordination:

- **No snapshot TTL**: A snapshot is simply the latest successful result. Whenever a background update fails, the previous result stays in place; the main thread uses whatever is available and **never stops submitting because an activity list has aged** (at worst seat counts lag slightly and the university rejects the submission).
- **Skip the round if required inputs are missing**: If no activity list, no My Activities snapshot under the current authentication generation, or no unused captcha is available, the main thread skips submission for that round and checks again next round; background updates do not interrupt or wake the main thread (only right after login, before the first activity list or My Activities snapshot arrives for the current generation, does the main thread re-check local memory every 0.2–0.5 seconds before returning to the regular phase).
- **Independent connections per thread**: The activity list, My Activities, captcha, and main threads each maintain their own HTTP session sharing the same account's authentication material; a connection opened by a background thread cannot be lent to the main thread for submission.

| Thread | Responsibility | When it runs |
| --- | --- | --- |
| Main thread | Authenticates, dispatches preparation tasks, filters, submits, and persists results | Runs every scan round; when known pending targets exist and time is within `T−30m` to `T−30s`, sends `HEAD queryActivityList.do` every 25–35 s (randomized) for keepalive (timer resets after prewarm or receiving a submission receipt); executes up to 3 `HEAD` prewarm attempts on entering the fast phase (`T−10s`) |
| Activity list thread | Queries visible activities, remaining seats, and personal booking markers | Continuously sends `POST queryActivityList.do` according to the three-phase cadence below |
| My Activities thread | Syncs personal bookings for deduplication, conflict checks, and progress display | When known pending targets exist and time is within `T−30m` to `T−30s`, sends `HEAD queryMyActivityList.do` every 25–35 s (randomized) for keepalive; refreshes on login success, entering the fast phase (`T−10s`), and reservation success |
| Captcha thread | Fetches images, runs OCR, and maintains one unused captcha | When known pending targets exist, no submittable candidate is ready, and time is within `T−30m` to `T−30s`, sends `HEAD queryActivityList.do` every 25–35 s (randomized) for keepalive (never `HEAD vcode.do`, avoiding server-side captcha overwrite); stays idle without fetching images before `T−30m` or when no pending targets and no candidates exist; fetches on events: entering the fast phase (`T−10s`), replenishment after use while pending targets remain in the window, scheduled rotation after 30 s for an existing usable captcha, or first candidate discovered with no captcha on hand (unlocking after 3 prior failures or transitioning from idle/keepalive/quiet period) |
| Mail thread | Sends success notifications and critical alerts | Sends asynchronously when notifications are queued without blocking bookings; failures are not retried |

Two additional notes:

- **The 30-second captcha interval is scheduled rotation for an existing usable captcha**: When 30 seconds elapse, the captcha thread withdraws the old captcha first, then fetches, recognizes, and validates the format of a new one before publishing it (a captcha currently being submitted is never swapped mid-flight). The main thread does not inspect captcha age and uses whatever captcha is available; valid format does not guarantee server acceptance.
- **My Activities persists between refresh events**: If you manually book or cancel on the university website, stop and restart the account in the console to resync.

## Phases and cadence

**`T` denotes the university's published booking opening time, not the lecture's scheduled event time** (for example, if booking opens at 19:00, `T−10s` is 18:59:50). Scheduling uses the clock of the host machine running the program, so verify NTP sync before opening; neither the browser clock nor the university-returned time drives phase scheduling.

| Phase | Time range | Main-thread round / activity list interval | Per-request budget |
| --- | --- | --- | --- |
| Regular phase | Before `T−10s`, after `T+5m`, or with no known pending targets | 4–6 s | 10 s |
| Fast phase | `T−10s` to `T+10s` | 50–100 ms | 10 s (main-thread `T−10s` `HEAD` prewarm additionally capped at `T`) |
| Slow phase | `T+10s` to `T+5m` | 0.5–1.5 s | 10 s |

- **Measured from dispatch**: Every round and request interval is measured from when it starts; if a single request takes longer than the current interval, the next one starts immediately upon completion with no extra sleep.
- **Immediate boundary transitions**: Fast and slow phases apply only to opening windows that still have pending targets (unstarted, submittable candidates, or temporarily full); upon reaching a time boundary, booking close, or booking all eligible activities in that window, the phase switches immediately (when windows overlap, fast phase takes precedence over slow phase).

## Keepalive, prewarm, and retries

### Per-thread HEAD keepalive from T−30m to T−30s and T−10s preparation

When known pending targets exist, the task is in the regular phase (no submittable candidate yet), and current time falls within **`T−30m` to `T−30s`**, the main thread, My Activities thread, and captcha thread each send one `HEAD` keepalive every **25–35 seconds (independently randomized per cycle)** (`HEAD queryActivityList.do` for the main and captcha sessions, `HEAD queryMyActivityList.do` for the My Activities session). This prevents connections from closing ahead of opening while avoiding all-day fixed-interval heartbeats before `T−30m`. Before `T−30m`, or when no future pending targets and no candidates exist, none of the three threads sends `HEAD` keepalives and the captcha thread stays idle without fetching images. The activity list thread continuously sends `POST` every 4–6 seconds and keeps its connection warm naturally.

When upcoming targets are known, the main thread still wakes on its next keepalive deadline even while waiting for the activity list or the current generation's My Activities snapshot (while also polling local memory every 0.2–0.5 s until the first snapshots under the current generation arrive). Submission itself still waits until a My Activities snapshot under the current authentication generation is ready.

At **`T−30s`**, new `HEAD` keepalives stop (any in-flight keepalive finishes by `T−20s` at the latest and cannot spill past `T−10s` to delay preparation), leaving a quiet transition from `T−30s` to `T−10s`.

Upon entering the fast phase (**`T−10s`**), the main thread **dispatches background preparation first, then prewarms its own submission connection**:

```mermaid
flowchart LR
    K["T−30m to T−30s: per-thread 25–35 s random HEAD keepalive"] --> G["T−30s to T−10s: stop new keepalives"]
    G --> T["Reach T−10s"]
    T --> D["1. Dispatch background prep"]
    D --> H["My Activities thread: refresh list"]
    D --> C["Captcha thread: fetch new captcha (drop old first)"]
    D --> W["2. Main thread: HEAD prewarm submission connection"]
    H --> R["Available to main thread on success"]
    C --> R
    W --> E["Stops on HTTP 200, 3 attempts, or T"]
```

`HEAD` keepalive and prewarm check only HTTP status without reading a response body: HTTP 200 completes the request without overwriting the activity list or replacing recent business bodies in the API Responses section.

### Request budgets and failure handling

A "request budget" caps only **how long a single network request may wait**; it has nothing to do with how long returned data remains usable. All threads across all phases share a unified **10-second** per-request budget, with only the main thread's `T−10s` `HEAD` prewarm additionally capped at `min(10 s, T − now)`.

| Request or preparation task | Trigger and per-attempt budget | Handling after ordinary failure |
| --- | --- | --- |
| Activity list query | Phase cadence, 10 s | Retry on next cycle; retain older list |
| Authentication / reservation submission | Main-thread round, 10 s | Retry on next round; stop on explicit account/password rejection |
| `T−30m` to `T−30s` `HEAD` keepalive (main / My Activities / captcha) | Every 25–35 s randomized, 10 s | Retry on next randomized cycle (main session resets timer after successful prewarm or receiving a submission receipt) |
| Main-session `T−10s` `HEAD` prewarm | Event-driven, `min(10 s, T − now)`, latest by `T` | Retry immediately within the same preparation, up to 3 attempts total |
| My Activities refresh (login / `T−10s` / reservation succeeded) | Event-driven, 10 s | Retry immediately within the same preparation, up to 3 attempts total |
| Captcha fetch (`T−10s` / first candidate without captcha / post-use replenishment / 30 s rotation) | Event-driven, 10 s (OCR uses separate local time) | Retry immediately on fetch or OCR failure, up to 3 attempts total |

- **Up to 3 attempts includes the first try**: Stops on first success; if all 3 fail, that preparation is exhausted and stops until the next triggering event without automatic re-dispatch by the main thread. Duplicate triggers while a task is already in flight are coalesced.
- **No retry on explicit business rejection**: If the university returns a business rejection, the current preparation ends immediately without burning remaining attempts; for captchas, the first failure timestamp is also recorded so the 5-minute continuous-failure alert still fires properly.
- **Session expiration handling**: If the My Activities thread or captcha thread encounters session expiration during either `HEAD` keepalive or a business request, it parks immediately in place without setting the global session-expired flag until the main thread re-authenticates and rebuilds the threads.
- **Captcha triggers and rotation**:
  - **Entering the fast phase (`T−10s`)**: Forces a fresh captcha (synchronously withdraws any unused old captcha under the caller's lock before waking the worker to fetch a new one, preventing the main thread from grabbing the old captcha or hitting a 30-second scheduled rotation mid-fast-phase; unlocks a new round if the previous 3 attempts were exhausted; the main thread finishes dispatching background events before running its own `HEAD` prewarm).
  - **First bookable candidate discovered (candidates transition from none to present, `first_candidate`)**: Does not replace an already usable captcha and does not interrupt an in-flight fetch; only unlocks a fresh round of up to 3 attempts when **no captcha is on hand and 3 prior attempts were exhausted** (including during an in-flight keepalive), or switches immediately from idle / keepalive / quiet period into fetching (ignored if already parked due to session expiration).
  - **Submission consumes captcha (`code_used`) and authentication succeeded**: Receiving a submission receipt or timing out / disconnecting after sending counts as consumed; replenishment triggers immediately only while candidates or pending targets remain in the window. If a successful booking finishes all targets in the window and exits the fast/slow phase, the candidate flag resets and the captcha thread returns directly to keepalive or idle without fetching a wasted captcha. If submission fails during connection setup with `request_not_sent=true`, the original captcha is returned directly for reuse without marking it used or triggering replenishment. Successful authentication rebuilds the threads under the new authentication generation.
- **HTTP 429 and older lists**: HTTP 429 is handled as an ordinary request failure without honoring `Retry-After` or pausing other requests; continuing to submit with an older list in the main thread **does not count as query recovery**—continuous-failure alerts and error deduplication remain active until the activity list thread actually fetches a fresh result.

## How reservation outcomes are judged

Before booking closes, the opening gate is considered satisfied if any one of these three conditions holds:

- The university-returned current time `xtdqsj` has reached the booking opening time.
- The university's booking-open flag `SFKSYY` is true (observed to lag real opening by several minutes; secondary signal only).
- The host machine clock has reached **`T+50ms`** (fallback condition; because the main thread runs in rounds, dispatch does not happen at exactly `T+50ms`).

After passing the opening gate, an activity must still pass seat availability, publish status, account filter, and time-conflict checks before submission.

| University response | How the app handles it |
| --- | --- |
| `code=0` and `datas=1` (including string equivalents) | Confirms and atomically saves the reservation for display, deduplication, and conflict checks; refreshes My Activities in the background and sends email if configured |
| Violation restriction rejection (mentions both violation and cannot/prohibited/restricted) | Records `violation_restricted` and **stops the account task immediately** (no captcha replenishment, no console auto-restart, reuses `task_failed` alert); see [ADR-0021](adr/0021-submission-restriction-and-rate-limit.en.md) |
| Submission rate-limit rejection ("requests too frequent" or similar rate-limit wording) | Records `rate_limited`, replenishes a fresh captcha as consumed, and continues on the next round **without backoff**; see [ADR-0021](adr/0021-submission-restriction-and-rate-limit.en.md) |
| Wrong captcha, not open yet, capacity full, or other business rejection | Records the HTML-stripped, redacted message and re-filters next round; rotates captcha after submission finishes |
| Connection setup failure (`request_not_sent=true`) | Saves diagnostics; request was definitely not sent, so **returns the same captcha as-is** for reuse next round (avoids wasted refetch; still rotates at 30 s if due) |
| Timeout, disconnect, invalid JSON, or ambiguous receipt after sending | Saves diagnostics; assumes captcha may be used, rotates to a fresh captcha, and continues next round without sending an extra lookup to verify whether this attempt succeeded |

**HTTP 200 does not mean reservation succeeded.** My Activities records and activity-list booking markers drive routine deduplication and cannot substitute for the current submission receipt. If a response is lost in transit, the university may already have accepted the booking, and with fast-phase rounds every 50–100 ms, the next round may submit the same activity again (the app keeps no per-activity submission cap or skip list; confirmed bookings are excluded directly from candidates).

After a single booking succeeds or the reference goal is reached, the task continues running until stopped manually; stopping a task never cancels existing university bookings.

## Session expiration and recovery

Each round, the main thread reads only local authentication state without sending extra login-check requests. Only the **activity list thread** and the **main thread's own requests** may set the session-expired flag; when the My Activities or captcha thread sees session expiration, it parks silently to await rebuild.

When re-authentication is required, recovery runs in this order:

1. Stop the three old input tasks and invalidate old captchas.
2. Re-authenticate in the main thread; if SMS verification is required, the user completes it in the console modal.
3. Rebuild the three input sessions with fresh auth material and re-dispatch preparation tasks.
4. **Wait for the first My Activities query under the new authentication generation to succeed before resuming new bookings.**

During re-authentication, the previous My Activities list remains displayed and already-confirmed bookings are preserved. If the university explicitly rejects the account or password, the task stops immediately for user action rather than looping logins.

## Troubleshooting reference

### University endpoints

All endpoints below are called over certificate-verified HTTPS under `https://ehall.seu.edu.cn/gsapp/sys/yddjzxxtjappseu/modules/hdyy/`.

| Request | Purpose | Key parameters or response fields |
| --- | --- | --- |
| `HEAD queryActivityList.do` | Main-session keepalive/prewarm, captcha-session keepalive | HTTP status only |
| `HEAD queryMyActivityList.do` | My Activities session keepalive | HTTP status only |
| `POST queryActivityList.do` | Query activities (empty form body) | `hdlbList` activities, `hdrsList` counts, `xsxxList` personal booking markers, `xtdqsj` university time, all inside `datas` |
| `POST queryMyActivityList.do` | Query My Activities | Parameter `param={}`; returns `datas.wdhdList` |
| `GET vcode.do` | Fetch captcha image | Parameter `_` is millisecond timestamp; returns Base64 image |
| `POST addReservation.do` | Submit reservation | Parameters `wid`, `vcode`; returns `code`, `msg`, `datas` |

Queries validate payload structure and required fields; malformed payloads are never treated as empty lists. Single-row anomalies or contradictory rows for the same activity are skipped and logged to diagnostics, and malformed personal booking markers do not break the whole list. The university frontend's `appiontCheck.do` pre-check is not integrated. Field rules for booking detection, cancellation, violation, and unknown status are documented in [ADR-0018](adr/0018-opening-gate-and-reservation-signals.en.md#reservation-detection).

### Full responses and diagnostics

The console displays the latest 50 Run Log entries and the latest response from each of the four business endpoints (`HEAD` keepalive and prewarm record only outcome and duration). Submission receipts (`addReservation.do`) plus keepalive, prewarm, captcha fetch, and failure-stage timing metrics are written to per-account private `diagnostics.jsonl` (full payloads of the three read endpoints are kept only as the single latest copy in `task.json` for console display, rather than appended repeatedly to diagnostics); credentials and tokens are redacted, while personal activity details remain private data; incomplete response bodies are marked `body_complete: false`.

For specific diagnostic fields covering keepalive, prewarm, captcha fetch, submission timing, and failure stages, see [State and logs](user-guide.en.md#state-and-logs). Design trade-offs are recorded in [ADR-0020](adr/0020-head-keepalive-and-ten-second-budgets.en.md) and [ADR-0022](adr/0022-streamlined-logging-and-diagnostics.en.md), and validated vs. pending items are tracked in [Validation status](acceptance/validation-status.en.md).
