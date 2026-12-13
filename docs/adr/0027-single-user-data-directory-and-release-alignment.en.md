---
status: accepted
---

# Single User Data Directory, In-Place Config Upgrade, Permissions, and Linux ARM64

[简体中文](0027-single-user-data-directory-and-release-alignment.md) · [Documentation index](../README.en.md) · [Glossary](../../GLOSSARY.en.md) · [Data directory location](../web.en.md#data-directory-location)

This decision supersedes the portable data-directory rules and `dist/` portable-data guard from [ADR-0024](0024-portable-config-and-dual-mode-console.en.md) and [ADR-0025](0025-strict-portable-lock-and-guarded-release.en.md), and updates the log rotation threshold and timing from [ADR-0022](0022-streamlined-logging-and-diagnostics.en.md).

Shipping an empty `data/` directory inside release archives caused unpacked copies and package-manager installs to read different data directories, while CLI flags, file permissions, and log rotation thresholds diverged across sibling tools.

## Decisions

- **Abolish portable mode and default to `~/.seu-reserve/`**: Unpacked bundles, script installs, Scoop/Homebrew installs, and source launches all default to `~/.seu-reserve/`. Release archives no longer include `data/`, portable `data/` and `pyproject.toml`/`site-packages` detection are removed, and `DataSource` dual mode is removed. Legacy portable `data/` folders are migrated manually by the user after stopping and backing up; the app never scans or moves them automatically.
- **Explicit `--data-dir` and read-only CLI queries**: Override the data directory per run only via `--data-dir <path>` (no parallel environment variable), resolving relative paths from the current working directory. Symlinks and Windows reparse points are rejected and invalid/unwritable directories fail closed without falling back to `~/.seu-reserve/`. Support `--help`/`-h`, `--version`/`-v` (reading single-source `seu_reserve.__version__`), and `--paths`; read-only queries print directly to stdout and exit 0 without creating directories/files/probes, acquiring locks, upgrading config, or changing permissions.
- **Config schema `version: 2` and atomic in-place upgrade**: `version` is an independent integer schema version. Missing files generate `version: 2`. On normal startup, valid `version: 1` configs are validated, converted in memory to `version: 2`, validated, and atomically replaced in place with no backup file. `version: 2` files are read without rewriting, and unknown higher versions (`> 2`) fail closed untouched with an upgrade prompt. Invalid configs remain untouched and report file path, line/column or key name, and recovery guidance.
- **OS account isolation and `0o700`/`0o600` permissions**: Fix `open_nofollow` default mode to `0o600`. On macOS/Linux, create sensitive directories at `0o700` and sensitive files at `0o600`, tightening overly broad existing app-owned files on normal startup without following symlinks. On Windows, rely on home-directory isolation and print a clear permission reminder on normal startup when `--data-dir` points outside the user's home directory.
- **Unified 1 MiB runtime log rotation**: Rotate both `diagnostics.jsonl` and `runner.log` atomically at runtime at 1 MiB into a single `.prev` backup while rejecting symlinks and Windows reparse points, leaving `confirmed_reservations` in `task.json` untouched.
- **Shared data-free archives and Linux ARM64**: Add `linux-arm64` (`ubuntu-24.04-arm`) to the release matrix; stage and atomically replace `dist/` in `build_release.py`; convert `install.ps1` to LF with Windows ARM64 x64-emulation fallback; pin all workflow runners and third-party Actions to full 40-char commit SHAs; and verify `__version__` parity plus bilingual `CHANGELOG` extraction in the Release `guard` job.

## Trade-offs

- Moving an unpacked folder no longer carries user data beside the binary; isolated instances use `--data-dir <path>` explicitly in exchange for consistent data across all installation channels.
- Skipping automatic migration avoids overwriting existing `~/.seu-reserve/` data and keeps user backups explicit.
