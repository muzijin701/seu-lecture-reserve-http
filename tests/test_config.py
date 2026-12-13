"""Tests for single user data directory resolution and versioned config.json."""

import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest

import seu_reserve.config as cfg_module
from seu_reserve.config import (
    CONFIG_VERSION,
    AppConfig,
    ConfigError,
    ConfigStore,
    is_outside_home,
    resolve_data_dir,
    resolve_program_dir,
)


@pytest.mark.parametrize('existing', [False, True])
def test_resolve_data_dir_always_defaults_to_dot_seu_reserve_ignoring_portable_data(
    tmp_path, monkeypatch, existing,
):
    project_root = tmp_path / 'repo'
    (project_root / 'data').mkdir(parents=True)
    (project_root / 'pyproject.toml').write_text('[project]\nname = "x"\n', encoding='utf-8')
    monkeypatch.chdir(project_root)

    home = tmp_path / 'home'
    home.mkdir()
    data = home / '.seu-reserve'
    if existing:
        data.mkdir()

    resolved = resolve_data_dir(home=home)
    assert resolved == data.resolve()


def test_resolve_data_dir_supports_relative_and_tilde_overrides(tmp_path):
    cwd = tmp_path / 'work'
    cwd.mkdir()
    home = tmp_path / 'home'
    home.mkdir()

    rel = resolve_data_dir('./custom/instance', home=home, cwd=cwd)
    assert rel == (cwd / 'custom' / 'instance').resolve()
    # Must not create the directory during resolution.
    assert not rel.exists()

    tilde = resolve_data_dir('~/alt-data', home=home, cwd=cwd)
    assert tilde == (home / 'alt-data').resolve()
    assert not tilde.exists()


def test_resolve_data_dir_read_only_mode_creates_nothing_and_skips_write_probe(tmp_path, monkeypatch):
    home = tmp_path / 'missing-home'
    cwd = tmp_path / 'missing-cwd'

    def forbid_probe(_path):
        raise AssertionError('read-only resolution must not probe writability')

    monkeypatch.setattr(cfg_module, '_dir_writable', forbid_probe)
    assert resolve_data_dir(home=home, validate_writable=False) == Path(os.path.abspath(home / '.seu-reserve'))
    assert resolve_data_dir('./sub/dir', home=home, cwd=cwd, validate_writable=False) == Path(
        os.path.abspath(cwd / 'sub' / 'dir')
    )
    assert not home.exists()
    assert not cwd.exists()


@pytest.mark.parametrize('location', ['home_data', 'home', 'explicit', 'explicit_parent'])
@pytest.mark.parametrize('broken', [False, True])
def test_resolve_data_dir_rejects_symlinks(tmp_path, location, broken):
    home = tmp_path / 'home'
    if location != 'home':
        home.mkdir()
    target = tmp_path / 'target'
    if not broken:
        target.mkdir()

    if location == 'home':
        link = home
        arg = None
    elif location == 'home_data':
        link = home / '.seu-reserve'
        arg = None
    elif location == 'explicit':
        link = tmp_path / 'linked-data'
        arg = link
    else:
        link = tmp_path / 'linked-parent'
        arg = link / 'child'

    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip('directory symlinks require developer mode or elevated privileges on Windows')

    with pytest.raises(ValueError, match='^invalid_data_directory$'):
        resolve_data_dir(arg, home=home)


@pytest.mark.parametrize('location', ['home_data', 'home', 'explicit', 'explicit_parent'])
def test_resolve_data_dir_rejects_directory_reparse_points(tmp_path, monkeypatch, location):
    home = tmp_path / 'home'
    home.mkdir()
    if location == 'home':
        candidate = home
        arg = None
    elif location == 'home_data':
        candidate = home / '.seu-reserve'
        candidate.mkdir()
        arg = None
    elif location == 'explicit':
        candidate = tmp_path / 'reparse-data'
        candidate.mkdir()
        arg = candidate
    else:
        candidate = tmp_path / 'reparse-parent'
        candidate.mkdir()
        arg = candidate / 'child'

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
        resolve_data_dir(arg, home=home)


