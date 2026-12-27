"""An inbox watch reads the post outside its seat's admission and decides only under it.

The reading whose cost scales with the whole post (the store's listing, every attempt) runs outside the admission and
decides nothing; the admission is taken on every look, for validation and a busy post's notice, and only a look that
may find something reads again under it. Durations here are by an injected clock: the costly reads advance it, and
the admission is measured on it, so nothing depends on how busy the machine is.
"""

from contextlib import contextmanager
import builtins
import io
import json
import os
from pathlib import Path
import threading
import time

import pytest

from quarterdeck import post, post_dir, ship_locks

SEAT = 'seat-synthetic'
OTHER = 'other-synthetic'
ISSUER = 'issuer-synthetic'
WAIT = 0.05  # one wait of a busy post; a hold longer than it is a busy spell
BOUND = 60   # seconds for an awaited event to happen at all; never a measure of speed


class Clock:
    """The watch's monotonic time: the costly reads advance it, nothing else does."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now


class Time:
    def __init__(self, clock):
        self._clock = clock

    def monotonic(self):
        return self._clock.monotonic()

    def __getattr__(self, name):
        return getattr(time, name)


class Watch:
    """One wait_batch in a thread of its own, with what it did under and outside its own admission."""

    def __init__(self, runtime, monkeypatch, cost=0.0, *, stop_after=BOUND, scan=None, validate=None):
        self.runtime, self.cost, self.clock = runtime, cost, Clock()
        self.thread_id = None
        self.held = 0
        self.spans = []            # each watch admission's length on the injected clock
        self.costly = []           # (what, under the admission?) for each costly read in the watch's thread
        self.scans = []            # each scan's answer
        self.results, self.errors = [], []
        self.scanned = threading.Condition()
        self.ended = False
        monkeypatch.setattr(post, 'time', Time(self.clock))
        real_admission, real_list, real_latest = post.admission, post_dir.list_children, post.Attempts.latest
        real_scan = post._watch_scan
        watch = self

        @contextmanager
        def admission(runtime, seat, **kwargs):
            mine = threading.get_ident() == watch.thread_id and seat == SEAT
            with real_admission(runtime, seat, **kwargs) as descriptor:
                began = watch.clock.now
                watch.held += mine
                try:
                    yield descriptor
                finally:
                    watch.held -= mine
                    if mine:
                        watch.spans.append(watch.clock.now - began)

        def costly(what, real, only=None):
            def read(*args, **kwargs):
                if threading.get_ident() == watch.thread_id and (only is None or only(*args)):
                    watch.costly.append((what, watch.held > 0))
                    watch.clock.now += watch.cost
                return real(*args, **kwargs)
            return read

        def scanned(*args):
            answer = (scan or real_scan)(*args)
            with watch.scanned:
                watch.scans.append(answer)
                watch.scanned.notify_all()
            return answer

        monkeypatch.setattr(post, 'admission', admission)
        monkeypatch.setattr(post_dir, 'list_children', costly('store listing', real_list, store_folder))
        monkeypatch.setattr(post.Attempts, 'latest', costly('attempts', real_latest))
        monkeypatch.setattr(post, '_watch_scan', scanned)
        self.real_scan = real_scan

        def run():
            watch.thread_id = threading.get_ident()
            try:
                watch.results.append(post.wait_batch(runtime, SEAT, interval=WAIT / 2, stop_after=stop_after,
                                                     validate=validate))
            except BaseException as error:  # noqa: BLE001 - the test reports whatever ended the watch
                watch.errors.append(error)
            finally:
                with watch.scanned:  # an ended watch wakes every wait on it, whatever it had done
                    watch.ended = True
                    watch.scanned.notify_all()

        self.thread = threading.Thread(target=run)

    def start(self):
        """Start the watch and return once it has looked once (a scan runs only after its registration), or has
        already ended, as a fast delivery or an expected error ends it: never by its registration file, which a
        quick watch retires before anyone sees it."""
        self.thread.start()
        with self.scanned:
            assert self.scanned.wait_for(lambda: self.scans or self.ended, BOUND)
        return self

    def scans_since(self, more=2):
        """Wait until the watch has scanned MORE times from now: one whole look after anything done before it."""
        with self.scanned:
            target = len(self.scans) + more
            assert self.scanned.wait_for(lambda: len(self.scans) >= target or self.ended, BOUND)

    def join(self):
        self.thread.join(BOUND)
        assert not self.thread.is_alive()
        return self

    def under(self):
        return [what for what, admitted in self.costly if admitted]


def store_folder(directory, *args, **kwargs):
    folder = Path(directory)
    return folder.name == 'store' and folder.parent.name == 'post'


@pytest.fixture
def runtime(tmp_path, monkeypatch) -> Path:
    monkeypatch.setattr(ship_locks, 'WAIT', WAIT)
    return tmp_path / 'ship-synthetic' / 'runtime'  # the production layout: the store's canonical reader


def file(runtime, to=SEAT, body='Synthetic work for the watch', **fields):
    """A message, filed from a thread of its own, admitted however briefly the watch holds its post."""
    out = []

    def send():
        deadline = time.monotonic() + BOUND
        while True:
            try:
                out.append(post.Store(runtime).new('order', ISSUER, to, body, **fields))
                return
            except ship_locks.Busy:
                assert time.monotonic() < deadline
                time.sleep(WAIT / 5)

    thread = threading.Thread(target=send)
    thread.start()
    thread.join(BOUND)
    [message] = out
    return message


def held_lines(runtime):
    log = runtime / 'log' / 'service.jsonl'
    if not log.exists():
        return []
    return [row for row in map(json.loads, log.read_text().splitlines()) if row.get('event') == 'post-admission-held'
            and row.get('seat') == SEAT]


def delivered(watch):
    assert not watch.errors, watch.errors
    [(messages, opened)] = watch.results
    assert len(opened) == len(messages)
    assert not post.watch_file(watch.runtime, SEAT).exists(), 'the watch did not retire'
    return [message.id for message in messages]


def certified(monkeypatch):
    """Let a listing certify a moment after the post's newest time: the racy-timestamp tick made small, and then
    waited out by the files' own times, never by a fixed sleep."""
    monkeypatch.setattr(post, 'POST_TIMESTAMP_TICK_NS', 1_000_000)


