# Developer Guide

[简体中文](development.md) · [Documentation index](README.en.md) · [Project conventions](../AGENTS.md) · [Domain guide](agents/domain.en.md)

## Running from source

Install Python 3.12 and [uv](https://docs.astral.sh/uv/), sync locked dependencies in the repository root, and launch the console:

```sh
git clone https://github.com/muzijin701/seu-lecture-reserve-http.git
cd seu-lecture-reserve-http
uv sync --locked
uv run --locked seu-reserve
```

Running from source uses `~/.seu-reserve/` by default. To give a development instance its own data directory, pass `--data-dir` (for example `uv run --locked seu-reserve --data-dir ./dev-data`, and check paths first with `--paths`). [Data directory requirements](web.en.md#data-directory-location)

## Checks and standalone packaging

```sh
uv run --locked mypy seu_reserve
uv run --locked pytest -q
uv run --locked --with "pyinstaller>=6.10" python scripts/build_release.py
```

`mypy` runs static type checks and `pytest` runs the offline regression suite. Local builds write to a private staging directory, verify the archive (without `data/`) and checksum, and replace `dist/` atomically; failures preserve the previous usable artifacts. **Rebuilding clears any data inside the old `dist/` directory**: back up any files stored inside `dist/` (from older versions or `--data-dir`) before rebuilding. [Architecture decision](adr/0027-single-user-data-directory-and-release-alignment.en.md)

After building a local archive, run `uv run --locked python -m scripts.check_release smoke`. It verifies inside a temporary directory that the unpacked archive contains no `data/`, read-only `--version`/`-v`/`--paths` queries work without creating files, `--data-dir` and default launches succeed, and script installation and upgrade replacement preserve user data. The release workflow verifies all four targets (Windows `x86_64`, macOS `arm64`, Linux `x86_64`, Linux `arm64`) plus version/`CHANGELOG` guards before publishing; Scoop and Homebrew manifests are then updated using the published version, asset URLs, and checksums.

## Live maintainer acceptance

Offline regression tests and release package checks do not prove real university reservations succeed. Booking behavior is governed by live university responses. Creating or canceling real reservations requires authorization. Live opening validation records captcha readiness, submission timestamps, university confirmation, and failure recovery. [Live evidence](agents/domain.en.md#live-evidence)

## OCR selection and offline comparison

The project continues using the locked default `ddddocr` model. An offline local comparison on 2026-11-12 across 423 deduplicated historical images (from 1,037 legacy source images) showed: on 14 filename candidate labels and 81 independent AI visual reviews (71 clear samples after excluding 10 ambiguous images), the current default model matched `11/14` and `49/71` versus `8/14` and `33/71` for RapidOCR English PP-OCRv5 mobile, with warm local inference averaging ~4.17 ms versus ~16.79 ms.

Because those labels are not verified human ground truth and university rejections cannot be attributed solely to OCR, current evidence does not justify replacing the default model. Re-evaluate only after reliable ground truth is collected (the findings above are archived here and do not depend on the Git-ignored `state/` directory).
