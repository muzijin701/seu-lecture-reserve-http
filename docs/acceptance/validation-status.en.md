# Validation Summary

[简体中文](validation-status.md) · [Documentation index](../README.en.md) · [Live runs and read-only checks](opening-runs.en.md) · [Query strategy](../thread-query-strategy.en.md)

## Automated checks

Offline tests, type checking, and release bundle launch/upgrade checks cover code paths and packaging without using real university accounts, and do not substitute for live opening runs. See [Checks and standalone packaging](../development.en.md#checks-and-standalone-packaging).

## Maintainer live runs

- [December 1](opening-runs.en.md#2026-12-01): The new version's first request passed the university's opening check, but the account did not receive a success receipt due to a violation restriction. Subsequent restriction handling is recorded in [ADR-0021](../adr/0021-submission-restriction-and-rate-limit.en.md).
- [November 24](opening-runs.en.md#2026-11-24): Two single-account bookings under that version received complete success receipts.
- [November 7 read-only checks](opening-runs.en.md#2026-11-07-read-only-checks) and [November 21 read-only comparison](opening-runs.en.md#2026-11-21-read-only-comparison) record controlled fault injection and recovery; they do not represent real submissions or natural session expiration. Success criteria and evidence are recorded in [ADR-0018](../adr/0018-opening-gate-and-reservation-signals.en.md).

On the next authorized live run, prioritize recording complete success receipts on the current version, post-booking phase exit, natural session-expiration recovery, and multi-account concurrency. Whenever the university refuses service, record the response and local handling without bypassing restrictions. For upgrades and backups, see [Updating an existing deployment](../web.en.md#updating-an-existing-deployment).
