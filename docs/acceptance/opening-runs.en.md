# Live Runs and Opening Observations

[简体中文](opening-runs.md) · [Documentation index](../README.en.md) · [Validation status](validation-status.en.md)

> All entries below are redacted live records from the code version running at that time, preserved for reference after cleaning private state; current behavior and parameters are defined in the [business rules](../requirements.en.md) and [query strategy](../thread-query-strategy.en.md).

This archive chronologically summarizes live runs, opening observations, and comparison samples from local Windows machines and a Volcengine server (Ubuntu 24.04). Unless explicitly noted as local or a read-only comparison, opening time `T` is `19:00` Beijing time. Earlier standalone full raw records can be traced in Git history.

## 2026-10-29

Local Windows foreground single account, commit `0e56c2e`. Targeted the 19:00 online Mental Health lecture (a same-day in-person session with the same title was skipped due to time conflict):

- **Opening result**: My Activities prewarm finished at `18:59:57.210` (`0.061s`), captcha prefetch finished at `18:59:58.620` (`0.052s`, OCR `0.021s`); submitted at `19:00:00.546`, received success receipt at `19:00:01.026` (`0.480s`), and confirmed by activity ID in My Activities at `19:00:01.778` (~`1.23s` from candidate appearance to confirmation).
- **Additional observations**: User confirmed receipt of the success notification email; the session expired ~1 hour 54 minutes after authentication (`20:36:15`) and requested SMS again. After booking succeeded, a 10.5-second scan stall and ~10 synchronous fallbacks were observed, prompting later additions of `background_reader_stopped` diagnostics, fallback rate limiting, and 8 MiB startup rotation; an earlier same-day read-only investigation remains viewable at commit [`8bfcd73`](https://github.com/MuZiJin701/seu-lecture-reserve-http/blob/8bfcd736e439ae90aa623103aff696a7a6c32200/docs/acceptance/2026-10-29-read-only-probe.md).

## 2026-10-30

Local Windows single sample on the same account, `--check` and first console run, validating optional device trust (`SEU_TRUST_DEVICE`):

- **Key comparison**: On `cbad3b2`, sending only `rememberTrustDevice` and `fingerPrint` still triggered SMS on a second `--check` in a new process; after `ac38ee8` added persistent `.seu.edu.cn` cookies (`trust-cookies.json`) and silent `verifyTgt` verification before login, a new process running `--check` after an interval of >60 s skipped SMS and completed the read-only check normally.
- **Observations and boundaries**: Adding the account in the console used a separate state directory and new device fingerprint, so first launch still required one SMS registration; afterward, 4 restarts within the same session (`23:20–23:37`) all authenticated silently in under 1 second. In this sample `TRUST_DEVICE` lasted ~30 days while `TGT`/`JSESSIONID` were session cookies; skipping SMS after cross-session expiration (~2 hours) was not validated.

## 2026-11-01

Volcengine Ubuntu 24.04 server, `systemd` persistent single-account web console, commit `eef1888` (NTP synced, in-person campus list empty):

- **Opening result**: My Activities prewarm finished at `18:59:56.542` (`0.088s`), captcha prefetch finished at `18:59:58.037` (`0.169s`, OCR `0.014s`); submitted at `19:00:00.319`, received success receipt at `19:00:00.811` (`0.492s`), and confirmed by activity ID in My Activities at `19:00:01.124` (online Mental Health lecture).
- **Observations and boundaries**: After confirmation, a burst of `network_timeout` errors lasted ~82 seconds during `19:00:13–19:01:34`, with the background reader recycled and 37 synchronous fallbacks before auto-recovery (no HTTP 429/5xx); this run also confirmed the exposure risk of binding plaintext port `8080` directly to the public internet.

## 2026-11-03

Volcengine Ubuntu 24.04 server, two accounts, commit `30d7fb5` (plus follow-up 1 s / 2 s fallback budget fixes and live read-only checks):

- **Live observation**: In the first second of opening, both accounts hit `network_timeout` on both background readers and main-thread synchronous fallbacks, leaving ~`45.9s` / `43.8s` gaps between consecutive complete scans; at `19:01:34`, one account spotted 1 remaining seat, fetched a captcha on the spot (`25ms`) + OCR (`9ms`) + submitted (`57ms`), and confirmed by ID ~`76ms` later (late fill, not a first-second hit).
- **Fix and read-only re-check**: Identified that legacy main-thread synchronous timeouts pushed back My Activities cooldown and amplified failures; subsequently tightened opening background reads to a 2 s budget, synchronous fallback to 1 s, restricted cross-thread handoffs, and added staged `request_failed` diagnostics. Later that evening, 12 live read-only queries against the real activity list and My Activities endpoints succeeded from a temporary directory on the server.

## 2026-11-04

Volcengine Ubuntu 24.04 server, two accounts (`A1`, `A2`), commit `8bfcd73`:

- **Outcome and failure**: Both accounts succeeded in pre-opening My Activities prewarm (`18:59:56.930` / `57.264`) and identified candidates immediately after opening, but on-demand captcha fetches exhausted their 8 s budget at `stage=tls` (TCP took only ~10 ms), while My Activities queries timed out continuously for ~2 minutes 10 seconds starting ~3 seconds after opening; seats were full upon recovery (`0` submissions, `0` confirmations).
- **Root-cause findings**: Server `/var/log/sysstat/sa04` ruled out saturating the 2 Mbps bandwidth; local reproduction revealed `_DeadlineHTTPSConnection.connect` did not subtract elapsed TCP time from the TLS timeout budget (a 2 s budget actually spent ~3.09 s), leading to tighter TCP→TLS remaining-budget enforcement.

## 2026-11-05

Local Windows and Volcengine server side-by-side comparison (different university accounts), commit `d91c3be`, targeting the same 150-seat online Law lecture:

- **Comparison result**: The server instance prewarmed at `18:59:55.162` (`connect_seconds=0.11`), fetched a captcha reusing the connection at `57.300` (`72ms`), submitted at `19:00:00.099`, and received `code=0` success in `300ms` followed by confirmation; the local machine corrected a 605.7 ms slow clock skew caused by a stopped `w32time` service beforehand, submitted 66 ms earlier at `19:00:00.033`, received an unclassifiable receipt 39 ms later, and seats filled up while the legacy 7-second three-round absence verification waited.
- **Same-night live captcha probes**: Intercepted probes against a full lecture confirmed university captchas are single-use, valid server-side for ~5 minutes (accepted at 120 s / 180.1 s, rejected at 300 s), and **bound to the login session rather than the client connection pool** (a separate `Session` with cloned cookies and the main `Session` can cross-fetch and submit).

## 2026-11-07 Read-only checks

Used a temporary cookie copy from a stopped account and an isolated state directory. Requests were restricted to queries, captcha fetches, and `HEAD`; no reservations were created or canceled, and no SMS or emails were sent.

| Check | Observed result |
| --- | --- |
| Consecutive My Activities failures | After 3 timeouts (injected via a temporary 1 ms request budget, not real university timeouts), retained the old snapshot without re-dispatching; recovered on the next event |
| Consecutive captcha failures | After 3 failures (also injected via a 1 ms budget), stopped retrying; recovered on the next event with valid recognized format |
| My Activities receives session-expired response | Ended the current task after one real HTTP 307 without setting the session-expired flag; next event succeeded after restoring cookies |
| Captcha receives session-expired response | Ended the current task after one real HTTP 307 without propagating an auth error to the main thread; recovered on the next event |
| First two `HEAD` attempts time out (1 ms budget injected) | Third attempt succeeded with each attempt capped within 2 s; captcha ready ~7.93 s ahead of opening |
| All three `HEAD` attempts fail | Current task ended; subsequent scans did not re-dispatch |
| Activity list thread triggers re-authentication | Old captcha session closed; fetched new captcha and fresh My Activities; re-prewarmed when the target was still before `T` |

Latest complete business bodies matched private diagnostics, and the original account's files remained untouched. This run corresponded to a snapshot of **713 regression tests across 61 modified files**. All three failure cases in the table were injected via a temporary 1 ms request budget—the request path was live, but the failure condition was locally injected rather than real university timeouts.

**This tested controlled invalidation of auth material, not natural server-side session expiration.** The university returned real HTTP 307 responses and re-authentication reused still-valid trust material; whether SMS is required and recovery latency under peak load were not validated here.

## 2026-11-08

Volcengine Ubuntu 24.04 server, two accounts (`A`, `B`), commit `2f533ab`, 2 Mbps public egress (default 10 Mbps ingress), targeting the same 150-seat online Art lecture:

- **Opening result**: Both accounts completed prewarm and prefetch around `T−8s` (`7.82s` / `7.80s` early), submitted first attempts at **`T+0.136s` / `T+0.134s`**, **both reusing their main-session connections** (`connect_seconds=null`), and both received `HTTP 200`, `code=0`, `datas=1` on the first try (`0.290s` / `0.654s`).
- **Key live evidence**:
  1. **Observed `SFKSYY` lag**: Across 204 activity list responses in the first 199.3 s after opening, `SFKSYY` remained `0` and only flipped to `1` at **`T+203.8s`** (around `xtdqsj=19:03:41`), proving submission cannot rely on `SFKSYY` alone (see [ADR-0018](../adr/0018-opening-gate-and-reservation-signals.en.md)).
  2. **2 Mbps bandwidth traffic**: During the fast phase, both accounts combined for ~24–25 list responses/second (~8.2–8.6 KB uncompressed each); `T−4s` to `T+1s` averaged 1172 kbps ingress with a 1594 kbps peak, 0 packet drops or errors.
  3. **`appiontCheck.do` probe**: Returned `code=0, datas=null` (`0.027s`) on a full activity without gating seats, leading to the decision not to add it to the main flow.

## 2026-11-11

Version `3d7beb0`. Two accounts made four submissions in total; the university confirmed one success. Both main-session `HEAD` prewarms succeeded, and both prefetched captchas were ready ~7.73 s ahead of opening.

| Relative time | Observation |
| --- | --- |
| `T+0.125s` | First account reused its main-session connection on initial submission and processed a complete receipt 1.212 s later: `HTTP 200`, `code=0`, `datas=1`. |
| `T+0.157s` | Second account also reused its connection on initial submission, rejected 1.083 s later for captcha error: `HTTP 200`, `code=-1`, `datas=null`. |
| `T+1.661s` to `T+9.591s` | On the rejected account, two consecutive successful activity list responses were ~7.93 s apart, with 2 s-budget response-header timeouts in between. A fresh captcha was ready at `T+3.797s`, but the old version blocked submission on its list-age threshold. After the activity list recovered, a second submission at `T+10.313s` was again rejected for captcha error. |
| `T+129.101s` | Submitted a third time when the activity list showed 1 remaining seat; university receipt returned full. This account did not succeed. |

Between 19:00:03.664 and 19:01:06.695, the rejected account recorded 28 activity-list response-header timeouts (2 s budget) and 2 HTTP 502 responses (the successful account also saw 1 timeout and 2 HTTP 502 responses in the same window), with a maximum gap of ~47.34 s between successful activity lists (by `T+56.934s`, both lectures were full). Offline replay of the 7 captcha images from that run with `ddddocr==1.6.1` default model and `beta=True` produced identical outputs; the 3rd character of the second rejected image had visual ambiguity (possible misread), while the first rejected image showed no obvious misread and its server-side rejection cause remained unknown. This run exposed how the 2-second list-age gate blocked submissions even after a fresh captcha arrived, motivating removal of the main-thread snapshot-age gate and longer request budgets (see [Query strategy](../thread-query-strategy.en.md) and [ADR-0020](../adr/0020-head-keepalive-and-ten-second-budgets.en.md)).

## 2026-11-15

Version `a23f139`. Two accounts each booked two non-conflicting online Humanities & Science Literacy lectures (150 seats each). All four submissions succeeded on the first try with complete university receipts of `HTTP 200`, `code=0`, `datas=1`. Zero retries and zero request failures inside the opening window.

| Observation item | Record |
| --- | --- |
| Pre-opening preparation | Dispatched at `T−9.000s`. Captchas ready 8.726–8.792 s early (image fetch 0.198–0.265 s, OCR ~0.020 s). Main-session `HEAD` succeeded on first try in 0.300–0.354 s. My Activities refresh took 0.354–0.408 s. |
| First lecture submission | Both accounts crossed the local `T+90ms` fallback, selected candidates at `T+0.110s` / `0.125s`, and submitted at `T+0.119s` / `0.134s` (duration 0.327 s / 0.398 s), both reusing prewarmed connections. University whole-second `xtdqsj=19:00:00` was first seen at `T+0.155s` / `0.275s`. |
| Chained second lecture | Post-use captcha replenishment took 0.508 s / 0.518 s. Second lecture submitted at `T+1.001s` / `1.145s` with 132 / 121 seats remaining (duration 0.432 s / 0.474 s). Both replenishment and submission reused connections. The two online lectures filled up at `T+7.29s` / `11.40s`; a 380-seat in-person lecture in the same batch filled up at `T+21.53s`. |
| Open flag and polling | `SFKSYY` for all four lectures in the batch flipped at `T+221.162s` (`xtdqsj=19:03:41`). Once all pending targets in the window finished, polling immediately returned to the 4–6 s regular phase without extra main-thread wakeups. |
| Network observations | NIC monitoring covered ~830 s with 760 valid samples, 0 packet drops, 0 errors. `T−4s` to `T+2s` ingress averaged 1.70 Mbps with a 6.08 Mbps 1-second peak at 19:00:01. One off-peak connection failure at 18:43:09.445 (`stage=tcp`, `request_not_sent=true`) self-recovered after ~5.6 s because a host without a global IPv6 route resolved only IPv6 and hit `ENETUNREACH`. |

IPv4-preferring fallback took effect in `5e4c82e` deployed after that evening's opening; this run could not validate that change against intermittent resolution failures.

## 2026-11-16

Version `5e4c82e`. Two accounts booked the same 150-seat lecture; both succeeded on the first try with complete university receipts of `HTTP 200`, `code=0`, `datas=1`.

- One account completed authentication at 18:58:38.408 and ran main-session `HEAD` prewarm 72.66 s later at `T−9s` (18:59:51.063), directly reusing the login connection (`connect_seconds=null`, duration 0.054 s); the other started at 18:48, so its old connection had idled out and `T−9s` opened a new TLS connection (total 0.165 s, `connect_seconds=0.115s`; captcha fetch new connection `connect_seconds=0.127s`).
- Both captchas were ready 8.816–8.848 s early; My Activities refresh took 0.076 s / 0.194 s; activity list polling reusing connections stayed steady at 0.04–0.05 s between 18:59:30 and 19:00:00.
- Submitted at `T+0.129s` / `0.130s`, both reusing prewarmed main-session connections (`connect_seconds=null`), taking 0.251–0.309 s.
- This was the successful sample from the exact same process and version prior to the November 19 failure (the service process ran continuously from Nov 16 to Nov 19 without restart), before pre-opening per-thread `HEAD` keepalive existed.

## 2026-11-19

Version `5e4c82e`. Four lectures opened (1,330 seats total; popular sessions filled in ~7–29 s), and neither task received a success receipt. Only one reached the submission path, where the request timed out during connection setup so the university never received it.

| Relative time | Observation |
| --- | --- |
| `T−29m` (18:30:38 / 18:30:52) | Both accounts completed startup login. Main and My Activities sessions sent no further requests, so after ~29 minutes idle the server closed those connections; the captcha thread had not started yet. |
| `T−30s` to `T−10s` | The activity list thread (`poller`), continuously reusing its connection every 4–6 s, saw latency climb from ~0.03 s to 0.53–1.07 s (showing university ingress load rising already at `T−30s`), yet every reused-connection request returned `HTTP 200`. |
| `T−9s` (18:59:51) | Both accounts simultaneously dispatched main-session `HEAD` (3 s budget), My Activities refresh (8 s budget), and first captcha prefetch (8 s budget); all 6 tasks needed fresh TLS handshakes. |
| `T−5.89s` to `T+0.041s` | Both main sessions ran 3 prewarm attempts each; all 6 timed out at `stage=tls` (TCP took only 10–12 ms before stalling in TLS until the 3 s budget aborted and restarted). Both accounts' initial My Activities and captcha fetches also exhausted their 8 s budget at `stage=tls` (TCP 10–15 ms, TLS 8.04–8.07 s). |
| `T+6.339s` | Account 1's second My Activities attempt succeeded (7.24 s), but its second captcha attempt spent 5.78 s in TLS leaving only 2.21 s for headers and timed out at `stage=headers`; its third attempt timed out again at `stage=tls` (8.02 s), exhausting 3 tries without reaching submission (3 more retries triggered after `T+31s` also all timed out at `stage=tls`, two with 2.07 s / 4.14 s TCP SYN retransmissions). |
| `T+6.452s` to `T+6.463s` | Account 2's second My Activities attempt succeeded (7.45 s), and its second captcha attempt succeeded in 7.333 s (5.630 s connecting), followed by submission based on a snapshot showing 11 remaining seats. |
| `T+14.494s` | Because prewarm had failed, the main session needed a cold connection; submission timed out after 8.032 s during TLS (`stage=tls`, `tcp=10ms`, `tls=8.017s`, `request_not_sent=true`), with no HTTP receipt. |
| `T+16.668s` | The old version invalidated the unsent captcha anyway and refetched over the now-open captcha connection in 2.159 s (`connect_seconds=null`), by which time seats were full with no second submission. |

- **Reused vs. new connections in the same run**: Across the entire 18:30–19:01 window (including the 18:59:30–19:01:20 peak), the activity list threads that continuously reused connections completed 450+ requests with **0 timeouts and 0 failures** (peak latency 0.4–2.4 s), whereas all requests opening new connections at or after `T−9s` suffered 16 failures (15 at `stage=tls`, 1 squeezed by a 5.78 s TLS handshake and dying at `stage=headers`). Server NTP offset was ~`0.02 ms`, `eth0` had 0 drops / 0 errors, and DNS resolved a single IPv4 (`< 15 ms`).
- **Historical connection idle-reuse threshold**: Aggregating all 69 cross-request idle samples on the server, authenticated connections succeeded in reusing (`connect_seconds=null`) after idle gaps of `72.66s` (login to main prewarm), `111.49s` (between captcha fetches), and **`114.30s`** (between submissions), whereas 100% of 47 legacy rotation samples at `270.07s` required reconnecting (`connect_seconds ≈ 48–80 ms`), placing the university gateway's (`Server: Sangine`) idle disconnect threshold between **`114.3s` and `270s`**. This run directly motivated per-thread 30 s `HEAD` keepalive before `T−30s`, unified 10-second budgets, and reusing the original captcha on `request_not_sent=true`. [ADR-0020](../adr/0020-head-keepalive-and-ten-second-budgets.en.md)

## 2026-11-20 to 21 Controlled drills

At that point the workspace implemented [ADR-0020](../adr/0020-head-keepalive-and-ten-second-budgets.en.md) (three phases, per-thread `HEAD` keepalive before `T−30s`, unified 10-second budgets across all threads, 30 s rotation, and retaining unused captchas on `request_not_sent=true`), along with fixes from an opening-timing and console audit (keeping the captcha thread idle when no future targets exist, immutable `known_targets` swaps to prevent cross-thread dict iteration errors, unlocking `first_candidate` during in-flight keepalives, switching captcha keepalive to `HEAD queryActivityList.do` so `HEAD vcode.do` does not overwrite the server captcha, clearing stale `failed_since`, restoring `T−10s` `captcha_prefetch_started`/`lead_seconds` diagnostics and clearing dedup on keepalive recovery, synchronously dropping old captchas under lock at `T−10s` before opening `prewarmed_openings` to prevent double fetches or stale grabs, finishing background event dispatch before main-thread `HEAD` prewarm and aligning 30 s keepalive wakeups, per-endpoint console timeouts, and catching HTTP 200 body-read errors). Local checks passed **713 regressions (3 skipped on Windows limits) and `mypy` across 13 source files**. On Nov 20–21 off-peak, direct runs against live `ehall.seu.edu.cn` using a stopped account's temporary cookie copy (bypassing local proxy, hard-blocking `submit`) verified:
  - Authenticated connections stayed reusable after idle gaps of 32 s, 56 s, 65 s, and 75 s (`connect_seconds=null`);
  - Confirmed `HEAD vcode.do` overwrites the server-side captcha, whereas `HEAD queryActivityList.do` both shares the connection pool with subsequent `GET vcode.do` (`connect_seconds=null`) and leaves existing captchas valid;
  - Injecting a 1 ms connect timeout on a nonexistent activity ID triggered a real `request_not_sent=true`, after which resubmitting with the exact same captcha was accepted by the university (no captcha error);
  - Idling 36 s with 0 activities produced 0 `GET vcode.do` calls; driving `T−68s → T+3s` with a synthetic full lecture produced 30 s `HEAD` keepalives on all three threads before `T−30s` (no `HEAD vcode.do`), zero keepalives during `T−30s`–`T−10s`, normal `captcha_prefetch_started` (`lead_seconds=9.996`) and `captcha_prefetched` (`0.056s` + OCR `0.005s`, `lead_seconds=9.882`) at `T−10s`, and **100% connection reuse (`connect_seconds=null`, 0 new connections)** across all three prep paths and 156 fast-phase activity list `POST` requests.

**Main-session keepalive wakeup regression (Nov 21)**: Offline injection simulated continuous timeouts on the initial My Activities query. Before the fix, regular polling slept past `T−30s` and missed the last keepalive; after the fix, keepalives fired at `T−92s`, `T−62s`, and `T−32s`, with normal `T−10s` prewarm. An isolated retest on the live server (with an empty university activity list, synthetic opening time, and 6 locally injected My Activities timeouts) returned `HTTP 200` on all four live `HEAD` requests, reused connections after the first, and had a real captcha ready 9.950 s early. Submissions and receipts under real peak load still required live opening acceptance.

## 2026-11-21 Read-only comparison

On the original live server, ran the Nov 21 workspace copy followed by its baseline `5e4c82e`, using a stopped account and isolated state directories. The university portal returned 0 activities, so opening time and candidates were constructed locally. Login, queries, `HEAD`, and captcha fetches hit real university endpoints. Submissions were intercepted before going on the wire to inject a connect timeout and an outcome-unknown timeout; 0 reservation requests reached the university.

| Observation item | `5e4c82e` | Nov 21 workspace |
| --- | --- | --- |
| `HEAD` and connection reuse | Sent main-session `HEAD` only at `T−8.995s` (`HTTP 200`). Both prewarm and first captcha fetch opened new connections. | Before `T−30s`: two main-session, two captcha, and one My Activities keepalives; zero keepalives during `T−30s`–`T−10s`. All five keepalives and `T−10s` prewarm returned `HTTP 200`; both prewarm and first captcha fetch reused connections. |
| Preparation readiness | Main-session prewarm took 0.152 s; captcha ready ~8.6 s early. | Main-session prewarm took 0.059 s; My Activities refreshed at `T−9.899s`; captcha ready 9.669 s early. |
| Request not sent | Refetched a new captcha between the two attempts. | 0.064 s between the two attempts reusing the original captcha with zero refetches; replenished normally after the second attempt's injected outcome-unknown timeout. |

An additional 1 ms budget `HEAD` against the real university endpoint triggered `connect_timeout` and `request_not_sent=true`. This comparison covered off-peak connection reuse and captcha handling under controlled faults; peak-load connection reuse lifetimes, real submission receipts, and opening hit rate remained to be validated in live openings.

## 2026-11-24

Version `f616985` (first live opening after implementing [ADR-0020](../adr/0020-head-keepalive-and-ten-second-budgets.en.md)). Single account with online enabled and in-person disabled; 4 lectures opened at 19:00 (2 in-person filtered by config, 2 non-conflicting online lectures of 150 seats each). Both submissions hit on the first attempt with complete receipts of `HTTP 200`, `code=0`, `datas=1`, achieving the account's reference goal (9 total, 0 category gaps); the user stopped the task manually at `19:00:14.639`.

| Relative time / item | Observation |
| --- | --- |
| `T−14m` (18:45:28 → 18:45:43) | Account started and authenticated; initial My Activities query finished at `18:45:43.989`, but the main thread slept a full 5 s after its first `QueryInFlight` and did not consume the initial snapshot until `18:45:48.985`. |
| Last keepalives before `T−30s` | `HEAD` keepalives ran for My Activities at `18:59:13.896` (`0.058s`), captcha at `18:59:19.232` (`0.239s`), and main session at `18:59:19.233` (`0.238s`), all reusing connections (`connect_seconds=null`). Zero keepalives between `T−30s` and `T−10s`. |
| `T−10.000s` prep (18:59:50.000) | Entered prep window on time, dispatched background prep before main-session prewarm: `main_session_warmed` `0.033s`, `captcha_prefetched` fetch `0.053s` + OCR `0.016s` (ready `9.929s` early), `history_refreshed` `0.093s` (`rows=8`), all three reusing connections (`connect_seconds=null`). |
| First booking (Mental Health) | Scan at `19:00:00.060` was before `T+90ms`, slept a random `79.2ms`, selected candidate via local `T+90ms` fallback at `19:00:00.141`, submitted at `19:00:00.150`, and received `code=0`, `datas=1` at `19:00:00.438` (`duration_seconds=0.294s`, `connect_seconds=null`); university `xtdqsj=19:00:00` first appeared at `19:00:00.385`. |
| Replenishment & second booking (Law) | Post-use replenishment triggered at `19:00:00.445`, ready at `19:00:01.080` (fetch `0.624s` + OCR `0.009s`, `connect_seconds=null`); submitted at `19:00:01.136` with `113/150` seats remaining and received `code=0`, `datas=1` at `19:00:02.024` (`duration_seconds=0.895s`, `connect_seconds=null`). Both online lectures filled before `19:00:07.4` (`150/150`). |
| Post-booking operational issues exposed | (1) After all targets finished and returned to the regular phase, `19:00:02.042` still fired a redundant `code_used` fetch at peak (`0.719s`, later discarded by keepalive); (2) main session did not reset its keepalive timer after submitting at `19:00:02`, sending an extra peak `HEAD` at `19:00:12.576` (`1.306s`); (3) presence of next-day lectures triggered all-day fixed 30 s keepalives; (4) `reservation_succeeded` emails did not update `health.last_mail_*` and timestamped at enqueue; (5) main thread blindly waited 4–6 s before the first post-login snapshot was ready. |
| Server and network monitoring | 129 samples across `18:59:31–19:01:40`: host NTP offset ~`0.02 ms`; all 4 worker connections to `ehall.seu.edu.cn:443` stayed `ESTAB` throughout with **0 cold handshakes**, 0 packet drops / errors / TCP retransmissions; fast-phase activity list ingress maxed at ~`0.74 Mbps` (`1.53 Mbps` 1-second peak near `19:00:05`). |

- **Unexercised / still-pending boundaries**: Because this was a single account with zero network errors stopped at `19:00:14.6`, multi-account peak congestion, peak `request_not_sent=true` captcha reuse, submitting with stale lists during continuous query failures, natural session-expiration recovery, `SFKSYY` flip, and the `T+10s` to `T+5m` slow phase remained pending further live validation. Fixes for the five issues above plus the `T−30m` to `T−30s` randomized keepalive window ([ADR-0020](../adr/0020-head-keepalive-and-ten-second-budgets.en.md)) landed in subsequent commits with offline regressions and awaited the next live opening.

## 2026-12-01

First live opening for post-Nov-24 improvements (`T−30m` to `T−30s` randomized `HEAD` keepalive, 0.2–0.5 s main-thread short polling for initial snapshots, and advancing the local opening fallback from `T+90ms` to `T+50ms`). Single account with online enabled and in-person disabled; 3 online 150-seat lectures opened at 19:00 (1 Law, 2 Other; 6 in-person sessions filtered by config / unselected campuses). The account had a recent no-show violation (`SFWY='1'`); the main thread sent its first submission reusing its connection at `T+0.089s` and passed the opening check, did not receive a success receipt, and was stopped manually at `19:01:58.858`.

| Relative time / item | Observation |
| --- | --- |
| Startup and initial snapshots (18:27:57 → 18:27:59) | Authenticated via trust cookies; initial activity list and My Activities snapshots were ready within `0.47s` (eliminating the legacy 5 s wait); zero keepalives and zero `vcode.do` fetches between `18:27:59` and `18:30:00` (before `T−30m`). |
| `T−30m` to `T−30s` randomized keepalive | Starting at `18:30:00.216`, each of the three threads opened once (`0.062–0.094s`) and completed 43–44 rounds of `25–35 s` randomized `HEAD` keepalives with 100% connection reuse (`connect_seconds=null`, 0 failures); after final keepalives at `18:59:03–18:59:16`, zero keepalives ran during `T−30s`–`T−10s`. |
| `T−10.000s` prep (18:59:50.002) | Entered prep window on time, dispatched background prep before main-session prewarm: `main_session_warmed` `0.087s`, `captcha_prefetched` fetch `0.106s` + OCR `0.012s` (ready `9.880s` early), `history_refreshed` `0.155s` (`rows=11`), all three reusing connections (`connect_seconds=null`). |
| `T+50ms` initial send and opening signals | Scan at `19:00:00.004` was before `T+50ms`, slept a random `69.9ms`, selected 3 online candidates via local `T+50ms` fallback at `19:00:00.078`, dispatched the first `addReservation.do` at `19:00:00.089` (`connect_seconds=null`), and received a business rejection at `19:00:00.469` (not "not yet open"). Whole-second university `xtdqsj=19:00:00` first appeared at `19:00:00.280`, and `SFKSYY=1` flipped at `19:00:36.461` (host NTP offset vs. `ntp.aliyun.com` was ~`-34ms` to `-46ms`). |
| Issue 1 exposed: violation-restriction retry loop | Because the account had a recent violation, the university returned `code=-1` stating online reservations were blocked for 30 days (message contained `</br>` tags). The older version classified it as ordinary `rejected`, retrying the same lecture 9 times in 5.1 s across `19:00:00.089–19:00:05.199` (8 violation rejections plus 1 `captcha_wrong` on attempt 6, refetched in `0.083s` + `0.005s` OCR and retried `249ms` later). |
| Issue 2 exposed: first capture of business-level rate limit | After 9 rapid submissions, attempts 10–12 (`19:00:05.763–19:00:07.987`, even after switching from a full lecture to another lecture) consistently received `code=-1, msg="请求过于频繁，请稍后重试"` ("requests too frequent, please try again later"), confirming an account/session-level submission rate limit. |
| Capacity full and slow-phase observations | The 3 online 150-seat lectures filled at `19:00:05.801` (Law), `19:00:06.463`, and `19:00:07.964` (Other); at `19:00:08.000` candidates dropped to zero and the slow phase continued running 30 s `vcode.do` hot-standby rotations (`19:00:38`, `19:01:08`, `19:01:38`, all `0.02s` reusing connections) until manual stop at `19:01:58.858`. Across all 12 submissions and 16 captcha fetches: 0 cold handshakes, 0 transport failures. |

- **Unexercised / still-pending boundaries**: Due to the account violation and early stop, this run did not collect a `code=0, datas=1` success receipt under `T+50ms` or observe natural exit from the `T+5m` slow phase back to the regular phase. Whole-account stop on violation restriction (`violation_restricted`), `rate_limited` classification, and `run_log` HTML stripping landed under [ADR-0021](../adr/0021-submission-restriction-and-rate-limit.en.md) and await validation on a non-violating account in the next live opening.

## Historical observation boundaries

- TCP/TLS budget fixes and prewarm were already present in `d91c3be`. Root causes of the shared Nov 3–4 failures and the raw text of the Nov 5 local rejection were not determined and cannot be used to claim university rate limiting, insufficient bandwidth, or account restrictions.
- DNS IPv4-preferring fallback, single-row anomaly degradation, and failure-email branches added after Nov 15 were verified only by offline regressions at the time. OCR comparison results are preserved in [OCR selection and offline comparison](../development.en.md#ocr-selection-and-offline-comparison).