def settled(runtime):
    """Wait until the post's newest folder time is older than the small tick: a listing begun now certifies."""
    folders = [runtime / 'post' / 'store', runtime / 'post' / 'attempts', runtime / 'post' / 'retired' / 'index']
    newest = max((max(f.stat().st_mtime_ns, f.stat().st_ctime_ns) for f in folders if f.exists()), default=0)
    deadline = time.monotonic() + BOUND
    while time.time_ns() <= newest + 2 * post.POST_TIMESTAMP_TICK_NS:
        assert time.monotonic() < deadline
        time.sleep(0.001)


@pytest.mark.parametrize('cost', [0.5, 5.0, 600.0])
def test_an_idle_watch_reads_the_whole_post_outside_its_admission_at_any_cost(runtime, monkeypatch, cost):
    watch = Watch(runtime, monkeypatch, cost)
    watch.start()
    watch.scans_since()
    for n in range(3):  # filings for another seat change every folder this watch's caches certify on
        file(runtime, OTHER, f'Synthetic work for another seat {n}')
        watch.scans_since()
    assert watch.costly, 'the injected cost never reached a read: the test proves nothing'
    assert ('store listing', False) in watch.costly  # the cold first look and each refresh, outside
    assert watch.under() == [], 'a read of the whole post ran under the idle watch admission'
    assert watch.spans and set(watch.spans) == {0.0}, 'the idle watch held its post for a costly read'
    assert held_lines(runtime) == [], 'a long hold of the idle watch post was logged'
    assert not any(watch.scans), 'nothing waits for the seat, yet a scan said maybe'
    message = file(runtime)
    watch.join()
    assert delivered(watch) == [message.id]


def test_a_waiting_message_is_decided_under_the_admission_from_proved_caches(runtime, monkeypatch):
    certified(monkeypatch)
    message = file(runtime)
    settled(runtime)
    watch = Watch(runtime, monkeypatch, 5.0)
    watch.start()
    watch.join()
    assert delivered(watch) == [message.id]
    assert watch.costly and not watch.under(), 'the deciding look read again what its stamps had proved'
    assert held_lines(runtime) == []


