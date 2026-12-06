"""Compare repeated retirement reads using ordinary synthetic post files."""

from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
import json
import os

import pytest

from quarterdeck import forward_post, lifecycle, post, post_dir, post_retirement as retirement
from tests.unit.test_post_retirement import delivery, service

pytestmark = pytest.mark.usefixtures('retirement_clock')


def put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def before_admission(monkeypatch, actor, name, change):
    admit = post.admission
    armed = True

    @contextmanager
    def admission(runtime, seat, **kwargs):
        nonlocal armed
        if armed and runtime == actor.runtime and seat == name:
            armed = False
            change()
        with admit(runtime, seat, **kwargs):
            yield

    monkeypatch.setattr(post, 'admission', admission)


def test_unchanged_inventory_reuses_order_and_fold_but_rechecks_under_locks(tmp_path, monkeypatch):
    actor = service(tmp_path / 'runtime')
    names = ('alpha', 'beta', 'gamma')
    for name in names:
        delivery(actor, phase='queued', name=name)
    index = actor.runtime / 'post/retired/index/batch.json'
    put(index, dict(format=1, attempts={}))
    put(actor.runtime / 'post/watch-evidence' / ('a' * 32) / 'absent.json', {})
    monkeypatch.setattr(post.time, 'time_ns', lambda: 2**62)
    calls, listings = Counter(), []
    lock_depth = 0
    lifecycle_seats, admitted_seats = [], []
    lock = actor.attempts._locked
    list_children = post_dir.list_children

    @contextmanager
    def attempts_lock(*args, **kwargs):
        nonlocal lock_depth
        with lock(*args, **kwargs):
            lock_depth += 1
            try:
                yield
            finally:
                lock_depth -= 1

    def observe_seat_lock(owner, method, seats):
        original = getattr(owner, method)

        @contextmanager
        def observed(runtime, seat, **kwargs):
            with original(runtime, seat, **kwargs):
                seats.append(seat)
                try:
                    yield
                finally:
                    seats.pop()

        monkeypatch.setattr(owner, method, observed)

    def listed(folder, **kwargs):
        result = list_children(folder, **kwargs)
        if folder in (actor.attempts.dir, index.parent) and kwargs.get('with_stat'):
            assert admitted_seats == lifecycle_seats
            listings.append((folder, len(result), lock_depth, tuple(admitted_seats)))
        return result

    def count(owner, method, name):
        original = getattr(owner, method)

        def observed(*args, **kwargs):
            calls[name] += 1
            return original(*args, **kwargs)

        monkeypatch.setattr(owner, method, observed)

    monkeypatch.setattr(actor.attempts, '_locked', attempts_lock)
    monkeypatch.setattr(post_dir, 'list_children', listed)
    observe_seat_lock(lifecycle, 'claim', lifecycle_seats)
    observe_seat_lock(post, 'admission', admitted_seats)
    count(actor.attempts, '_all_current', 'build')
    count(actor.attempts, 'recheck_inventory', 'recheck')
    count(retirement, '_closure', 'closure')
    count(retirement, '_attempt_view', 'view')

    assert retirement.run(actor) == dict(attempts=0, journals=0)
    scopes = [(0, ()), *((1, (name,)) for name in names), (1, ())]
    assert listings == [(folder, amount, depth, seats) for depth, seats in scopes
                        for folder, amount in ((index.parent, 1), (actor.attempts.dir, 3))]
    assert calls == dict(build=1, recheck=4, closure=1, view=1)

    assert retirement.run(actor) == dict(attempts=0, journals=0)
    assert calls == dict(build=1, recheck=9, closure=1, view=1)
    assert listings[:10] == listings[10:]

    actor.attempts = post.Attempts(actor.runtime)
    actor.store = post.Store(actor.runtime)
    assert retirement.run(actor) == dict(attempts=0, journals=0)
    assert calls == dict(build=1, recheck=9, closure=2, view=2)


def edit_in_place(path, value):
    before, parent = path.stat(), path.parent.stat()
    raw = path.read_bytes()
    changed = json.dumps(value).encode()
    assert len(changed) <= len(raw)
    path.write_bytes(changed.ljust(len(raw)))
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_ino, after.st_size, after.st_mtime_ns) == (before.st_ino, before.st_size, before.st_mtime_ns)
    assert path.parent.stat().st_mtime_ns == parent.st_mtime_ns


