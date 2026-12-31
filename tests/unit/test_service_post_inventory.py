"""The service's kept store inventory: every read equals the canonical one, and its cost no longer follows the store.

Costs are counted, never timed: listings of the store and the entries they stat, every stat call, every body read,
every read of the store, and every entry the inventory copies. Clocks are controlled the way the store's own tests
control them. An aged store reads a clock several ticks ahead. The drain and checkpoint cost cases hold the young
clock at publication and age projection inputs separately.
"""

from collections import Counter
from contextlib import contextmanager
import errno
from itertools import count
import json
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quarterdeck import post, post_append, post_index, post_notices, service_inbox, servicectl
from tests.watch_standin import FIRST, host_proof, standin_watches  # noqa: F401 - fixture
from .test_delivery_notice_eligibility import accepted_once, crew, delivery  # noqa: F401 - fixtures
from .test_delivery_reading import human_delivery  # noqa: F401 - fixture

# Every watch here is the host-free stand-in (tests/watch_standin.py), and the host has no inotify instance to give, so
# no case depends on how busy the machine is: the kept store's watch, its recovery among them. The cost cases put
# their own publication queues (cost_watches) in front of it, and hand it whatever they did not open.
pytestmark = pytest.mark.usefixtures('synthetic_disk_room', 'standin_watches')


@pytest.fixture(autouse=True)
def closed_inventories(monkeypatch):
    """Every kept inventory a test makes, the service's replaced stores among them, is closed at teardown: no test
    holds a watch past its end."""
    made = []
    init = post._Inventory.__init__

    def tracked(self, store):
        init(self, store)
        made.append(self)

    monkeypatch.setattr(post._Inventory, '__init__', tracked)
    yield made
    for inventory in made:
        inventory.close()

SEAT = 'seat-synthetic'
REAL_AGED = post._Inventory._aged  # before any test ages the projection's inputs separately
OTHER = 'other-synthetic'
ISSUER = 'issuer-synthetic'


APPEND_REREAD = 'quarterdeck.post_append:DeliveryAppend._unchanged'
KEPT_DELTA = 'quarterdeck.post:_Inventory._message'
CANONICAL_BODIES = 'quarterdeck.post:Store._refresh_messages'


class Counts:
    """What one stretch of work cost, in the test's own thread. Every read of a stored message's bytes is kept by
    category: whether it stood inside another read already counted (a read_text reading through read_bytes, the
    store's own reader through either), and the quarterdeck function that made it. Nothing is discarded: bodies are
    the outer reads, each a file read once; the inner ones are kept beside them."""

    FIELDS = ('listings', 'listed', 'stats', 'reads', 'checkpoints', 'drains')

    def __init__(self, folder):
        self.folder = Path(folder)
        self.thread = threading.get_ident()
        self.reset()

    def reset(self):
        for name in self.FIELDS:
            setattr(self, name, 0)
        self.categories = Counter()

    def mine(self):
        return threading.get_ident() == self.thread

    def by(self, caller, nesting='outer'):
        return self.categories[(nesting, caller)]

    @property
    def bodies(self):
        return sum(n for (nesting, _), n in self.categories.items() if nesting == 'outer')

    @property
    def inner(self):
        return sum(n for (nesting, _), n in self.categories.items() if nesting == 'inner')

    @property
    def appended(self):
        return self.by(APPEND_REREAD)

    def taken(self):
        return dict({name: getattr(self, name) for name in self.FIELDS}, bodies=self.bodies, inner=self.inner,
                    appended=self.appended,
                    categories={f'{nesting} {caller}': n for (nesting, caller), n in sorted(self.categories.items())})


def reader():
    """The quarterdeck function that asked for a read: the first frame outside post_dir and this module's own
    counters."""
    frame = sys._getframe(2)
    while frame is not None:
        name = frame.f_globals.get('__name__', '')
        if name.startswith('quarterdeck') and name != 'quarterdeck.post_dir':
            return f'{name}:{frame.f_code.co_qualname}'
        frame = frame.f_back
    return 'test'


@pytest.fixture
def counted(monkeypatch):
    """Install the counters on a store folder; returns a function that makes them."""
    from quarterdeck.service import Service
    made = []
    listing, read_body, load = post.post_dir.list_children, post.Store._read_body, post.Store._load_current
    read_bytes = post.post_dir.read_bytes
    stats = {name: getattr(os, name) for name in ('stat', 'lstat', 'fstat')}
    checkpoints = {name: getattr(Service, name) for name in ('mail_checkpoint', 'act_checkpoint')}
    drain = Service.drain_deliveries

    def listed(folder, *args, **kwargs):
        found = listing(folder, *args, **kwargs)
        for counts in made:
            if counts.mine() and Path(folder) == counts.folder and kwargs.get('with_stat'):
                counts.listings += 1
                counts.listed += len(found)
        return found

    depth = threading.local()

    def record(path):
        nesting = 'inner' if getattr(depth, 'n', 0) else 'outer'
        for counts in made:
            if counts.mine() and Path(path).parent == counts.folder:
                counts.categories[(nesting, reader())] += 1

    def body(self, path, read):
        record(path)
        depth.n = getattr(depth, 'n', 0) + 1
        try:
            return read_body(self, path, read)
        finally:
            depth.n -= 1

    def loaded(self):
        for counts in made:
            if counts.mine() and self.dir == counts.folder:
                counts.reads += 1
        return load(self)

    def appended(path, *args, **kwargs):  # every read_bytes of a stored message: the append's own rereads among them
        record(path)
        depth.n = getattr(depth, 'n', 0) + 1
        try:
            return read_bytes(path, *args, **kwargs)
        finally:
            depth.n -= 1

    def checkpoint(real):
        def call(self, *args, **kwargs):
            for counts in made:
                if counts.mine():
                    counts.checkpoints += 1
            return real(self, *args, **kwargs)
        return call

    def drained(self, *args, **kwargs):
        hinted = len(getattr(self, 'filed_recipients', None) or ())
        try:
            return drain(self, *args, **kwargs)
        finally:
            if len(getattr(self, 'filed_recipients', None) or ()) < hinted:
                for counts in made:
                    if counts.mine():
                        counts.drains += 1  # a drain that took a hinted address

    def stat_call(real):
        def call(*args, **kwargs):
            for counts in made:
                if counts.mine():
                    counts.stats += 1
            return real(*args, **kwargs)
        return call

    monkeypatch.setattr(post.post_dir, 'list_children', listed)
    monkeypatch.setattr(post.Store, '_read_body', body)
    monkeypatch.setattr(post.Store, '_load_current', loaded)
    monkeypatch.setattr(post.post_dir, 'read_bytes', appended)
    for name, real in checkpoints.items():
        monkeypatch.setattr(Service, name, checkpoint(real))
    monkeypatch.setattr(Service, 'drain_deliveries', drained)
    for name, real in stats.items():
        monkeypatch.setattr(os, name, stat_call(real))

    def make(folder):
        counts = Counts(folder)
        made.append(counts)
        return counts

    return make


