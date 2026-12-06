---
status: accepted
---

# Event-Driven Main-Session Prewarm and Session-Expired Signal

[简体中文](0017-main-prewarm-and-authentication-signal.md) · [Documentation index](../README.en.md) · [Query strategy](../thread-query-strategy.en.md)

[ADR-0020](0020-head-keepalive-and-ten-second-budgets.en.md) subsequently updated pre-opening `HEAD` keepalive and unified 10-second budgets. This record continues to define authentication signaling and recovery responsibilities.

On November 7, 2026, the user chose to reduce network wait time before main-thread submissions: the main thread handles scheduling and submission, while the activity list thread helps detect session expiration, without adding per-round network liveness checks. This adjusted the prewarm classification, retry caps, and authentication responsibilities from [ADR-0016](0016-school-compatible-automatic-client.en.md). On November 12, preparation dispatch moved earlier and snapshot-age eviction thresholds were removed (current consumption rules are in the [query strategy](../thread-query-strategy.en.md)); the parameters below reflect that state prior to ADR-0020.

## Event-driven HEAD prewarm

At `T−9s`, My Activities and captcha preparation tasks are dispatched first, followed by a main-session `HEAD` to the activity list endpoint. Receiving HTTP 200 completes prewarm without requiring JSON or overwriting the latest business body. Using the main session itself ensures submissions reuse the same connection pool.

| Event-driven task | Per-attempt budget | Attempt cap and cutoff |
| --- | --- | --- |
| Main-session `HEAD` prewarm | Up to 3 s | Initial + up to 2 retries, ending no later than `T`; backfills if discovered late before `T`, skipped after `T` |
| My Activities refresh | 8 s | Initial + up to 2 retries, may continue past `T` |
| Captcha preparation | 8 s | Initial + up to 2 retries, may continue past `T` |

Budgets in the table apply to a single network request; local work such as OCR takes additional time. Network, HTTP, parsing, image, or OCR failures may retry immediately. HTTP 200 indicates a valid transport response while business payload semantics are evaluated separately; explicit business rejection or session expiration ends the current preparation task. Exhausted tasks are not auto-requeued—each task waits for its existing triggers, and successful re-authentication generates fresh preparation events; duplicate triggers coalesce into an in-flight task.

Phase intervals for all requests (including each main-thread round) are measured from request dispatch; if a single request exceeds the interval, the next one begins immediately upon completion without extra sleep.

## Authentication detected by two sources, executed by the main thread

Only the activity list thread and the main thread's own requests may set the session-expired flag; the main thread reads only local state at the start of each round. When the My Activities or captcha thread hits session expiration, it ends the current event, keeps its existing successful snapshot, and waits for the next event without setting the flag or raising an exception to force re-login.

Whichever permitted source detects expiration first, the main thread uniformly stops the old input tasks, invalidates old captchas, re-authenticates, and rebuilds all three input sessions. New bookings pause until a fresh My Activities snapshot succeeds; the old list remains visible and saved confirmed bookings are preserved. Explicit account or password rejection still stops the task without looping logins.

Periodic queries, main-thread authentication, and reservation submissions still operate per cycle/round with at most one submission per round. Event-driven preparation runs independently, and the main thread skips submission when inputs are missing.

## Trade-offs and evidence

Live university probes of `HEAD` against the activity list endpoint reused connections twice after an 8-second idle gap. Checking authentication proactively on every round could also recover sessions, but adds pre-submission requests and latency in the main thread and was rejected. Pure TLS pre-connect reconnected after both 8-second idle samples and was likewise rejected.

Once an event-driven preparation exhausts its retries, it waits strictly for existing triggers. If both pre-opening prep and the next trigger fail rapidly, an account may lack a captcha or submission-basis My Activities snapshot for that opening. The user accepted this trade-off in exchange for bounded retries and no automatic requeueing.

In the November 5 live run, both instances recorded `connect_seconds=null` on submission receipts (no new connection; ~4.9 s from prewarm to submission); November 7 live probes reused the same connection twice after 8 s idle; and the November 15 19:00 live run further validated 9-second connection reuse after `T−9s` `HEAD` prewarm (all four submissions across two accounts and two lectures recorded `connect_seconds=null`).

Seven isolated live checks against the university endpoints covered three-attempt budgets, no auto-requeue, silent parking on auth expiration in auxiliary threads, and unified recovery; offline regressions covered empty `HEAD` bodies, the `T` cutoff, and fresh My Activities / captcha gates. Controlled cookie invalidation and off-peak requests do not prove natural expiration or live opening runs; see [Validation summary](../acceptance/validation-status.en.md).