def test_service_rechecks_a_relevant_in_place_edit(tmp_path, monkeypatch):
    actor = service(tmp_path / 'runtime')
    _, attempt, journal = delivery(actor, result='withheld')
    monkeypatch.setattr(post.time, 'time_ns', lambda: 2**62)
    revised = retirement.row(replace(attempt, result='delivered'))
    before_admission(monkeypatch, actor, attempt.seat, lambda: edit_in_place(attempt.path, revised))

    assert retirement.run(actor, complete_reads=True) == dict(attempts=1, journals=1)
    assert not journal.exists()
    assert json.loads(retirement.retired(attempt.path, actor.runtime).read_bytes()) == revised


@pytest.mark.parametrize('archived', [False, True])
def test_service_rechecks_a_relevant_sibling_from_another_seat(tmp_path, monkeypatch, archived):
    actor = service(tmp_path / 'runtime')
    message, attempt, journal = delivery(actor)
    sibling = actor.attempts.open(message, 'other', None, None, None)
    sibling = actor.attempts.close(sibling, 'queued')
    revised = retirement.row(replace(sibling, result='delivered'))
    if archived:
        index = actor.runtime / 'post/retired/index/batch.json'
        put(index, dict(format=1, attempts={sibling.path.name: retirement.row(sibling)}))
        index.write_bytes(index.read_bytes() + b'   ')
        sibling.path.unlink()

        def edit():
            edit_in_place(index, dict(format=1, attempts={sibling.path.name: revised}))
    else:
        def edit():
            edit_in_place(sibling.path, revised)

    monkeypatch.setattr(post.time, 'time_ns', lambda: 2**62)
    before_admission(monkeypatch, actor, attempt.seat, edit)
    assert retirement.run(actor, complete_reads=True) == dict(attempts=1, journals=1)
    assert not attempt.path.exists() and not journal.exists()


def test_service_quiet_selection_does_not_list_unrelated_attempts_again(tmp_path, monkeypatch):
    actor = service(tmp_path / 'runtime')
    _, held, journal = delivery(actor, name='alpha', result='withheld', phase='queued')
    waiting = actor.store.new('order', 'lead', 'beta', 'Still-open synthetic task')
    other = actor.attempts.close(actor.attempts.open(waiting, 'beta', None, None, None), 'withheld')
    # Keep the edited row the same size even though the new result is one character longer.
    other.path.write_bytes(other.path.read_bytes() + b' ')
    monkeypatch.setattr(post.time, 'time_ns', lambda: 2**62)
    revised = retirement.row(replace(other, result='delivered'))
    before_admission(monkeypatch, actor, held.seat, lambda: edit_in_place(other.path, revised))
    lists = []
    inventory = actor.attempts._inventory_metadata

    def listed():
        lists.append(True)
        return inventory()

    monkeypatch.setattr(actor.attempts, '_inventory_metadata', listed)
    assert retirement.run(actor, complete_reads=True) == dict(attempts=0, journals=0)
    assert len(lists) == 1
    assert json.loads(other.path.read_bytes())['result'] == 'delivered'
    assert held.path.exists() and journal.exists()


def test_service_move_rechecks_the_whole_inventory_under_all_locks(tmp_path, monkeypatch):
    actor = service(tmp_path / 'runtime')
    message, attempt, journal = delivery(actor, closed=False)
    monkeypatch.setattr(post.time, 'time_ns', lambda: 2**62)
    writer = post.Store(actor.runtime)
    report = writer.prepare('report', attempt.seat, 'lead', 'Done', re=message.id)
    before_admission(monkeypatch, actor, attempt.seat, lambda: writer.write(report))
    locks, listings = [], []

    def observe(owner, attr, name):
        original = getattr(owner, attr)

        @contextmanager
        def held(*args, **kwargs):
            with original(*args, **kwargs):
                locks.append(name)
                try:
                    yield
                finally:
                    locks.pop()

        monkeypatch.setattr(owner, attr, held)

    observe(lifecycle, 'claim', 'lifecycle')
    observe(post, 'admission', 'admission')
    observe(actor.attempts, '_locked', 'attempts')
    inventory = actor.attempts._inventory_metadata
    move = retirement.move

    def listed():
        listings.append(tuple(locks))
        return inventory()

    def moved(source, destination):
        assert listings == [(), ('lifecycle', 'admission', 'attempts')]
        assert tuple(locks) == listings[-1]
        return move(source, destination)

    monkeypatch.setattr(actor.attempts, '_inventory_metadata', listed)
    monkeypatch.setattr(retirement, 'move', moved)
    assert retirement.run(actor, complete_reads=True) == dict(attempts=1, journals=1)
    assert not attempt.path.exists() and not journal.exists()


