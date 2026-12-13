"""Exercise release handoff and archive validation with disposable directories only."""

import hashlib
import importlib
import tarfile
import zipfile
from pathlib import Path

import pytest


@pytest.fixture
def builder(monkeypatch):
    monkeypatch.syspath_prepend(Path(__file__).resolve().parents[1])
    return importlib.import_module('scripts.build_release')


def prepare(tmp_path):
    final = tmp_path / 'dist'
    staged = tmp_path / 'scratch' / 'output'
    previous = staged.parent / 'previous-dist'
    final.mkdir()
    staged.mkdir(parents=True)
    (final / 'old.zip').write_bytes(b'old')
    (staged / 'new.zip').write_bytes(b'new')
    return staged, final, previous


def test_successful_handoff_never_mixes_old_and_new_files(tmp_path, builder):
    staged, final, previous = prepare(tmp_path)
    builder._replace_output(staged, final, previous)
    assert [item.name for item in final.iterdir()] == ['new.zip']
    assert (previous / 'old.zip').read_bytes() == b'old'


def test_handoff_replaces_old_dist_even_if_it_had_data_dir(tmp_path, builder):
    staged, final, previous = prepare(tmp_path)
    (final / 'data').mkdir()
    (final / 'data' / 'old.json').write_text('old', encoding='utf-8')
    builder._replace_output(staged, final, previous)
    assert [item.name for item in final.iterdir()] == ['new.zip']
    assert (previous / 'data' / 'old.json').read_text(encoding='utf-8') == 'old'


def test_handoff_refuses_to_replace_symlinked_dist(tmp_path, builder):
    staged, final, previous = prepare(tmp_path)
    linked = tmp_path / 'ordinary-folder'
    linked.mkdir()
    (final / 'old.zip').unlink()
    final.rmdir()
    try:
        final.symlink_to(linked, target_is_directory=True)
    except OSError:
        pytest.skip('The host does not permit creating symlinks')
    with pytest.raises(ValueError, match='linked or redirected'):
        builder._replace_output(staged, final, previous)
    assert final.is_symlink()
    assert linked.is_dir()


@pytest.mark.parametrize('fmt', ('zip', 'tar.gz'))
@pytest.mark.parametrize('include_data', (False, True))
def test_validate_output_requires_no_bundled_data_directory(tmp_path, builder, fmt, include_data):
    staged = tmp_path / 'output'
    staged.mkdir()
    bundle_name = 'seu-reserve-0.2.0-test'
    (staged / bundle_name).mkdir()
    license_bytes = b'MIT License\n'
    filename = f'{bundle_name}.{fmt}'
    archive = staged / filename
    if fmt == 'zip':
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('seu-reserve.exe', b'exe')
            zf.writestr('LICENSE', license_bytes)
            if include_data:
                zf.writestr(zipfile.ZipInfo('data/'), '')
    else:
        src = tmp_path / 'src'
        src.mkdir()
        (src / 'seu-reserve').write_bytes(b'bin')
        (src / 'LICENSE').write_bytes(license_bytes)
        if include_data:
            (src / 'data').mkdir()
        with tarfile.open(archive, 'w:gz') as tf:
            for item in sorted(src.iterdir()):
                tf.add(item, arcname=item.name)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (staged / 'SHA256SUMS.txt').write_text(f'{digest}  {filename}\n', encoding='utf-8')

    if include_data:
        with pytest.raises(ValueError, match='must not bundle data/'):
            builder._validate_output(staged, bundle_name, filename, license_bytes)
    else:
        builder._validate_output(staged, bundle_name, filename, license_bytes)


def test_build_failure_does_not_touch_previous_output(tmp_path, builder, monkeypatch):
    monkeypatch.setattr(builder, 'ROOT', tmp_path)
    final = tmp_path / 'dist'
    final.mkdir()
    (final / 'old.zip').write_bytes(b'old')

    def fail_build(workspace):
        (workspace / 'partial').write_bytes(b'incomplete')
        raise ValueError('fixture build failed')

    monkeypatch.setattr(builder, '_build_staged', fail_build)
    with pytest.raises(ValueError, match='fixture build failed'):
        builder.build()
    assert (final / 'old.zip').read_bytes() == b'old'
    assert not list(tmp_path.glob('.release-*'))


@pytest.mark.parametrize('fail_rollback', (False, True))
def test_replacement_failure_restores_or_retains_previous_output(tmp_path, builder, monkeypatch, fail_rollback):
    monkeypatch.setattr(builder, 'ROOT', tmp_path)
    final = tmp_path / 'dist'
    final.mkdir()
    (final / 'old.zip').write_bytes(b'old')
    rename = Path.rename

    def fake_build(workspace):
        staged = workspace / 'output'
        staged.mkdir()
        (staged / 'new.zip').write_bytes(b'new')
        return 'bundle', 'new.zip'

    def fail_rename(path, target):
        if path.name == 'output' or (path.name == 'previous-dist' and fail_rollback):
            raise OSError('fixture move failed')
        return rename(path, target)

    monkeypatch.setattr(builder, '_build_staged', fake_build)
    monkeypatch.setattr(Path, 'rename', fail_rename)
    if fail_rollback:
        with pytest.raises(RuntimeError, match='previous build is preserved at'):
            builder.build()
        backups = list(tmp_path.glob('.release-*/previous-dist/old.zip'))
        assert len(backups) == 1
        assert backups[0].read_bytes() == b'old'
        assert not final.exists()
    else:
        with pytest.raises(OSError, match='fixture move failed'):
            builder.build()
        assert (final / 'old.zip').read_bytes() == b'old'
        assert not list(tmp_path.glob('.release-*'))