def aged_clock(monkeypatch):
    """Every stamp reads as older than the tick: a clock several ticks ahead, for the store and the append alike."""
    def later():
        return time.time_ns() + 5 * post.POST_TIMESTAMP_TICK_NS
    monkeypatch.setattr(post_append, 'time', SimpleNamespace(time_ns=later))
    monkeypatch.setattr(post, 'time', Mock(wraps=time, time_ns=later))


def aged_context(monkeypatch):
    """The projection's own inputs aged separately, the store left young: they must still be unchanged."""
    real = post._Inventory._aged

    def aged(context, started):
        return real(context, started + 10 * post.POST_TIMESTAMP_TICK_NS)
    monkeypatch.setattr(post._Inventory, '_aged', staticmethod(aged))


def projection_folders(runtime):
    """Each projection folder present, so that each input is its own folder's time, not the post folder's."""
    for name in ('imports', 'addressed', 'forwarded'):
        (runtime / 'post' / name).mkdir(parents=True, exist_ok=True)


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    folder = tmp_path / 'ship-synthetic' / 'runtime'  # the production layout: the store's canonical reader
    projection_folders(folder)
    aged_context(monkeypatch)
    return folder


def file(runtime, to=SEAT, body='Synthetic work', kind='order', sender=ISSUER, **fields):
    """A message filed by a separate writer, in a thread of its own: its own store's reads and listings are never
    the counted store's (the counters count the test's own thread)."""
    out, errors = [], []

    def write():
        try:
            out.append(post.Store(runtime).new(kind, sender, to, body, **fields))
        except BaseException as error:  # noqa: BLE001 - raised again in the test's own thread
            errors.append(error)

    thread = threading.Thread(target=write)
    thread.start()
    thread.join(60)
    if errors:
        raise errors[0]
    [message] = out
    return message


def canonical(runtime):
    """A fresh Store's own reading: the reference every kept reading must equal. It runs in a thread of its own,
    so that the counters, which count the test's own thread, never count the reference."""
    out = []

    def read():
        messages, replies = post.Store(runtime)._loaded()
        out.append(([m.id for m in messages], {k: [m.id for m in v] for k, v in replies.items()}))

    thread = threading.Thread(target=read)
    thread.start()
    thread.join(60)
    [result] = out
    return result


def kept(store):
    messages, replies = store._loaded()
    return [m.id for m in messages], {k: [m.id for m in v] for k, v in replies.items()}


def seeded(runtime, filler=1):
    for n in range(filler):
        file(runtime, OTHER, f'Synthetic filler {n}')
    store = post.Store(runtime, inventory=True)
    store.all()
    assert store._inventory.watched, f'not the baseline; watch unavailable: {store._inventory.unavailable!r}'
    return store


# -- the store alone ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize('inventory', [True, False], ids=['kept', 'canonical'])
def test_one_filing_costs_the_same_whatever_the_store_size(runtime, counted, inventory):
    file(runtime, OTHER, 'Synthetic first')
    store = post.Store(runtime, inventory=inventory)
    store.all()
    counts = counted(store.dir)
    measured = []
    for more in (10, 40):
        for n in range(more):
            file(runtime, OTHER, f'Synthetic filler {more} {n}')
        store.all()  # takes the filler in
        copied = store._inventory.copied if inventory else 0
        new = file(runtime)
        counts.reset()
        store.all()  # the one read that takes the filing in
        measured.append(dict(counts.taken(), copied=(store._inventory.copied - copied) if inventory else 0))
        assert kept(store) == canonical(runtime) and new.id in {m.id for m in store.all()}
    print('per filing, smaller then larger store:', json.dumps(measured))
    small, large = measured
    if inventory:
        assert small['listings'] == large['listings'] == 0 and small['listed'] == large['listed'] == 0
        assert small['bodies'] == large['bodies'] == 1
        assert small['categories'] == large['categories'] == {f'outer {KEPT_DELTA}': 1, 'inner quarterdeck.post:Store._read_body': 1}
        assert small['stats'] == large['stats'], 'a kept read stats nothing per stored file'
        assert small['copied'] < large['copied']  # the stated cost: one copy of the structures per delta
    else:
        assert small['listings'] == large['listings'] == 1  # young: every read lists again
        assert large['listed'] == small['listed'] + 41  # the 40 filler and the first filing


def test_quiet_reads_list_nothing_and_copy_nothing(runtime, counted):
    store = seeded(runtime, filler=5)
    counts = counted(store.dir)
    first = store._loaded()[0]
    copied = store._inventory.copied
    for _ in range(3):
        assert store._loaded()[0] is first
    assert counts.listings == 0 and counts.bodies == 0 and store._inventory.copied == copied


def test_the_time_certificate_keeps_real_aging(runtime, counted, monkeypatch):
    store = seeded(runtime)
    new = file(runtime)
    store.all()
    assert store._inventory.watched and store._cache_at is None, 'a young delta grants no time certificate'
    assert store.proved_inventory() is None
    aged_clock(monkeypatch)
    counts = counted(store.dir)
    store.all()
    assert counts.listings == 1, 'young files, once aged, are certified by the canonical listing rule'
    assert store._cache_at is not None and new.id in {m.id for m in store.proved_inventory()}
    assert store._inventory.watched
    counts.reset()
    copied = store._inventory.copied
    store.all()
    assert counts.listings == 0 and counts.bodies == 0 and store._inventory.copied == copied
    assert store._cache_at is not None, 'a quiet read keeps the certificate it had'