def test_a_new_sibling_and_journal_binding_are_read_under_the_service_scope(tmp_path, monkeypatch):
    actor = service(tmp_path / 'runtime')
    message, attempt, journal = delivery(actor, result='withheld')
    monkeypatch.setattr(post.time, 'time_ns', lambda: 2**62)

    def add_binding():
        sibling = actor.attempts.open(message, attempt.seat, None, None, None)
        actor.attempts.close(sibling, 'delivered')
        data = json.loads(journal.read_bytes())
        data['attempts'].append(sibling.path.name)
        put(journal, data)

    before_admission(monkeypatch, actor, attempt.seat, add_binding)
    assert retirement.run(actor, complete_reads=True) == dict(attempts=2, journals=1)
    retained = retirement.retired(journal, actor.runtime)
    assert len(json.loads(retained.read_bytes())['attempts']) == 2
    assert not attempt.path.exists() and not journal.exists()


def test_retained_reads_recheck_edits_and_late_closure(tmp_path, monkeypatch):
    actor = service(tmp_path / 'runtime')
    monkeypatch.setattr(post.time, 'time_ns', lambda: 2**62)
    message, waiting, journal = delivery(actor, closed=False)
    _, changing, other_journal = delivery(actor, result='cancelled')
    assert retirement.run(actor) == dict(attempts=0, journals=0)

    stamp = changing.path.stat()
    put(changing.path, retirement.row(replace(changing, result='delivered')))
    assert stamp.st_ino == changing.path.stat().st_ino
    actor.store.new('report', message.to, message.sender, 'Done', re=message.id)
    originals = {path: path.read_bytes() for path in (changing.path, waiting.path, journal, other_journal)}

    assert retirement.run(actor) == dict(attempts=2, journals=2)
    assert retirement.run(actor) == dict(attempts=0, journals=0)
    for path, raw in originals.items():
        assert not path.exists()
        assert retirement.retired(path, actor.runtime).read_bytes() == raw


@pytest.mark.parametrize('replace_file', [False, True])
def test_same_name_attempt_edit_changes_locked_selection(tmp_path, monkeypatch, replace_file):
    actor = service(tmp_path / 'runtime')
    _, attempt, journal = delivery(actor)
    revised = retirement.row(replace(attempt, result='cancelled'))

    def edit():
        if replace_file:
            temporary = attempt.path.with_suffix('.tmp')
            put(temporary, revised)
            temporary.replace(attempt.path)
        else:
            put(attempt.path, revised)

    before_admission(monkeypatch, actor, attempt.seat, edit)
    assert retirement.run(actor) == dict(attempts=0, journals=0)
    assert json.loads(attempt.path.read_text()) == revised
    assert journal.is_file()


@pytest.mark.parametrize('kind', ['order', 'question'])
def test_new_closure_changes_locked_selection_without_an_attempt_edit(tmp_path, monkeypatch, kind):
    actor = service(tmp_path / 'runtime')
    _, anchor, journal = delivery(actor)
    message = actor.store.new(kind, 'lead', anchor.seat, 'Another synthetic task')
    other = actor.attempts.close(actor.attempts.open(message, anchor.seat, None, None, None), 'delivered')
    writer = post.Store(actor.runtime)
    reply = writer.prepare('report' if kind == 'order' else 'answer', anchor.seat, 'lead', 'Done', re=message.id)
    before_admission(monkeypatch, actor, anchor.seat, lambda: writer.write(reply))
    originals = {path: path.read_bytes() for path in (anchor.path, other.path, journal)}

    assert retirement.run(actor) == dict(attempts=2, journals=1)
    for path, raw in originals.items():
        assert not path.exists()
        assert retirement.retired(path, actor.runtime).read_bytes() == raw


def test_canonical_projection_changes_locked_selection(tmp_path, monkeypatch):
    actor = service(tmp_path / 'runtime')
    (tmp_path / 'ship.toml').write_text('[ship]\n')
    order, attempt, journal = delivery(actor)
    route = forward_post.path(actor.runtime, order.id)
    before_admission(monkeypatch, actor, attempt.seat, lambda: put(
        route, {'from': f'{attempt.seat}@{tmp_path.name}', 'to': f'other@{tmp_path.name}'}))
    assert retirement.run(actor) == dict(attempts=0, journals=0)
    assert attempt.path.is_file() and journal.is_file()


