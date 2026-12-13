"""Regression tests for the release artifact gate (no real builds or network)."""

import hashlib
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
VERSION = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['project']['version']
ARTIFACTS = {
    'release-windows-x86_64': f'seu-reserve-{VERSION}-windows-x86_64.zip',
    'release-macos-arm64': f'seu-reserve-{VERSION}-macos-arm64.tar.gz',
    'release-linux-x86_64': f'seu-reserve-{VERSION}-linux-x86_64.tar.gz',
    'release-linux-arm64': f'seu-reserve-{VERSION}-linux-arm64.tar.gz',
}
CHECKSUMS = 'SHA256SUMS.txt'


def checksum_line(path: Path) -> str:
    return f'{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}'


def fixture_artifacts(root: Path) -> Path:
    source = root / 'artifacts'
    source.mkdir()
    for group_name, name in ARTIFACTS.items():
        group = source / group_name
        group.mkdir()
        archive = group / name
        archive.write_bytes(group_name.encode('ascii'))
        (group / CHECKSUMS).write_text(checksum_line(archive) + '\n', encoding='utf-8')
    return source


def run_collector(source: Path, output: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, '-B', '-m', 'scripts.check_release', 'collect', str(source), str(output)],
        cwd=ROOT, capture_output=True, text=True, timeout=15,
    )


def test_complete_release_copies_four_verified_archives(tmp_path: Path) -> None:
    source = fixture_artifacts(tmp_path)
    output = tmp_path / 'publication'
    result = run_collector(source, output)
    assert result.returncode == 0, result.stderr
    assert {path.name for path in output.iterdir()} == {CHECKSUMS, *ARTIFACTS.values()}
    assert (output / CHECKSUMS).read_text(encoding='utf-8').splitlines() == sorted(
        checksum_line(output / name) for name in ARTIFACTS.values()
    )


@pytest.mark.parametrize(('problem', 'failure'), (
    ('missing', 'must contain only'), ('extra', 'must contain only'), ('corrupt', 'Invalid SHA-256'),
))
def test_incomplete_or_corrupt_release_cannot_be_collected(tmp_path: Path, problem: str, failure: str) -> None:
    source = fixture_artifacts(tmp_path)
    output = tmp_path / 'publication'
    group = source / 'release-windows-x86_64'
    if problem == 'missing':
        (group / CHECKSUMS).unlink()
    elif problem == 'extra':
        (group / 'unexpected.zip').touch()
    else:
        (group / ARTIFACTS[group.name]).write_bytes(b'corrupt')
    result = run_collector(source, output)
    assert result.returncode != 0
    assert failure in result.stderr
    assert not output.exists()