def test_a_lost_watch_forces_a_listing_and_a_new_seed(runtime, counted, monkeypatch):
    store = seeded(runtime, filler=3)
    file(runtime)
    monkeypatch.setattr(store._inventory.watch, 'names', lambda **kwargs: None)
    counts = counted(store.dir)
    assert kept(store) == canonical(runtime)
    assert counts.listings == 1, 'a lost watch is a listing, never a stale stamp'
    assert store._inventory.watched, 'the listing seeds a new watch'
    file(runtime, body='Synthetic second')
    counts.reset()
    store.all()
    assert counts.listings == 0 and kept(store) == canonical(runtime)


def test_an_unsupported_watch_reads_canonically_with_aged_reuse(runtime, counted, monkeypatch):
    class Unsupported(post_index.DirectoryChanges):
        def __init__(self, directory, identity):
            self.identity, self.fd, self.cause = identity, None, 'unsupported'

    monkeypatch.setattr(post_index, 'DirectoryChanges', Unsupported)
    file(runtime)
    aged_clock(monkeypatch)
    store = post.Store(runtime, inventory=True)
    counts = counted(store.dir)
    store.all()
    assert counts.listings == 1 and not store._inventory.watched
    reads = counts.taken()
    for _ in range(3):
        store.all()
    assert counts.listings == reads['listings'] and counts.bodies == reads['bodies'], 'aged reuse, no forced reads'


def test_a_second_name_during_a_delta_under_a_same_stamp_is_canonical(runtime, counted, monkeypatch):
    store = seeded(runtime, filler=2)
    base = store._cache[0]
    real_metadata = post.post_dir.metadata

    def coarse(path, *args, **kwargs):
        info = real_metadata(path, *args, **kwargs)
        if info is not None and Path(path) == store.dir:  # a filesystem whose directory time did not move
            return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                                   st_mtime_ns=base[2], st_ctime_ns=base[3])
        return info

    monkeypatch.setattr(post.post_dir, 'metadata', coarse)
    first = file(runtime)
    second = []
    message = post._Inventory._message

    def reading(self, path, record):
        if not second:
            second.append(file(runtime, body='Synthetic second'))  # lands while the delta is under way
        return message(self, path, record)

    monkeypatch.setattr(post._Inventory, '_message', reading)
    counts = counted(store.dir)
    ids, _ = kept(store)
    assert counts.listings == 1, 'not quiet at the finish: canonical, no retry'
    assert ids == canonical(runtime)[0] and {first.id, second[0].id} <= set(ids)


def test_a_temporary_alone_is_canonical(runtime, counted):
    store = seeded(runtime)
    (store.dir / post.post_dir.temporary_name('ord-20320405-0000-synthetic-zzzzaa.json')).write_text('{')
    counts = counted(store.dir)
    assert kept(store) == canonical(runtime)
    assert counts.listings == 1


def test_a_failure_halfway_keeps_the_published_view(runtime, counted, monkeypatch):
    store = seeded(runtime, filler=2)
    held = store._loaded()[0]
    before = [m.id for m in held]
    file(runtime)
    file(runtime, body='Synthetic second')
    calls = []
    message = post._Inventory._message

    def failing(self, path, record):
        calls.append(path)
        if len(calls) == 2:
            raise ValueError('synthetic failure halfway through a delta')
        return message(self, path, record)

    monkeypatch.setattr(post._Inventory, '_message', failing)
    counts = counted(store.dir)
    assert kept(store) == canonical(runtime)
    assert counts.listings == 1 and len(calls) == 2
    assert [m.id for m in held] == before, 'the view already published is never changed'


def test_a_suspended_view_and_its_indexes_are_unchanged_by_a_delta(runtime):
    store = seeded(runtime, filler=2)
    first = store.all()[0]
    with post.reading_pass(store=store):
        messages, replies = store._loaded()
        ids, threads = [m.id for m in messages], {k: list(v) for k, v in replies.items()}
        assert store.get(first.id) == first  # the index is built on this view
        shorts = store._shorts()
        with post.suspend_reading():  # a checkpoint inside the pass
            new = file(runtime)
            assert new.id in {m.id for m in store.all()}
        assert [m.id for m in messages] == ids and {k: list(v) for k, v in replies.items()} == threads
        assert new.short not in shorts, 'a held index is never changed in place'
        assert store.get(new.id).id == new.id and new.short in store._shorts()  # no stale index after it
    assert [m.id for m in store.for_seat(SEAT)][-1] == new.id


def test_a_second_name_during_a_quiet_finish_under_a_same_stamp_is_canonical(runtime, counted, monkeypatch):
    store = seeded(runtime, filler=2)
    base = store._cache[0]
    real_metadata = post.post_dir.metadata

    def coarse(path, *args, **kwargs):
        info = real_metadata(path, *args, **kwargs)
        if info is not None and Path(path) == store.dir:
            return SimpleNamespace(st_mode=info.st_mode, st_dev=info.st_dev, st_ino=info.st_ino,
                                   st_mtime_ns=base[2], st_ctime_ns=base[3])
        return info

    monkeypatch.setattr(post.post_dir, 'metadata', coarse)
    landed = []
    context = post._Inventory._context

    def checking(self, projection, started):
        if not landed:
            landed.append(file(runtime, body='Synthetic quiet-finish arrival'))  # after the first, quiet drain
        return context(self, projection, started)

    monkeypatch.setattr(post._Inventory, '_context', checking)
    counts = counted(store.dir)
    ids, _ = kept(store)
    assert landed and counts.listings == 1, 'the final drain was not empty: canonical'
    assert landed[0].id in ids and ids == canonical(runtime)[0]


def test_every_kept_read_equals_the_canonical_one(runtime):
    store = seeded(runtime, filler=3)
    orders = []
    for n in range(8):
        to = SEAT if n % 2 else OTHER
        orders.append(file(runtime, to, f'Synthetic step {n}'))
        if n % 3 == 2:
            file(runtime, ISSUER, f'Synthetic reply {n}', kind='report', sender=orders[-2].to, re=orders[-2].id)
        assert kept(store) == canonical(runtime)
        assert store._inventory.watched
    assert store._validated_complete and store._single_links


def test_a_young_projection_input_is_canonical(runtime, counted, monkeypatch):
    store = seeded(runtime)
    monkeypatch.setattr(post._Inventory, '_aged', staticmethod(REAL_AGED))  # this case ages nothing separately
    os.utime(runtime / 'post' / 'imports')  # an unwatched projection input changes
    file(runtime)
    counts = counted(store.dir)
    assert kept(store) == canonical(runtime)
    assert counts.listings == 1 and not store._inventory.watched


