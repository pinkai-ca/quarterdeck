"""Generated targeted delivery, compared with the ordinary inventory path.

Every watch here is the host-free stand-in (tests/watch_standin.py), and the host itself has no inotify instance to
give for the file's length, so no case depends on how busy the machine is. The unavailable cases meet a refused
instance or registration through post_index's own code."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import errno
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import alarms, file_watch, pending, post, post_append, post_index, turn_failure
from tests.watch_standin import Watches, scarce_host
from .test_delivery_notice_eligibility import BRIEF, accepted_once, crew, delivery
from .test_delivery_reading import human_delivery

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture(autouse=True)
def watches(monkeypatch):
    """The stand-in watch for every case, on a host with no instance to give (watch_standin)."""
    scarce_host(monkeypatch)
    standin = Watches.install(monkeypatch)
    yield standin
    standin.close_all()


@pytest.fixture
def warmed(delivery, monkeypatch):
    w = delivery
    svc, store = w.svc, w.svc.store
    svc.delivery_ready = True
    # Age the prior inventory and routing inputs without sleeping. After
    # publication the reference Store must see a young directory as usual.
    def later():
        return time.time_ns() + 5 * post.POST_TIMESTAMP_TICK_NS

    monkeypatch.setattr(post_append, 'time', SimpleNamespace(time_ns=later))
    monkeypatch.setattr(post, 'time', Mock(wraps=time, time_ns=later))
    w.new = store.prepare('order', 'worker', w.seat.name, 'New work')
    assert store._cache_at is not None
    w.hits, w.inventories, w.alarms = [], [], []
    read = post_append.DeliveryAppend.read
    listing = post.post_dir.list_children

    def observed(self, reader, recipient, *, selection):
        found = read(self, reader, recipient, selection=selection)
        if found is not None:
            w.hits.append('queue' if selection else 'inbox')
        return found

    def listed(folder, **kwargs):
        if folder == store.dir and kwargs.get('with_stat'):
            w.inventories.append(post._READING.get())
        return listing(folder, **kwargs)

    monkeypatch.setattr(post_append.DeliveryAppend, 'read', observed)
    monkeypatch.setattr(post.post_dir, 'list_children', listed)
    monkeypatch.setattr(svc, 'needs_human', lambda seat, **kwargs: w.alarms.append(seat.name))
    return w


def filing(w):
    return post.service_pass(filed=(w.svc.runtime, w.svc.filed_recipients))


def publish(w):
    post.time.time_ns = time.time_ns
    path = post.write_drop(w.svc.runtime, w.new)
    assert post.file_drops(w.svc.store) == []
    assert not path.exists() and list(w.svc.filed_recipients) == [w.seat.name]
    return post._APPEND.get().watch


def between(w, monkeypatch, change):
    deliver = w.svc.deliveries

    def after_inbox(*, only):
        change()
        deliver(only=only)

    monkeypatch.setattr(w.svc, 'deliveries', after_inbox)


@crew
@pytest.mark.parametrize('reference', [False, True])
def test_local_drop_rechecks_each_stage_and_leaves_no_certificate(warmed, monkeypatch, reference):
    w = warmed
    store = w.svc.store
    if reference:
        monkeypatch.setattr(post_append.DeliveryAppend, '_arm', lambda *args: False)
    with filing(w):
        watch = publish(w)
        w.svc.drain_deliveries()
        assert w.hits == ([] if reference else ['inbox', 'queue'])
        if not reference:
            assert watch.fd is None and not w.inventories and store._cache_at is None
        else:
            assert len(w.inventories) == 2 and w.inventories[0] is not w.inventories[1]
        assert w.alarms == [w.seat.name] and not w.svc.filed_recipients
        assert w.checks == [(False, False), (True, False)] and not w.reads
        assert w.new.short in (store.dir.parent / 'inbox' / (w.seat.name + '.md')).read_text()
        w.inventories.clear()
        assert store.all() == [w.message, w.new]
        if not reference:
            assert w.inventories == [None]  # the later ordinary read must still certify
    accepted_once(w, w.new)


@crew
def test_a_filed_timer_keeps_its_header_in_both_reads_without_an_extra_listing(warmed):
    w = warmed
    unit = 'fictional-daily-round'
    w.new = w.svc.store.prepare('order', post.SHIP, w.seat.name, 'Synthetic round', timer=unit)
    w.inventories.clear()
    with filing(w):
        publish(w)
        w.svc.drain_deliveries()
        assert w.hits == ['inbox', 'queue'] and not w.inventories
        text = (w.svc.runtime / 'post/inbox' / (w.seat.name + '.md')).read_text()
        assert f'timer {unit}' in text
    accepted_once(w, w.new)


@crew
@pytest.mark.parametrize('stage', ['before inbox', 'before queue'])
@pytest.mark.parametrize('change', ['replace', 'arrival', 'route', 'lost', 'clock'])
def test_invalidation_reopens_the_current_reading(warmed, monkeypatch, stage, change):
    w = warmed
    svc, store = w.svc, w.svc.store
    expected = [w.new]
    selected = []
    svc.deliver = lambda seat, messages: selected.extend(messages)

    def invalidate():
        if change == 'replace':
            expected[0] = replace(w.new, body='New body')
            post.durable.replace_file(store.dir / (w.new.id + '.json'), expected[0].to_json())
        elif change == 'arrival':
            extra = replace(w.new, id=w.new.id + '-other', at=w.new.at - timedelta(seconds=1))
            post.Store(svc.runtime).write(extra)
            expected.insert(0, extra)
        elif change == 'route':
            with svc.ship.file.open('a') as out:
                out.write('\n[forward]\nreader="worker@elsewhere"\n')
            expected.clear()
        elif change == 'lost':
            monkeypatch.setattr(watch, 'names', lambda: None)
        elif change == 'clock':
            monkeypatch.setattr(post_append.time, 'time_ns', lambda: 1)

    with filing(w):
        watch = publish(w)
        assert watch is not None
        if stage == 'before inbox':
            invalidate()
        else:
            between(w, monkeypatch, invalidate)
        svc.drain_deliveries()
        assert watch.fd is None and w.inventories
        assert w.hits == ([] if stage == 'before inbox' else ['inbox'])
        assert selected == expected == svc.attempts.undelivered(post.Store(svc.runtime), w.seat.name)
        assert w.alarms == [w.seat.name]


@crew
@pytest.mark.parametrize('reference', [False, True])
@pytest.mark.parametrize('change', ['before notice', 'notice', 'attempt', 'owner'])
def test_admission_is_independent_of_both_reads(warmed, monkeypatch, reference, change):
    w = warmed
    svc = w.svc
    if reference:
        monkeypatch.setattr(post_append.DeliveryAppend, '_arm', lambda *args: False)

    def late_change():
        if change in ('before notice', 'notice'):
            older = replace(w.new, kind='report', sender='ship', body=BRIEF, at=w.new.at - timedelta(days=2))
            (svc.store.dir / 'other.json').write_text(older.to_json())
        elif change == 'attempt':
            previous = svc.attempts.open(w.new, w.seat.name, None, None, None)
            svc.attempts.close(previous, 'delivered')
        else:
            monkeypatch.setattr(pending, 'current_identity', lambda seat: None)

    admission = post.admission

    @contextmanager
    def changed(runtime, name, **kwargs):
        with admission(runtime, name, **kwargs):
            if name == w.seat.name and w.checks == [(False, False)]:
                late_change()
            yield

    with filing(w):
        publish(w)
        if change == 'before notice':
            deliver = svc.deliver

            def changed_selection(seat, messages):
                late_change()
                return deliver(seat, messages)

            monkeypatch.setattr(svc, 'deliver', changed_selection)
        else:
            monkeypatch.setattr(post, 'admission', changed)
        svc.drain_deliveries()
    assert w.hits == ([] if reference else ['inbox', 'queue'])
    if change == 'before notice':
        assert w.checks == [(False, True)] and w.reads == [False]
    else:
        assert w.checks == [(False, False), (True, change == 'notice')]
        assert w.reads == ([True] if change == 'notice' else [])
    assert not w.terminal.typed and pending.journals(w.seat) == ([], [])
    assert [a.result for a in svc.attempts.for_message(w.new.id)] == (['delivered'] if change == 'attempt' else [])
    assert w.alarms == [w.seat.name]


@crew
@pytest.mark.parametrize('reference', [False, True])
def test_uncertain_attempt_between_stages_keeps_the_alarm(warmed, monkeypatch, reference):
    w = warmed
    svc = w.svc
    if reference:
        monkeypatch.setattr(post_append.DeliveryAppend, '_arm', lambda *args: False)
    monkeypatch.delattr(svc, 'needs_human')  # run the service's own standing alarm check
    monkeypatch.setattr(turn_failure, 'error_hold', lambda seat: 'waiting for review')
    monkeypatch.setattr(svc, 'alarm_recipients', lambda *args: ['worker'])

    def notify(service, name, human, reason, body, **kwargs):
        if 'channel' not in kwargs:
            w.alarms.append((name, human, reason, body, kwargs['initial']))

    def hold():
        attempt = svc.attempts.open(w.new, w.seat.name, None, None, None)
        svc.attempts.close(attempt, 'uncertain')

    monkeypatch.setattr(alarms, 'notify', notify)
    between(w, monkeypatch, hold)
    with filing(w):
        publish(w)
        svc.drain_deliveries()
    assert w.hits == ([] if reference else ['inbox', 'queue'])
    assert not w.terminal.typed and not w.checks and pending.journals(w.seat) == ([], [])
    assert [a.result for a in svc.attempts.for_message(w.new.id)] == ['uncertain']
    assert w.alarms == [(w.seat.name, False, 'waiting for review',
                         f'{w.seat.name} obstructed, waiting for review', ['worker'])]


@crew
def test_backdated_reply_does_not_mutate_the_old_reading(warmed):
    w = warmed
    store = w.svc.store
    last = store.new('answer', 'worker', w.seat.name, 'Last', re=w.message)
    w.new = replace(store.prepare('answer', 'worker', w.seat.name, 'Earlier', re=w.message),
                    at=w.message.at - timedelta(minutes=1))
    messages, replies = store._loaded()
    prior = replies[w.message.id]
    with filing(w):
        publish(w)
        with post.reading_pass(store=store, fresh=True, filed_to=w.seat.name):
            assert store.all() == [w.new, w.message, last]
            assert store.replies(w.message) == [w.new, last]
            assert store.proved_inventory() is None
    assert w.hits == ['inbox']
    assert messages == [w.message, last] and replies[w.message.id] is prior and prior == [last]


@crew
@pytest.mark.parametrize('case', ['young', 'unavailable', 'unregistered', 'two drops', 'links',
                                  'changed before watch'])
def test_no_proof_uses_the_ordinary_inventory(warmed, monkeypatch, watches, case):
    w = warmed
    svc, store = w.svc, w.svc.store
    opened = []
    original = post_index.DirectoryChanges.__init__

    def observed(self, *args):
        original(self, *args)
        opened.append(self)

    monkeypatch.setattr(post_index.DirectoryChanges, '__init__', observed)
    if case == 'young':
        post.time.time_ns = lambda: store.dir.stat().st_mtime_ns
        assert store.all() == [w.message] and store._cache_at is None
        w.inventories.clear()
    elif case == 'unavailable':  # no instance to give, through post_index's own code
        watches.refuse('instance', errno.EMFILE)
    elif case == 'unregistered':  # an instance, but no watch on the store
        watches.refuse('registration', errno.ENOSPC)
    elif case == 'links':
        monkeypatch.setattr(post, '_single_link', lambda info: False)
    elif case == 'changed before watch':
        prior = store.dir.stat()
        post.Store(svc.runtime).new('report', 'worker', 'ship', 'Another post')
        # Force a distinct stamp even if the fixture used a single clock tick.
        os.utime(store.dir, ns=(prior.st_atime_ns, prior.st_mtime_ns - 2 * post.POST_TIMESTAMP_TICK_NS))
    with filing(w):
        watch = publish(w)
        if case == 'two drops':
            extra = replace(w.new, id=w.new.id + '-second', to='ship')
            store.publish_text(extra, extra.to_json())
            assert watch.fd is None
        svc.drain_deliveries()
    assert not w.hits and w.inventories and w.alarms == [w.seat.name]
    if case in ('unavailable', 'unregistered'):
        stage, code = ('instance', errno.EMFILE) if case == 'unavailable' else ('registration', errno.ENOSPC)
        assert opened and all(watch.fd is None and watch.cause == file_watch.reason(stage, code) for watch in opened)
        assert watches.outstanding() == (set(), set()), 'a refused registration also closes its instance'
    accepted_once(w, w.new)


def test_the_host_has_no_inotify_instance_to_give_for_this_file():
    """The host shim this file runs under (watch_standin.scarce_host): the real C library's own inotify_init1, as
    any module but post_index would call it, answers -1 with EMFILE, so no case here can lean on the host's."""
    import ctypes
    library = ctypes.CDLL(None, use_errno=True)
    initialize = library.inotify_init1
    initialize.argtypes, initialize.restype = (ctypes.c_int,), ctypes.c_int  # as service_wait sets them
    ctypes.set_errno(0)
    assert initialize(os.O_NONBLOCK | os.O_CLOEXEC) == -1 and ctypes.get_errno() == errno.EMFILE
    assert library.getpid() == os.getpid(), 'every other function is the real library\'s'