def test_a_message_filed_within_the_tick_is_read_again_under_the_admission(runtime, monkeypatch):
    """The residual cost, stated: a positive that the scan could not certify (a filing within the racy tick) is read
    again under the admission, in full, at the seat's own delivery. The tick is made longer than the test, so a
    listing never certifies, however slowly the test runs."""
    monkeypatch.setattr(post, 'POST_TIMESTAMP_TICK_NS', 10 ** 15)
    message = file(runtime)
    watch = Watch(runtime, monkeypatch, 5.0)
    watch.start()
    watch.join()
    assert delivered(watch) == [message.id]
    assert 'store listing' in watch.under()  # the full listing again, under the admission, at this delivery


def test_a_message_that_lands_during_the_scan_is_delivered_on_the_next_look(runtime, monkeypatch):
    """The stamp is taken before the listing: an item for the seat that lands after the listing but before anything
    else is never hidden by a certified negative until some unrelated filing; the next look reads it."""
    certified(monkeypatch)
    file(runtime, OTHER, 'Synthetic work for another seat')  # the store exists, so the first scan lists it
    settled(runtime)
    landed, begun = [], []
    real_list = post_dir.list_children

    def listing(directory, *args, **kwargs):
        children = real_list(directory, *args, **kwargs)
        if store_folder(directory) and threading.get_ident() == watch.thread_id and not begun:
            begun.append(True)  # once: the filing below lists the store too, from a thread of its own
            landed.append(file(watch.runtime))
        return children

    monkeypatch.setattr(post_dir, 'list_children', listing)
    watch = Watch(runtime, monkeypatch, 0.0, stop_after=BOUND)
    watch.start()
    watch.join()
    assert landed and delivered(watch) == [landed[0].id]
    assert watch.scans[0] is False, 'the listing missed the landing, so the first scan said no'
    assert len(post.Store(runtime).all()) == 2, 'it was delivered without any later filing'


def test_a_stale_yes_delivers_nothing_the_door_already_took(runtime, monkeypatch):
    """The scan says maybe; before the admission the door takes the message; the deciding look reads afresh and
    delivers nothing twice."""
    first = file(runtime)
    took = []

    def scan(*args):
        answer = watch.real_scan(*args)
        if answer and not took:
            def door():
                with post.admission(runtime, SEAT, wait=BOUND):
                    took.append(post.Attempts(runtime).open(first, SEAT, None, None, None))
            thread = threading.Thread(target=door)
            thread.start()
            thread.join(BOUND)
        return answer

    watch = Watch(runtime, monkeypatch, 0.0, scan=scan)
    watch.start()
    watch.scans_since()
    assert took and watch.results == [], 'the watch delivered what the door had taken'
    second = file(runtime, body='Synthetic second work')
    watch.join()
    assert delivered(watch) == [second.id]
    assert [a.message for a in post.Attempts(runtime).all()].count(first.id) == 1


def test_a_transient_scan_failure_reads_again_under_the_admission(runtime, monkeypatch):
    message = file(runtime)
    failed = []

    def scan(store, attempts, look, seat):
        real_undelivered = attempts.undelivered

        def vanished(*args, **kwargs):
            if not failed:
                failed.append(True)
                raise FileNotFoundError('an attempt retired between list and read (synthetic)')
            return real_undelivered(*args, **kwargs)

        attempts.undelivered = vanished
        try:
            return watch.real_scan(store, attempts, look, seat)
        finally:
            del attempts.undelivered

    watch = Watch(runtime, monkeypatch, 0.0, scan=scan)
    watch.start()
    watch.join()
    assert failed and watch.scans[0] is True, 'a failed scan must count as maybe'
    assert delivered(watch) == [message.id]


def test_a_real_error_still_ends_the_watch_from_the_deciding_look(runtime, monkeypatch):
    """The deciding path keeps its own error handling: what fails there under the admission raises, as before."""
    file(runtime)

    def broken(self, *args, **kwargs):
        raise ValueError('synthetic unreadable post')

    monkeypatch.setattr(post.Attempts, 'undelivered', broken)
    watch = Watch(runtime, monkeypatch, 0.0)
    watch.start()
    watch.join()
    assert watch.scans == [True]
    assert [type(error) for error in watch.errors] == [ValueError]
    assert not post.watch_file(runtime, SEAT).exists(), 'the watch did not retire'


