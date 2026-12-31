"""Ordinary indexed candidates and their canonical command fallback."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest

from quarterdeck import cli, durable, post, post_lookup, post_reads, post_threads, ship as shipmod, trusted_files
from tests.watch_standin import host_proof, standin_watches  # noqa: F401 - fixture
from .test_post_repeat import operator  # noqa: F401

# The holders' store watch is the host-free stand-in (tests/watch_standin.py), and the host has no inotify instance to
# give, so no case depends on how busy the machine is.
pytestmark = pytest.mark.usefixtures('standin_watches')


@pytest.fixture
def ordinary_store(drydock):
    ship = shipmod.load(drydock)
    store = post.Store(ship.runtime)
    root = store.new('order', 'captain', 'operator', 'Root')
    first = store.new('answer', 'operator', 'captain', 'First', re=root.id)
    return ship, store, root, first


@pytest.fixture
def holder(ordinary_store, monkeypatch, tmp_path):
    _, store, _, _ = ordinary_store
    clock = SimpleNamespace(monotonic=time.monotonic, monotonic_ns=time.monotonic_ns,
                            time_ns=lambda: time.time_ns() + 2 * post.POST_TIMESTAMP_TICK_NS)
    monkeypatch.setattr(post_lookup, 'time', clock)
    with sqlite3.connect(tmp_path / 'lookup.db', timeout=0) as db:
        index = post_lookup.Holder(store, db)
        try:
            index.refresh()
            assert index.certified is not None
            yield index
        finally:
            index.close()


def deadline():
    # Exercise the holder proof without tying the test result to process scheduling.
    return time.monotonic_ns() + 30_000_000_000


def test_post_index_setting_defaults_off_and_requires_a_boolean(drydock, capsys, operator):
    args = ['--ship', str(drydock), 'post-index']
    assert shipmod.load(drydock).post_index is False
    assert cli.main(args) == 2
    assert capsys.readouterr().err == 'qd: the post index is off: set post_index = true under [ship] to use it\n'
    toml = drydock / 'ship.toml'
    toml.write_text(toml.read_text().replace('[ship]', '[ship]\npost_index = "true"', 1))
    assert cli.main(args) == 2
    assert capsys.readouterr().err == 'qd: ship.post_index must be true or false\n'


def test_reference_and_thread_use_the_canonical_bytes(ordinary_store, holder):
    _, store, root, first = ordinary_store
    for ref in (root.id, root.short):
        assert post.Message.from_json(holder.answer(ref, None, deadline()).decode()) == root
    result = holder.answer(first.short, 'operator', deadline())
    assert post_lookup._thread_from_wire(json.loads(result)) == post_threads.whole(store, first.short, 'operator')


def test_exact_legacy_and_current_shorts_and_missing(ordinary_store, holder):
    _, store, root, _ = ordinary_store
    legacy = replace(root, id='ord-20300101-0000-captain-abcd')
    other = replace(legacy, id=legacy.id.replace('-0000-', '-0001-'))
    store.write(legacy)
    holder.refresh()
    assert post.Message.from_json(holder.answer(legacy.short, None, deadline()).decode()) == legacy
    store.write(other)
    holder.refresh()
    assert holder.answer(legacy.short, None, deadline()) is None
    assert holder.answer(legacy.short[:-1], None, deadline()) is None
    assert post.Message.from_json(holder.answer(other.id, None, deadline()).decode()) == other
    assert post.Message.from_json(holder.answer(root.short, None, deadline()).decode()) == root


def test_reply_to_an_old_ancestor_during_the_read_invalidates_the_candidate(ordinary_store, holder, monkeypatch):
    _, store, root, first = ordinary_store
    response = store.new('answer', 'operator', 'captain', 'Nested', re=first.id)
    holder.refresh()
    original = holder._message
    published = []

    def publish(*args):
        candidate = original(*args)
        if not published:
            published.append(store.new('answer', 'operator', 'captain', 'Late reply', re=root.id))
        return candidate

    with monkeypatch.context() as scoped:
        scoped.setattr(holder, '_message', publish)
        assert holder.answer(response.short, 'operator', deadline()) is None
    assert len(published) == 1
    holder.refresh()
    result = post_lookup._thread_from_wire(json.loads(holder.answer(response.short, 'operator', deadline())))
    assert result == post_threads.whole(store, response.short, 'operator')
    assert published[0] in result.messages


def test_lost_watch_needs_a_complete_new_inventory(ordinary_store, holder):
    _, store, root, _ = ordinary_store
    holder.watch.close()
    late = store.new('answer', 'operator', 'captain', 'After watch loss', re=root.id)
    assert holder.answer(late.id, None, deadline()) is None
    holder.refresh()
    assert post.Message.from_json(holder.answer(late.id, None, deadline()).decode()) == late


def test_interrupted_inventory_cannot_age_into_a_proof(ordinary_store, holder, monkeypatch):
    _, store, root, _ = ordinary_store
    holder.close()
    read = holder._entry
    published = []

    def publish(*args):
        if not published:
            published.append(store.new('answer', 'operator', 'captain', 'During inventory', re=root.id))
        return read(*args)

    with monkeypatch.context() as scoped:
        scoped.setattr(holder, '_entry', publish)
        holder.refresh()
    assert published and holder.certified is None
    assert holder.answer(root.id, None, deadline()) is None
    holder.retry_at = 0
    holder.refresh()
    assert post.Message.from_json(holder.answer(published[0].id, None, deadline()).decode()) == published[0]


def test_busy_database_uses_no_candidate(ordinary_store, holder, tmp_path):
    _, _, root, _ = ordinary_store
    with sqlite3.connect(tmp_path / 'lookup.db', timeout=0) as busy:
        busy.execute('BEGIN EXCLUSIVE')
        assert holder.answer(root.id, None, deadline()) is None
    assert holder.answer(root.id, None, deadline()) is not None


@pytest.fixture
def fixed_holder(ordinary_store, monkeypatch, tmp_path):
    """A holder certified under a fixed clock, later than every fixture file by more than the tick."""
    _, store, _, _ = ordinary_store
    now = time.time_ns() + 2 * post.POST_TIMESTAMP_TICK_NS
    clock = SimpleNamespace(monotonic=time.monotonic, monotonic_ns=time.monotonic_ns, time_ns=lambda: now)
    monkeypatch.setattr(post_lookup, 'time', clock)
    with sqlite3.connect(tmp_path / 'fixed.db', timeout=0) as db:
        index = post_lookup.Holder(store, db)
        try:
            index.refresh()
            assert index.certified == now
            yield index, now
        finally:
            index.close()


def recent(path, now):
    """Stamp a path within the fixed clock's tick: a change the reader cannot yet prove settled."""
    os.utime(path, ns=(now - 1_000_000, now - 1_000_000), follow_symlinks=False)


