---
status: accepted
---

# Automatic Reservation Client Aligned with the University Frontend

[简体中文](0016-school-compatible-automatic-client.md) · [Documentation index](../README.en.md) · [Business rules](../requirements.en.md) · [Query strategy](../thread-query-strategy.en.md)

On November 7, 2026, the user confirmed the project's positioning as an automatic reservation client replacing the university frontend. This decision records trade-offs for success detection, unknown receipts, the console, and state format; prewarm classification, three-attempt budgets, and authentication responsibilities are covered in [ADR-0017](0017-main-prewarm-and-authentication-signal.en.md), and violation-restriction stop plus submission rate-limit observation boundaries are added in [ADR-0021](0021-submission-restriction-and-rate-limit.en.md).

## Determine success solely from the submission receipt

The university's shared request wrapper first checks `code == 0` and then passes `datas` to the page; the page displays reservation success and refreshes details only when that value `== 1`. Accordingly, the client also requires **`code=0` and `datas=1`**, accepting numeric and string equivalents.

A confirmed booking fact is persisted atomically for display, deduplication, and conflict checks, followed by an asynchronous My Activities refresh. All other replies display a redacted `msg` and continue on the next round; HTTP 200 alone is never treated as success.

This two-field criterion was verified against the university frontend source downloaded on November 7 and confirmed by complete `code=0`, `datas=1` live success receipts on November 8 and November 15.

## Do not enter extra verification after unknown outcomes

An older version waited across multiple query rounds after an unclassifiable receipt; on November 5, that kept the local machine from retrying for ~7 seconds and missed available seats. The current design logs diagnostics and continues on the next round, sending no extra query to infer whether that submission succeeded and maintaining no skip list for rejected candidates.

When a reply is lost, the university may already have processed the request and a later round may submit again; the user accepts this trade-off. Queries serve normal display, deduplication, and conflict checks only.

Because the current fast phase starts a round every 50–100 ms, an ambiguous receipt leads to resubmitting the same activity on the next round; the client sets no per-activity submission limit and keeps no skip list. Confirmed reservations are excluded directly via saved booking facts.

Rate-limit waiting was also removed: earlier shared waits, `Retry-After` parsing, and special backoff lacked live evidence of benefit on the university system. HTTP 429 is handled as an ordinary HTTP failure, with retries governed by [Keepalive, prewarm, and retries](../thread-query-strategy.en.md#keepalive-prewarm-and-retries).

## Console for configuration, observation, and verification

Single-page layout: a fixed Account sidebar on the left, and on the right an Account status bar plus five fixed-height sections—Configuration, Run Log, Activities, My Activities, and API Responses. Activities and My Activities are read-only; each section uses a generous fixed height with internal scrolling while the page remains scrollable. Run Log retains the latest 50 entries; API Responses displays the latest complete business response from each of the four endpoints independently, keeps expanded entries open across auto-refreshes, and redacts credentials and tokens. The page reads local state every 2 seconds without making extra requests to the university.

On November 21, 2026, this layout was reaffirmed. On mobile, section jump links were added to the Account status bar to reduce cross-section scrolling when viewing Run Log and other panels, while preserving the same five sections and order on desktop and mobile. [Console rules](../requirements.en.md#console)

SMS verification uses a temporarily dismissible modal that closes upon success and reopens when switching back to an account still awaiting verification. For user instructions, see [Web console and deployment](../web.en.md).

## State format explicitly rejects legacy data

`task.json` version 3 stores snapshots, Run Log entries, latest responses, and confirmed reservation facts, removing legacy pending-confirmation, deferred-flag, and protection-list fields. Legacy formats fail directly with `state_invalid`; the app never migrates or deletes them automatically.

When upgrading from a legacy format, the operator stops the service, backs up data, handles old account files, and re-adds accounts; routine upgrades already on version 3 do not require clearing accounts. See [Updating an existing deployment](../web.en.md#updating-an-existing-deployment).

## Validation boundaries

Source review and offline regressions verify specific code paths, and off-peak university probes verify requests and controlled recovery; neither proves peak opening hit rate or long-term multi-account stability. Live runs and remaining unverified items are tracked in [Validation summary](../acceptance/validation-status.en.md).
