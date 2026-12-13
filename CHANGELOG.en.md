# Changelog

[简体中文](CHANGELOG.md)

## [0.2.0] - 2026-12-13

### Breaking changes

- **Remove portable mode (`data/`) and unify the default data directory to `~/.seu-reserve/`**: Unpacked bundles, script installs, Scoop/Homebrew installs, and source launches all default to `~/.seu-reserve/`. Release archives no longer bundle `data/`, and manually creating `data/` next to the binary does not change the data location. Use `--data-dir <path>` when you need an isolated directory or multiple instances.
  - **Manual migration from legacy portable `data/`**: Users already using `~/.seu-reserve/` do not need to move anything. If your previous data lives in a `data/` folder beside the executable (`config.json`, `accounts.sqlite3`, `accounts/`), stop the older version first, back up the old `data/` folder (and back up `~/.seu-reserve/` separately if both contain data), copy the files you want to keep into `~/.seu-reserve/`, verify the new release starts and shows your accounts normally, and then decide whether to delete the old program folder. The new version never scans, moves, or deletes legacy `data/`.
- **Upgrade `config.json` schema to `version: 2`**: `version` is an independent integer config schema version decoupled from the app release version. On normal startup, valid legacy `version: 1` configs are validated, converted in memory to `version: 2`, and atomically replaced in place (no backup file created). `version: 2` files are read without rewriting, and unknown higher versions (`> 2`) fail closed without touching the file.
- **Atomic full replacement of `dist/`**: Running `scripts/build_release.py` stages and validates the build before atomically replacing `dist/`, without preserving portable user data inside old `dist/` folders. Back up any data stored inside `dist/` before rebuilding.

### Added and improved

- **CLI flags and read-only queries**: Add `--data-dir <path>` (relative paths resolve from the current working directory; symlinks and Windows reparse points are rejected without falling back to `~/.seu-reserve/`), `--paths` (prints program directory, data directory, config path, and log paths before first run and even when `config.json` is malformed), and `-v`. `--help`/`-h`, `--version`/`-v`, and `--paths` never create directories/files, acquire locks, upgrade config, or change permissions.
- **Linux ARM64 release bundle**: Add `linux-arm64.tar.gz` alongside `windows-x86_64.zip`, `macos-arm64.tar.gz`, and `linux-x86_64.tar.gz`, verified with SHA-256 checksums and build provenance attestations.
- **Permissions and file safety**: Tighten `open_nofollow` default file creation mode from `0o666` to `0o600`; create and tighten app-owned sensitive directories (`0o700`) and files (`0o600`) on macOS/Linux during normal startup without following symlinks; emit a clear directory-permission reminder on Windows when `--data-dir` points outside the user's home directory.
- **Unified 1 MiB runtime log rotation**: Rotate both `diagnostics.jsonl` (lowered from 2 MiB to 1 MiB) and `runner.log` atomically at runtime into a single `.prev` backup at 1 MiB, rejecting symlinks and Windows reparse points while keeping `confirmed_reservations` in `task.json` untouched.
- **Installers, workflows, and documentation**: Convert `install.ps1` to LF, add Windows ARM64 fallback to `windows-x86_64.zip` with notice when x64 emulation is supported, remove `data/` deletion from `install.ps1` and `install.sh`, and print program directory, data directory, and run examples upon completion. Pin CI and Release runners and third-party Actions to full 40-char commit SHAs, and check `__version__` parity plus bilingual `CHANGELOG` extraction in the Release `guard` job.
- **Maintenance**: Complete bilingual user and core docs, rename `docs/usage*.md` to `docs/user-guide*.md`, remove an unredacted local screenshot, add `.gitattributes`, a bug report template with redaction guidance, and `license = "MIT"` in `pyproject.toml`.

## [v0.1.1] (2026-12-03)

### Breaking changes

- A `data/` entry beside the executable strictly locks portable mode. Startup fails with `invalid_data_directory` if `data/` is a symlink, Windows junction, non-directory, or unwritable, instead of silently falling back to `~/.seu-reserve`. Stop the program and back up your data directory before upgrading, make sure portable `data/` is a regular writable directory, or move `data/` away to use installed mode.

### Fixes and improvements

- Keep redirected Windows console startup output encoded as UTF-8.
- Stage and verify local release builds in a sibling directory before replacing `dist/`, refusing to overwrite non-empty portable `data/` directories.
- Add `scripts/check_release.py` to smoke-test portable launch, installation, upgrades, and multi-platform SHA-256 collection, and add tag/commit guards and build provenance attestation to `release.yml`.
- Refine the web console UI and documentation, add a redacted console screenshot, and remove redundant in-repo Scoop and Homebrew templates.

## [v0.1.0] (2026-12-02)

- First standalone release of `seu-reserve`, providing a dual-mode local/server web console with multi-account management, lecture filtering, conflict avoidance, and opening-time preparation.
- Consolidate global settings into `config.json` inside a single data directory (replacing legacy `.env` and `state/`), supporting portable mode (`data/`) and installed mode (`~/.seu-reserve`).
- Ship standalone archives for Windows x86-64, macOS Apple silicon, and Linux x86-64 alongside installer scripts and Scoop/Homebrew support.
- Fix cross-platform JavaScript MIME type handling and CI test portability.
