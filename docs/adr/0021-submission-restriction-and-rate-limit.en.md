---
status: accepted
---

# Stop on Violation Restriction, Log Submission Rate Limit Only, and Keep Slow-Phase Captcha Hot Standby

[简体中文](0021-submission-restriction-and-rate-limit.md) · [Documentation index](../README.en.md) · [Business rules](../requirements.en.md) · [Query strategy](../thread-query-strategy.en.md) · [Dec 1 live run](../acceptance/opening-runs.en.md#2026-12-01)

During the December 1, 2026 19:00 live run, an account with a recent no-show violation hit a hard university rejection (`您有违约记录，30天内无法进行线上预约...` — "You have a violation record and cannot make online reservations within 30 days..."). The prior client classified it as ordinary `rejected`, retrying the same lecture 9 useless times in 5.1 seconds, after which attempts 10–12 across activities hit a business-level `addReservation.do` rate limit (`请求过于频繁，请稍后重试` — "Requests too frequent, please try again later"); meanwhile, the slow phase continued rotating captchas every 30 seconds after all candidates filled. Design review confirmed three trade-offs below.

## Detect violation restriction solely from submission receipts and stop the account task

- **Decision**: When `addReservation.do` returns a violation restriction rejection, record `violation_restricted`, stop the current account's reservation task (without replenishing another captcha), include it in the console's `FATAL_ERRORS` to prevent auto-restart, and reuse the `task_failed` alert email to tell the user to restart manually after the restriction ends.
- **Alternatives rejected**:
  - *Block proactively before submission by calculating 30 days locally from My Activities `SFWY='1'`*: My Activities returns only the lecture time with no server-side unlock timestamp, and the exact 30-day calculation rule, semester boundaries, and appeal exceptions are unverified; guessing locally risks falsely blocking valid accounts, so we rely strictly on live submission receipts.
  - *Skip only online lectures and keep trying in-person ones*: "Online reservation" in the university's wording typically refers to booking through the online system itself, with no evidence that in-person lectures are exempt; keeping the task running during a restriction brings no benefit, so we stop the whole account.
  - *Add a 6th standalone email alert category*: A violation restriction is fundamentally an account stopped by an explicit error requiring user action; reusing `task_failed` preserves the existing five alert categories and version-3 state contract unchanged.

## Classify and log submission rate limit without backoff

- **Decision**: When `addReservation.do` returns "requests too frequent" or equivalent rate-limit wording, mark `outcome='rate_limited'` in Run Log and diagnostics **without adding any backoff or delay**, treat the captcha as consumed, replenish immediately, and continue on the next round (continuing and extending [ADR-0016](0016-school-compatible-automatic-client.en.md)'s no-rate-limit-wait boundary; HTTP 429 likewise remains an ordinary failure).
- **Rationale and trade-offs**: In the Dec 1 live run, the account-level rate limit triggered only after a violation-restriction retry loop fired 9 requests in 5.1 seconds. Once violation restriction stops the account immediately, a normal account makes only 1–3 valid submissions per opening window and rarely hits this threshold. Keeping the submission path minimal with `rate_limited` observability fits the project better than adding cross-round backoff state machines; if normal non-violating accounts later trigger rate limits frequently during multi-lecture openings, backoff can be re-evaluated with evidence.

## Retain 30-second captcha hot standby when slow-phase targets are full

- **Decision**: During the slow phase (`T+10s` to `T+5m`), as long as `capacity_full` targets remain in the opening window, the captcha thread keeps rotating captchas every 30 seconds even when `candidate_count == 0`, rather than going idle.
- **Rationale and trade-offs**: Compared with pausing fetches once full (saving ~10 `vcode.do` requests over 5 minutes), keeping a hot standby saves ~50–100 ms of image fetch + OCR when a canceled seat suddenly reopens—more valuable for grabbing single dropped seats in popular lectures. Live measurements show a reused-connection fetch takes only ~0.02–0.05 s with negligible connection load, so we keep the hot-standby strategy.