def test_a_filing_after_a_read_in_a_pass_is_in_the_next_read(runtime, counted):
    store = seeded(runtime)
    with post.reading_pass(store=store):
        before = [m.id for m in store._loaded()[0]]
        new = file(runtime)
        assert [m.id for m in store._loaded()[0]] == before  # the pass keeps its one view
    counts = counted(store.dir)
    assert new.id in {m.id for m in store.all()}
    assert counts.listings == 0 and counts.bodies == 1


def bare_runtime(tmp_path, monkeypatch, folders=('imports', 'addressed')):
    """The ship's own shape: imports and addressed present, no forwarded folder."""
    runtime = tmp_path / 'ship-synthetic' / 'runtime'
    for name in folders:
        (runtime / 'post' / name).mkdir(parents=True, exist_ok=True)
    aged_context(monkeypatch)
    return runtime


def test_with_no_forwarded_folder_a_change_of_the_post_folder_is_one_canonical_read(tmp_path, monkeypatch, counted):
    """With forwarded absent, as on this ship, its input is the post folder's own time: a filing into the store
    alone stays a delta, while an entry made in the post folder itself is one canonical read and a new seed."""
    runtime = bare_runtime(tmp_path, monkeypatch)
    file(runtime, body='Synthetic warm-up')  # the seat's first filing makes its own folders, before the seed
    store = seeded(runtime, filler=3)
    projection = service_inbox.projection(runtime)
    counts = counted(store.dir)
    file(runtime)  # a separate writer's filing: its own store's listing is not the kept store's
    assert service_inbox.projection(runtime) == projection, 'a filing into the store leaves the projection unchanged'
    store.all()
    assert counts.listings == 0 and counts.bodies == 1 and counts.by(KEPT_DELTA) == 1
    (runtime / 'post' / 'transient-synthetic').mkdir()  # any entry made in post/ itself
    counts.reset()
    assert kept(store) == canonical(runtime)
    assert counts.listings == 1 and store._inventory.watched
    file(runtime, body='Synthetic after the change')
    counts.reset()
    store.all()
    assert counts.listings == 0
    print('absent forwarded: per filing', json.dumps(counts.taken()))


def test_a_removed_file_is_canonical_and_equal(runtime, counted):
    store = seeded(runtime, filler=3)
    victim = store.all()[1]
    (store.dir / f'{victim.id}.json').unlink()
    counts = counted(store.dir)
    assert kept(store) == canonical(runtime)
    assert counts.listings == 1 and victim.id not in {m.id for m in store.all()}


def test_a_replaced_directory_is_canonical_and_equal(runtime, counted):
    import shutil
    store = seeded(runtime, filler=3)
    old = store._inventory.watch.identity
    aside = store.dir.with_name('store-replaced-synthetic')
    os.rename(store.dir, aside)
    shutil.copytree(aside, store.dir)
    counts = counted(store.dir)
    assert kept(store) == canonical(runtime)
    assert counts.listings == 1
    info = os.lstat(store.dir)
    assert store._inventory.watched and store._inventory.watch.identity == (info.st_dev, info.st_ino) != old


def test_an_incomplete_first_listing_never_seeds(runtime, counted):
    file(runtime, OTHER, 'Synthetic filler')
    odd = runtime / 'post' / 'store' / 'ord-20320405-0003-synthetic-zzzzad.json'
    odd.mkdir()  # not a regular file: the listing cannot establish a negative
    store = post.Store(runtime, inventory=True)
    assert kept(store) == canonical(runtime) and not store._inventory.watched
    assert not store.inventory_complete()
    odd.rmdir()
    counts = counted(store.dir)
    assert kept(store) == canonical(runtime)
    assert counts.listings == 1 and store._inventory.watched


def test_an_unreadable_name_fails_as_the_canonical_reader_does(runtime):
    store = seeded(runtime, filler=2)
    partial = store.dir / 'ord-20320405-0004-synthetic-zzzzae.json'
    partial.write_text('{"id": "ord-20320405-0004-synthetic-zzzzae", "kind": "ord')  # written in part
    with pytest.raises(Exception) as kept_error:
        store.all()
    out = []

    def fresh():
        try:
            post.Store(runtime).all()
        except Exception as error:  # noqa: BLE001 - compared below
            out.append(error)

    thread = threading.Thread(target=fresh)
    thread.start()
    thread.join(60)
    assert [type(error) for error in out] == [type(kept_error.value)]
    partial.unlink()
    assert kept(store) == canonical(runtime)


def test_a_projection_change_during_the_seeding_read_never_seeds(runtime, counted, monkeypatch):
    file(runtime, OTHER, 'Synthetic filler')
    store = post.Store(runtime, inventory=True)
    listing = post.post_dir.list_children
    moved = []

    def listed(folder, *args, **kwargs):
        found = listing(folder, *args, **kwargs)
        if Path(folder) == store.dir and kwargs.get('with_stat') and not moved:
            moved.append(True)
            os.utime(runtime / 'post' / 'imports')  # the projection moves while the store is being listed
        return found

    monkeypatch.setattr(post.post_dir, 'list_children', listed)
    assert kept(store) == canonical(runtime)
    assert moved and not store._inventory.watched and store._cache_at is None, 'no stale seed, no certificate'
    counts = counted(store.dir)
    assert kept(store) == canonical(runtime)
    assert counts.listings == 1 and store._inventory.watched, 'the next listing, the projection stable, seeds'


# -- the service ----------------------------------------------------------------------------------------------------


def served(w, monkeypatch, *, inventory, aged):
    svc = w.svc
    svc.delivery_ready = True
    projection_folders(svc.runtime)
    if aged:
        aged_clock(monkeypatch)
    else:
        aged_context(monkeypatch)
    svc.store_inventory = inventory
    svc.replace_store()
    svc.store.all()
    if inventory:
        assert svc.store._inventory.watched, f'not the baseline; watch unavailable: {svc.store._inventory.unavailable!r}'
    else:
        assert svc.store._inventory is None
    return svc


def delivered_once_in_order(w, messages):
    for message in messages:
        assert [a.result for a in w.svc.attempts.for_message(message.id)] == ['delivered']
    typed = ''.join(w.terminal.typed)
    positions = [typed.index(message.short) for message in messages]
    assert positions == sorted(positions)


