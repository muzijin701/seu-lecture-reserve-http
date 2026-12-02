"""Tests for 3-tier standardized data directory resolution and config.json."""

import json
import os
import sys
from pathlib import Path

import pytest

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


def test_resolve_data_dir_allows_portable_symlink_or_junction(tmp_path):
    app_dir = tmp_path / 'app'
    app_dir.mkdir()
    persisted = tmp_path / 'scoop-persist' / 'data'
    persisted.mkdir(parents=True)
    link = app_dir / 'data'
    try:
        os.symlink(persisted, link, target_is_directory=True)
    except OSError:
        pytest.skip('directory symlinks require developer mode or elevated privileges on Windows')

    resolved = resolve_data_dir(executable=app_dir / 'seu-reserve.exe', frozen=True, home=tmp_path / 'home')
    assert resolved == DataLocation(persisted.resolve(), 'portable')


def test_resolve_data_dir_falls_back_to_dot_seu_reserve_in_home(tmp_path):
    project_root = tmp_path / 'repo'
    project_root.mkdir()
    home = tmp_path / 'home'
    home.mkdir()

    resolved = resolve_data_dir(frozen=False, project_root=project_root, home=home)
    assert resolved == DataLocation((home / '.seu-reserve').resolve(), 'home')


def test_resolve_data_dir_raises_without_system_fallback_when_home_unwritable(tmp_path, monkeypatch):
    import seu_reserve.config as cfg_module

    project_root = tmp_path / 'repo'
    project_root.mkdir()
    home = tmp_path / 'ro-home'
    home.mkdir()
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