@pytest.mark.parametrize('invalid', ['empty', 'file', 'parent_file', 'unwritable', 'stat_error'])
def test_resolve_data_dir_explicit_override_fails_closed_without_home_fallback(tmp_path, monkeypatch, invalid):
    home = tmp_path / 'home'
    home.mkdir()
    if invalid == 'empty':
        arg: str | Path = '   '
    elif invalid == 'file':
        target = tmp_path / 'not-a-dir'
        target.touch()
        arg = target
    elif invalid == 'parent_file':
        blocker = tmp_path / 'file-parent'
        blocker.touch()
        arg = blocker / 'child'
    elif invalid == 'unwritable':
        target = tmp_path / 'ro-dir'
        target.mkdir()
        monkeypatch.setattr(cfg_module, '_dir_writable', lambda path: path != target)
        arg = target
    else:
        target = tmp_path / 'err-dir'
        target.mkdir()
        real_lstat = Path.lstat

        def lstat(path):
            if path == target:
                raise PermissionError('cannot inspect dir')
            return real_lstat(path)

        monkeypatch.setattr(Path, 'lstat', lstat)
        arg = target

    with pytest.raises(ValueError, match='^invalid_data_directory$'):
        resolve_data_dir(arg, home=home)
    assert not (home / '.seu-reserve').exists()


@pytest.mark.parametrize('existing', [False, True])
def test_resolve_data_dir_raises_without_fallback_when_home_unwritable(tmp_path, monkeypatch, existing):
    home = tmp_path / 'ro-home'
    home.mkdir()
    if existing:
        (home / '.seu-reserve').mkdir()
    monkeypatch.setattr(cfg_module, '_dir_writable', lambda path: False)

    with pytest.raises(ValueError, match='^invalid_data_directory$'):
        resolve_data_dir(home=home)


def test_is_outside_home_and_resolve_program_dir(tmp_path):
    home = tmp_path / 'user-home'
    home.mkdir()
    inside = home / '.seu-reserve'
    outside = tmp_path / 'other-dir'
    assert not is_outside_home(inside, home=home)
    assert not is_outside_home(home, home=home)
    assert is_outside_home(outside, home=home)

    fake_exe = tmp_path / 'bin' / 'seu-reserve'
    assert resolve_program_dir(executable=fake_exe, frozen=True) == fake_exe.parent.resolve()
    assert resolve_program_dir(frozen=False) == Path(cfg_module.__file__).resolve().parent.parent


def test_config_store_creates_v2_default_and_does_not_rewrite_v2_on_startup(tmp_path, monkeypatch):
    root = tmp_path / 'data'
    store = ConfigStore(root)
    cfg, rev = store.load_or_create()
    assert cfg.version == CONFIG_VERSION == 2
    assert cfg.mode == 'local'
    assert cfg.host == '127.0.0.1'
    assert cfg.port == 8080
    assert cfg.vpn_ip == '121.249.14.2'
    assert (root / 'config.json').is_file()
    raw = json.loads((root / 'config.json').read_text(encoding='utf-8'))
    assert raw['version'] == 2

    # public_view must expose data_dir and no longer expose data_source.
    view = store.public_view(cfg, rev)
    assert view['data_dir'] == str(root)
    assert 'data_source' not in view

    # Subsequent startup reads v2 without rewriting the file.
    def forbid_write(*args, **kwargs):
        raise AssertionError('v2 config must not be rewritten on startup')

    monkeypatch.setattr(store, '_write_locked', forbid_write)
    reloaded, rev2 = store.load_or_create()
    assert reloaded == cfg and rev2 == rev


