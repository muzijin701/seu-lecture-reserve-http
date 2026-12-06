---
status: accepted
---

# Converge on a Web-Only Console Entry Point (Remove Reservation CLI Mode)

[简体中文](0023-web-only-console.md) · [Documentation index](../README.en.md) · [Glossary](../../GLOSSARY.en.md) · [Configuration and troubleshooting](../user-guide.en.md) · [Web console and deployment](../web.en.md)

The multi-account HTTP console has become the sole practical entry point; the legacy reservation CLI `seu-reserve` (`seu_reserve/cli.py`)—along with its `--account`, `--check`, `--status`, `--test-mail`, and `--new-task` modes and 14 early single-account `.env` keys—duplicated the console's runtime model and troubleshooting UI while leaving multiple read-only and compatibility branches inside `app.run()`. With user confirmation, the project converged on a web-only console entry point.

## Decision

- **Remove the `seu-reserve` CLI and `seu_reserve/cli.py`**:
  - Delete the `seu-reserve` script entry in `pyproject.toml` and the entire `seu_reserve/cli.py` module, keeping `seu-reserve-web` (supporting `--config` and `--hash-password`) as the single command entry point so existing Linux `systemd` services and admin password hashing workflows remain unchanged.
  - Move shared `.env` parser `configuration_from()` and data-root resolver `data_root_from()` into `seu_reserve/web.py` returning a shared environment dict directly; lift OCR loader `load_recognizer()` to the top level of `seu_reserve/app.py` for reuse by `manager.py` and the engine.
- **Clean up CLI-only branches in `app.run()`**:
  - Remove `check_only` and `new_task` parameters and related branches; status inspection, test emails, and read-only observation are handled uniformly by the console UI and worker processes.
  - Retain underlying file locks (`manager.lock`, `task.lock`, and `state_in_use` / `external_running` detection) to prevent concurrent writes to the same data directory or account state; change UI and log comments from "CLI running" to generic "in use by another process".
- **Tighten the `.env` allowlist and drop `SEU_STATE_DIR` fallback**:
  - Restrict allowed `.env` keys strictly to the 10 console and shared keys from `.env.example`: `SEU_WEB_ADMINS`, `SEU_WEB_HOST`, `SEU_WEB_PORT`, `SEU_DATA_DIR`, `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `MAIL_FROM`, `SEU_VPN_IP`.
  - Remove 14 legacy single-account and scheduling environment variables (`SEU_CARD_NUMBER`, `SEU_USERNAME`, `SEU_PASSWORD`, `SEU_PREFERRED_LECTURES`, `SEU_REQUIRED_CATEGORIES`, `SEU_PREFERRED_CAMPUS`, `SEU_ENABLE_ONLINE`, `SEU_ENABLE_OFFLINE`, `SEU_STATE_DIR`, `SEU_MAIL_SUCCESS`, `MAIL_TO`, `SEU_CAPTCHA_PREFETCH`, `SEU_PREWARM`, `SEU_TRUST_DEVICE`), rejecting any unlisted key with `unknown_configuration_key`; `data_root_from()` defaults to `SEU_DATA_DIR` (or `state` when unset) without falling back to `SEU_STATE_DIR`.
- **Unify terminology and preserve documentation split**:
  - Remove the transitional term "managed university account" in the [Glossary](../../GLOSSARY.en.md), standardizing on "university account".
  - Preserve the two-document split between the [user guide](../user-guide.en.md) and [Web console and deployment](../web.en.md), removing only residual reservation CLI instructions and legacy variables to avoid breaking links.

## Alternatives rejected

- **Keep `--check` and `--status` as read-only CLI troubleshooting tools**: Although they allow running a terminal check without starting the web server, the console's Run Log, Activities, My Activities, and API Responses sections plus `task.json` / `diagnostics.jsonl` / `runner.log` already cover troubleshooting; keeping them would force `app.run()` to maintain two lifecycle paths and split the operational experience from running workers.
- **Remove `--hash-password` as well**: `systemd` deployments still commonly need password hashes in configuration, and keeping `seu-reserve-web --hash-password` costs almost nothing without introducing reservation logic.

## Validation boundaries

- Offline checks cover: `mypy` static type checks across the converged 12 modules; tests verifying the 10-key config allowlist and rejection of legacy single-account keys, web manager startup and `load_recognizer` usage, privacy redaction, and concurrent lock release regressions (still-relevant config and timezone tests from `test_cli.py` were moved to `tests/test_web.py`).
- Historical acceptance logs referencing removed CLI commands remain untouched and reflect only the versions at those times.
- **Subsequent evolution**: `.env` and the `seu-reserve-web` entry point were further superseded by [ADR-0024](0024-portable-config-and-dual-mode-console.en.md), introducing `config.json`, portable-first data directory selection, dual runtime modes, and the single `seu-reserve` command.
