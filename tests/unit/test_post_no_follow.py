"""A link under runtime/post is a hold. The outside target is left unchanged.

The directories and symlinks are real. Nothing is written through the link, and
the link is left in place.
"""

from __future__ import annotations

import os
from pathlib import Path
import stat
import threading
from types import SimpleNamespace

import pytest

from quarterdeck import durable, pane_obstruction as pane_meta, pending, post, post_dir, ship as shipmod, watch
from quarterdeck import headlines
from quarterdeck.ship import ShipError


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def runtime_of(folder: Path) -> Path:
    runtime = folder / 'ship' / 'runtime'
    (runtime / 'post').mkdir(parents=True)
    return runtime


def outside_of(folder: Path) -> Path:
    target = folder / 'outside'
    target.mkdir()
    (target / 'kept.txt').write_text('kept')
    return target


def snapshot(folder: Path):
    found = []
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        dirnames.sort()
        for name in sorted(dirnames + filenames):
            path = Path(dirpath) / name
            info = path.lstat()
            body = path.read_bytes() if stat.S_ISREG(info.st_mode) else None
            found.append((str(path.relative_to(folder)), stat.S_IFMT(info.st_mode),
                          info.st_size, info.st_mtime_ns, body))
    return tuple(found)


def held(error, link: Path) -> None:
    text = str(error)
    assert text.startswith(post_dir.LINK_HELD) and str(link) in text, text


def test_ordinary_store_inbox_lock_and_admission(tmp_path):
    runtime = runtime_of(tmp_path)
    store = post.Store(runtime)
    message = store.new('order', 'desk', 'captain', 'Ordinary body.')
    saved = store.dir / f'{message.id}.json'
    assert saved.is_file() and not saved.is_symlink()
    assert store.get(message.id).body == 'Ordinary body.'
    rendered = post.render_inbox(runtime, store, 'captain')
    assert rendered.name == 'captain.md' and 'Ordinary body.' in rendered.read_text()
    assert list((runtime / 'post' / 'inbox').glob('*.tmp')) == []
    post.render_inbox(runtime, store, 'captain')
    with post.admission(runtime, 'captain'):
        pass
    attempts = post.Attempts(runtime)
    with attempts._locked():
        pass
    lock = runtime / 'locks' / 'attempts.lock'  # the ship's locks lie where every jail hides them
    assert lock.is_file() and not lock.is_symlink()
    assert not (runtime / 'post' / 'attempts' / '.lock').exists() and not (runtime / 'post' / 'admission').exists()


