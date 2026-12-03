"""Tests for data directory resolution and config.json."""

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

import seu_reserve.config as cfg_module
from seu_reserve.config import AppConfig, ConfigStore, DataLocation, resolve_data_dir


def test_resolve_data_dir_prefers_portable_data_folder(tmp_path):
    app_dir = tmp_path / 'app'
    app_dir.mkdir()
    portable = app_dir / 'data'
    portable.mkdir()
    home = tmp_path / 'home'
    home.mkdir()

    resolved = resolve_data_dir(
        executable=app_dir / 'seu-reserve.exe',
        frozen=True,
        home=home,
        project_root=tmp_path / 'unused',
    )
    assert resolved == DataLocation(portable.resolve(), 'portable')


@pytest.mark.parametrize('location', ['portable', 'home_data', 'home'])
@pytest.mark.parametrize('broken', [False, True])
def test_resolve_data_dir_rejects_symlinks(tmp_path, location, broken):
    home = tmp_path / 'home'
    if location != 'home':
        home.mkdir()
    link = {
        'portable': tmp_path / 'data',
        'home_data': home / '.seu-reserve',
        'home': home,
    }[location]
    target = tmp_path / 'target'
    if not broken:
        target.mkdir()
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip('directory symlinks require developer mode or elevated privileges on Windows')

    with pytest.raises(ValueError, match='^invalid_data_directory$'):
        resolve_data_dir(frozen=False, project_root=tmp_path, home=home)


@pytest.mark.parametrize('location', ['portable', 'home_data', 'home'])
def test_resolve_data_dir_rejects_directory_reparse_points(tmp_path, monkeypatch, location):
    home = tmp_path / 'home'
    home.mkdir()
    candidate = {
        'portable': tmp_path / 'data',
        'home_data': home / '.seu-reserve',
        'home': home,
    }[location]
    candidate.mkdir(exist_ok=True)
    real_lstat = Path.lstat

    def lstat(path):
        info = real_lstat(path)
        if path == candidate:
            return SimpleNamespace(
                st_mode=info.st_mode,
                st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT,
            )
        return info

    monkeypatch.setattr(Path, 'lstat', lstat)
    with pytest.raises(ValueError, match='^invalid_data_directory$'):
        resolve_data_dir(frozen=False, project_root=tmp_path, home=home)


@pytest.mark.parametrize('invalid', ['file', 'unwritable', 'stat_error'])
def test_resolve_data_dir_locks_to_invalid_portable_entry(tmp_path, monkeypatch, invalid):
    home = tmp_path / 'home'
    home.mkdir()
    portable = tmp_path / 'data'
    if invalid == 'file':
        portable.touch()
    else:
        portable.mkdir()
    if invalid == 'unwritable':
        monkeypatch.setattr(cfg_module, '_dir_writable', lambda path: path != portable)
    elif invalid == 'stat_error':
        real_lstat = Path.lstat

        def lstat(path):
            if path == portable:
                raise PermissionError('cannot inspect data')
            return real_lstat(path)

        monkeypatch.setattr(Path, 'lstat', lstat)

    with pytest.raises(ValueError, match='^invalid_data_directory$'):
        resolve_data_dir(frozen=False, project_root=tmp_path, home=home)


@pytest.mark.parametrize('existing', [False, True])
def test_resolve_data_dir_uses_dot_seu_reserve_when_portable_is_absent(tmp_path, existing):
    project_root = tmp_path / 'repo'
    project_root.mkdir()
    home = tmp_path / 'home'
    home.mkdir()
    data = home / '.seu-reserve'
    if existing:
        data.mkdir()

    resolved = resolve_data_dir(frozen=False, project_root=project_root, home=home)
    assert resolved == DataLocation(data.resolve(), 'home')