def test_an_unreadable_or_partial_file_is_a_maybe(runtime):
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    file(runtime, OTHER, 'Synthetic work for another seat')
    look = post.AttemptsLook(attempts)
    assert post._watch_scan(store, attempts, look, SEAT) is False
    partial = runtime / 'post' / 'store' / 'ord-20320405-0000-synthetic-zzzzaa.json'
    partial.write_text('{"id": "ord-20320405-0000-synthetic-zzzzaa", "kind": "ord')  # written in part
    assert post._watch_scan(store, attempts, look, SEAT) is True
    partial.unlink()
    assert post._watch_scan(store, attempts, look, SEAT) is False
    odd = runtime / 'post' / 'store' / 'ord-20320405-0001-synthetic-zzzzab.json'
    odd.mkdir()  # not a regular file: the listing cannot establish a negative
    assert post._watch_scan(store, attempts, look, SEAT) is True


def test_the_scan_writes_nothing(runtime, monkeypatch):
    """No file is opened for writing, renamed, linked, removed or touched anywhere in the scan, through every refresh:
    cold, after a filing, after an attempt changes, and the attempts' minute rescan."""
    writes, scanning = [], threading.local()
    flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def spy(name, real, written=lambda *args, **kwargs: True):
        def call(*args, **kwargs):
            if getattr(scanning, 'on', False) and written(*args, **kwargs):
                writes.append((name, str(args[0]) if args else ''))
            return real(*args, **kwargs)
        return call

    def mode(*args, **kwargs):
        value = args[1] if len(args) > 1 else kwargs.get('mode', 'r')
        return any(c in value for c in 'wax+')

    monkeypatch.setattr(os, 'open', spy('os.open', os.open, lambda *a, **k: bool((a[1] if len(a) > 1 else
                                                                                   k.get('flags', 0)) & flags)))
    monkeypatch.setattr(builtins, 'open', spy('open', builtins.open, mode))
    monkeypatch.setattr(io, 'open', spy('io.open', io.open, mode))  # Path.open and its write_text and write_bytes
    for name in ('replace', 'rename', 'unlink', 'remove', 'mkdir', 'makedirs', 'rmdir', 'link', 'symlink', 'utime',
                 'truncate', 'ftruncate', 'chmod'):
        monkeypatch.setattr(os, name, spy(f'os.{name}', getattr(os, name)))

    def scan(*args):
        scanning.on = True
        try:
            return watch.real_scan(*args)
        finally:
            scanning.on = False

    watch = Watch(runtime, monkeypatch, 61.0, scan=scan)  # each read past the attempts' minute: a rescan
    watch.start()
    watch.scans_since()
    other = file(runtime, OTHER, 'Synthetic work for another seat')
    watch.scans_since()

    def attempt():
        with post.admission(runtime, OTHER, wait=BOUND):
            post.Attempts(runtime).open(other, OTHER, None, None, None)
    thread = threading.Thread(target=attempt)
    thread.start()
    thread.join(BOUND)
    watch.scans_since()
    message = file(runtime)
    watch.join()
    assert delivered(watch) == [message.id]
    assert ('attempts', False) in watch.costly, 'no attempts refresh ran in the scan: the test proves nothing'
    assert writes == [], writes


def test_a_busy_post_is_said_once_while_a_scan_says_maybe(runtime, monkeypatch, capsys):
    """The positive case of the busy notice (the empty case is test_inbox_watch_busy_post's): scans that say maybe meet
    a post held by another act, the watch stays armed, says so once, and decides once the post is free."""
    release, taken = threading.Event(), threading.Event()
    watch = Watch(runtime, monkeypatch, 0.0, scan=lambda *args: True)
    watch.start()

    def keep():
        with post.admission(runtime, SEAT, wait=BOUND):
            taken.set()
            release.wait(BOUND)

    holder = threading.Thread(target=keep)
    holder.start()
    assert taken.wait(BOUND)
    watch.scans_since(3)  # several scans that say maybe, each meeting the busy post
    assert all(watch.scans) and watch.results == [] and watch.thread.is_alive()
    assert post.watch_reading(runtime, SEAT).armed is True
    said = capsys.readouterr().err
    release.set()
    holder.join(BOUND)
    message = file(runtime)
    watch.join()
    assert delivered(watch) == [message.id]
    assert said.count(f'qd inbox --wait: {SEAT}: {post.WATCH_STILL_ARMED}') == 1, said


