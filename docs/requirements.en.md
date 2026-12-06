# Current Business Rules

[简体中文](requirements.md) · [Documentation index](README.en.md) · [Query strategy](thread-query-strategy.en.md) · [User guide](user-guide.en.md) · [Glossary](../GLOSSARY.en.md)

This document defines the product rules for filtering, reservation outcomes, recovery, and notifications. Thread timing, timeout budgets, and retry details are centralized in the [query strategy](thread-query-strategy.en.md), and step-by-step operations are covered in the [user guide](user-guide.en.md).

## Product scope

- A single console can manage multiple university accounts; each account authenticates, runs, and stores its progress independently. By default it runs in **local mode** (listening only on loopback addresses and entering passwordlessly via the terminal **launch link**); **server mode** targets trusted LAN or VPN deployments and enforces admin account sign-in over plain HTTP. All admins share the same account list with equal permissions.
- University requests use certificate-verified HTTPS. University passwords and cookies are stored in plaintext locally, and credentials never enter logs or emails. The console displays saved university passwords and SMTP authorization codes with a fixed mask; the show toggle only reveals the current input, and saving replaces the stored value only when a new value is entered. Personal activity details are restricted to the authorized UI, local state, and private diagnostics.
- Only one manager service runs per data directory, and only one process writes to any account's state. Separate machines or data directories cannot coordinate duplicate reservations; keep only one active reservation task per university account in routine use.

## Console

The UI is a single page: on the left is the fixed **Account sidebar** (with a "System Settings" entry at the top, vertically scrollable account cards, and the selected account highlighted); on the right is the main area showing five fixed sections: **Configuration, Run Log, Activities, My Activities, and API Responses**. Switching accounts refreshes all sections; each section uses a generous fixed height with internal scrolling so content changes do not stretch the layout, while the page itself remains scrollable.

On mobile screens, the UI keeps a horizontal top account bar and a single-column five-section layout with fixed section heights. When an account is selected, the Account status bar provides four **section jump links** ordered as "Run Log, Activities, My Activities, API Responses".

The interface uses a modern flat purple style that adapts automatically to light and dark themes via `prefers-color-scheme`. Regular panels keep flat thin borders, with light shadows reserved for the sticky status bar and modals to indicate elevation; purple highlights primary actions and keyboard focus, and the selected account uses a purple tinted background with a check mark; green, orange, and red indicate success, pending, and error states alongside text labels.

| Feature | Rule |
| --- | --- |
| System Settings modal | Shows the active runtime mode and data directory as read-only; supports editing listen port, fallback gateway IP, and shared SMTP settings online and atomically writing them back to `config.json` (with overwrite-conflict checks; SMTP / gateway edits hot-reload immediately and safely restart affected accounts, while port changes take effect after restart). `mode`, `host`, and `admins` can only be changed by editing `config.json` directly |
| Activities / My Activities | Read-only display of the latest successful snapshots; no book or cancel buttons |
| Run Log | Latest 50 runtime events and submission outcomes |
| API Responses | Latest complete business response from each of the four university endpoints, expandable; auto-refresh keeps expanded entries open, and credentials and session tokens are redacted |
| Page refresh | Reads local state every 2 seconds without sending extra requests to the university; pauses polling when the tab moves to the background and refreshes immediately when returning to the foreground. Late responses from older requests do not overwrite current connection status |
| SMS verification | Opens the modal when the selected account requires verification, allowing sending/resending SMS and entering the 6-digit OTP; can be dismissed temporarily and reappears when switching back to that account |

Closing the browser tab (or signing out of an admin account in server mode) does not stop running reservation tasks. A task continues after booking a single lecture or reaching the reference goal until the user stops it; stopping or deleting a local account does not cancel university reservations.

## Goal tracking and conflicts

