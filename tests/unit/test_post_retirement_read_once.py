"""Compare repeated retirement reads using ordinary synthetic post files."""

from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
import json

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
def test_locked_selection_observes_archive_changes(tmp_path, monkeypatch, change):
    actor = service(tmp_path / 'runtime')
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
    assert retirement.run(actor) == dict(attempts=0, journals=expected_journals)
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