def test_locked_read_ignores_an_enclosing_presentation_snapshot(tmp_path, monkeypatch):
    actor = service(tmp_path / 'runtime')
    order, attempt, journal = delivery(actor)
    route = forward_post.path(actor.runtime, order.id)
    (tmp_path / 'ship.toml').write_text('[ship]\n')
    before_admission(monkeypatch, actor, attempt.seat, lambda: put(
        route, {'from': f'{attempt.seat}@{tmp_path.name}', 'to': f'other@{tmp_path.name}'}))
    with post.reading_pass(store=actor.store, attempts=actor.attempts):
        assert actor.store.get(order.id).to == attempt.seat
        assert actor.attempts.all()
        assert retirement.run(actor) == dict(attempts=0, journals=0)
    assert attempt.path.is_file() and journal.is_file()


@pytest.mark.parametrize('change', ['index edit', 'active to archive'])
@pytest.mark.parametrize('complete_reads', [False, True])
def test_locked_selection_observes_archive_changes(tmp_path, monkeypatch, change, complete_reads):
    actor = service(tmp_path / 'runtime')
    monkeypatch.setattr(post.time, 'time_ns', lambda: 2**62)
    message, attempt, journal = delivery(actor)
    batch = actor.runtime / 'post/retired/index/batch.json'
    archived = retirement.retired(attempt.path, actor.runtime)
    later = replace(attempt, at='2099-01-01T00:00:00+00:00')
    later_name = f'{message.id}-2.json'
    if change == 'index edit':
        put(batch, dict(format=1, attempts={later_name: retirement.row(later)}))

    def update():
        if change == 'index edit':
            put(batch, dict(format=1, attempts={later_name: retirement.row(replace(later, result='queued'))}))
        else:
            put(batch, dict(format=1, attempts={attempt.path.name: retirement.row(attempt)}))
            archived.parent.mkdir(parents=True)
            attempt.path.rename(archived)

    before_admission(monkeypatch, actor, attempt.seat, update)
    expected_journals = int(change == 'active to archive')
    assert retirement.run(actor, complete_reads=complete_reads) == dict(attempts=0, journals=expected_journals)
    assert journal.exists() == attempt.path.exists() == (change == 'index edit')
    assert archived.exists() == (change == 'active to archive')


@pytest.mark.parametrize('missing', ['store', 'attempts'])
def test_incomplete_listed_read_preserves_missing_file_behavior(tmp_path, monkeypatch, missing):
    actor = service(tmp_path / 'runtime')
    order, attempt, journal = delivery(actor)
    path = attempt.path if missing == 'attempts' else actor.store.dir / f'{order.id}.json'
    read = post_dir.read_text

    def disappearing(source, **kwargs):
        if source == path:
            path.unlink()
        return read(source, **kwargs)

    monkeypatch.setattr(post_dir, 'read_text', disappearing)
    assert retirement.run(actor) == dict(attempts=0, journals=0)
    assert not path.exists()
    assert journal.is_file()
    assert not list((actor.runtime / 'post/retired/index').glob('*.json'))


def test_busy_interrupted_batch_does_not_block_other_seats(tmp_path, monkeypatch):
    actor = service(tmp_path / 'runtime')
    _, attempt, journal = delivery(actor, name='alpha')
    originals = {path: path.read_bytes() for path in (attempt.path, journal)}
    move = retirement.move

    def interrupt(source, destination):
        if source == attempt.path:
            raise InterruptedError('synthetic cut after moving the journal')
        return move(source, destination)

    with monkeypatch.context() as patch:
        patch.setattr(retirement, 'move', interrupt)
        with pytest.raises(InterruptedError):
            retirement.run(actor)
    assert attempt.path.is_file() and not journal.exists()
    _, other, _ = delivery(actor, name='beta')
    with lifecycle.claim(actor.runtime, attempt.seat):
        assert retirement.run(actor) == dict(attempts=1, journals=1)
    assert not other.path.exists() and attempt.path.is_file()
    assert retirement.run(actor) == dict(attempts=1, journals=0)
    assert retirement.run(actor) == dict(attempts=0, journals=0)
    for path, raw in originals.items():
        assert retirement.retired(path, actor.runtime).read_bytes() == raw
