---
status: accepted
---

# Strict Portable Directory Lock and Guarded GitHub Release Verification

[简体中文](0025-strict-portable-lock-and-guarded-release.md) · [Documentation index](../README.en.md) · [Glossary](../../GLOSSARY.en.md) · [Data directory location](../web.en.md#data-directory-location)

The portable-mode directory rules and `dist/` portable-data guard were later superseded by [ADR-0027](0027-single-user-data-directory-and-release-alignment.en.md).

[ADR-0024](0024-portable-config-and-dual-mode-console.en.md) established portable-directory precedence. Previously, the implementation allowed `data/` to point to a symlink or Windows directory junction and fell back to `~/.seu-reserve` when `data/` was unwritable, risking silently opening a different set of accounts and settings when portable data was unavailable. The release pipeline also needed safeguards protecting published archives and checksums for an existing tag.

## Decision

- **Any `data/` entry locks portable mode.** Standalone binaries check the directory containing the executable; source launches check a project root containing `pyproject.toml` outside `site-packages` and `dist-packages`. Inspection uses `lstat()` and rejects symlinks (including broken links), Windows reparse points (including directory junctions), non-directory entries, and unwritable directories. If the entry exists but is invalid, or if permission or other OS errors occur during inspection, startup stops with `invalid_data_directory`.
- **Installed mode uses `~/.seu-reserve`.** Installed mode activates only when portable inspection is skipped or confirms `data/` does not exist. An existing directory must be a regular writable directory; if it does not yet exist, the user's home directory must be a regular writable directory.
- **Validate, build, and publish per tag.** Pushing a `v*` tag or manually providing an existing `tag` triggers GitHub Actions. Before building, the workflow validates the tag regex `^v\d+\.\d+\.\d+(?:[-.][0-9A-Za-z.]+)?$`, verifies `pyproject.toml`'s version at the tagged commit, and rejects tags that already have a published public Release. Workflows for the same tag run serially; both build and publish jobs check out that tag and verify the resolved commit.
- **Stage and verify builds before replacing the output directory.** Each build runs inside a private staging directory on the same filesystem as `dist/` so intermediate files and older versions never mix into fresh output. Only after confirming archive, license, empty portable directory, and checksum integrity is `dist/` replaced atomically. On replacement failure, the original directory is restored; if the OS blocks restoration, the backup is preserved and its path reported. If existing output contains non-empty portable user data or symlinks/reparse points, replacement is refused until the user moves real data outside the repository.
- **Publish verified public Releases.** Before publishing, re-check that no public Release already exists and clean up any unpublished draft for the same tag. Generate build provenance attestations for all platform archives and merged `SHA256SUMS.txt`, then upload assets and publish the Release via GitHub CLI with generated release notes. Install scripts are served directly from the repository.

## Trade-offs

- Stopping startup on an invalid portable directory forces fixing the directory first and prevents silently writing settings to a different data set. Install channels select installed mode by removing the empty `data/` directory shipped inside the portable bundle.
- Avoiding in-place file-by-file overwrites removes stale files on a successful rebuild while keeping prior usable artifacts on failure; this uses extra staging disk space compared to writing directly into `dist/`, but never hands half-built files to the release workflow.
- Published Releases keep their original assets and checksums immutable; fixing a release requires a new version tag, while unpublished drafts left by interrupted uploads are cleaned up automatically when retrying the same tag.