@pytest.mark.parametrize(('package_dir', 'marker', 'explicit', 'expected'), [
    ('src', 'file', False, 'portable'),
    ('src', 'directory', False, 'home'),
    ('src', 'missing', False, 'home'),
    ('src', 'missing', True, 'portable'),
    ('site-packages', 'file', False, 'home'),
    ('dist-packages', 'file', True, 'home'),
])
def test_resolve_data_dir_only_checks_portable_for_source_tree(
    tmp_path, monkeypatch, package_dir, marker, explicit, expected,
):
    project_root = tmp_path / package_dir / 'project'
    module_path = project_root / 'seu_reserve' / 'config.py'
    module_path.parent.mkdir(parents=True)
    module_path.touch()
    monkeypatch.setattr(cfg_module, '__file__', str(module_path))
    portable = project_root / 'data'
    portable.mkdir()
    pyproject = project_root / 'pyproject.toml'
    if marker == 'file':
        pyproject.touch()
    elif marker == 'directory':
        pyproject.mkdir()
    home = tmp_path / 'home'
    home.mkdir()

    resolved = resolve_data_dir(frozen=False, project_root=project_root if explicit else None, home=home)
    expected_path = portable if expected == 'portable' else home / '.seu-reserve'
    assert resolved == DataLocation(expected_path.resolve(), expected)


@pytest.mark.parametrize('existing', [False, True])
def test_resolve_data_dir_raises_without_system_fallback_when_home_unwritable(tmp_path, monkeypatch, existing):
    project_root = tmp_path / 'repo'
    project_root.mkdir()
    home = tmp_path / 'ro-home'
    home.mkdir()
    if existing:
        (home / '.seu-reserve').mkdir()
    monkeypatch.setattr(cfg_module, '_dir_writable', lambda path: False)

    with pytest.raises(ValueError, match='invalid_data_directory'):
        resolve_data_dir(
            frozen=False,
            project_root=project_root,
            home=home,
        )


def test_config_store_creates_default_local_config_and_validates_strictly(tmp_path):
    root = tmp_path / 'data'
    store = ConfigStore(DataLocation(root, 'portable'))
    cfg, rev = store.load_or_create()
    assert cfg.mode == 'local'
    assert cfg.host == '127.0.0.1'
    assert cfg.port == 8080
    assert cfg.vpn_ip == '121.249.14.2'
    assert (root / 'config.json').is_file()
    reloaded, rev2 = store.load()
    assert reloaded == cfg and rev2 == rev

    # Unknown nested key inside smtp is rejected.
    (root / 'config.json').write_text(json.dumps({
        'version': 1,
        'mode': 'local',
        'smtp': {'unknown': 1},
    }), encoding='utf-8')
    with pytest.raises(ValueError, match='unknown_configuration_key'):
        store.load()

    # Duplicate keys are rejected.
    (root / 'config.json').write_text('{"version": 1, "mode": "local", "mode": "server"}', encoding='utf-8')
    with pytest.raises(ValueError, match='configuration_or_state_invalid'):
        store.load()

    # Local mode refuses non-loopback host.
    with pytest.raises(ValueError, match='local_mode_requires_loopback'):
        AppConfig(mode='local', host='0.0.0.0')

    # Server mode refuses empty admins and defaults host to 0.0.0.0 when blank.
    with pytest.raises(ValueError, match='admin_configuration_invalid'):
        AppConfig(mode='server', admins={})
    server_cfg = AppConfig(mode='server', host='', admins={'admin': 'secret'})
    assert server_cfg.host == '0.0.0.0'


def test_config_store_refuses_symlinked_config_json(tmp_path):
    root = tmp_path / 'data'
    root.mkdir()
    outside = tmp_path / 'outside.json'
    outside.write_text('{"version": 1}', encoding='utf-8')
    link = root / 'config.json'
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip('file symlinks require developer mode or elevated privileges on Windows')
    with pytest.raises(ValueError, match='unsafe_state_directory'):
        ConfigStore(DataLocation(root, 'portable')).load()
