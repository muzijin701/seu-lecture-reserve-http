"""Exercise release handoff with disposable directories only."""

import importlib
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


@pytest.mark.parametrize('prefix', ('', 'old-unpacked-bundle'))
def test_handoff_refuses_to_replace_nonempty_portable_data(tmp_path, builder, prefix):
    staged, final, previous = prepare(tmp_path)
    data = final / prefix / 'data'
    data.mkdir(parents=True)
    (data / 'fixture.json').write_text('preserve', encoding='utf-8')
    with pytest.raises(ValueError, match='move it out first'):
        builder._replace_output(staged, final, previous)
    assert (data / 'fixture.json').read_text(encoding='utf-8') == 'preserve'
    assert (final / 'old.zip').exists()
    assert not previous.exists()


def test_handoff_refuses_to_follow_linked_data(tmp_path, builder):
    staged, final, previous = prepare(tmp_path)
    linked = tmp_path / 'ordinary-folder'
    linked.mkdir()
    try:
        (final / 'data').symlink_to(linked, target_is_directory=True)
    except OSError:
        pytest.skip('The host does not permit creating symlinks')
    with pytest.raises(ValueError, match='linked or redirected'):
        builder._replace_output(staged, final, previous)
    assert (final / 'data').is_symlink()
    assert linked.is_dir()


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
