"""Unit tests for bilingual changelog release note extraction."""

import importlib
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def extractor(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT))
    return importlib.import_module("scripts.extract_release_notes")


def write_changelogs(directory: Path, chinese: str, english: str) -> None:
    (directory / "CHANGELOG.md").write_text(chinese, encoding="utf-8")
    (directory / "CHANGELOG.en.md").write_text(english, encoding="utf-8")


def test_extract_release_notes_keeps_only_the_exact_version_in_language_order(
    tmp_path: Path,
    extractor,
) -> None:
    write_changelogs(
        tmp_path,
        "# 更新日志\n\n## [Unreleased]\n\n- 未发布\n\n"
        "## [v0.1.10] (2026-12-04)\n\n- 较新版本\n\n"
        "## [v0.1.1] (2026-12-03)\n\n### 修复\n\n- 修复发布流程\n\n"
        "## [v0.1.0] (2026-12-02)\n\n- 旧版本\n",
        "# Changelog\n\n## [v0.1.1] (2026-12-03)\n\n### Fixes\n\n- Fix releases\n",
    )

    assert extractor.release_notes("v0.1.1", tmp_path) == (
        "## 简体中文\n\n### 修复\n\n- 修复发布流程\n\n"
        "## English\n\n### Fixes\n\n- Fix releases\n"
    )


@pytest.mark.parametrize(
    "english",
    [
        "## [v0.1.10] (2026-12-04)\n\n- Newer version\n",
        "## [v0.1.1] (2026-12-03)\n\n",
        "## [v0.1.1] (2026-12-03)\n\n- First\n\n"
        "## [v0.1.1] (2026-12-03)\n\n- Duplicate\n",
    ],
    ids=["missing", "empty", "duplicate"],
)
def test_extract_release_notes_rejects_invalid_sections(
    tmp_path: Path,
    english: str,
    extractor,
) -> None:
    write_changelogs(tmp_path, "## [v0.1.1] (2026-12-03)\n\n- 修复发布流程\n", english)

    with pytest.raises(ValueError, match=r"CHANGELOG\.en\.md: .* v0\.1\.1"):
        extractor.release_notes("v0.1.1", tmp_path)


def test_extract_release_notes_cli_outputs_repository_v0_1_1(tmp_path: Path) -> None:
    output = tmp_path / "release-notes.md"
    result = subprocess.run(
        [sys.executable, "-B", "scripts/extract_release_notes.py", "v0.1.1", "--output", str(output)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    notes = output.read_text(encoding="utf-8")
    assert notes.startswith("## 简体中文\n\n")
    assert "\n\n## English\n\n" in notes
    assert "invalid_data_directory" in notes


def test_extract_release_notes_cli_outputs_repository_v0_2_0(tmp_path: Path) -> None:
    output = tmp_path / "release-notes-020.md"
    result = subprocess.run(
        [sys.executable, "-B", "scripts/extract_release_notes.py", "v0.2.0", "--output", str(output)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    notes = output.read_text(encoding="utf-8")
    assert notes.startswith("## 简体中文\n\n")
    assert "\n\n## English\n\n" in notes
    assert "--data-dir" in notes
    assert "Linux ARM64" in notes
