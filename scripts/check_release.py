"""Check a release archive locally and verify all platform artifacts before publishing."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

from scripts.build_release import ROOT, _platform_tag, _read_version

PLATFORMS = {
    'windows-x86_64': 'zip',
    'macos-arm64': 'tar.gz',
    'linux-x86_64': 'tar.gz',
}
CHECKSUMS = 'SHA256SUMS.txt'


def asset_name(version: str, target: str) -> str:
    return f'seu-reserve-{version}-{target}.{PLATFORMS[target]}'


def sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def collect(source: Path, destination: Path, version: str) -> None:
    expected_dirs = {f'release-{target}' for target in PLATFORMS}
    if {path.name for path in source.iterdir()} != expected_dirs:
        raise ValueError(f'Expected exactly these platform artifact groups: {sorted(expected_dirs)}')

    verified = []
    for target in PLATFORMS:
        group = source / f'release-{target}'
        name = asset_name(version, target)
        if {path.name for path in group.iterdir()} != {name, CHECKSUMS}:
            raise ValueError(f'{group.name} must contain only {name} and {CHECKSUMS}')

        archive = group / name
        checksum_line = f'{sha256(archive)}  {name}'
        if (group / CHECKSUMS).read_text(encoding='utf-8').splitlines() != [checksum_line]:
            raise ValueError(f'Invalid SHA-256 for {name}')
        verified.append((archive, checksum_line))

    destination.mkdir()
    for archive, _ in verified:
        shutil.copyfile(archive, destination / archive.name)
    # Verify the exact copies that will be attested and uploaded.
    for archive, line in verified:
        if f'{sha256(destination / archive.name)}  {archive.name}' != line:
            raise ValueError(f'Copied archive does not match: {archive.name}')
    (destination / CHECKSUMS).write_text(
        '\n'.join(sorted(line for _, line in verified)) + '\n', encoding='utf-8',
    )


def check_start(binary: Path, env: dict[str, str], log: Path, data: Path) -> None:
    with log.open('wb') as output:
        with subprocess.Popen(
            [str(binary)], cwd=binary.parent, env=env,
            stdout=output, stderr=subprocess.STDOUT,
        ) as process:
            try:
                deadline = time.monotonic() + 30
                while process.poll() is None and time.monotonic() < deadline:
                    address = re.search(rb'http://127\.0\.0\.1:(\d+)/\?token=', log.read_bytes())
                    if address:
                        connection = http.client.HTTPConnection(
                            '127.0.0.1', int(address.group(1)), timeout=1,
                        )
                        try:
                            connection.request('GET', '/')
                            response = connection.getresponse()
                            if response.status == 200 and response.getheader('Content-Type', '').startswith('text/html'):
                                if not (data / 'config.json').is_file():
                                    raise ValueError('Startup did not create the expected config.json')
                                return
                        except (OSError, http.client.HTTPException):
                            pass
                        finally:
                            connection.close()
                    time.sleep(0.2)
                detail = re.sub(rb'(?<=token=)[A-Za-z0-9_-]+', b'[redacted]', log.read_bytes())
                tail = detail.decode('utf-8', errors='replace')[-1500:].strip()
                raise ValueError(f'The local web console did not start (exit={process.poll()}): {tail}')
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=8)


def run_smoke() -> None:
    version = _read_version()
    target = _platform_tag()
    archive = ROOT / 'dist' / asset_name(version, target)
    windows = target.startswith('windows-')
    executable = 'seu-reserve.exe' if windows else 'seu-reserve'

    with tempfile.TemporaryDirectory(prefix='seu-reserve-smoke-') as temporary:
        tmp = Path(temporary).resolve()
        home = tmp / 'home'
        portable = tmp / 'portable'
        installed = tmp / 'installed'
        home.mkdir()
        portable.mkdir()

        if windows:
            with zipfile.ZipFile(archive) as package:
                package.extractall(portable)
        else:
            with tarfile.open(archive) as package:
                package.extractall(portable, filter='data')

        if (portable / 'LICENSE').read_bytes() != (ROOT / 'LICENSE').read_bytes():
            raise ValueError('The release archive must include the project license')

        portable_data = portable / 'data'
        if not portable_data.is_dir() or any(portable_data.iterdir()):
            raise ValueError('The release archive must include an empty data/ directory')

        env = {
            **os.environ, 'HOME': str(home), 'USERPROFILE': str(home), 'PYTHONUTF8': '1',
            'SEU_RESERVE_INSTALL_DIR': str(installed), 'SEU_RESERVE_BIN_DIR': str(tmp / 'bin'),
            'SEU_RESERVE_ARCHIVE': str(archive), 'SEU_RESERVE_NO_MODIFY_PATH': '1',
        }
        version_result = subprocess.run(
            [str(portable / executable), '--version'], check=True, timeout=30,
            text=True, capture_output=True, env=env,
        )
        if version_result.stdout.strip() != f'seu-reserve {version}':
            raise ValueError('Packaged executable version does not match pyproject.toml')
        subprocess.run([str(portable / executable), '--help'], check=True, timeout=30, env=env)
        home_data = home / '.seu-reserve'
        check_start(portable / executable, env, tmp / 'portable.log', portable_data)
        if home_data.exists():
            raise ValueError('Portable startup unexpectedly wrote to the installed data directory')

        command = (
            ['pwsh', '-NoProfile', '-File', str(ROOT / 'install.ps1')]
            if windows else ['sh', str(ROOT / 'install.sh')]
        )
        subprocess.run(command, env=env, check=True, timeout=120)
        if (installed / 'data').exists():
            raise ValueError('The installed package unexpectedly contains a portable data directory')

        check_start(installed / executable, env, tmp / 'installed.log', home_data)
        config = home_data / 'config.json'
        before = config.read_bytes()
        sentinel = home_data / 'keep-on-upgrade.txt'
        sentinel.write_text('preserve my data', encoding='utf-8')
        install_marker = installed / '.seu-reserve-install'
        old_marker = 'disposable old installation'
        install_marker.write_text(old_marker, encoding='utf-8')

        subprocess.run(command, env=env, check=True, timeout=120)
        if install_marker.read_text(encoding='utf-8').strip() == old_marker:
            raise ValueError('The upgrade did not replace the old installation')
        if (installed / 'data').exists():
            raise ValueError('The upgrade unexpectedly recreated a portable data directory')
        if (installed / 'LICENSE').read_bytes() != (ROOT / 'LICENSE').read_bytes():
            raise ValueError('The updated installation must retain the project license')

        check_start(installed / executable, env, tmp / 'upgraded.log', home_data)
        if sentinel.read_text(encoding='utf-8') != 'preserve my data' or config.read_bytes() != before:
            raise ValueError('The upgrade changed existing user data')
        print(f'{target}: portable startup and installed startup/upgrade verified')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('smoke')
    collector = commands.add_parser('collect')
    collector.add_argument('source', type=Path)
    collector.add_argument('destination', type=Path)
    args = parser.parse_args()
    if args.command == 'smoke':
        run_smoke()
    else:
        collect(args.source, args.destination, _read_version())