def test_unrelated_runtime_activity_keeps_the_candidate(ordinary_store, fixed_holder):
    ship, store, root, first = ordinary_store
    holder, now = fixed_holder
    (ship.runtime / 'service-activity').write_text('unrelated')
    recent(ship.runtime, now)
    assert post.Message.from_json(holder.answer(root.id, None, deadline()).decode()) == root
    result = holder.answer(first.short, 'operator', deadline())
    assert post_lookup._thread_from_wire(json.loads(result)) == post_threads.whole(store, first.short, 'operator')


@pytest.mark.parametrize('target', ['declaration', 'post'])
def test_recent_actual_inputs_still_use_no_candidate(ordinary_store, fixed_holder, target):
    ship, _, root, first = ordinary_store
    holder, now = fixed_holder
    trusted_files.make(ship.runtime, 'operator')
    path = {'declaration': ship.folder / 'ship.toml', 'post': ship.runtime / 'post'}[target]
    assert holder.answer(first.short, 'operator', deadline()) is not None
    recent(path, now)
    assert holder.answer(first.short, 'operator', deadline()) is None
    if target == 'declaration':
        assert holder.answer(root.id, None, deadline()) is None


def test_an_input_changed_during_the_read_uses_no_candidate(ordinary_store, fixed_holder, monkeypatch):
    ship, _, root, _ = ordinary_store
    holder, _ = fixed_holder
    declaration = ship.folder / 'ship.toml'
    original = holder._message

    def rewrite(*args):
        candidate = original(*args)
        declaration.write_text(declaration.read_text())
        return candidate

    with monkeypatch.context() as scoped:
        scoped.setattr(holder, '_message', rewrite)
        assert holder.answer(root.id, None, deadline()) is None
    assert holder.answer(root.id, None, deadline()) is not None