- **What counts as a valid reservation**: A booking confirmed by a successful submission receipt, or shown as active in My Activities (not withdrawn, not canceled, not marked as a violation), belonging to one of the four formal lecture categories: Mental Health, Law, Art, or Other. Deduplicated by activity ID without requiring attendance check-in; activities with unknown category do not count toward the goal. If My Activities has a personal record whose publish status is unknown, the UI marks it "Status pending confirmation" and excludes it from the reference goal, while still treating it as booked for deduplication and time-conflict avoidance.
- **Reference goal**: **At least 8 lectures total, including at least 1 each in Mental Health, Law, and Art**. The goal is display-only—it does not change selection order, does not stop the task, and does not represent official university credit recognition; **booking continues after the goal is met**. Salons may be booked if configured but do not count toward the goal; test activities and ticket notices are neither booked nor counted.
- **Conflicts and anomalies**: Two activities have a time conflict whenever their time ranges overlap or touch back-to-back; all valid reservations (including salons and bookings made manually on the university website) participate in conflict avoidance. Records with unclear status or time are conservatively treated as booked; if contradictory records exist for the same activity, that activity is skipped without discarding the rest of the list.

## Candidate filtering

- **Filtering and ordering**: Filters by selected categories, online/in-person toggles, allowed in-person campuses, and time conflicts; no account applies a title filter, and **if no in-person campus is selected, no in-person events are booked**. Candidates are uniformly ordered by **configured category order → online first → lecture start time → activity ID**; remaining reference goal gaps do not alter priority.
- **Opening gate**: `T` denotes the university's published booking opening time (valid until booking closes). Submission is allowed as soon as any one of three conditions holds: **the university-returned time has reached `T`**, **the university booking-open flag `SFKSYY` is true**, or **the host machine clock has reached `T+50ms`** (live observations show `SFKSYY` often lags opening, so it serves only as a secondary signal); publish status, remaining seats, and time conflicts are still checked afterward.
- **Single-row tolerance and unified defaults**: When a single row in the activity list lacks required fields or rows for the same ID contradict each other, that row/activity is skipped and logged to diagnostics rather than invalidating the entire list; malformed payloads are never treated as an empty list. All accounts automatically enable device trust, connection keepalive, pre-opening preparation (My Activities and captcha), and success notifications (whether emails are actually sent depends on whether a recipient email is configured).

## Authentication, polling, and submission

