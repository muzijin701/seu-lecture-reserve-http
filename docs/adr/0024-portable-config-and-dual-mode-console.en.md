---
status: accepted
---

# Portable-First Data Directory, `config.json`, and Dual Runtime Modes

[简体中文](0024-portable-config-and-dual-mode-console.md) · [Documentation index](../README.en.md) · [Glossary](../../GLOSSARY.en.md) · [Configuration and troubleshooting](../user-guide.en.md) · [Web console and deployment](../web.en.md)

Symlink handling and directory-resolution failure behavior were later revised by [ADR-0025](0025-strict-portable-lock-and-guarded-release.en.md).

Earlier versions relied on a working-directory `.env`, a `state/` directory, the `seu-reserve-web` entry point, and mandatory admin sign-in—hindering zero-config single-machine use and leaving globally installed binaries and web-based global settings (SMTP, fallback gateway, port) without a unified home. This change establishes a **portable-first unified data directory, `config.json` as the single configuration source, dual local/server runtime modes**, and the streamlined single **`seu-reserve`** command.

## Decision

- **Explicit dual runtime modes and security guardrails**:
  - **`local` (local mode, default)**: Targeted at single-machine users; enforces loopback-only binding (`127.0.0.1`, `localhost`, or `::1`, refusing to start on non-loopback addresses) and hides the sign-in page and sign-out button. On startup, generates a per-process random token and prints a clickable **launch link** (`http://127.0.0.1:<port>/?token=<token>`); visiting it exchanges the token for an `HttpOnly; SameSite=Strict` session cookie and `303`-redirects to `/`, while checking the `Host` header allows only loopback hosts to prevent DNS rebinding; if the default port is busy, automatically increments to the next free port.
  - **`server` (server mode)**: Targeted at trusted LAN or VPN deployments; listens on `0.0.0.0` by default, binds the configured port strictly, and requires a non-empty, valid `admins` map—failing closed on missing admin config rather than silently downgrading to passwordless access.
- **Two-tier data directory selection and program/data separation (no `--data-dir` flag)**:
  - All local persistent files (`config.json`, `accounts.sqlite3`, `manager.lock`, `accounts/<id>/`) live in one **data directory**, resolved in order (removing OS standard-dir fallbacks; failing startup if neither tier is writable):
    1. **Portable directory**: A writable `data/` directory beside the executable (enabled when extracting a GitHub Releases portable archive or keeping `data/` in a source checkout root).
    2. **User directory**: `~/.seu-reserve` under the user's home directory (nonexistent with writable home, or existing and writable).
  - Outside GitHub Releases portable archives, Scoop, Homebrew, and the one-line install scripts **separate program files from user data**: binaries install into the package manager or user program path (Windows `%LOCALAPPDATA%\Programs\seu-reserve`, macOS/Linux `~/.local/share/seu-reserve`) with the bundled `data/` removed, storing all user data in `~/.seu-reserve` to prevent upgrade overwrites or package-manager conflicts.
  - Explicitly **drops compatibility with legacy `.env` and `state/` directories** with no automatic reading or migration, and drops the `uv tool` install channel.
- **`config.json` single source of truth and web sync**:
  - Completely removes `.env`, business environment variables, and the `python-dotenv` dependency; first launch generates version-1 `config.json` and validates strictly (rejecting unknown fields and duplicate keys).
  - Adds a "System Settings" modal in the sidebar displaying read-only runtime mode and data directory path, and allowing online editing of `smtp`, `vpn_ip`, and `port` with atomic writes back to `config.json` (plus digest-based overwrite-conflict checks); saving `smtp` / `vpn_ip` hot-reloads memory and safely restarts affected running accounts immediately, while `port` prompts for restart; `mode`, `host`, and `admins` remain editable only in `config.json` (with `--hash-password`) to prevent accidental remote exposure without authentication from the UI.
- **Streamlined CLI entry point and frozen multiprocessing support**:
  - Converges on the single command **`seu-reserve`** (replacing `seu-reserve-web`) with only four standard flags—`--help`, `--version`, `--open`, and `--hash-password`—removing `--config`, `--data-dir`, `--server`, `--host`, and `--port` to eliminate dual-source conflicts between CLI flags and `config.json`; calls `multiprocessing.freeze_support()` at startup for standalone bundled multiprocessing.

## Alternatives rejected

- **Fully unauthenticated local mode without a launch token**: While allowing direct typing of the URL, malicious web pages or local scripts on the same machine could read personal activity snapshots via DNS rebinding and unauthenticated requests; exchanging a launch link for a cookie protects local privacy at zero extra user effort.
- **Keeping `--data-dir` / `--server` / `--host` / `--port` CLI overrides**: Creates a split source of truth between CLI flags and web writes to `config.json`, so all global settings consolidate into `config.json`.
- **Keeping `.env` or environment-variable fallback**: Masks online edits to `config.json` and adds deployment mental overhead.

## Validation boundaries

- Offline regressions cover: two-tier data directory resolution (including portable symlinks/junctions, `~/.seu-reserve`, and `invalid_data_directory` without fallback), `config.json` validation and version conflicts, local token-to-cookie exchange and DNS-rebinding `Host` checks, port-conflict auto-increment, `GET`/`PUT /api/settings` hot restarts and password non-echo, and streamlined CLI flag validation.
- Per-platform standalone archives and Scoop/Homebrew manifests are validated on real targets in the next stage.