@contextmanager
def filing(svc):
    with post.service_pass(filed=(svc.runtime, svc.filed_recipients)):
        yield


@pytest.fixture
def cost_watches(delivery, monkeypatch):
    """Feed DirectoryChanges the JSON publications in these single-writer cases, without a host watch.
    Each open has its own queue. Keep the real event parser, stamps, validation and delivery reads. A watch opened
    before these queues (the file's stand-in, standin_watches) is read and closed by the stand-in still: its
    descriptors and these never meet."""
    store = delivery.svc.store.dir
    projection_folders(delivery.svc.runtime)
    info = store.stat()
    identity = info.st_dev, info.st_ino
    routes = max(item.changed for item in service_inbox.projection(delivery.svc.runtime))
    mode = SimpleNamespace(loss=None, published=False, young=max(info.st_mtime_ns, info.st_ctime_ns, routes), log=[])
    first = FIRST << 8  # disjoint from real descriptors and from the stand-in's
    serial = count(first)
    queues = {}
    opened = set()
    beneath = post_index.os  # the stand-in's read and close, for every descriptor not opened here

    def instance(flags):
        if mode.loss == 'instance':
            return -1
        descriptor = next(serial)
        opened.add(descriptor)
        return descriptor

    def register(fd, path, mask):
        info = os.fstat(int(os.path.basename(path)))  # the directory passed as /proc/self/fd/<fd>
        key = info.st_dev, info.st_ino
        if key == identity and mode.loss == 'notice' and mode.published:
            return -1
        events = []
        if mode.loss == 'overflow':
            events.append(post_index.EVENT.pack(-1, 0x4000, 0, 0))
        queues[fd] = key, events
        return 1

    def read(fd, size):
        if fd not in opened:
            return beneath.read(fd, size)
        if fd not in queues:
            return os.read(fd, size)  # closed here: the descriptor is no longer an instance
        events = queues[fd][1]
        if not events:
            raise BlockingIOError
        return events.pop(0)

    def close(fd):
        if fd not in opened:
            return beneath.close(fd)
        opened.discard(fd)
        queues.pop(fd, None)  # registration failure also closes the instance

    replace = post.post_dir._replace_bytes

    def publish(path, *args, **kwargs):
        replace(path, *args, **kwargs)
        path = Path(path)
        if path.suffix != '.json':
            return
        info = path.parent.stat()
        key = info.st_dev, info.st_ino
        if key == identity:
            # Freeze at the new file and directory stamps even if descheduled after the rename.
            file = path.stat()
            mode.young = max(mode.young, info.st_mtime_ns, info.st_ctime_ns, file.st_mtime_ns, file.st_ctime_ns)
            mode.published = True
        name = os.fsencode(path.name) + b'\0'
        for watched, events in queues.values():
            if key == watched:
                events.append(post_index.EVENT.pack(1, 0x80, 0, len(name)) + name)

    libc = SimpleNamespace(inotify_init1=instance, inotify_add_watch=register)
    monkeypatch.setattr(post_index, 'ctypes', SimpleNamespace(
        CDLL=lambda *a, **kw: libc, get_errno=lambda: errno.EMFILE if mode.loss == 'instance' else errno.ENOSPC))
    monkeypatch.setattr(post_index, 'os', SimpleNamespace(**(vars(os) | dict(read=read, close=close))))
    monkeypatch.setattr(post.post_dir, '_replace_bytes', publish)
    # Age the actual projection inputs independently of the checkpoint and store clocks.
    monkeypatch.setattr(post_notices, 'time', SimpleNamespace(time_ns=lambda: routes + 2 * post.POST_TIMESTAMP_TICK_NS))

    def logged(runtime, event, **fields):
        if event.startswith('delivery-watch-'):
            mode.log.append((event, fields))
    monkeypatch.setattr(servicectl, 'append_log', logged)
    return mode


COST_CASES = ('append-fast', 'append-missed', 'young', 'kept-aged', 'kept-young',
              'append-no-notice', 'append-no-watches')


def cost_service(w, monkeypatch, watches, case):
    inventory = case.startswith('kept')
    aged = case.startswith('append') or case == 'kept-aged'
    if not aged:
        monkeypatch.setattr(post, 'time', Mock(wraps=time, time_ns=lambda: watches.young))
        monkeypatch.setattr(post_append, 'time', SimpleNamespace(time_ns=lambda: watches.young))
    svc = served(w, monkeypatch, inventory=inventory, aged=aged)
    if case == 'append-missed':
        monkeypatch.setattr(post_append.DeliveryAppend, '_arm', lambda *args: False)
    if case == 'append-no-notice':
        watches.loss = 'notice'
    if case == 'append-no-watches':
        watches.loss = 'instance'
    return svc, inventory, aged


def watch_log(watches, case):
    if case == 'append-no-notice':
        cause = 'watch registration failed (ENOSPC)'
        assert watches.log == [('delivery-watch-unavailable', dict(scope='notice', cause=cause))]
    elif case == 'append-no-watches':
        cause = 'inotify instance unavailable (EMFILE)'
        assert watches.log == [('delivery-watch-unavailable', dict(scope=scope, cause=cause))
                               for scope in ('append', 'notice')]
    else:
        assert watches.log == []


