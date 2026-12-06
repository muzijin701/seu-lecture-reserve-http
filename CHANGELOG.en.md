# Changelog

[简体中文](CHANGELOG.md)

## [Unreleased]

- Complete bilingual user and core documentation, rename `docs/usage*.md` to `docs/user-guide*.md`, and remove an unredacted local screenshot.
- Harden `install.sh` and `install.ps1` against symlinks, reparse points, and directory-over-symlink collisions, and surface rollback failures explicitly.
- Add `.gitattributes`, a bug report template with a redaction notice, a cross-platform `ci.yml` workflow, and `license = "MIT"` in `pyproject.toml`.
- Update `release.yml` to extract version-specific Chinese-then-English release notes from the bilingual changelogs and title releases `seu-reserve v<version>`.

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