- **Login and authentication**: Authenticate before querying or submitting; prefer direct campus access and fall back to the gateway according to the connection rules when the app is unreachable; stop if the account or password is explicitly rejected or the request is blocked by security rules. When SMS verification is needed, the user triggers and enters the OTP; device trust reuses local cookies but does not guarantee skipping SMS.
- **Separation of duties and submitting with older lists**: Each main-thread round first checks stop and authentication state, and **submits at most one activity per round**; if a required list or captcha is missing, the round skips submission without blocking (before the first activity list or My Activities snapshot arrives after login, the main thread checks local memory on a short interval without sending extra network requests). When background refresh fails, the main thread keeps submitting with the latest successful activity list rather than stopping because older data "expired". When known pending targets exist, threads send randomized `HEAD` keepalives every 25–35 seconds from `T−30m` to `T−30s`; outside keepalive periods, the captcha thread automatically refreshes captchas every 30 seconds or after consumption (while pending targets remain). See the [reservation query strategy](thread-query-strategy.en.md) for full coordination details.
- **Re-authentication and bounded retries**: Only failures in the activity list thread or the main thread trigger re-authentication; during re-authentication the previous My Activities list remains visible and confirmed reservations are preserved, while old captchas are invalidated and **new bookings wait until a fresh My Activities snapshot succeeds under the new authentication generation**. Every thread uses a unified **10-second** per-request budget (the main session's `T−10s` `HEAD` prewarm is additionally capped at `T`); `HEAD` prewarm, My Activities refresh, and captcha preparation attempt **at most 3 times per trigger (including the initial attempt)** and wait for the next triggering event once exhausted without auto-requeueing; HTTP 429 is treated as an ordinary HTTP failure without special waiting. See [Keepalive, prewarm, and retries](thread-query-strategy.en.md#keepalive-prewarm-and-retries).

## State and recovery

Reservation success is determined strictly by the submission receipt: **`code=0` and `datas=1`** (accepting string equivalents). A confirmed booking is saved immediately for display, deduplication, and conflict checks, followed by a background My Activities refresh.

| Situation | How the app handles it |
| --- | --- |
| Successful submission receipt received | Saves the reservation record and continues scanning remaining activities |
| Violation restriction receipt received | Determined strictly from the submission receipt (no local inference of unlock dates); strips HTML tags from Run Log text, records `violation_restricted`, **stops the account task immediately without auto-restart**, and sends a task-stopped alert email (restart manually once the restriction ends) |
| Submission rate limit received (requests too frequent) | Categorized separately as rate-limited in Run Log and diagnostics **without backoff**; rotates to a fresh captcha and continues on the next round |
| Wrong captcha, not open yet, full, or other rejection | Records the HTML-stripped, redacted `msg` in Run Log (full raw JSON kept in API Responses and private diagnostics), rotates to a fresh captcha, and continues on the next round |
| Connection setup failed before sending (`request_not_sent=true`) | Logged to diagnostics; **returns the unused captcha as-is** for reuse in the next round without triggering replenishment |
| Timeout, disconnect, or ambiguous receipt after sending | Logged to diagnostics; assumes the captcha may have been consumed, rotates to a fresh captcha, and continues on the next round with current snapshots; sends no extra lookup to verify success and keeps no per-activity submission cap or skip list |
| Personal booking seen in query responses | My Activities drives deduplication, conflict checks, and progress, with the activity-list marker as secondary signal; neither replaces the submission receipt for the current attempt |
| Corrupted local state or account mismatch | Preserves original files and stops; never deletes or rebuilds files automatically |
| Stopping or restarting the app | Preserves saved reservations and configuration; never cancels university reservations |

When a reply is lost, the university may already have accepted the booking, and because fast-phase rounds run every 50–100 ms, the next round may submit the same activity again; this is an accepted trade-off to avoid delaying opening attempts with extra verification round-trips. Task state is fixed at `task.json` version 3, with no automatic migration or cleanup of legacy formats; when upgrading from an incompatible legacy format, stop the service, back up data, handle legacy account files, and re-add accounts (routine version-3 upgrades do not require clearing accounts). See [Updating an existing deployment](web.en.md#updating-an-existing-deployment).

## Email and alerts

When Recipient Email is left blank, no emails are sent and the app does not fall back to a shared recipient.

- **Only success notifications and five critical alerts are sent**: login/verification required, account rejected by university, activity queries failing continuously for 5 minutes, captcha or submission failing continuously for 5 minutes, and abnormal task stop. **No daily summaries, goal-reached emails, or recovery emails are sent**; an unresolved issue attempts sending only once across restarts, and mail failures are not retried and never block bookings. Both success notifications and critical alerts update the console's last-mail status and elapsed duration upon actual delivery completion (enqueueing a success notification does not write an intermediate "sending" checkpoint).
- **Query failure recovery criterion**: Continuing to submit using an older activity list in the main thread does not count as query recovery; the continuous-failure timer and error deduplication state clear only when the activity list thread actually fetches a fresh result.
- **Short format and redaction**: The subject summarizes the outcome in one sentence, and the body uses at most six lines (what happened, whether action is needed, current progress, next step). Success notifications include only category, lecture time, booked count and category gaps, and account alias—never lecture titles, activity IDs, full campus card IDs, passwords, cookies, captchas, or raw diagnostics. SMTP acceptance does not guarantee inbox delivery; see [Email alerts](user-guide.en.md#email-alerts).

## Development and acceptance

Business acceptance is governed by live university responses and runtime records. Offline regression tests verify code paths; off-peak probes do not prove live opening runs, natural session expiration, OCR accuracy, or long-term multi-account stability. Items lacking evidence remain explicitly marked pending verification; see [Validation summary](acceptance/validation-status.en.md).