@crew
def test_coalesced_replacement_before_first_watch_drain_uses_actual_bytes(warmed, monkeypatch):
    w = warmed
    store = w.svc.store
    write = store._write_text
    changed = replace(w.new, body='New body')

    def replace_before_return(message, text):
        path = write(message, text)
        post.durable.replace_file(path, changed.to_json())
        return path

    monkeypatch.setattr(store, '_write_text', replace_before_return)
    with filing(w):
        publish(w)
        w.svc.drain_deliveries()
    assert not w.hits and w.inventories
    accepted_once(w, changed)


@crew
@pytest.mark.parametrize('case', ['failure', 'nested', 'skipped', 'no drain', 'interrupted'])
def test_watch_lifetime_is_bounded_by_filing_and_pass(warmed, monkeypatch, case):
    w = warmed
    store = w.svc.store
    watches = []
    original = post_index.DirectoryChanges.__init__

    def capture(self, *args):
        original(self, *args)
        watches.append(self)

    def fail(*args):
        raise OSError('publication interrupted')

    monkeypatch.setattr(post_index.DirectoryChanges, '__init__', capture)
    with filing(w):
        if case == 'failure':
            monkeypatch.setattr(store, '_write_text', fail)
            with pytest.raises(OSError, match='interrupted'):
                store.publish_text(w.new, w.new.to_json())
            assert not w.svc.filed_recipients and watches[0].fd is None
        else:
            watch = publish(w)
            assert watch.fd is not None
            if case == 'nested':
                with filing(w):
                    assert watch.fd is None
            elif case == 'skipped':
                w.svc.drain_deliveries(exclude=w.seat.name)
            elif case == 'interrupted':
                monkeypatch.setattr(post, 'render_inbox', fail)
                w.svc.drain_deliveries()
            if case != 'no drain':
                assert watch.fd is None
    assert watches and all(watch.fd is None for watch in watches)
    assert post._APPEND.get() is None