def test_a_linked_runtime_uses_no_candidate(ordinary_store, fixed_holder, monkeypatch):
    ship, _, root, _ = ordinary_store
    holder, _ = fixed_holder
    runtime, real = ship.runtime, ship.runtime.with_name('runtime-real')

    def link():
        runtime.rename(real)
        runtime.symlink_to(real.name)

    link()
    assert holder.answer(root.id, None, deadline()) is None
    runtime.unlink()
    real.rename(runtime)
    assert holder.answer(root.id, None, deadline()) is not None
    original = holder._message

    def replace_during_read(*args):
        candidate = original(*args)
        link()
        return candidate

    with monkeypatch.context() as scoped:
        scoped.setattr(holder, '_message', replace_during_read)
        assert holder.answer(root.id, None, deadline()) is None


def test_runtime_identity_absence_and_type(ordinary_store):
    ship, store, _, _ = ordinary_store
    runtime, old = ship.runtime, ship.runtime.with_name('runtime-old')
    started = time.time_ns() + 2 * post.POST_TIMESTAMP_TICK_NS
    clock = SimpleNamespace(time_ns=lambda: started)
    with pytest.MonkeyPatch.context() as scoped:
        scoped.setattr(post_lookup, 'time', clock)
        before, observe = post_lookup._ordinary_inputs(store, None, started)
        (runtime / 'service-activity').write_text('unrelated')
        assert observe() == before
        runtime.rename(old)
        runtime.mkdir()
        (old / 'post').rename(runtime / 'post')
        # The same post folder under another runtime directory: the runtime's entry names the new directory.
        assert observe()[1] != before[1]
        (runtime / 'post').rename(old / 'post')
        runtime.rmdir()
        with pytest.raises(post_lookup.post_index.IndexUnavailable, match='ordinary store is unproved'):
            post_lookup._ordinary_inputs(store, None, started)
        runtime.write_text('not a directory')
        with pytest.raises(post_lookup.post_index.IndexUnavailable, match='runtime is not a directory'):
            post_lookup._ordinary_inputs(store, None, started)
        runtime.unlink()
        old.rename(runtime)
        assert post_lookup._ordinary_inputs(store, None, started)[0][1] == before[1]


def quiet(seat_folder, at):
    """Replace the seat's quiet observation as the service does: a temporary file renamed over the old one."""
    durable.replace_file(seat_folder / trusted_files.PERSON_QUIET, json.dumps({'quiet_since': at}))


def test_unrelated_trusted_replacements_keep_the_seat_thread(ordinary_store, fixed_holder, monkeypatch):
    ship, store, _, first = ordinary_store
    holder, now = fixed_holder
    seat = trusted_files.make(ship.runtime, 'operator')
    trusted = trusted_files.root(ship.runtime)
    canonical = post_threads.whole(store, first.short, 'operator')
    assert post_lookup._thread_from_wire(json.loads(holder.answer(first.short, 'operator', deadline()))) == canonical
    for at in (1, 2):
        quiet(seat, at)
        durable.replace_file(trusted / 'unrelated.json', json.dumps({'at': at}))
    for folder in (trusted, seat):
        recent(folder, now)
    result = holder.answer(first.short, 'operator', deadline())
    assert result is not None and post_lookup._thread_from_wire(json.loads(result)) == canonical
    original, replaced = holder._message, []

    def replace_during_read(*args):
        candidate = original(*args)
        if not replaced:
            replaced.append(quiet(seat, 3))
            for folder in (trusted, seat):
                recent(folder, now)
        return candidate

    with monkeypatch.context() as scoped:
        scoped.setattr(holder, '_message', replace_during_read)
        result = holder.answer(first.short, 'operator', deadline())
    assert replaced and result is not None and post_lookup._thread_from_wire(json.loads(result)) == canonical