@crew
@pytest.mark.parametrize('case', COST_CASES)
def test_each_filing_counted_through_its_drain(delivery, monkeypatch, counted, cost_watches, case):
    w = delivery
    svc, inventory, aged = cost_service(w, monkeypatch, cost_watches, case)
    hits = []
    read = post_append.DeliveryAppend.read

    def observed(self, reader, recipient, *, selection):
        found = read(self, reader, recipient, selection=selection)
        if found is not None:
            hits.append('queue' if selection else 'inbox')
        return found

    monkeypatch.setattr(post_append.DeliveryAppend, 'read', observed)
    counts = counted(svc.store.dir)
    new = svc.store.prepare('order', 'worker', w.seat.name, 'New work')
    if aged:  # the aged baseline is real: the clock the store and the append read is ahead by more than the tick
        now = time.time_ns()
        assert post_append.time.time_ns() - now >= 4 * post.POST_TIMESTAMP_TICK_NS
        assert svc.store._cache_at is not None
    with filing(svc):
        if case.startswith('append'):
            post.time.time_ns = lambda: cost_watches.young
        post.write_drop(svc.runtime, new)
        assert post.file_drops(svc.store) == []
        assert list(svc.filed_recipients) == [w.seat.name]
        svc.drain_deliveries()
    print(case, json.dumps(dict(counts.taken(), hits=hits,
                                copied=svc.store._inventory.copied if inventory else 0)))
    assert counts.drains == 1 and counts.checkpoints == 0
    watch_log(cost_watches, case)
    if case == 'append-fast':
        assert hits == ['inbox', 'queue'] and counts.listings == 0 and counts.appended == 2
    elif case == 'append-missed':
        assert hits == [] and counts.listings == 2 and counts.appended == 0
    elif case == 'append-no-notice':
        assert hits == ['inbox', 'queue'] and counts.listings == 3 and counts.appended == 2
    elif case == 'append-no-watches':
        assert hits == [] and counts.listings == 5 and counts.appended == 0
    elif case == 'young':
        assert hits == [] and counts.listings >= 1
    else:
        # Young, the drain lists nothing. Aged, the first quiet reading after the delta goes once to the canonical
        # listing, which alone grants the time certificate; the new file it already holds is not read again.
        assert hits == [] and counts.listings == (1 if aged else 0)
        assert counts.by(KEPT_DELTA) == 1 and counts.by(CANONICAL_BODIES) == 0, counts.taken()['categories']
        assert svc.store._inventory.watched and svc.store._inventory.taken >= 1
    assert not svc.filed_recipients
    accepted_once(w, new)


@crew
def test_an_external_filing_is_delivered_by_the_regular_walk(delivery, monkeypatch, counted):
    w = delivery
    svc = served(w, monkeypatch, inventory=True, aged=False)
    out = []
    thread = threading.Thread(target=lambda: out.append(post.Store(svc.runtime).new(
        'order', 'worker', w.seat.name, 'Work filed elsewhere')))
    thread.start()
    thread.join(60)
    [new] = out
    assert w.seat.name not in svc.filed_recipients, 'only the service hints its own filings'
    counts = counted(svc.store.dir)
    svc.deliveries()
    assert counts.listings == 0
    accepted_once(w, new)


@crew
def test_a_second_store_filing_in_the_service_pass_is_hinted(delivery, monkeypatch, counted):
    w = delivery
    svc = served(w, monkeypatch, inventory=True, aged=False)
    new = svc.store.prepare('order', 'worker', w.seat.name, 'Work filed by another store')
    counts = counted(svc.store.dir)
    with filing(svc):
        post.write_drop(svc.runtime, new)
        assert post.file_drops(post.Store(svc.runtime)) == []
        assert list(svc.filed_recipients) == [w.seat.name]
        svc.drain_deliveries()
    assert counts.listings == 0 and not svc.filed_recipients
    accepted_once(w, new)


@crew
def test_a_filing_during_a_drain_is_delivered_without_another_filing(delivery, monkeypatch, counted):
    w = delivery
    svc = served(w, monkeypatch, inventory=True, aged=False)
    first = svc.store.prepare('order', 'worker', w.seat.name, 'First work')
    later = []
    deliver = svc.deliveries

    def after_inbox(*, only):
        later.append(post.Store(svc.runtime).new('order', 'worker', w.seat.name, 'Work filed mid-drain'))
        deliver(only=only)

    monkeypatch.setattr(svc, 'deliveries', after_inbox)
    with filing(svc):
        post.write_drop(svc.runtime, first)
        assert post.file_drops(svc.store) == []
        svc.drain_deliveries()
    monkeypatch.setattr(svc, 'deliveries', deliver)
    if not svc.attempts.for_message(later[0].id):
        w.record.end('Done.')
        counts = counted(svc.store.dir)
        svc.deliveries()  # the regular walk, with no new filing
        assert counts.listings == 0
    delivered_once_in_order(w, [first, later[0]])


@crew
def test_the_factory_keeps_its_choice_and_a_replaced_store_closes_its_watch(delivery, monkeypatch):
    w = delivery
    svc = served(w, monkeypatch, inventory=True, aged=False)
    old = svc.store
    watch = old._inventory.watch
    assert watch is not None and watch.fd is not None
    svc.inboxes()  # the inbox refresh's first pass replaces the store through the factory
    assert svc.store is not old and svc.store._inventory is not None
    assert watch.fd is None and old._inventory.watch is None
    svc.store.all()
    svc.replace_store()
    assert svc.store._inventory is not None


def checkpoint_ready(svc, monkeypatch, *, due=True):
    """A pass's own conditions for a checkpoint: within the accounting tick, the mail check due or not."""
    svc._accounting_tick = True
    svc.next_mail_check = 0 if due else float('inf')
    monkeypatch.setattr(svc, 'heartbeat', lambda: None)  # the beat's own files: not what is measured
    monkeypatch.setattr(svc, 'loop_stamp', lambda duty: None)
    monkeypatch.setattr(svc, 'status_due', lambda: None)


