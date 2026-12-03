"""Build standalone PyInstaller release archives for seu-reserve."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read_version() -> str:
    data = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))
    return str(data['project']['version'])


def _platform_tag() -> str:
    sys_name = platform.system().lower()
    if sys_name == 'darwin':
        sys_name = 'macos'
    machine = platform.machine().lower()
    arch_map = {'amd64': 'x86_64', 'x86_64': 'x86_64', 'arm64': 'arm64', 'aarch64': 'arm64'}
    arch = arch_map.get(machine, machine)
    return f'{sys_name}-{arch}'


def _sha256(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _validate_output(staged: Path, bundle_name: str, filename: str, license_bytes: bytes) -> None:
    archive = staged / filename
    sums = staged / 'SHA256SUMS.txt'
    if {path.name for path in staged.iterdir()} != {bundle_name, filename, sums.name}:
        raise ValueError('Unexpected contents in the new build output')
    if sums.read_text(encoding='utf-8').splitlines() != [f'{_sha256(archive)}  {filename}']:
        raise ValueError('Release archive checksum does not match')
    if filename.endswith('.zip'):
        with zipfile.ZipFile(archive) as package:
            if package.testzip() is not None:
                raise ValueError('Invalid Windows ZIP archive')
            names = package.namelist()
            actual_license = package.read('LICENSE')
        executable = 'seu-reserve.exe'
    else:
        with tarfile.open(archive) as package:
            names = package.getnames()
            license_file = package.extractfile('LICENSE')
            if license_file is None:
                raise ValueError('Release archive license must be a regular file')
            with license_file:
                actual_license = license_file.read()
        executable = 'seu-reserve'
    names = [name.rstrip('/') for name in names]
    if (names.count(executable) != 1 or names.count('LICENSE') != 1
            or names.count('data') != 1 or any(name.startswith('data/') for name in names)
            or actual_license != license_bytes):
        raise ValueError('Release archive must contain the executable, the project license and empty data/')


def _reject_unsafe_path(path: Path, info: os.stat_result) -> None:
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ValueError(f'Cannot replace dist containing a linked or redirected path: {path}')


def _check_old_output(final: Path) -> bool:
    try:
        info = final.lstat()
    except FileNotFoundError:
        return False
    _reject_unsafe_path(final, info)
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f'Build output path is not an ordinary directory: {final}')

    def check_data(data: Path) -> None:
        try:
            data_info = data.lstat()
        except FileNotFoundError:
            return
        _reject_unsafe_path(data, data_info)
        if not stat.S_ISDIR(data_info.st_mode) or any(data.iterdir()):
            raise ValueError(f'Cannot replace dist while portable data exists at {data}; move it out first')

    check_data(final / 'data')
    for entry in final.iterdir():
        entry_info = entry.lstat()
        _reject_unsafe_path(entry, entry_info)
        if stat.S_ISDIR(entry_info.st_mode) and entry.name != 'data':
            check_data(entry / 'data')
    return True


def _replace_output(staged: Path, final: Path, previous: Path) -> None:
    """Install validated output as a unit; never mix new and old files."""
    had_previous = _check_old_output(final)
    try:
        if had_previous:
            final.rename(previous)
        staged.rename(final)
    except BaseException:
        if had_previous and previous.exists() and not final.exists():
            try:
                previous.rename(final)
            except OSError as rollback_error:
                raise RuntimeError(f'Could not restore dist; the previous build is preserved at {previous}') from rollback_error
        raise


def _build_staged(workspace: Path) -> tuple[str, str]:
    version = _read_version()
    tag = _platform_tag()
    bundle_name = f'seu-reserve-{version}-{tag}'
    work_dir = workspace / 'work'
    stage_dir = workspace / 'stage'
    output = workspace / 'output'
    output.mkdir()

    entry_script = workspace / '_entry.py'
    entry_script.write_text(
        'import multiprocessing\n'
        'from seu_reserve.web import main\n\n'
        "if __name__ == '__main__':\n"
        '    multiprocessing.freeze_support()\n'
        '    raise SystemExit(main())\n',
        encoding='utf-8',
    )

    import ddddocr
    onnx_path = (Path(ddddocr.__file__).resolve().parent / 'common_old.onnx').as_posix()
    assets_path = (ROOT / 'seu_reserve' / 'web_assets').as_posix()
    root_posix = ROOT.as_posix()
    entry_posix = entry_script.as_posix()

    spec_path = workspace / 'seu-reserve.spec'
    spec_path.write_text(
        f"""# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, copy_metadata