def test_a_present_or_new_refusal_journal_uses_no_candidate(ordinary_store, fixed_holder, monkeypatch):
    ship, _, _, first = ordinary_store
    holder, now = fixed_holder
    seat = trusted_files.make(ship.runtime, 'operator')
    journal = seat / trusted_files.REFUSAL
    original = holder._message

    def write_during_read(*args):
        candidate = original(*args)
        if not journal.exists():
            journal.write_text('{}')
            os.utime(journal, ns=(now - 3 * post.POST_TIMESTAMP_TICK_NS,) * 2)
        return candidate

    with monkeypatch.context() as scoped:
        scoped.setattr(holder, '_message', write_during_read)
        assert holder.answer(first.short, 'operator', deadline()) is None
    assert journal.exists()
    for stamp in (now - 3 * post.POST_TIMESTAMP_TICK_NS, now - 1_000_000):
        os.utime(journal, ns=(stamp, stamp))
        assert holder.answer(first.short, 'operator', deadline()) is None
    journal.unlink()
    assert holder.answer(first.short, 'operator', deadline()) is not None


@pytest.mark.parametrize('target', ['trusted root', 'reader folder'])
@pytest.mark.parametrize('replacement', ['link', 'directory', 'file'])
def test_a_replaced_or_linked_trusted_ancestor_uses_no_candidate(
        ordinary_store, fixed_holder, monkeypatch, target, replacement):
    ship, _, _, first = ordinary_store
    holder, _ = fixed_holder
    seat = trusted_files.make(ship.runtime, 'operator')
    path = {'trusted root': trusted_files.root(ship.runtime), 'reader folder': seat}[target]
    moved = path.with_name(path.name + '-real')

    def replace_ancestor():
        path.rename(moved)
        if replacement == 'link':
            path.symlink_to(moved.name)
        elif replacement == 'directory':
            # The same contents under a new directory: only its identity tells it apart.
            path.mkdir()
            for entry in moved.iterdir():
                entry.rename(path / entry.name)
        else:
            path.write_text('not a directory')

    def restore():
        if path.is_symlink() or path.is_file():
            path.unlink()
        else:
            for entry in path.iterdir():
                entry.rename(moved / entry.name)
            path.rmdir()
        moved.rename(path)

    assert holder.answer(first.short, 'operator', deadline()) is not None
    if replacement != 'directory':
        replace_ancestor()
        assert holder.answer(first.short, 'operator', deadline()) is None
        if replacement == 'file':
            with pytest.raises(post_lookup.post_index.IndexUnavailable, match=f'the {target} is not a directory'):
                post_lookup._ordinary_inputs(holder.store, 'operator', post_lookup.time.time_ns())
        restore()
        assert holder.answer(first.short, 'operator', deadline()) is not None
    original, replaced = holder._message, []

    def replace_during_read(*args):
        candidate = original(*args)
        if not replaced:
            replaced.append(replace_ancestor())
        return candidate

    with monkeypatch.context() as scoped:
        scoped.setattr(holder, '_message', replace_during_read)
        assert holder.answer(first.short, 'operator', deadline()) is None
    assert replaced and holder.certified is not None
    restore()
    assert holder.answer(first.short, 'operator', deadline()) is not None


def test_client_abandons_a_late_attempt_once(ordinary_store, monkeypatch):
    _, store, root, _ = ordinary_store
    called, release = threading.Event(), threading.Event()
    exchanges = []

    def wait_for_release(store, request, deadline):
        exchanges.append(json.loads(request))
        called.set()
        release.wait()
        return root.to_json().encode()

    monkeypatch.setattr(post_lookup, '_connect', wait_for_release)
    try:
        assert post_lookup.try_read(store, root.short) is None
        assert called.wait(10) and len(exchanges) == 1
        assert exchanges[0][1:] == [root.short, None]
    finally:
        release.set()