@crew
@pytest.mark.parametrize('case, slow', [
    pytest.param(case, False, id=case) for case in COST_CASES
] + [
    pytest.param('append-fast', False, id='append-fast-repeat'),
    pytest.param('append-fast', True, id='append-fast-slow'),
    pytest.param('append-fast', True, id='append-fast-slow-repeat'),
])
def test_each_filing_counted_through_a_mail_checkpoint(delivery, monkeypatch, counted, cost_watches, case, slow):
    """A drop left by a seat, filed by the checkpoint's own drain of drops and delivered by its own hinted drain."""
    w = delivery
    svc, inventory, aged = cost_service(w, monkeypatch, cost_watches, case)
    checkpoint_ready(svc, monkeypatch)
    new = svc.store.prepare('order', 'worker', w.seat.name, 'Work left as a drop')
    if aged:
        now = time.time_ns()
        assert post_append.time.time_ns() - now >= 4 * post.POST_TIMESTAMP_TICK_NS
    drop = post.write_drop(svc.runtime, new)
    # The scanner yields at the folder and again before filing the drop. Two 11 ms steps
    # exhaust its normal 20 ms slice there. Keep the append's aged clock and the store's
    # young directory independent of this budget and leave the service's clock alone.
    ticks = count(0.0, 0.011 if slow else 0.001)
    wall = (lambda: cost_watches.young) if case.startswith('append') else post.time.time_ns
    monkeypatch.setattr(post, 'time', Mock(wraps=time, monotonic=ticks.__next__, time_ns=wall))
    checks = len(w.checks)
    counts = counted(svc.store.dir)
    with filing(svc):
        if slow:
            svc.mail_checkpoint('inboxes')
            print(case, 'before publication', json.dumps(counts.taken()))
            assert counts.checkpoints == 1 and counts.drains == counts.appended == counts.listings == 0
            assert svc.drop_filer.steps is not None and drop.is_file() and not (svc.store.dir / drop.name).exists()
            assert not svc.filed_recipients and len(w.checks) == checks and not w.terminal.typed
            svc.next_mail_check = 0  # the next due checkpoint resumes the same scan
        svc.mail_checkpoint('inboxes')
    print(case, json.dumps(dict(counts.taken(), checks=len(w.checks) - checks,
                                copied=svc.store._inventory.copied if inventory else 0)))
    assert counts.checkpoints == (2 if slow else 1) and counts.drains == 1 and not svc.filed_recipients
    assert not drop.exists()
    assert len(w.checks) - checks >= 1
    watch_log(cost_watches, case)
    if case == 'append-fast':
        assert counts.listings == 0 and counts.appended == 2
    elif case == 'append-missed':
        assert counts.listings == 2 and counts.appended == 0
    elif case == 'append-no-notice':
        assert counts.listings == 3 and counts.appended == 2
    elif case == 'append-no-watches':
        assert counts.listings == 5 and counts.appended == 0
    elif case == 'young':
        assert counts.listings >= 1
    else:
        assert counts.listings == (1 if aged else 0) and counts.appended == 0
        assert counts.by(KEPT_DELTA) == 1 and counts.by(CANONICAL_BODIES) == 0, counts.taken()['categories']
    accepted_once(w, new)


@crew
def test_a_checkpoint_not_due_drains_nothing_and_a_due_one_delivers_once(delivery, monkeypatch, counted):
    w = delivery
    svc = served(w, monkeypatch, inventory=True, aged=False)
    checkpoint_ready(svc, monkeypatch, due=False)
    new = svc.store.prepare('order', 'worker', w.seat.name, 'Work waiting for a checkpoint')
    counts = counted(svc.store.dir)
    with filing(svc):
        post.write_drop(svc.runtime, new)
        assert post.file_drops(svc.store) == []
        svc.mail_checkpoint('inboxes')
        assert counts.checkpoints == 1 and counts.drains == 0 and list(svc.filed_recipients) == [w.seat.name]
        svc.next_mail_check = 0
        svc.mail_checkpoint('inboxes')
    assert counts.checkpoints == 2 and counts.drains == 1 and counts.listings == 0
    accepted_once(w, new)


FIRST_SLICE, SLOW_SLICE = 0.001, 0.011  # seconds per reading of the scanner's clock; its slice's budget is 20 ms


def scanner_clock(monkeypatch, step):
    """The filing scanner's own monotonic clock (post.time.monotonic), advancing ``step`` seconds a reading, every other
    clock real. FIRST_SLICE lets one slice file the drop; SLOW_SLICE spends the slice's budget in its two first steps,
    at the folder and before the drop, as a slow runner may, so the drop waits for the next advance. A slice yields by
    this count, never by the runner's speed."""
    monkeypatch.setattr(post, 'time', Mock(wraps=time, monotonic=count(0.0, step).__next__))


@crew
@pytest.mark.parametrize('slow', [False, True], ids=['first-slice', 'slow-slice'])
def test_a_checkpoint_inside_a_pass_reads_fresh_and_the_pass_resumes_fresh(delivery, monkeypatch, counted, slow):
    w = delivery
    svc = served(w, monkeypatch, inventory=True, aged=False)
    checkpoint_ready(svc, monkeypatch)
    new = svc.store.prepare('order', 'worker', w.seat.name, 'Work filed during an inbox walk')
    counts = counted(svc.store.dir)
    scanner_clock(monkeypatch, SLOW_SLICE if slow else FIRST_SLICE)
    with filing(svc), post.reading_pass(store=svc.store):
        before = [m.id for m in svc.store.all()]
        drop = post.write_drop(svc.runtime, new)
        svc.mail_checkpoint('inboxes')  # suspends the walk's view: its drains read fresh
        if slow:  # the slice yielded before filing: the drop waits, unfiled and undelivered, and nothing is tried
            assert svc.drop_filer.steps is not None and drop.is_file() and not (svc.store.dir / drop.name).exists()
            assert not svc.attempts.for_message(new.id) and not svc.filed_recipients
            assert counts.checkpoints == 1 and counts.drains == 0
            svc.next_mail_check = 0  # the next due checkpoint, inside the same outer pass, resumes the same scan
            svc.mail_checkpoint('inboxes')
        assert not drop.exists()
        assert svc.attempts.for_message(new.id), 'the nested drain delivered it'
        after = [m.id for m in svc.store.all()]  # the resumed walk reads afresh, not its old view
    assert new.id not in before and after == before + [new.id]
    assert counts.checkpoints == (2 if slow else 1) and counts.drains == 1 and counts.listings == 0
    accepted_once(w, new)


@crew
@pytest.mark.parametrize('slow', [False, True], ids=['first-slice', 'slow-slice'])
def test_an_act_checkpoint_leaves_the_active_seat_to_its_act(delivery, monkeypatch, counted, slow):
    w = delivery
    svc = served(w, monkeypatch, inventory=True, aged=False)
    checkpoint_ready(svc, monkeypatch)
    new = svc.store.prepare('order', 'worker', w.seat.name, 'Work for the seat whose act is under way')
    checks = len(w.checks)
    counts = counted(svc.store.dir)
    scanner_clock(monkeypatch, SLOW_SLICE if slow else FIRST_SLICE)
    with filing(svc):
        drop = post.write_drop(svc.runtime, new)
        svc.act_checkpoint(w.seat)  # files the drop, and drains every address but the active seat's
        if slow:  # the slice yielded before filing: nothing filed, nothing tried, the act's seat untouched
            assert svc.drop_filer.steps is not None and drop.is_file() and not svc.filed_recipients
            assert counts.checkpoints == 1 and counts.drains == 0 and len(w.checks) == checks
            svc.act_checkpoint(w.seat)  # the act's next checkpoint resumes the same scan
        assert not drop.exists()
        assert list(svc.filed_recipients) == [w.seat.name] and not svc.attempts.for_message(new.id)
        assert counts.checkpoints == (2 if slow else 1) and counts.drains == 0 and len(w.checks) == checks
        svc.drain_deliveries()  # after the act
    assert counts.drains == 1 and counts.listings == 0
    accepted_once(w, new)