def test_store_directory_link_holds_on_write_and_listing(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    link = runtime / 'post' / 'store'
    link.symlink_to(target, target_is_directory=True)
    before = snapshot(target)
    with pytest.raises(ShipError) as caught:
        post.Store(runtime).new('order', 'desk', 'captain', 'Do not write through the store link.')
    held(caught.value, link)
    with pytest.raises(ShipError) as listed:
        post.Store(runtime).all()
    held(listed.value, link)
    assert snapshot(target) == before and link.is_symlink()


def test_inbox_directory_link_holds(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    link = runtime / 'post' / 'inbox'
    link.symlink_to(target, target_is_directory=True)
    before = snapshot(target)
    with pytest.raises(ShipError) as caught:
        post.render_inbox(runtime, post.Store(runtime), 'captain')
    held(caught.value, link)
    assert snapshot(target) == before and link.is_symlink()


def test_inbox_temp_link_is_not_written(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    inbox = runtime / 'post' / 'inbox'
    inbox.mkdir()
    link = inbox / 'captain.tmp'
    link.symlink_to(target / 'kept.txt')
    before = snapshot(target)
    rendered = post.render_inbox(runtime, post.Store(runtime), 'captain')
    assert rendered.is_file() and not rendered.is_symlink()
    assert link.is_symlink() and snapshot(target) == before
    assert list(inbox.glob('*.tmp')) == [link]


def test_attempts_directory_link_holds(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    link = runtime / 'post' / 'attempts'
    link.symlink_to(target, target_is_directory=True)
    before = snapshot(target)
    with pytest.raises(ShipError) as caught:
        post.Attempts(runtime).all()
    held(caught.value, link)
    assert snapshot(target) == before and link.is_symlink()


def test_attempts_lock_link_holds(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    locks = runtime / 'locks'
    locks.mkdir()
    link = locks / 'attempts.lock'
    link.symlink_to(target / 'kept.txt')
    before = snapshot(target)
    with pytest.raises(ShipError) as caught:
        with post.Attempts(runtime)._locked():
            pass
    held(caught.value, link)
    assert snapshot(target) == before and link.is_symlink()


def test_admission_directory_link_holds(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    (runtime / 'locks').mkdir()
    link = runtime / 'locks' / 'admission'
    link.symlink_to(target, target_is_directory=True)
    before = snapshot(target)
    with pytest.raises(ShipError) as caught:
        with post.admission(runtime, 'captain'):
            pass
    held(caught.value, link)
    assert snapshot(target) == before and link.is_symlink()
    assert list(target.rglob('*.lock')) == []


def test_pending_journal_directory_link_holds(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    link = runtime / 'post' / 'pending'
    link.symlink_to(target, target_is_directory=True)
    before = snapshot(target)
    proof = pending.Proof(link / 'captain' / 'ord-1.json', {})
    with pytest.raises(ShipError) as caught:
        proof.save(phase='prepared')
    held(caught.value, link)
    assert snapshot(target) == before and link.is_symlink()


@pytest.mark.parametrize('name', [
    'pending', 'retired', 'transient', 'lifecycle', 'groups', 'group-holds',
    'structure-waits', 'auth-relaunch', 'imports', 'outbound',
    'fetched', 'addressed',
])
def test_post_subfolder_link_holds_on_write(tmp_path, name):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    link = runtime / 'post' / name
    link.symlink_to(target, target_is_directory=True)
    before = snapshot(target)
    with pytest.raises(ShipError) as caught:
        durable.replace_file(link / 'written.json', '{}\n')
    held(caught.value, link)
    assert snapshot(target) == before and link.is_symlink()
    assert list(target.rglob('*.json')) == []


def test_post_directory_itself_is_a_hold(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    post_dir_path = runtime / 'post'
    for child in post_dir_path.iterdir():
        child.rmdir()
    post_dir_path.rmdir()
    post_dir_path.symlink_to(target, target_is_directory=True)
    before = snapshot(target)
    with pytest.raises(ShipError) as caught:
        post.Store(runtime).new('order', 'desk', 'captain', 'Do not write through post.')
    held(caught.value, post_dir_path)
    assert snapshot(target) == before and post_dir_path.is_symlink()


def test_file_link_is_not_replaced(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    store = runtime / 'post' / 'store'
    store.mkdir()
    link = store / 'message.json'
    link.symlink_to(target / 'kept.txt')
    before = snapshot(target)
    with pytest.raises(ShipError) as caught:
        durable.replace_file(link, '{}\n')
    held(caught.value, link)
    assert snapshot(target) == before and link.is_symlink()


def at_once(action):
    """Run action. It must finish within two seconds; a blocked open fails the test."""
    box = []

    def run():
        try:
            box.append((None, action()))
        except Exception as error:
            box.append((error, None))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(2)
    assert not thread.is_alive()
    error, value = box[0]
    if error is not None:
        raise error
    return value


def opened_names(monkeypatch, name):
    seen = []
    real_open = os.open

    def counted(path, flags, *args, **kwargs):
        if Path(os.fsdecode(path)).name == name:
            seen.append(name)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, 'open', counted)
    return seen


def test_a_fifo_at_the_pending_marker_is_unread_without_opening(tmp_path, monkeypatch):
    runtime = runtime_of(tmp_path)
    directory = runtime / 'post' / 'pending' / 'captain'
    directory.mkdir(parents=True)
    marker = directory / pane_meta.NAME
    os.mkfifo(marker)
    seen = opened_names(monkeypatch, marker.name)
    seat = SimpleNamespace(ship=SimpleNamespace(runtime=runtime), name='captain')
    assert at_once(lambda: pane_meta.reading(seat)) is None
    assert seen == [] and marker.is_fifo()


def test_a_fifo_in_the_store_is_unread_and_a_real_message_remains(tmp_path, monkeypatch):
    runtime = runtime_of(tmp_path)
    message = post.Store(runtime).new('order', 'desk', 'captain', 'Ordinary body.')
    fifo = runtime / 'post' / 'store' / 'fifo.json'
    os.mkfifo(fifo)
    seen = opened_names(monkeypatch, fifo.name)
    found = at_once(lambda: post.Store(runtime).all())
    assert [item.id for item in found] == [message.id]
    assert seen == [] and fifo.is_fifo()
    with pytest.raises(ShipError, match='post path is not a regular file'):
        at_once(lambda: post_dir.read_bytes(fifo))


def test_rename_refuses_an_existing_name_and_a_link(tmp_path):
    runtime = runtime_of(tmp_path)
    target = outside_of(tmp_path)
    folder = runtime / 'post' / 'pending'
    folder.mkdir()
    source = folder / 'one.json'
    source.write_text('one')
    destination = folder / 'two.json'
    destination.write_text('two')
    with pytest.raises(ShipError, match='post destination already exists'):
        post_dir.rename(source, destination)
    assert source.read_text() == 'one' and destination.read_text() == 'two'
    link = folder / 'link.json'
    link.symlink_to(target / 'kept.txt')
    before = (target / 'kept.txt').read_bytes()
    with pytest.raises(ShipError) as caught:
        post_dir.rename(source, link)
    held(caught.value, link)
    assert source.read_text() == 'one' and link.is_symlink() and (target / 'kept.txt').read_bytes() == before
    source_link = folder / 'source.json'
    source_link.symlink_to(target / 'kept.txt')
    with pytest.raises(ShipError) as caught:
        post_dir.rename(source_link, folder / 'fresh.json')
    held(caught.value, source_link)
    assert source_link.is_symlink() and not (folder / 'fresh.json').exists()


def declared_ship(folder: Path):
    (folder / 'ship.toml').write_text('[ship]\ncode="checkout"\nname="synthetic"\n')
    ship = shipmod.load(folder)
    ship.runtime.mkdir(parents=True)
    (ship.runtime / 'post').mkdir()
    return ship


def assert_post_link_status(facts, link, target, monkeypatch):
    detail = f'{post_dir.LINK_HELD}{link}'
    assert detail in facts.post_held
    with monkeypatch.context() as budget:
        budget.setattr(headlines, 'WIDTH', headlines.WIDTH + headlines.columns(detail))
        wide = facts.line()
        assert detail in wide
        assert str(target) not in wide
        budget.setattr(headlines, 'WIDTH', 48)
        narrow = facts.line()
        assert '1 post hold' in narrow
        assert str(link) not in narrow
        assert str(target) not in narrow


def test_a_store_link_is_named_on_the_status_line(tmp_path, monkeypatch):
    ship = declared_ship(tmp_path)
    target = outside_of(tmp_path)
    link = ship.runtime / 'post' / 'store'
    link.symlink_to(target, target_is_directory=True)
    facts = watch.facts(ship, SimpleNamespace())
    assert_post_link_status(facts, link, target, monkeypatch)


def test_an_imports_link_is_named_on_the_status_line(tmp_path, monkeypatch):
    ship = declared_ship(tmp_path)
    target = outside_of(tmp_path)
    (ship.runtime / 'post' / 'store').mkdir()
    link = ship.runtime / 'post' / 'imports'
    link.symlink_to(target, target_is_directory=True)
    facts = watch.facts(ship, SimpleNamespace())
    assert_post_link_status(facts, link, target, monkeypatch)
    with pytest.raises(ShipError) as caught:
        post.Store(ship.runtime).new('order', 'desk', 'captain', 'Still listed.')
    held(caught.value, link)
    facts = watch.facts(ship, SimpleNamespace())
    assert_post_link_status(facts, link, target, monkeypatch)


def test_a_fifo_at_a_store_name_is_skipped_and_ordinary_messages_remain(tmp_path, monkeypatch):
    from quarterdeck.fleet_post import stable_bytes

    runtime = runtime_of(tmp_path)
    kept = post.Store(runtime).new('order', 'desk', 'captain', 'Ordinary body.')
    blocked = post.Store(runtime).new('order', 'desk', 'captain', 'Blocked record.')
    store = runtime / 'post' / 'store'
    imports = runtime / 'post' / 'imports'
    imports.mkdir()
    store_fifo = store / 'imported.json'
    os.mkfifo(store_fifo)
    (imports / 'imported.json').write_text('{"origin": "peer"}\n')
    seen = opened_names(monkeypatch, store_fifo.name)
    found = at_once(lambda: post.Store(runtime).all())
    assert [item.id for item in found] == [item.id for item in sorted((kept, blocked), key=lambda m: (m.at, m.id))]
    assert seen == [] and store_fifo.is_fifo()
    with pytest.raises(post_dir.NotRegular, match='post transport source is not a regular file'):
        at_once(lambda: stable_bytes(store_fifo))


def test_a_fifo_at_an_imports_record_holds_the_listing_and_names_it(tmp_path, monkeypatch):
    """A special file at imports/<id>.json must not drop the real message stored under that id."""
    from quarterdeck.fleet_post import stable_bytes

    ship = declared_ship(tmp_path)
    kept = post.Store(ship.runtime).new('order', 'desk', 'captain', 'Ordinary body.')
    blocked = post.Store(ship.runtime).new('order', 'desk', 'captain', 'Blocked record.')
    imports = ship.runtime / 'post' / 'imports'
    imports.mkdir()
    record_fifo = imports / f'{blocked.id}.json'
    os.mkfifo(record_fifo)
    seen = opened_names(monkeypatch, record_fifo.name)
    with pytest.raises(post_dir.NotRegular, match='post transport source is not a regular file'):
        at_once(lambda: post.Store(ship.runtime).all())
    line = at_once(lambda: watch.facts(ship, SimpleNamespace()).line())
    assert 'post transport source is not a regular file' in line
    assert kept.id != blocked.id and seen == [] and record_fifo.is_fifo()
    with pytest.raises(post_dir.NotRegular, match='post transport source is not a regular file'):
        at_once(lambda: stable_bytes(record_fifo))


def test_an_oserror_in_the_store_listing_is_named_on_the_status_line(tmp_path):
    ship = declared_ship(tmp_path)
    message = post.Store(ship.runtime).new('order', 'desk', 'captain', 'Ordinary body.')
    path = ship.runtime / 'post' / 'store' / f'{message.id}.json'
    path.chmod(0)
    try:
        with pytest.raises(OSError, match='Permission denied'):
            at_once(lambda: post.Store(ship.runtime).all())
        line = at_once(lambda: watch.facts(ship, SimpleNamespace()).line())
    finally:
        path.chmod(0o644)
    assert 'Permission denied' in line


def test_a_store_listing_error_is_named_on_the_status_line(tmp_path):
    ship = declared_ship(tmp_path)
    message = post.Store(ship.runtime).new('order', 'desk', 'captain', 'Ordinary body.')
    imports = ship.runtime / 'post' / 'imports'
    imports.mkdir()
    (imports / f'{message.id}.json').write_text('{"origin": "peer", "sha256": "0"}\n')
    line = watch.facts(ship, SimpleNamespace()).line()
    assert 'imported post differs from its immutable source' in line
    with pytest.raises(ShipError, match='imported post differs from its immutable source'):
        post.Store(ship.runtime).all()
