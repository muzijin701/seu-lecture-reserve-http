"""Build standalone PyInstaller release archives for seu-reserve."""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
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


def _write_sha256sums(dist_dir: Path, archive_path: Path, version: str) -> Path:
    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    sums_path = dist_dir / 'SHA256SUMS.txt'
    prefix = f'seu-reserve-{version}-'
    existing = []
    if sums_path.is_file():
        for line in sums_path.read_text(encoding='utf-8').splitlines():
            parts = line.strip().split('  ', 1)
            if len(parts) != 2:
                continue
            name = parts[1]
            if name != archive_path.name and name.startswith(prefix) and (dist_dir / name).is_file():
                existing.append(line.strip())
    existing.append(f'{digest}  {archive_path.name}')
    sums_path.write_text('\n'.join(sorted(existing)) + '\n', encoding='utf-8')
    return sums_path


def build() -> Path:
    version = _read_version()
    tag = _platform_tag()
    build_dir = ROOT / 'build' / 'release'
    dist_dir = ROOT / 'dist'
    bundle_name = f'seu-reserve-{version}-{tag}'
    work_dir = build_dir / 'work'
    stage_dir = build_dir / 'stage'

    for directory in (work_dir, stage_dir):
        if directory.exists():
            shutil.rmtree(directory)
    build_dir.mkdir(parents=True, exist_ok=True)
    dist_dir.mkdir(parents=True, exist_ok=True)

    entry_script = build_dir / '_entry.py'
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

    spec_path = build_dir / 'seu-reserve.spec'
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
    # Ship an empty portable data/ folder so unpacked release archives run in portable mode by default.
    (bundle_dir / 'data').mkdir(exist_ok=True)

    if platform.system() == 'Windows':
        archive_path = dist_dir / f'{bundle_name}.zip'
        with zipfile.ZipFile(archive_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(zipfile.ZipInfo('data/'), '')
            for item in sorted(bundle_dir.rglob('*')):
                if item.is_file():
                    zf.write(item, arcname=item.relative_to(bundle_dir).as_posix())
    else:
        archive_path = dist_dir / f'{bundle_name}.tar.gz'
        with tarfile.open(archive_path, 'w:gz') as tf:
            for entry in sorted(bundle_dir.iterdir()):
                tf.add(entry, arcname=entry.name)

    unzipped_dist = dist_dir / bundle_name
    if unzipped_dist.exists():
        shutil.rmtree(unzipped_dist)
    shutil.copytree(bundle_dir, unzipped_dist, symlinks=True)

    sums_path = _write_sha256sums(dist_dir, archive_path, version)
    print(f'Built archive: {archive_path}')
    print(f'Unpacked dir:  {unzipped_dist}')
    print(f'Checksums:     {sums_path}')
    return archive_path


if __name__ == '__main__':
    os.chdir(ROOT)
    build()