def test_ordinary_command_attempts_once_and_falls_back_to_one_read(
        ordinary_store, capsys, operator, monkeypatch):
    ship, _, root, _ = ordinary_store
    argv = ['--ship', str(ship.folder), 'thread', root.short, '--whole']
    assert cli.main(argv) == 0
    off = capsys.readouterr()
    toml = ship.folder / 'ship.toml'
    toml.write_text(toml.read_text().replace('[ship]', '[ship]\npost_index = true', 1))
    loads, attempts = [], []
    load = post.Store._load_current

    def canonical(store):
        loads.append(store.dir)
        return load(store)

    def unavailable(store, ref, *, reader=None):
        attempts.append((ref, reader))
        return None

    monkeypatch.setattr(post.Store, '_load_current', canonical)
    monkeypatch.setattr(post_lookup, 'try_read', unavailable)
    assert cli.main(argv) == 0
    assert capsys.readouterr() == off
    assert loads == [ship.runtime / 'post/store'] and attempts == [(root.short, 'operator')]

    for ref, to in ((root.short, []), (root.id, ['--to', 'captain'])):
        args = ['--ship', str(ship.folder), 'post', 'answer', *to, '--re', ref, f'Reply to {ref}']
        assert cli.main(args) == 0
        assert capsys.readouterr().out.startswith('Posted ')
    assert attempts[1:] == [(root.short, None), (root.id, None)]


def test_thread_command_falls_back_while_index_discovery_is_blocked(
        ordinary_store, capsys, operator, monkeypatch):
    ship, _, root, _ = ordinary_store
    argv = ['--ship', str(ship.folder), 'thread', root.short, '--whole']
    assert cli.main(argv) == 0
    off = capsys.readouterr()
    toml = ship.folder / 'ship.toml'
    toml.write_text(toml.read_text().replace('[ship]', '[ship]\npost_index = true', 1))

    entered, release = threading.Event(), threading.Event()
    discoveries, loads = [], []
    ordinary, load = post_lookup.ordinary, post.Store._load_current

    def blocked(store):
        discoveries.append(store.dir)
        entered.set()
        release.wait()
        return ordinary(store)

    def canonical(store):
        loads.append(store.dir)
        return load(store)

    monkeypatch.setattr(post_lookup, 'ordinary', blocked)
    monkeypatch.setattr(post.Store, '_load_current', canonical)
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(cli.main, argv)
        try:
            assert entered.wait(10)
            assert result.result(timeout=10) == 0
            assert capsys.readouterr() == off
            assert loads == discoveries == [ship.runtime / 'post/store']
        finally:
            release.set()


def test_candidate_whole_and_numbered_output_keep_the_same_receipts(
        ordinary_store, holder, monkeypatch, capsys):
    ship, store, root, _ = ordinary_store
    root = store.new('order', 'operator', 'captain', 'Long text ' * 15000)
    reply = store.new('answer', 'operator', 'captain', 'Receipt', re=root.id)
    holder.refresh()
    payload = post_threads.whole(store, root.short, 'captain')
    assert reply.id in payload.readable
    toml = ship.folder / 'ship.toml'
    original = toml.read_text()
    monkeypatch.setenv('QD_SEAT', 'captain')
    calls, receipts = [], []
    monkeypatch.setattr(post_reads, 'record_part', lambda *args: receipts.append(args[1:]))
    monkeypatch.setattr(post_reads, 'record', lambda *args: receipts.append(args[1:]))

    def read(store, reference, *, reader=None):
        calls.append((reference, reader))
        return payload

    monkeypatch.setattr(post_lookup, 'try_read', read)
    argv = ['--ship', str(ship.folder), 'thread', root.short]
    commands = (['--whole'], ['--part', '1'], ['--json'])
    for options in commands:
        toml.write_text(original)
        assert cli.main([*argv, *options]) == 0
        off = capsys.readouterr()
        receipt = receipts[-1]
        toml.write_text(original.replace('[ship]', '[ship]\npost_index = true', 1))
        assert cli.main([*argv, *options]) == 0
        assert capsys.readouterr() == off
        assert receipts[-1] == receipt
    assert calls == [(root.short, 'captain')] * len(commands)


def test_the_host_has_no_inotify_instance_to_give_for_this_file(tmp_path):
    """The shim and the stand-in this file runs under (watch_standin.host_proof)."""
    host_proof(tmp_path)