def test_config_store_upgrades_v1_in_place_without_backup_file(tmp_path):
    root = tmp_path / 'data'
    root.mkdir()
    cfg_path = root / 'config.json'
    v1_payload = {
        'version': 1,
        'mode': 'server',
        'host': '192.168.1.10',
        'port': 9090,
        'vpn_ip': '192.0.2.10',
        'smtp': {
            'host': 'smtp.example.com',
            'port': 465,
            'username': 'sender@example.com',
            'password': 'synthetic-password',
            'mail_from': 'sender@example.com',
        },
        'admins': {'admin': 'synthetic-admin'},
    }
    cfg_path.write_text(json.dumps(v1_payload), encoding='utf-8')

    store = ConfigStore(root)
    upgraded, _ = store.load_or_create()
    assert upgraded.version == 2
    assert upgraded.mode == 'server'
    assert upgraded.host == '192.168.1.10'
    assert upgraded.port == 9090
    assert upgraded.vpn_ip == '192.0.2.10'
    assert upgraded.smtp.username == 'sender@example.com'
    assert upgraded.admins == {'admin': 'synthetic-admin'}

    on_disk = json.loads(cfg_path.read_text(encoding='utf-8'))
    assert on_disk['version'] == 2
    assert on_disk['port'] == 9090
    assert on_disk['admins'] == {'admin': 'synthetic-admin'}
    # No backup or temporary files may remain.
    assert [p.name for p in root.iterdir()] == ['config.json']


def test_config_store_rejects_higher_version_and_invalid_v1_leaving_file_untouched(tmp_path):
    root = tmp_path / 'data'
    root.mkdir()
    cfg_path = root / 'config.json'
    store = ConfigStore(root)

    # Higher unknown version (> 2) fails closed and leaves file untouched.
    future_raw = json.dumps({'version': 3, 'mode': 'local'})
    cfg_path.write_text(future_raw, encoding='utf-8')
    with pytest.raises(ConfigError, match='^unsupported_config_version$') as exc_info:
        store.load_or_create()
    assert str(cfg_path) in exc_info.value.detail
    assert '3' in exc_info.value.detail
    assert cfg_path.read_text(encoding='utf-8') == future_raw
    assert [p.name for p in root.iterdir()] == ['config.json']

    # Invalid v1 config fails closed without modifying original file.
    bad_v1 = json.dumps({'version': 1, 'mode': 'local', 'unknown_key': 'SECRET_VALUE'})
    cfg_path.write_text(bad_v1, encoding='utf-8')
    with pytest.raises(ConfigError, match='^unknown_configuration_key$') as exc_info:
        store.load_or_create()
    assert 'unknown_key' in exc_info.value.detail
    assert str(cfg_path) in exc_info.value.detail
    assert 'SECRET_VALUE' not in exc_info.value.detail
    assert cfg_path.read_text(encoding='utf-8') == bad_v1

    # Broken JSON reports file path and line/column without touching file.
    broken_json = '{\n  "version": 2,\n  "mode": \n}'
    cfg_path.write_text(broken_json, encoding='utf-8')
    with pytest.raises(ConfigError, match='^configuration_or_state_invalid$') as exc_info:
        store.load_or_create()
    assert str(cfg_path) in exc_info.value.detail
    assert '4' in exc_info.value.detail
    assert cfg_path.read_text(encoding='utf-8') == broken_json

    # Unknown nested key inside smtp is rejected.
    cfg_path.write_text(json.dumps({
        'version': 2,
        'mode': 'local',
        'smtp': {'unknown': 1},
    }), encoding='utf-8')
    with pytest.raises(ConfigError, match='^unknown_configuration_key$') as exc_info:
        store.load()
    assert 'smtp.unknown' in exc_info.value.detail

    # Duplicate keys are rejected with key name in detail.
    cfg_path.write_text('{"version": 2, "mode": "local", "mode": "server"}', encoding='utf-8')
    with pytest.raises(ConfigError, match='^configuration_or_state_invalid$') as exc_info:
        store.load()
    assert 'mode' in exc_info.value.detail

    # Mode invariants.
    with pytest.raises(ValueError, match='local_mode_requires_loopback'):
        AppConfig(mode='local', host='0.0.0.0')
    with pytest.raises(ValueError, match='admin_configuration_invalid'):
        AppConfig(mode='server', admins={})
    server_cfg = AppConfig(mode='server', host='', admins={'admin': 'secret'})
    assert server_cfg.host == '0.0.0.0'


def test_config_store_refuses_symlinked_config_json(tmp_path):
    root = tmp_path / 'data'
    root.mkdir()
    outside = tmp_path / 'outside.json'
    outside.write_text('{"version": 2}', encoding='utf-8')
    link = root / 'config.json'
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip('file symlinks require developer mode or elevated privileges on Windows')
    with pytest.raises(ValueError, match='unsafe_state_directory'):
        ConfigStore(root).load()