@crew
@pytest.mark.parametrize('scope', ['append', 'notice'])
def test_delivery_watch_outage_lasts_until_a_clean_drain(delivery, monkeypatch, cost_watches, scope):
    svc = served(delivery, monkeypatch, inventory=False, aged=True)
    new = svc.store.prepare('order', 'worker', delivery.seat.name, 'Synthetic work')

    def observe(loss):
        cost_watches.loss = loss
        if scope == 'append':
            append = post_append.DeliveryAppend(svc.runtime)
            with append.filing(svc.store, new, new.to_json()):
                assert (append.watch is not None) == (loss is None)
            # No publication. An ordinary miss is not an outage.
        else:
            notice = post_notices.DeliveryPass(svc.store)
            try:
                assert (notice.generation() is not None) == (loss is None)
            finally:
                notice.close()

    observe(None)
    assert cost_watches.log == []
    observe('instance')
    svc.replace_store()
    svc.store.all()
    observe('instance')
    observe('overflow')  # reopened but still cannot drain
    down = ('delivery-watch-unavailable', dict(scope=scope, cause='inotify instance unavailable (EMFILE)'))
    assert cost_watches.log == [down]
    observe(None)
    observe(None)
    up = ('delivery-watch-recovered', dict(scope=scope))
    assert cost_watches.log == [down, up]
    observe('overflow')
    observe('overflow')
    again = ('delivery-watch-unavailable', dict(scope=scope, cause='event queue overflowed'))
    assert cost_watches.log == [down, up, again]


@crew
def test_delivery_watch_log_failure_leaves_the_full_fallback(delivery, monkeypatch, counted, cost_watches):
    svc, _, _ = cost_service(delivery, monkeypatch, cost_watches, 'append-no-watches')
    new = svc.store.prepare('order', 'worker', delivery.seat.name, 'Synthetic work')
    post.time.time_ns = lambda: cost_watches.young
    attempted = []

    def broken(runtime, event, **fields):
        if event.startswith('delivery-watch-'):
            attempted.append(fields['scope'])
            raise OSError('unwritable log')

    monkeypatch.setattr(servicectl, 'append_log', broken)
    counts = counted(svc.store.dir)
    with filing(svc):
        post.write_drop(svc.runtime, new)
        assert post.file_drops(svc.store) == []
        svc.drain_deliveries()
    assert attempted == ['append', 'notice']
    assert counts.listings == 5 and counts.appended == 0
    accepted_once(delivery, new)


def test_the_service_says_once_when_its_store_watch_is_unsupported_and_when_it_recovers(runtime, monkeypatch):
    """Observability, not a fallback: the kept inventory records why it could not watch, in file_watch's fixed
    words; the service says so once in its log and keeps it in the status Systems reads while it lasts, says its
    recovery once and removes it, and changes nothing for a store that has not yet tried a watch."""
    from quarterdeck import operational_notices
    from quarterdeck.service import Service

    real = post_index.DirectoryChanges

    class Unsupported(real):
        def __init__(self, directory, identity):
            self.identity, self.fd, self.cause = identity, None, 'inotify instance unavailable (EMFILE)'

    file(runtime, OTHER, 'Synthetic filler')
    monkeypatch.setattr(post_index, 'DirectoryChanges', Unsupported)
    store = post.Store(runtime, inventory=True)
    logged = []
    service = SimpleNamespace(runtime=runtime, store=store, log=lambda event, **data: logged.append((event, data)))
    Service.observe_store_watch(service)
    assert logged == [], 'a store that has not yet tried a watch changes nothing'
    assert kept(store) == canonical(runtime) and not store._inventory.watched  # the canonical fallback reads
    assert store._inventory.tried and store._inventory.unavailable == 'inotify instance unavailable (EMFILE)'
    for _ in range(2):
        Service.observe_store_watch(service)
    assert logged == [('store-watch-unsupported', {'cause': 'inotify instance unavailable (EMFILE)'})], 'said once'
    assert operational_notices.readings(runtime) == [
        'post store watch unsupported: inotify instance unavailable (EMFILE); reading in full']
    monkeypatch.setattr(post_index, 'DirectoryChanges', real)
    store._inventory.retry_at = float('-inf')
    store._cache_at = None  # the next reading lists, and tries the watch again
    assert kept(store) == canonical(runtime)
    assert store._inventory.watched and store._inventory.unavailable is None
    for _ in range(2):
        Service.observe_store_watch(service)
    assert logged[1:] == [('store-watch-recovered', {})] and operational_notices.readings(runtime) == []


def test_the_host_has_no_inotify_instance_to_give_for_this_file(tmp_path):
    """The shim and the stand-in this file runs under (watch_standin.host_proof)."""
    host_proof(tmp_path)


@crew
def test_the_cost_queues_hand_the_stand_ins_watches_back_to_it(delivery, monkeypatch, cost_watches, standin_watches):
    """A watch the stand-in opened before cost_watches stays the stand-in's: read through it and closed by it, never
    a cost queue's; and a cost queue's descriptor never reaches the stand-in."""
    store = delivery.svc.store.dir

    def opened():
        directory = os.open(store, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            info = os.fstat(directory)
            return post_index.DirectoryChanges(directory, (info.st_dev, info.st_ino))
        finally:
            os.close(directory)

    library = SimpleNamespace(inotify_init1=standin_watches.instance, inotify_add_watch=standin_watches.register)
    with monkeypatch.context() as before:  # as a watch opened before cost_watches was
        before.setattr(post_index, 'ctypes', SimpleNamespace(CDLL=lambda *a, **kw: library, get_errno=lambda: 0))
        earlier = opened()
    assert earlier.fd in standin_watches.registered and earlier.fd in standin_watches.instances
    queued = opened()  # a cost queue's
    assert queued.fd is not None and queued.fd not in standin_watches.instances
    name = 'ord-20320405-0005-synthetic-zzzzaf.json'
    (store / name).write_text('{}')  # written by hand: no publication reaches the cost queue
    assert earlier.names() == {name} and queued.names() == set()
    descriptor = earlier.fd
    earlier.close()
    queued.close()
    assert descriptor not in standin_watches.registered and descriptor not in standin_watches.instances