datas = [
    ({assets_path!r}, 'seu_reserve/web_assets'),
    ({onnx_path!r}, 'ddddocr'),
    *collect_data_files('tzdata'),
    *collect_data_files('onnxruntime'),
    *copy_metadata('seu-lecture-reserve-http'),
]
binaries = [
    *collect_dynamic_libs('onnxruntime'),
]
hiddenimports = [
    'uvicorn.logging',
    'uvicorn.loops',
    'uvicorn.loops.auto',
    'uvicorn.protocols',
    'uvicorn.protocols.http',
    'uvicorn.protocols.http.auto',
    'uvicorn.protocols.websockets',
    'uvicorn.protocols.websockets.auto',
    'uvicorn.lifespan',
    'uvicorn.lifespan.on',
    'ddddocr',
    'ddddocr.core',
    'ddddocr.core.ocr_engine',
    'ddddocr.models',
    'ddddocr.models.model_loader',
    'ddddocr.models.charset_manager',
    'ddddocr.charsets',
    'onnxruntime',
    'seu_reserve.accounts',
    'seu_reserve.admin',
    'seu_reserve.app',
    'seu_reserve.client',
    'seu_reserve.config',
    'seu_reserve.mail',
    'seu_reserve.manager',
    'seu_reserve.model',
    'seu_reserve.poller',
    'seu_reserve.runtime',
    'seu_reserve.state',
]

a = Analysis(
    [{entry_posix!r}],
    pathex=[{root_posix!r}],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={{}},
    runtime_hooks=[],
    excludes=['tkinter', 'pytest', '_pytest', 'mypy', 'mypyc', 'httpx2', 'ddddocr.api'],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='seu-reserve',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name={bundle_name!r},
)
""",
        encoding='utf-8',
    )

    subprocess.run(
        [
            sys.executable,
            '-m',
            'PyInstaller',
            '--noconfirm',
            '--clean',
            '--workpath',
            str(work_dir),
            '--distpath',
            str(stage_dir),
            str(spec_path),
        ],
        cwd=ROOT,
        check=True,
    )

    bundle_dir = stage_dir / bundle_name
    (bundle_dir / '.seu-reserve-install').write_text(f'seu-reserve {version}\n', encoding='utf-8')
    license_path = ROOT / 'LICENSE'
    shutil.copyfile(license_path, bundle_dir / 'LICENSE')
    # Ship an empty portable data/ folder so unpacked release archives run in portable mode by default.
    (bundle_dir / 'data').mkdir(exist_ok=True)

    if platform.system() == 'Windows':
        archive_path = output / f'{bundle_name}.zip'
        with zipfile.ZipFile(archive_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(zipfile.ZipInfo('data/'), '')
            for item in sorted(bundle_dir.rglob('*')):
                if item.is_file():
                    zf.write(item, arcname=item.relative_to(bundle_dir).as_posix())
    else:
        archive_path = output / f'{bundle_name}.tar.gz'
        with tarfile.open(archive_path, 'w:gz') as tf:
            for entry in sorted(bundle_dir.iterdir()):
                tf.add(entry, arcname=entry.name)

    shutil.copytree(bundle_dir, output / bundle_name, symlinks=True)
    (output / 'SHA256SUMS.txt').write_text(
        f'{_sha256(archive_path)}  {archive_path.name}\n', encoding='utf-8',
    )
    _validate_output(output, bundle_name, archive_path.name, license_path.read_bytes())
    return bundle_name, archive_path.name


def build() -> Path:
    dist_dir = ROOT / 'dist'
    workspace = Path(tempfile.mkdtemp(prefix='.release-', dir=ROOT))
    previous = workspace / 'previous-dist'
    published = False
    try:
        bundle_name, filename = _build_staged(workspace)
        _replace_output(workspace / 'output', dist_dir, previous)
        published = True
    finally:
        # If rollback failed, leave only the private workspace for manual recovery.
        if published or not previous.exists():
            shutil.rmtree(workspace, ignore_errors=True)
    archive = dist_dir / filename
    print(f'Built archive: {archive}')
    print(f'Unpacked dir:  {dist_dir / bundle_name}')
    print(f'Checksums:     {dist_dir / "SHA256SUMS.txt"}')
    return archive


if __name__ == '__main__':
    os.chdir(ROOT)
    build()