def test_validation_runs_under_the_admission_on_every_look(runtime, monkeypatch):
    calls = []

    def validate():
        calls.append((bool(watch.scans), watch.held > 0))  # (in the watch's loop?, under its admission?)

    watch = Watch(runtime, monkeypatch, 0.0, validate=validate)
    watch.start()
    watch.scans_since(3)
    message = file(runtime)
    watch.join()
    assert delivered(watch) == [message.id]
    looked = [admitted for in_loop, admitted in calls if in_loop]
    assert len(looked) >= 3 and all(looked), calls


def test_a_reply_only_wait_is_settled_under_the_admission_and_then_rests(runtime, monkeypatch):
    """An order the seat already closed by its own report waits only to be settled: the deciding look settles it under
    the admission and opens nothing; later idle looks then read nothing under the admission."""
    order = file(runtime)

    def report():
        deadline = time.monotonic() + BOUND
        while True:
            try:
                return post.Store(runtime).new('report', SEAT, ISSUER, 'Synthetic report', re=order.id)
            except ship_locks.Busy:
                assert time.monotonic() < deadline
                time.sleep(WAIT / 5)

    report()
    watch = Watch(runtime, monkeypatch, 1.0)
    watch.start()
    watch.scans_since(4)
    assert watch.results == [], 'a settled order was delivered'
    assert watch.scans[0] is True
    results = post.Attempts(runtime).latest(SEAT)
    assert results.get(order.id) == 'replied'
    assert watch.scans[-1] is False, 'a settled order kept the watch deciding on every look'
    before = len(watch.under())
    watch.scans_since()
    assert len(watch.under()) == before
    message = file(runtime, body='Synthetic later work')
    watch.join()
    assert delivered(watch) == [message.id]


def test_an_incomplete_attempt_inventory_is_a_maybe_and_is_never_certified(runtime, monkeypatch):
    """A name that vanishes between the attempts' listing and its stat leaves the inventory incomplete without raising.
    Such a reading establishes no negative, and the attempts' cache does not certify it for the deciding look; once
    the inventory reads whole again, an unchanged post stays cheap."""
    certified(monkeypatch)
    other = file(runtime, OTHER, 'Synthetic work for another seat')

    def attempt():
        with post.admission(runtime, OTHER, wait=BOUND):
            post.Attempts(runtime).open(other, OTHER, None, None, None)
    thread = threading.Thread(target=attempt)
    thread.start()
    thread.join(BOUND)
    settled(runtime)
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    look = post.AttemptsLook(attempts)
    real_list = post_dir.list_children
    vanishing = [True]

    def listing(directory, *args, on_missing=None, **kwargs):
        children = real_list(directory, *args, on_missing=on_missing, **kwargs)
        folder = Path(directory)
        if vanishing[0] and folder.name == 'attempts' and folder.parent.name == 'post' and on_missing is not None:
            on_missing('att-20320405-0000-synthetic-zzzzac.json')  # gone between the listing and its stat
        return children

    monkeypatch.setattr(post_dir, 'list_children', listing)
    assert post._watch_scan(store, attempts, look, SEAT) is True
    assert not attempts.inventory_complete()
    reads = look.full_reads
    assert post._watch_scan(store, attempts, look, SEAT) is True
    assert look.full_reads == reads + 1, 'an incomplete inventory was certified and reused'
    vanishing[0] = False
    assert post._watch_scan(store, attempts, look, SEAT) is False
    reads = look.full_reads
    assert post._watch_scan(store, attempts, look, SEAT) is False
    assert look.full_reads == reads, 'an untouched, complete inventory was read again'
