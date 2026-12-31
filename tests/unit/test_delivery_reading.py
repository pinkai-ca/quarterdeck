"""A crew candidate decision shares reads; every delivery/alarm action leaves that view."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
import errno
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import auth_failure, human_wake, post, post_index, recovery, service, turn_failure
from quarterdeck.service import Service
from tests.watch_standin import host_proof, standin_watches  # noqa: F401 - fixture

# Every watch in this file is the host-free stand-in (tests/watch_standin.py), and the host has no inotify instance to
# give, so no case depends on how busy the machine is. human_delivery, which other files import, requests the same one.
pytestmark = pytest.mark.usefixtures('standin_watches')


def world(tmp_path):
    runtime = tmp_path / 'runtime'
    seat = SimpleNamespace(name='worker', session=SimpleNamespace(human=False), is_up=True,
                           ship=SimpleNamespace(runtime=runtime),
                           launched=lambda: SimpleNamespace(at='2031-01-01T00:00:00+00:00'))
    svc = object.__new__(Service)
    svc.ship = SimpleNamespace(runtime=runtime, forward={})
    svc.store, svc.attempts = post.Store(runtime), post.Attempts(runtime)
    svc.withheld = {}
    svc.resolved_seats = lambda: [seat]
    delivered, alarms = [], []

    def deliver(subject, messages):
        assert post._READING.get() is None
        delivered.extend(m.id for m in messages)
        for message in messages:
            attempt = svc.attempts.open(message, subject.name, '%1', 123, subject.launched().at)
            svc.attempts.close(attempt, 'delivered')

    def alarm(subject, **kwargs):
        assert post._READING.get() is None
        alarms.append(subject.name)

    svc.deliver, svc.needs_human = deliver, alarm
    return SimpleNamespace(svc=svc, seat=seat, delivered=delivered, alarms=alarms)


@pytest.mark.parametrize('result,expected', [(None, True), ('withheld', True), ('blind', False),
                                             ('delivered', False), ('queued', False),
                                             ('launch', False), ('watch', False)])
def test_existing_candidate_decisions_are_preserved(tmp_path, result, expected):
    w = world(tmp_path)
    message = w.svc.store.new('order', 'operator', w.seat.name, 'Synthetic work')
    if result is not None:
        attempt = w.svc.attempts.open(message, w.seat.name, '%1', 123, w.seat.launched().at)
        w.svc.attempts.close(attempt, result)
    w.svc.deliveries()
    assert w.delivered == ([message.id] if expected else [])
    assert w.alarms == [w.seat.name]
    assert post._READING.get() is None


@pytest.mark.parametrize('latest_result,expected', [('delivered', False), ('blind', False), ('withheld', True)])
def test_latest_attempt_from_another_launch_still_decides(tmp_path, latest_result, expected):
    w = world(tmp_path)
    message = w.svc.store.new('order', 'operator', w.seat.name, 'Synthetic work')
    first = w.svc.attempts.open(message, w.seat.name, '%1', 123, w.seat.launched().at)
    w.svc.attempts.close(first, 'withheld')
    other_launch = (post.now() - timedelta(days=1)).isoformat()
    latest = w.svc.attempts.open(message, w.seat.name, '%9', 999, other_launch)
    w.svc.attempts.close(latest, latest_result)
    assert w.svc.attempts.latest()[message.id] == latest_result
    w.svc.deliveries()
    assert w.delivered == ([message.id] if expected else [])
    assert w.alarms == [w.seat.name]


def test_withheld_screen_is_compared_on_each_tick_and_a_change_retries(tmp_path, monkeypatch):
    w = world(tmp_path)
    message = w.svc.store.new('order', 'operator', w.seat.name, 'Synthetic work')
    attempt = w.svc.attempts.open(message, w.seat.name, '%1', 123, w.seat.launched().at)
    w.svc.attempts.close(attempt, 'withheld')
    w.svc.withheld[(message.id, w.seat.name)] = 'same screen'
    screen = ['same screen']
    comparisons = []

    def reading():
        assert post._READING.get() is not None
        comparisons.append(screen[0])
        return SimpleNamespace(text=screen[0])

    monkeypatch.setattr(service, 'Door', lambda seat: SimpleNamespace(screen=reading))
    for _ in range(3):
        w.svc.deliveries()
        assert not w.delivered
    screen[0] = 'changed screen'
    w.svc.deliveries()
    assert comparisons == ['same screen'] * 3 + ['changed screen']
    assert w.delivered == [message.id]
    w.svc.deliveries()
    assert w.delivered == [message.id] and len(comparisons) == 4
    assert len(w.alarms) == 5


def test_actions_and_their_writes_are_outside_and_next_seat_sees_a_new_post(tmp_path, monkeypatch):
    w = world(tmp_path)
    other = SimpleNamespace(name='other', session=SimpleNamespace(human=False), is_up=True,
                            ship=w.seat.ship, launched=w.seat.launched)
    w.svc.resolved_seats = lambda: [w.seat, other]
    first = w.svc.store.new('order', 'operator', w.seat.name, 'First task')
    writer = post.Store(w.svc.ship.runtime)
    # The reader starts with a certified listing; its own cache does not see the writer.
    monkeypatch.setattr(post.time, 'time_ns', lambda: w.svc.store.dir.stat().st_ctime_ns + 10_000_000_000)
    with post.reading_pass(store=w.svc.store, delivery_candidates=True):
        assert w.svc.store.for_seat(w.seat.name) == [first]
    assert w.svc.store._cache_at is not None
    original_write = post.Store._write

    def write(store, message):
        assert post._READING.get() is None
        return original_write(store, message)

    monkeypatch.setattr(post.Store, '_write', write)
    deliver = w.svc.deliver
    posted = []

    def action(seat, messages):
        deliver(seat, messages)
        if seat.name == w.seat.name:
            stamp = writer.dir.stat().st_mtime_ns
            posted.append(writer.new('order', 'operator', other.name, 'Next task'))
            os.utime(writer.dir, ns=(stamp, stamp + 1))

    w.svc.deliver = action
    w.svc.deliveries()
    assert w.delivered == [first.id, posted[0].id]
    assert w.alarms == [w.seat.name, other.name]
    w.svc.deliveries()
    assert w.delivered == [first.id, posted[0].id]
    assert w.alarms == [w.seat.name, other.name] * 2


def test_quiet_passes_reuse_indexes_and_still_read_each_alarm(tmp_path, monkeypatch):
    w = world(tmp_path)
    other = SimpleNamespace(name='other', session=SimpleNamespace(human=False), is_up=True,
                            ship=w.seat.ship, launched=w.seat.launched)
    w.svc.resolved_seats = lambda: [w.seat, other]
    message = w.svc.store.new('order', 'operator', w.seat.name, 'Synthetic work')
    attempt = w.svc.attempts.open(message, w.seat.name, '%1', 123, w.seat.launched().at)
    w.svc.attempts.close(attempt, 'delivered')
    monkeypatch.setattr(post.time, 'time_ns', lambda: w.svc.store.dir.stat().st_ctime_ns + 10_000_000_000)
    folds, inventories = [], []
    latest, inventory = w.svc.attempts.latest, w.svc.attempts._inventory_metadata

    def count_fold(**kwargs):
        folds.append(True)
        return latest(**kwargs)

    def count_inventory():
        inventories.append(True)
        return inventory()

    monkeypatch.setattr(w.svc.attempts, 'latest', count_fold)
    monkeypatch.setattr(w.svc.attempts, '_inventory_metadata', count_inventory)
    w.svc.deliveries()
    first_index = w.svc.store._delivery_recipients
    assert first_index is not None
    w.svc.deliveries()
    assert w.svc.store._delivery_recipients is first_index
    assert len(folds) == 1 and len(inventories) == 2
    assert not w.delivered and w.alarms == [w.seat.name, other.name] * 2


def test_changed_or_unreadable_attempt_inventory_discards_candidate_results(tmp_path):
    w = world(tmp_path)
    message = w.svc.store.new('order', 'operator', w.seat.name, 'Synthetic work')
    attempt = w.svc.attempts.open(message, w.seat.name, '%1', 123, w.seat.launched().at)
    w.svc.attempts.close(attempt, 'queued')
    first = w.svc.attempts.delivery_results()
    assert first[message.id] == 'queued'
    saved = json.loads(attempt.path.read_bytes())
    directory_stamp = attempt.path.parent.stat().st_mtime_ns
    attempt.path.write_text('{broken')
    with pytest.raises(json.JSONDecodeError):
        w.svc.attempts.delivery_results()
    attempt.path.write_text(json.dumps(saved | {'result': 'launch'}))
    assert attempt.path.parent.stat().st_mtime_ns == directory_stamp
    assert w.svc.attempts.delivery_results()[message.id] == 'launch'


def test_uncertified_store_still_selects_from_the_current_listing(tmp_path, monkeypatch):
    w = world(tmp_path)
    message = w.svc.store.new('order', 'operator', w.seat.name, 'Synthetic work')
    monkeypatch.setattr(post.time, 'time_ns', lambda: w.svc.store.dir.stat().st_ctime_ns)
    w.svc.deliveries()
    assert w.svc.store._delivery_recipients is None
    assert w.delivered == [message.id] and w.alarms == [w.seat.name]


def certified_times(store) -> list[int]:
    """Every timestamp the canonical store's certification reads (post.py _refresh_messages and _load_current): the
    directory's and each message file's mtime and ctime, and the projection inputs' (forward_post.stamp)."""
    from quarterdeck.forward_post import stamp
    found = [store.dir.stat(), *(path.lstat() for path in store.dir.iterdir() if path.name.endswith('.json'))]
    times = [value for info in found for value in (info.st_mtime_ns, info.st_ctime_ns)]
    times += [value for item in stamp(store.dir.parent.parent, canonical=True) if item is not None
              for value in item[-2:]]
    return times


def aged_past(store) -> int:
    """A clock strictly past every certified timestamp and its tick: certification then never waits on the
    filesystem's own order or granularity."""
    return max(certified_times(store)) + post.POST_TIMESTAMP_TICK_NS + 1


@pytest.mark.parametrize('ordering', ['natural', 'later file'])
def test_message_replaced_during_delivery_read_uses_full_scan_then_index(tmp_path, monkeypatch, ordering):
    w = world(tmp_path)
    store = w.svc.store
    ready = store.new('order', 'operator', w.seat.name, 'Ready for the worker')
    original = store.new('order', 'operator', 'other', 'Initially addressed elsewhere')
    store.new('order', 'operator', 'other', 'Stays addressed elsewhere')
    replacement = replace(original, to=w.seat.name)
    message_path = store.dir / f'{original.id}.json'
    staged = tmp_path / 'replacement.json'
    staged.write_text(replacement.to_json())

    # Age every certified timestamp before each pass so the first pass fails certification on the file identity alone.
    clock = aged_past(store)
    assert all(value + post.POST_TIMESTAMP_TICK_NS < clock for value in certified_times(store))
    monkeypatch.setattr(post.time, 'time_ns', lambda: clock)
    read_text = post.post_dir.read_text
    reads = []

    def read_then_replace(path, *args, **kwargs):
        text = read_text(path, *args, **kwargs)
        if path == message_path:
            reads.append(post.Message.from_json(text))
            if len(reads) == 1:
                # The listing has already captured the old inode. The post-read stat sees the replacement.
                staged.replace(message_path)
        return text

    full_scan = store.all
    scans = []

    def scan():
        scans.append(True)
        return full_scan()

    monkeypatch.setattr(post.post_dir, 'read_text', read_then_replace)
    monkeypatch.setattr(store, 'all', scan)

    w.svc.deliveries()
    assert reads == [original]
    assert store._cache_at is None and store._delivery_recipients is None
    assert scans == [True]
    assert w.delivered == [ready.id]

    if ordering == 'later file':
        # The replacement, once in the store, made deterministically later than its directory (as a rename on a fine
        # timestamp clock can leave it): a clock aged past the directory alone would leave it uncertified.
        replaced = message_path.lstat()
        folder = store.dir.stat()
        later = max(folder.st_mtime_ns, folder.st_ctime_ns) + post.POST_TIMESTAMP_TICK_NS
        os.utime(message_path, ns=(replaced.st_atime_ns, later))
        newer = message_path.lstat()
        assert newer.st_ino == replaced.st_ino and newer.st_mtime_ns == later
        folder = store.dir.stat()
        assert newer.st_mtime_ns > max(folder.st_mtime_ns, folder.st_ctime_ns), 'the file is newer than its directory'
        directory_only = max(folder.st_mtime_ns, folder.st_ctime_ns) + post.POST_TIMESTAMP_TICK_NS + 1
        assert not newer.st_mtime_ns + post.POST_TIMESTAMP_TICK_NS < directory_only, 'the directory alone falls short'
    clock = aged_past(store)  # the natural rename's own stamps, or the forced later one: every one aged past
    assert all(value + post.POST_TIMESTAMP_TICK_NS < clock for value in certified_times(store))
    w.svc.deliveries()
    assert reads == [original, replacement]
    assert store._cache_at is not None and store._delivery_recipients is not None
    assert scans == [True]
    assert w.delivered == [ready.id, replacement.id]


def test_human_wake_stays_outside_the_crew_reading_scope(tmp_path, monkeypatch):
    w = world(tmp_path)
    w.seat.session.human = True
    monkeypatch.setattr(auth_failure, 'status', lambda seat: None)
    monkeypatch.setattr(recovery, 'held', lambda seat: None)
    monkeypatch.setattr(turn_failure, 'obstruction', lambda seat, store: None)
    wakes = []

    def wake(seat):
        assert post._READING.get() is None
        wakes.append(seat.name)

    monkeypatch.setattr(human_wake, 'run', wake)
    w.svc.deliveries()
    assert wakes == [w.seat.name] and not w.delivered
    assert w.alarms == [w.seat.name]


@pytest.fixture
def human_delivery(tmp_path, request, standin_watches):
    """A delivery world on the stand-in watch: other files import this fixture, and wherever it goes the shared
    standin_watches comes with it, once (tests/watch_standin.py). A file that imports it imports standin_watches too,
    since pytest finds a fixture's own fixtures by name in the file of the test."""
    from quarterdeck import ship, trusted_files
    from quarterdeck.harness.synthetic_record import PiShape
    from quarterdeck.seat import Launched
    from quarterdeck.tmux import Pane

    human = 'true' if getattr(request, 'param', True) else 'false'
    (tmp_path / 'ship.toml').write_text(f'''
[ship]
name = "fictional"
operator = "operator"
code = "checkout"
[pools.fake]
provider = "synthetic"
[sessions.office]
title = "Generated"
human = {human}
[sessions.crew]
title = "Generated crew"
[seats.reader]
session = "office"
role = "reviewer"
harness = "fake"
pool = "fake"
model = "synthetic"
[seats.worker]
session = "crew"
role = "reviewer"
harness = "fake"
pool = "fake"
model = "synthetic"
''')
    pane = Pane('%1', 'office', 'reader', 5001, 100, 24, False, False, None)

    class Terminal:
        def __init__(self):
            self.box = ''
            self.current_pane = pane
            self.typed = []
            self.entered = []

        def pane(self, identifier):
            return self.current_pane if identifier == pane.id else None

        def capture(self, identifier, **options):
            lines = self.box.count('\n')
            shown = f'[Pasted text #1 +{lines} lines]' if lines else self.box
            draft = f'  {shown}\n' if shown else ''
            return f'────────\n{draft}────────\nfake pi · model synthetic · effort high · idle'

        def paste(self, identifier, text):
            assert identifier == pane.id and self.box == ''
            self.typed.append(text)
            self.box = text

        def keys(self, identifier, key):
            assert identifier == pane.id and key == 'Enter' and self.box
            self.entered.append(self.box)
            record.begin(self.box, 'synthetic', 'high')
            self.box = ''

    terminal = Terminal()
    svc = Service(ship.load(tmp_path), terminal)
    seat = svc.seat('reader')
    svc.resolved_seats = lambda: [seat]
    now = post.now() - timedelta(hours=1)
    Launched(pane.id, pane.pid, now.isoformat(), 'fake', None, ['fake'], 'fake', harness='fake').write(
        seat.trusted / trusted_files.LAUNCH)
    record = PiShape(seat.home, svc.ship.folder, 'synthetic-session', 'synthetic')
    record.begin('Earlier synthetic work', 'synthetic', 'high')
    record.end('Done.')
    assert seat.record() == record.path
    message = svc.store.new('order', 'operator', seat.name, 'Synthetic work')
    attempt = svc.attempts.open(message, seat.name, pane.id, pane.pid, now.isoformat())
    svc.attempts.close(attempt, 'delivered')
    yield SimpleNamespace(svc=svc, seat=seat, terminal=terminal, record=record, message=message, attempt=attempt)
    svc.ledger.close()


@pytest.mark.parametrize('human_delivery', [False], indirect=True)
@pytest.mark.parametrize('attest', [False, True], ids=['clearance', 'clearance-and-attestation'])
def test_report_before_first_delivery_keeps_the_handoff_current(human_delivery, monkeypatch, attest):
    from quarterdeck import compaction, handoff_refresh, post_threads
    from quarterdeck.harness.compactions import Compactions

    w = human_delivery
    seat, store, attempts = w.seat, w.svc.store, w.svc.attempts
    seat.spec = replace(seat.spec, fresh_after_compactions=2)
    w.record.begin('Finish the current work', 'synthetic', 'high')
    data = compaction.new()
    with post.admission(seat.ship.runtime, seat.name):
        compaction.threshold(seat, data)
    request = compaction.decode(data['request'])
    thread = post_threads.whole(store, request.id, seat.name)
    assert thread.messages == (request,) and not thread.readable
    w.record.tool_start('bash', f'qd thread {request.id}')
    w.record.tool_end(post_threads.render(thread), failed=False)
    assert request.id not in store.read_ids(seat.name)
    assert attempts.undelivered(store, seat.name) == [request]
    handoff = store.new('order', seat.name, seat.name, 'Resume here', re=request)
    report = store.new('report', seat.name, post.SHIP,
                       f'Handoff: {handoff.id}\nProtected work: finished', re=request)
    assert compaction.clear_report_handoff(report) == handoff.id
    state = seat.harness.state(w.record.path)
    assert state.turn_open
    if attest:
        # The synthetic harness has no compaction counter. Use its actual open turn for the binding.
        reading = Compactions(conversation=state.conversation, count=2, reason=None, turn=state.input_id,
                              origin=seat.harness.first_timestamp(w.record.path), state=state)
        with monkeypatch.context() as patch:
            patch.setattr(compaction, 'current', lambda s: (w.record.path, reading, s.launched()))
            intent = compaction.prepare_ready(seat, request.id, handoff.id)
        assert store.get(intent['report']).body == compaction.ATTESTATION_BODY.format(
            request=request.id, handoff=handoff.id)
    assert store.closing_report(request) == report
    assert store.is_open(handoff)
    assert compaction.load(seat.ship.runtime, seat.name)['reserved'] == handoff.id
    posts = [request, *store.replies(request)]
    assert handoff in posts and report in posts
    assert sum(m.kind == 'report' for m in posts) == 1 + attest
    assert not attempts.for_message(request.id)
    w.record.end('Handoff filed.')
    state, turns = seat.harness.read(w.record.path)
    assert not state.turn_open and not handoff_refresh.stale(state, turns, handoff.at, report.at)

    assert attempts.undelivered(store, seat.name) == []
    assert not attempts.for_message(request.id)  # a read-only selection cannot write a receipt
    w.svc.deliveries()
    receipt, = attempts.for_message(request.id)
    assert (receipt.result, receipt.seat, receipt.detail) == ('replied', seat.name, report.id)
    assert not receipt.accepted and (receipt.pane, receipt.pid, receipt.launched_at) == (None, None, None)
    assert receipt.result in handoff_refresh.SETTLED
    assert not any(handoff_refresh._request_delivery(seat, seat.launched(), store, request, handoff.at, [receipt]))
    w.svc.deliveries()
    assert attempts.for_message(request.id) == [receipt]
    assert w.terminal.typed == w.terminal.entered == []
    assert seat.harness.read(w.record.path)[1] == turns
    for message in posts:  # law: post-is-files
        assert (store.dir / f'{message.id}.json').read_bytes() == message.to_json().encode()
    w.record.begin('Genuine new work', 'synthetic', 'high')
    w.record.end('Later turn.')
    later, completed = seat.harness.read(w.record.path)
    assert len(completed) == len(turns) + 1
    assert handoff_refresh.stale(later, completed, handoff.at, report.at)


@pytest.mark.parametrize('human_delivery', [False], indirect=True)
def test_another_seats_answer_cannot_suppress_first_delivery(human_delivery):
    w = human_delivery
    store = w.svc.store
    question = store.new('question', 'operator', w.seat.name, 'Synthetic question')
    answer = store.new('answer', 'worker', 'operator', 'An answer from someone else', re=question)
    assert store.closing(question) == answer
    w.svc.deliveries()
    assert w.terminal.typed == w.terminal.entered == [post.typed([question])]
    assert [a.result for a in w.svc.attempts.for_message(question.id)] == ['delivered']


@pytest.mark.parametrize('human_delivery', [False], indirect=True)
@pytest.mark.parametrize('kind,reply_kind', [('order', 'report'), ('question', 'answer')])
@pytest.mark.parametrize('complete', [True, False])
def test_closing_post_between_selection_and_admission(human_delivery, monkeypatch, kind, reply_kind, complete):
    w = human_delivery
    message = w.svc.store.new(kind, 'operator', w.seat.name, 'Still waiting')
    other = post.Store(w.svc.runtime)
    closing = other.prepare(reply_kind, message.to, post.SHIP, 'Finished', re=message)
    admission = post.admission
    filed = []

    @contextmanager
    def before_lock(runtime, name, **kwargs):
        if name == message.to and not filed:
            filed.append(closing)
            assert not w.svc.attempts.for_message(message.id)
            other.write(closing)
            if not complete:
                (other.dir / 'other.json').write_text(w.message.to_json())
        with admission(runtime, name, **kwargs):
            yield

    deliver = w.svc.deliver

    def selected(seat, messages):
        assert messages == [message] and not filed
        with monkeypatch.context() as patch:
            patch.setattr(post, 'admission', before_lock)
            return deliver(seat, messages)

    monkeypatch.setattr(w.svc, 'deliver', selected)
    w.svc.deliveries()
    assert filed == [closing]
    receipt, = w.svc.attempts.for_message(message.id)
    if complete:
        assert (receipt.result, receipt.detail) == ('replied', closing.id)
    else:
        assert receipt.result == 'delivered'
    w.svc.deliveries()
    assert w.terminal.typed == w.terminal.entered == ([] if complete else [post.typed([message])])
    assert w.svc.attempts.for_message(message.id) == [receipt]


@pytest.mark.parametrize('drop', [False, True])
def test_answer_publication_admits_both_parties_once_in_order(tmp_path, monkeypatch, drop):
    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    question = store.new('question', 'lead', 'builder', 'Finished?')
    answer = store.prepare('answer', 'builder', 'lead', 'Yes', re=question)
    assert post.parties(runtime, replace(answer, re=None)) == {'lead'}
    assert post.parties(runtime, replace(answer, to='builder')) == {'builder'}
    admission = post.admission
    held, seen = [], []

    @contextmanager
    def observe(runtime, name, **kwargs):
        with admission(runtime, name, **kwargs):
            held.append(name)
            try:
                yield
            finally:
                held.pop()

    publish = store._write_text

    def write(message, text):
        seen.append(tuple(held))
        return publish(message, text)

    monkeypatch.setattr(post, 'admission', observe)
    monkeypatch.setattr(store, '_write_text', write)
    if drop:
        post.write_drop(runtime, answer)
        assert post.file_drops(store) == []
    else:
        store.write(answer)
    assert seen == [('builder', 'lead')] and not held
    assert store.get(answer.id) == answer


@pytest.mark.parametrize('human_delivery', [False], indirect=True)
def test_idle_service_schedules_and_ends_a_delivery_hold_once(human_delivery, monkeypatch):
    from quarterdeck import delivery_hold, service_wait

    w = human_delivery
    service, name = w.svc, w.seat.name
    store, runtime = service.store, service.runtime
    handoff = replace(store.prepare('order', name, name, 'Synthetic notes', re=w.message), speed=post.HANDOFF_SPEED)
    store.write(handoff)
    now = post.now()
    with post.admission(runtime, name):
        before = delivery_hold.arm(runtime, store, handoff, w.message, owner='refresh', operator='operator', now=now)
    assert before and not service.attempts.undelivered(store, name)
    monkeypatch.setattr(post, 'now', lambda: now)
    monkeypatch.setattr(delivery_hold, 'monotonic', lambda: 100)
    service.rest = service_wait.Rest()
    service.deliveries()
    assert service.rest.deadline == 100 + delivery_hold.HOLD.total_seconds()
    now += delivery_hold.HOLD
    assert delivery_hold.load(runtime, name) == before
    for _ in range(2):
        service.deliveries()
    assert delivery_hold.load(runtime, name) == dict(before, state='expired')
    logs = [json.loads(line) for line in service.log_path.read_text().splitlines()]
    assert [row['handoff'] for row in logs if row['event'] == 'delivery-hold'] == [handoff.id]
    assert not service.attempts.for_message(handoff.id) and not w.terminal.typed


def test_operator_watch_uses_one_indexed_parent_for_repeated_handoffs(tmp_path, monkeypatch):
    from quarterdeck import compaction

    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    request = store.new('order', post.SHIP, 'reader', compaction.THRESHOLD_BODY)
    for _ in range(3):
        store.new('order', 'reader', 'reader', 'Synthetic threshold reply', re=request)
    work = store.new('order', 'reader', 'reader', 'Ordinary self-order')
    read, calls = post_index.MessageIndex.get, []

    def lookup(index, identifier):
        calls.append(identifier)
        return read(index, identifier)

    monkeypatch.setattr(post_index.MessageIndex, 'get', lookup)
    monkeypatch.setattr(post.Store, '_loaded', lambda *_: pytest.fail('unexpected whole-store read'))
    messages, opened, *_ = post.operator_ready(runtime, 'reader')
    assert messages == [request, work] and calls == [request.id]
    post.printed(runtime, opened)


@pytest.mark.parametrize('route', ['watch', 'operator'])
def test_watch_records_only_own_answer_and_preserves_explicit_reoffer(tmp_path, route):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    question = store.new('question', 'worker', 'reader', 'Which one?')
    first = store.new('answer', 'other', 'worker', 'Maybe', re=question)
    own = store.new('answer', 'reader', 'worker', 'Yes', re=question)
    assert store.closing(question) == first
    assert attempts.undelivered(store, 'reader') == [] and not attempts.all()

    def receive():
        if route == 'operator':
            return post.operator_ready(runtime, 'reader')
        return post.wait_batch(runtime, 'reader', stop_after=0)

    assert receive() is None and receive() is None
    receipt, = attempts.for_message(question.id)
    assert (receipt.result, receipt.detail) == ('replied', own.id)
    assert attempts.undelivered(store, 'reader', for_launch=True) == [question]
    attempts.close(attempts.open(question, 'reader', None, None, None), 'resend')
    messages, opened, *_ = receive()
    assert messages == [question]
    post.printed(runtime, opened)
    assert [a.result for a in attempts.for_message(question.id)] == ['replied', 'resend', 'watch']


@pytest.mark.parametrize('human_delivery', [False], indirect=True)
@pytest.mark.parametrize('route', ['door', 'watch', 'operator'])
@pytest.mark.parametrize('state', ['open', 'visible', 'misnamed', 'incomplete-at-admission'])
def test_incomplete_post_reading_keeps_normal_delivery(human_delivery, monkeypatch, route, state):
    w = human_delivery
    runtime, store, attempts = w.svc.runtime, w.svc.store, w.svc.attempts
    order = store.new('order', 'operator', w.seat.name, 'Work for the reader')
    extra = store.dir / 'other.json'
    if state != 'open':
        report = store.new('report', order.to, post.SHIP, 'Done', re=order)
    if state == 'misnamed':
        (store.dir / f'{report.id}.json').rename(extra)
    elif state != 'incomplete-at-admission':
        extra.write_text(w.message.to_json())

    if state == 'incomplete-at-admission':
        assert attempts.undelivered(store, order.to) == []
        assert store.inventory_complete()
        settle = post.Attempts.settle_replies

        def lose_completeness(self, current, seat, messages, **kwargs):
            if not extra.exists():
                assert messages == [order]
                extra.write_text(w.message.to_json())
            return settle(self, current, seat, messages, **kwargs)

        monkeypatch.setattr(post.Attempts, 'settle_replies', lose_completeness)
    else:
        assert attempts.undelivered(store, order.to) == [order]
        assert not store.inventory_complete() and store.proved_inventory() is None
    assert not attempts.for_message(order.id)

    if route == 'door':
        w.svc.deliveries()
        assert w.terminal.typed == w.terminal.entered == [post.typed([order])]
    else:
        later = store.new('order', 'operator', order.to, 'Next in the batch')
        batch = (post.wait_batch(runtime, order.to, stop_after=0) if route == 'watch'
                 else post.operator_ready(runtime, order.to))
        messages, opened, *_ = batch
        assert messages == sorted([order, later], key=lambda m: (m.at, m.id))
        assert [a.message for a in opened] == [m.id for m in messages]
        post.printed(runtime, opened)
        assert [a.result for a in attempts.for_message(later.id)] == ['watch']
    assert extra.exists()
    assert [a.result for a in attempts.for_message(order.id)] == ['delivered' if route == 'door' else 'watch']
    assert not attempts.undelivered(store, order.to)


@pytest.mark.parametrize('loss', ['lost-name', 'changed', 'unreadable'])
def test_admission_needs_complete_evidence_only_for_a_receipt(tmp_path, monkeypatch, loss):
    runtime = tmp_path / 'runtime'
    store, attempts = post.Store(runtime), post.Attempts(runtime)
    order = store.new('order', 'lead', 'worker', 'Work')
    report = store.new('report', order.to, order.sender, 'Done', re=order)
    assert not attempts.undelivered(store, order.to)
    store = post.Store(runtime)  # force a body read whatever the filesystem clock
    if loss == 'lost-name':
        listing = post.post_dir.list_children

        def missed(directory, **kwargs):
            if directory == store.dir and kwargs.get('with_stat'):
                kwargs['on_missing']('lost.json')
            return listing(directory, **kwargs)

        monkeypatch.setattr(post.post_dir, 'list_children', missed)
    else:
        read = store._read_body

        def interrupted(path, reader):
            data = read(path, reader)
            if path.name == f'{report.id}.json':
                if loss == 'unreadable':
                    raise PermissionError('synthetic read failure')
                path.write_text(data + ' ')
            return data

        monkeypatch.setattr(store, '_read_body', interrupted)

    with post.admission(runtime, order.to):
        if loss == 'unreadable':
            with pytest.raises(PermissionError, match='synthetic read failure'):
                attempts.settle_replies(store, order.to, [order])
        else:
            assert not attempts.settle_replies(store, order.to, [order])
            assert not store.inventory_complete()
    assert not attempts.for_message(order.id)


def test_open_order_with_ack_wrong_kind_wrong_sender_or_wrong_parent_still_delivers(tmp_path):
    w = world(tmp_path)
    store = w.svc.store
    message = store.new('order', 'lead', w.seat.name, 'Still open')
    unrelated = store.new('order', 'lead', 'other', 'Different work')
    store.new('ack', message.to, 'lead', 'Started', re=message)
    store.new('answer', message.to, 'lead', 'Wrong kind', re=message)
    store.new('report', 'other', 'lead', 'Wrong sender', re=message)
    store.new('report', message.to, 'lead', 'Wrong parent', re=unrelated)
    assert store.is_open(message)
    w.svc.deliveries()
    assert w.delivered == [message.id]


@pytest.mark.parametrize('prior', [None, 'pending', 'blind', 'queued', 'watch', 'launch', 'delivered',
                                   'withheld', 'cancelled'])
def test_reply_preserves_transport_history_and_open_attempt(tmp_path, prior):
    w = world(tmp_path)
    w.svc.runtime = w.seat.ship.runtime
    store, attempts = w.svc.store, w.svc.attempts
    message = store.new('order', 'lead', w.seat.name, 'In progress')
    opened = attempts.open(message, w.seat.name, '%1', 123, w.seat.launched().at)
    original = opened if prior is None else attempts.close(opened, prior)
    before = original.path.read_bytes()
    report = store.new('report', w.seat.name, 'lead', 'Complete', re=message)
    w.svc.deliveries()
    w.svc.deliveries()
    assert not w.svc.seat_holds
    assert original.path.read_bytes() == before and not w.delivered
    history = attempts.for_message(message.id)
    if prior in ('withheld', 'cancelled'):
        assert [a.result for a in history] == [prior, 'replied']
        assert history[-1].detail == report.id
    else:
        assert history == [original]
    if prior is None:
        assert attempts.close(opened, 'delivered').result == 'delivered'
        w.svc.deliveries()
        assert [a.result for a in attempts.for_message(message.id)] == ['delivered']


@pytest.mark.parametrize('human_delivery', [False], indirect=True)
def test_reply_leaves_an_explicit_resend_to_the_door(human_delivery):
    from quarterdeck import pending

    w = human_delivery
    message = w.svc.store.new('order', 'operator', w.seat.name, 'Already read')
    w.svc.store.new('report', message.to, 'operator', 'Done', re=message)
    w.svc.deliveries()
    assert not w.terminal.typed
    w.svc.answer(dict(kind='resend', message=message.id))
    assert w.terminal.typed == w.terminal.entered == [post.typed([message], second=(message.id,))]
    receipt, delivery = w.svc.attempts.for_message(message.id)
    assert (receipt.result, delivery.result) == ('replied', 'delivered')
    proofs, errors = pending.journals(w.seat)
    assert not errors and [p.data['at'] for p in proofs] == [delivery.at]


@pytest.mark.parametrize('human_delivery', [False], indirect=True)
def test_answer_while_a_delivery_is_in_flight_keeps_the_original_attempt(human_delivery, monkeypatch):
    w = human_delivery
    message = w.svc.store.new('question', 'operator', w.seat.name, 'In flight')
    writer = post.Store(w.svc.runtime)
    paste = w.terminal.paste
    started = []

    def answer_before_paste(identifier, text):
        attempt, = post.Attempts(w.svc.runtime).for_message(message.id)
        assert attempt.result is None
        started.append(attempt.path)
        writer.new('answer', w.seat.name, 'operator', 'Already seen', re=message)
        paste(identifier, text)

    monkeypatch.setattr(w.terminal, 'paste', answer_before_paste)
    w.svc.deliveries()
    w.svc.deliveries()
    assert w.terminal.typed == w.terminal.entered == [post.typed([message])]
    delivered, = w.svc.attempts.for_message(message.id)
    assert delivered.result == 'delivered' and started == [delivered.path]


@pytest.mark.parametrize('human_delivery', [False], indirect=True)
def test_walk_rechecks_deliveries_served_at_its_own_checkpoint(human_delivery, monkeypatch):
    """The original candidate pass reaches the same reader again after the nested door has closed."""
    w = human_delivery
    svc = w.svc
    first = svc.seat('worker')
    svc.resolved_seats = lambda: [first, w.seat]
    svc._accounting_tick = svc.delivery_ready = True
    svc.next_mail_check = 1
    monkeypatch.setattr(service, 'time', SimpleNamespace(monotonic=lambda: 1))
    events, passes = [], []
    select = svc.attempts.undelivered
    enter = w.terminal.keys

    def selected(store, seat, *, results, replied):
        pending = select(store, seat, results=results, replied=replied)
        passes.append(post.delivery_attempt_pass(svc.runtime))
        events.append((seat, [m.id for m in pending], [results.get(m.id) for m in messages]))
        return pending

    def accept(identifier, key):
        enter(identifier, key)
        w.record.end('Done.')
        events.append('accepted')

    monkeypatch.setattr(svc.attempts, 'undelivered', selected)
    monkeypatch.setattr(w.terminal, 'keys', accept)
    monkeypatch.setattr(svc, 'loop_stamp', events.append)
    with post.service_pass(filed=(svc.runtime, svc.filed_recipients)):
        messages = [svc.store.new('order', 'operator', w.seat.name, body) for body in ('first', 'second')]
        svc.deliveries()

    assert events == [(first.name, [], [None, None]), 'drain',
                      (w.seat.name, [m.id for m in messages], [None, None]), 'accepted', 'accepted',
                      'deliveries', (w.seat.name, [], ['delivered', 'delivered'])]
    assert passes[0] is passes[1] is passes[2] and passes[0] is not None
    assert not svc.filed_recipients
    expected = [post.typed([message]) for message in messages]
    assert w.terminal.typed == w.terminal.entered == expected
    rows = [json.loads(line) for line in w.record.path.read_text().splitlines()]
    accepted = [row['message']['content'][0]['text'] for row in rows
                if row.get('message', {}).get('role') == 'user']
    assert accepted == ['Earlier synthetic work', *expected]
    journal = post.Attempts(svc.runtime)
    for message in messages:
        assert [attempt.result for attempt in journal.for_message(message.id)] == ['delivered']


@pytest.mark.parametrize('watch', ['quiet', 'no instance'])
def test_stable_pass_shares_one_inventory_across_crew_wake_and_alarm(standin_watches, human_delivery, monkeypatch,
                                                                     watch):
    """One complete attempt inventory for the pass's crew, wake and alarm, while the pass's attempt watches stay
    quiet. Where they cannot be had (no inotify instance), each selection reads the inventory again and nothing
    else changes: the fallback, never a failure."""
    w = human_delivery
    calls = []
    results, arm = post._DeliveryAttemptPass.results, post._DeliveryAttemptPass._arm

    def counted(self):
        calls.append(True)
        return results(self)

    def refused(self):
        standin_watches.refuse('instance', errno.EMFILE)
        try:
            return arm(self)
        finally:
            standin_watches.allow()

    monkeypatch.setattr(post._DeliveryAttemptPass, 'results', counted)
    if watch == 'no instance':
        monkeypatch.setattr(post._DeliveryAttemptPass, '_arm', refused)
    crew = w.svc.seat('worker')
    w.svc.resolved_seats = lambda: [crew, w.seat]
    (w.svc.runtime / 'post/retired/index').mkdir(parents=True)
    alarm = w.svc.needs_human
    alarms = []

    def observe(seat, **kwargs):
        alarms.append(seat.name)
        if seat is w.seat:
            alarm(seat, **kwargs)

    monkeypatch.setattr(w.svc, 'needs_human', observe)
    complete_reads, metadata_reads, folds, selections = [], [], [], []
    full, metadata, fold = w.svc.attempts._all_current, w.svc.attempts._inventory_metadata, w.svc.attempts.latest

    def full_read(**kwargs):
        complete_reads.append(True)
        return full(**kwargs)

    def inventory():
        metadata_reads.append(True)
        return metadata()

    def latest(**kwargs):
        folds.append(True)
        return fold(**kwargs)

    undelivered = post.Attempts.undelivered

    def selected(self, store, seat, **kwargs):
        selections.append((seat, kwargs.get('results')))
        return undelivered(self, store, seat, **kwargs)

    monkeypatch.setattr(w.svc.attempts, '_all_current', full_read)
    monkeypatch.setattr(w.svc.attempts, '_inventory_metadata', inventory)
    monkeypatch.setattr(w.svc.attempts, 'latest', latest)
    monkeypatch.setattr(post.Attempts, 'undelivered', selected)
    for count in (1, 2):
        selections.clear()
        w.svc.deliveries()
        assert len(complete_reads) == len(folds) == 1
        if watch == 'quiet':
            assert len(metadata_reads) == count
        else:  # one inventory per selection's reading, each refused its watch at the first folder
            assert len(metadata_reads) == len(calls) > count and standin_watches.refused == len(calls)
        assert [seat for seat, _ in selections] == [crew.name, w.seat.name, w.seat.name]
        first = selections[0][1]
        assert first is not None and all(results is first for _, results in selections)
    assert alarms == [crew.name, w.seat.name] * 2
    assert not w.terminal.typed and not w.svc.wake_errors


def change_result_in_place(path):
    original = path.read_text()
    status, directory = path.stat(), path.parent.stat()
    replacement = original.replace('"delivered"', '"withheld" ')
    assert len(replacement) == len(original) and replacement != original
    path.write_text(replacement)
    os.utime(path, ns=(status.st_atime_ns, status.st_mtime_ns))
    assert path.stat().st_ino == status.st_ino and path.stat().st_mtime_ns == status.st_mtime_ns
    assert path.parent.stat().st_mtime_ns == directory.st_mtime_ns


@pytest.mark.parametrize('archived', [False, True])
def test_delivery_sees_edit_between_crew_lanes(tmp_path, archived):
    w = world(tmp_path)
    other = SimpleNamespace(name='other', session=w.seat.session, is_up=True,
                            ship=w.seat.ship, launched=w.seat.launched)
    w.svc.resolved_seats = lambda: [w.seat, other]
    message = w.svc.store.new('order', 'operator', other.name, 'Second seat task')
    attempt = w.svc.attempts.open(message, other.name, '%1', 123, other.launched().at)
    w.svc.attempts.close(attempt, 'delivered')
    path = attempt.path
    if archived:
        folder = w.seat.ship.runtime / 'post/retired/index'
        folder.mkdir(parents=True)
        batch = folder / 'batch.json'
        batch.write_text(json.dumps({'format': 1, 'attempts': {path.name: json.loads(path.read_text())}}))
        path.unlink()
        path = batch

    alarm = w.svc.needs_human

    def between_lanes(seat, **kwargs):
        alarm(seat, **kwargs)
        if seat is w.seat:
            change_result_in_place(path)

    w.svc.needs_human = between_lanes
    w.svc.deliveries()
    assert w.delivered == [message.id] and w.alarms == [w.seat.name, other.name]


def test_human_alarm_sees_an_attempt_edited_between_its_two_readings(human_delivery):
    w = human_delivery
    with post.reader_scope(store=w.svc.store, attempts=w.svc.attempts, delivery_candidates=True):
        assert not human_wake.metadata_context(w.seat, reuse_candidates=True)[1]
        change_result_in_place(w.attempt.path)
        assert human_wake.status(w.seat) == 'human wake awaiting service observation'


def test_an_uncertain_human_observation_rereads_the_attempts(human_delivery, monkeypatch):
    w = human_delivery
    complete_reads = []
    full, metadata = w.svc.attempts._all_current, w.svc.attempts._inventory_metadata

    def full_read(**kwargs):
        complete_reads.append(True)
        return full(**kwargs)

    listings = []

    def missing_once():
        active, retired, complete = metadata()
        assert complete
        listings.append(True)
        return active, retired, len(listings) > 1

    monkeypatch.setattr(w.svc.attempts, '_all_current', full_read)
    monkeypatch.setattr(w.svc.attempts, '_inventory_metadata', missing_once)
    with post.reader_scope(store=w.svc.store, attempts=w.svc.attempts, delivery_candidates=True):
        assert not human_wake.metadata_context(w.seat, reuse_candidates=True)[1]
        assert not w.svc.attempts.inventory_complete()
        assert human_wake.status(w.seat) is None
    assert len(complete_reads) == 2


def test_incomplete_intervening_read_forces_validation_even_with_quiet_watches(human_delivery, monkeypatch):
    w = human_delivery
    inventories = []
    inventory = w.svc.attempts._inventory_metadata

    def incomplete_once():
        active, retired, complete = inventory()
        inventories.append(True)
        return active, retired, complete and len(inventories) != 2

    monkeypatch.setattr(w.svc.attempts, '_inventory_metadata', incomplete_once)
    with post.reader_scope(store=w.svc.store, attempts=w.svc.attempts, delivery_candidates=True):
        assert not human_wake.metadata_context(w.seat, reuse_candidates=True)[1]
        assert w.svc.attempts.inventory_complete()
        w.svc.attempts.all()
        assert not w.svc.attempts.inventory_complete()
        assert human_wake.status(w.seat) is None
        assert w.svc.attempts.inventory_complete()
    assert len(inventories) == 3


@pytest.mark.parametrize('loss', ['setup', 'drain', 'missing', 'alias'])
def test_uncertain_watch_uses_ordinary_inventory(human_delivery, monkeypatch, tmp_path, loss):
    w = human_delivery
    inventories = []
    inventory = w.svc.attempts._inventory_metadata

    def read():
        inventories.append(True)
        return inventory()

    monkeypatch.setattr(w.svc.attempts, '_inventory_metadata', read)
    if loss == 'setup':
        monkeypatch.setattr(post_index.DirectoryChanges, '__init__',
                            lambda self, *_: setattr(self, 'fd', None))
    alias = tmp_path / 'alternate'
    if loss == 'alias':
        os.link(w.attempt.path, alias)
    with post.reader_scope(store=w.svc.store, attempts=w.svc.attempts, delivery_candidates=True):
        assert not human_wake.metadata_context(w.seat, reuse_candidates=True)[1]
        if loss == 'drain':
            monkeypatch.setattr(post_index.DirectoryChanges, 'names', lambda self: None)
        elif loss == 'missing':
            w.attempt.path.parent.rename(w.attempt.path.parent.with_name('moved'))
        if loss == 'alias':
            change_result_in_place(alias)
        elif loss != 'missing':
            change_result_in_place(w.attempt.path)
        assert human_wake.status(w.seat) == 'human wake awaiting service observation'
    assert len(inventories) == 2


@pytest.mark.parametrize('human_delivery', [False], indirect=True)
@pytest.mark.parametrize('late_result', [None, 'delivered'])
def test_generated_crew_send_reads_current_attempts_before_opening(human_delivery, monkeypatch, late_result):
    w = human_delivery
    w.svc.attempts.close(w.attempt, 'withheld')
    deliver = w.svc.deliver
    history = w.svc.attempts.for_message
    candidates, current = [], []

    def selected(seat, messages):
        candidates.extend(message.id for message in messages)
        if late_result is not None:
            w.svc.attempts.close(w.attempt, late_result)
        return deliver(seat, messages)

    def read(identifier):
        assert post._READING.get() is None
        rows = history(identifier)
        current.append(rows[-1].result)
        return rows

    monkeypatch.setattr(w.svc, 'deliver', selected)
    monkeypatch.setattr(w.svc.attempts, 'for_message', read)
    w.svc.deliveries()
    assert candidates == [w.message.id]
    assert current == [late_result or 'withheld']
    if late_result is None:
        assert w.terminal.typed == w.terminal.entered == [post.typed([w.message])]
        assert w.svc.attempts.latest()[w.message.id] == 'delivered'
    else:
        assert w.terminal.typed == w.terminal.entered == []
        assert len(history(w.message.id)) == 1


@pytest.mark.parametrize('late', ['none', 'attempt', 'record', 'box', 'pane', 'watch', 'receipt', 'after-paste'])
def test_a_generated_wake_checks_current_admission_record_and_composer(human_delivery, monkeypatch, late):
    from quarterdeck.door import Door

    w = human_delivery
    w.svc.attempts.close(w.attempt, 'withheld')
    original_deliver = Door.deliver
    observed = []
    final_waits = []
    original_undelivered = post.Attempts.undelivered

    def undelivered(self, store, seat, **kwargs):
        proof = human_wake.load(w.seat)
        if proof is not None and proof.data['phase'] in ('prepared', 'submitting'):
            final_waits.append((proof.data['phase'], kwargs.get('results')))
        return original_undelivered(self, store, seat, **kwargs)

    def deliver(door, text, **kwargs):
        assert kwargs['human_wake'] and kwargs['proof'].data['phase'] == 'prepared'
        if late == 'attempt':
            w.svc.attempts.close(w.attempt, 'delivered')
        elif late == 'record':
            w.record.begin('New synthetic input', 'synthetic', 'high')
        elif late == 'box':
            w.terminal.box = 'Synthetic draft'
        elif late == 'pane':
            w.terminal.current_pane = replace(w.terminal.current_pane, in_mode=True)
        elif late == 'watch':
            post.watch_file(w.svc.runtime, w.seat.name).with_name('watch-generation').write_text('f' * 32)
        elif late == 'receipt':
            w.record.begin(human_wake.LINE, 'synthetic', 'high')
            w.record.end('Done.')
        outcome = original_deliver(door, text, **kwargs)
        observed.append(outcome)
        return outcome

    monkeypatch.setattr(post.Attempts, 'undelivered', undelivered)
    monkeypatch.setattr(Door, 'deliver', deliver)
    if late == 'after-paste':
        paste = w.terminal.paste

        def settle_during_paste(identifier, text):
            paste(identifier, text)
            w.svc.attempts.close(w.attempt, 'delivered')

        monkeypatch.setattr(w.terminal, 'paste', settle_during_paste)
    w.svc.deliveries()
    assert not w.svc.wake_errors
    outcome, = observed
    if late == 'none':
        assert w.terminal.typed == w.terminal.entered == [human_wake.LINE]
        assert outcome.result == 'delivered'
        assert human_wake.load(w.seat).data['phase'] == 'delivered'
        assert sum(phase == 'prepared' for phase, _ in final_waits) >= 3
        assert any(phase == 'submitting' for phase, _ in final_waits)
    elif late == 'after-paste':
        assert w.terminal.typed == [human_wake.LINE] and w.terminal.entered == []
        assert outcome.result == 'blind' and 'waiting message changed after waking paste' in outcome.detail
    else:
        assert w.terminal.typed == w.terminal.entered == []
        assert outcome.result == 'withheld'
        reasons = {'attempt': 'no waiting message', 'record': 'waiting for recorded work', 'box': 'box not empty',
                   'pane': 'launch/pane identity unavailable', 'watch': 'inbox watch rearmed',
                   'receipt': 'receipt-time boundary ambiguous'}
        assert reasons[late] in outcome.detail
    assert final_waits and all(results is None for _, results in final_waits)


# -- the delivery wait log costs the walk nothing: memory during it, one flush after its last seat -------------------

def two_seats(tmp_path, monkeypatch, runtime=None):
    """Two crew seats through the real walk, each with its own message: 'worker' finds its door closed while it is in
    HELD, 'writer' takes its message at once. ORDER records each delivery, each journal step of the flush and each
    line, as they happen."""
    from quarterdeck import delivery_hold, delivery_wait
    runtime = runtime or tmp_path / 'runtime'
    seats = [SimpleNamespace(name=name, session=SimpleNamespace(human=False), is_up=True,
                             ship=SimpleNamespace(runtime=runtime),
                             launched=lambda: SimpleNamespace(at='2031-01-01T00:00:00+00:00'))
             for name in ('worker', 'writer')]
    svc = object.__new__(Service)
    svc.ship = SimpleNamespace(runtime=runtime, forward={})
    svc.runtime, svc.log_path = runtime, runtime / 'log' / 'service.jsonl'
    svc.store, svc.attempts = post.Store(runtime), post.Attempts(runtime)
    svc.withheld = {}
    svc.resolved_seats = lambda: seats
    order, held = [], {'worker'}

    def deliver(subject, messages):
        order.append(('deliver', subject.name))
        for message in messages:
            if subject.name in held:  # as _deliver_current notes a closed door
                delivery_wait.note(svc, subject.name, message, 'activity unknown')
                continue
            attempt = svc.attempts.open(message, subject.name, '%1', 123, subject.launched().at)
            svc.attempts.close(attempt, 'delivered')
            delivery_wait.note_attempt(svc, subject.name, message, 'delivered')

    def log(event, **data):
        if event.startswith('delivery-wait'):
            order.append(('log', event, data.get('seat')))
        Service.log(svc, event, **data)
    svc.deliver, svc.needs_human, svc.log = deliver, lambda subject, **kwargs: None, log
    monkeypatch.setattr(delivery_hold, 'settle_expiry', lambda service, name: None)  # its own step, not this change's
    for name in ('load', 'save', '_discover'):
        real = getattr(delivery_wait, name)

        def step(*args, _real=real, _name=name, **kwargs):
            order.append(('io', _name, args[1] if _name != '_discover' else None))
            return _real(*args, **kwargs)
        monkeypatch.setattr(delivery_wait, name, step)
    return SimpleNamespace(svc=svc, seats=seats, order=order, held=held, runtime=runtime)


def lines_of(w):
    return [(event, seat) for kind, event, seat in (row for row in w.order if row[0] == 'log')]


def after_every_delivery(w):
    """Every journal step and line of this change comes after the walk's last delivery."""
    last = max(index for index, row in enumerate(w.order) if row[0] == 'deliver')
    return all(index > last for index, row in enumerate(w.order) if row[0] in ('io', 'log'))


def test_two_seats_no_journal_or_line_between_deliveries_and_none_for_an_idle_seat(tmp_path, monkeypatch):
    w = two_seats(tmp_path, monkeypatch)
    w.svc.store.new('order', 'operator', 'worker', 'a task behind a closed door')
    w.svc.store.new('order', 'operator', 'writer', 'a task taken at once')
    w.svc.deliveries()
    assert [row[1] for row in w.order if row[0] == 'deliver'] == ['worker', 'writer']
    assert after_every_delivery(w), 'nothing of the log between one seat and the next'
    assert all(row[2] != 'writer' for row in w.order if row[0] in ('io', 'log')), 'the idle seat is never touched'
    assert lines_of(w) == [('delivery-wait', 'worker')]
    w.order.clear()
    w.held.clear()
    w.svc.deliveries()
    assert after_every_delivery(w) and lines_of(w) == [('delivery-wait-end', 'worker')]
    from quarterdeck import delivery_wait
    assert not delivery_wait.path(w.runtime, 'worker').exists(), 'its last entry closed'
    w.order.clear()
    w.svc.deliveries()
    assert [row for row in w.order if row[0] in ('io', 'log')] == [], 'nothing open, nothing deferred: no I/O at all'


def test_a_drain_between_seats_adds_to_the_pass_and_never_flushes_inside_the_walk(tmp_path, monkeypatch):
    w = two_seats(tmp_path, monkeypatch)
    w.svc.store.new('order', 'operator', 'worker', 'a task that waits, then is taken in the drain')
    w.svc.store.new('order', 'operator', 'writer', 'a task taken at once')
    drained = []

    def checkpoint(self, duty):  # the walk's mail checkpoint, draining the first seat again between seats
        if not drained:
            drained.append(True)
            w.held.clear()
            self.deliveries(only=w.seats[0])
    monkeypatch.setattr(Service, 'mail_checkpoint', checkpoint)
    w.svc.deliveries()
    assert [row[1] for row in w.order if row[0] == 'deliver'] == ['worker', 'worker', 'writer']
    assert after_every_delivery(w), 'the drain inside the walk flushed nothing'
    assert lines_of(w) == [('delivery-wait', 'worker'), ('delivery-wait-end', 'worker')], 'first wait, then its end'


def test_a_drain_on_its_own_flushes_after_its_seat(tmp_path, monkeypatch):
    w = two_seats(tmp_path, monkeypatch)
    w.svc.store.new('order', 'operator', 'worker', 'a task behind a closed door')
    w.svc.deliveries(only=w.seats[0])
    assert [row[1] for row in w.order if row[0] == 'deliver'] == ['worker']
    assert after_every_delivery(w) and lines_of(w) == [('delivery-wait', 'worker')]


def test_a_restart_reads_only_the_journal_with_open_entries_and_closes_it(tmp_path, monkeypatch):
    first = two_seats(tmp_path, monkeypatch)
    first.svc.store.new('order', 'operator', 'worker', 'a task across a restart')
    first.svc.deliveries()
    restarted = two_seats(tmp_path, monkeypatch, runtime=first.runtime)
    restarted.svc.deliveries()
    steps = [row for row in restarted.order if row[0] == 'io']
    assert steps[0] == ('io', '_discover', None) and ('io', 'load', 'writer') not in steps
    assert lines_of(restarted) == [], 'no first line repeated'
    restarted.order.clear()
    restarted.held.clear()
    restarted.svc.deliveries()
    assert lines_of(restarted) == [('delivery-wait-end', 'worker')] and after_every_delivery(restarted)
    restarted.order.clear()
    restarted.svc.deliveries()
    assert [row for row in restarted.order if row[0] in ('io', 'log')] == []


def test_a_failing_journal_or_set_aside_record_never_changes_the_walk_s_deliveries(tmp_path, monkeypatch):
    from quarterdeck import delivery_wait
    w = two_seats(tmp_path, monkeypatch)
    w.svc.store.new('order', 'operator', 'worker', 'a task behind a closed door')
    taken = w.svc.store.new('order', 'operator', 'writer', 'a task taken at once')

    def broken(*args, **kwargs):
        raise OSError('synthetic journal failure')
    monkeypatch.setattr(delivery_wait, 'save', broken)

    class Broken(delivery_wait.Aside):
        def update(self, *args, **kwargs):
            raise RuntimeError('synthetic record failure')
    monkeypatch.setattr(delivery_wait, 'observe', lambda service, seat: Broken())
    w.svc.deliveries()
    assert [row[1] for row in w.order if row[0] == 'deliver'] == ['worker', 'writer']
    assert w.svc.attempts.latest()[taken.id] == 'delivered', 'the delivery as before'
    assert lines_of(w) == [('delivery-wait-error', 'worker')]


# -- a closing report ends a logged wait: from the walk's own complete reading, even at the first flush ----------------

def own_handoff(w, body='Synthetic notes for the next conversation', seat='worker'):
    """A seat's own handoff, filed as qd post order --handoff files it: set aside for the successor, never attempted."""
    from dataclasses import replace as replaced
    handoff = replaced(w.svc.store.prepare('order', seat, seat, body), speed=post.HANDOFF_SPEED)
    w.svc.store.write(handoff)
    assert post.marked_handoff(w.runtime, handoff)
    return handoff


def closes(w, message, sender='worker', kind='report'):
    return w.svc.store.new(kind, sender, 'ship', 'Synthetic closing words', re=message.id)


def seeded(runtime, **entries):
    """A journal written before any service of this run exists: ENTRIES {name: (message, first reason)}."""
    from quarterdeck import delivery_wait
    delivery_wait.save(runtime, 'worker', {message.id: [word, getattr(message.at, 'isoformat', lambda: message.at)()]
                                           for message, word in entries.values()})


def ends_of(w):
    rows = [json.loads(line) for line in w.svc.log_path.read_text().splitlines()] if w.svc.log_path.exists() else []
    return [(row['event'], row.get('reason') or row.get('outcome')) for row in rows if row['event'].startswith('delivery-wait')]


def journal(w):
    from quarterdeck import delivery_wait
    return set(delivery_wait.load(w.runtime, 'worker'))


def test_a_seeded_journal_ends_only_its_closed_entries_once_at_the_first_pass_after_a_restart(tmp_path, monkeypatch):
    first = two_seats(tmp_path, monkeypatch)  # only to file the post: no pass of this service runs
    closed, other, still = own_handoff(first, 'one'), own_handoff(first, 'two'), own_handoff(first, 'three')
    closes(first, closed)
    closes(first, other)
    seeded(first.runtime, a=(closed, 'successor handoff'), b=(other, 'activity unknown'), c=(still, 'successor handoff'))
    fresh = two_seats(tmp_path, monkeypatch, runtime=first.runtime)
    fresh.svc.store.new('order', 'operator', 'writer', 'a task taken at once')
    fresh.svc.deliveries()
    assert ends_of(fresh) == [('delivery-wait-end', 'closed by its report')] * 2, 'whatever the first reason'
    assert journal(fresh) == {still.id}, 'the open handoff is left alone'
    assert after_every_delivery(fresh)
    fresh.order.clear()
    fresh.svc.deliveries()
    assert [row for row in fresh.order if row[0] in ('io', 'log')] == [], 'settled once: the next pass touches nothing'
    again = two_seats(tmp_path, monkeypatch, runtime=first.runtime)
    again.svc.deliveries()
    assert lines_of(again) == [] and journal(again) == {still.id}, 'no reappearance after another restart'


def test_a_journal_of_closed_entries_alone_settles_on_an_otherwise_quiet_first_pass(tmp_path, monkeypatch):
    first = two_seats(tmp_path, monkeypatch)
    closed = own_handoff(first)
    closes(first, closed)
    seeded(first.runtime, a=(closed, 'successor handoff'))
    fresh = two_seats(tmp_path, monkeypatch, runtime=first.runtime)
    fresh.svc.deliveries()
    assert [row for row in fresh.order if row[0] == 'deliver'] == [], 'nothing else to do in the pass'
    assert lines_of(fresh) == [('delivery-wait-end', 'worker')]
    assert ends_of(fresh) == [('delivery-wait-end', 'closed by its report')]
    from quarterdeck import delivery_wait
    assert not delivery_wait.path(fresh.runtime, 'worker').exists(), 'its last entry closed'
    for world_ in (fresh, two_seats(tmp_path, monkeypatch, runtime=first.runtime)):
        world_.order.clear()
        world_.svc.deliveries()
        assert lines_of(world_) == []


def test_an_order_already_closed_is_never_journaled_and_one_closed_while_running_ends(tmp_path, monkeypatch):
    w = two_seats(tmp_path, monkeypatch)
    old = own_handoff(w, 'closed before any pass')
    closes(w, old)
    new = own_handoff(w, 'open at the first pass')
    w.svc.store.new('order', 'operator', 'writer', 'a task taken at once')
    w.svc.deliveries()
    assert ends_of(w) == [('delivery-wait', 'successor handoff')] and journal(w) == {new.id}, 'only the open one waits'
    closes(w, new)
    w.order.clear()
    w.svc.deliveries()
    assert ends_of(w)[-1:] == [('delivery-wait-end', 'closed by its report')]
    from quarterdeck import delivery_wait
    assert not delivery_wait.path(w.runtime, 'worker').exists()


@pytest.mark.parametrize('reply', ['another seat', 'acknowledgment', 'answer'])
def test_only_the_addressee_s_report_closes_a_logged_wait(tmp_path, monkeypatch, reply):
    w = two_seats(tmp_path, monkeypatch)
    handoff = own_handoff(w)
    w.svc.deliveries()
    assert journal(w) == {handoff.id}
    if reply == 'another seat':
        closes(w, handoff, sender='writer')
    else:
        closes(w, handoff, kind='ack' if reply == 'acknowledgment' else 'answer')
    for _ in range(2):
        w.svc.deliveries()
    assert ends_of(w) == [('delivery-wait', 'successor handoff')] and journal(w) == {handoff.id}, 'still open'


def test_an_incomplete_reading_proves_no_closure_and_a_later_complete_one_does(tmp_path, monkeypatch):
    first = two_seats(tmp_path, monkeypatch)
    closed = own_handoff(first)
    closes(first, closed)
    seeded(first.runtime, a=(closed, 'successor handoff'))
    fresh = two_seats(tmp_path, monkeypatch, runtime=first.runtime)
    real = post.Store.reply_inventory_complete
    with monkeypatch.context() as patch:
        patch.setattr(post.Store, 'reply_inventory_complete', lambda self: False)
        fresh.svc.deliveries()
    assert ends_of(fresh) == [] and journal(fresh) == {closed.id}, 'no end from an incomplete reading'
    assert post.Store.reply_inventory_complete is real
    fresh.svc.deliveries()
    assert ends_of(fresh) == [('delivery-wait-end', 'closed by its report')] and journal(fresh) == set()


def test_closure_spends_no_place_of_the_walk_s_bounds_and_leaves_an_unrelated_wait_open(tmp_path, monkeypatch):
    from quarterdeck import delivery_wait
    monkeypatch.setattr(delivery_wait, 'BOUND', 2)
    first = two_seats(tmp_path, monkeypatch)
    history = [own_handoff(first, f'an older handoff {n}') for n in range(5)]  # more closed history than places
    for handoff in history:
        closes(first, handoff)
    unrelated = first.svc.store.new('order', 'operator', 'worker', 'a task behind a closed door')
    seeded(first.runtime, a=(history[0], 'successor handoff'), b=(unrelated, 'activity unknown'))
    fresh = two_seats(tmp_path, monkeypatch, runtime=first.runtime)
    new = own_handoff(fresh, 'a new open handoff')
    fresh.svc.deliveries()
    assert ends_of(fresh) == [('delivery-wait', 'successor handoff'), ('delivery-wait-end', 'closed by its report')]
    assert journal(fresh) == {unrelated.id, new.id}, 'the unrelated wait stays, the new one has its place'
    assert all(row['event'] != 'delivery-wait-bound' for row in map(json.loads, fresh.svc.log_path.read_text().splitlines()))


def test_a_drain_that_sees_the_report_logs_the_wait_then_its_end_after_the_walk(tmp_path, monkeypatch):
    w = two_seats(tmp_path, monkeypatch)
    handoff = own_handoff(w)
    w.svc.store.new('order', 'operator', 'writer', 'a task taken at once')
    drained = []

    def checkpoint(self, duty):  # between the seats the seat reports on its handoff, and a drain revisits it
        if not drained:
            drained.append(True)
            closes(w, handoff)
            self.deliveries(only=w.seats[0])
    monkeypatch.setattr(Service, 'mail_checkpoint', checkpoint)
    w.svc.deliveries()
    assert after_every_delivery(w), 'nothing between the seats, the drain included'
    assert ends_of(w) == [('delivery-wait', 'successor handoff'), ('delivery-wait-end', 'closed by its report')]
    from quarterdeck import delivery_wait
    assert not delivery_wait.path(w.runtime, 'worker').exists(), 'a wait and its end in one pass: no entry'


def test_a_launch_result_still_ends_an_open_entry_and_a_closed_one_ends_once(tmp_path, monkeypatch):
    w = two_seats(tmp_path, monkeypatch)
    opened = w.svc.store.new('order', 'operator', 'worker', 'a task carried by a launch')
    handoff = own_handoff(w)
    w.svc.deliveries()
    assert journal(w) == {opened.id, handoff.id}
    closes(w, handoff)
    for message in (opened, handoff):  # a launch carried both, as an index line or a fresh start's carriage
        attempt = w.svc.attempts.open(message, 'worker', '%1', 123, '2031-01-01T00:00:00+00:00')
        w.svc.attempts.close(attempt, 'launch')
    w.order.clear()
    w.svc.deliveries()
    assert sorted(ends_of(w)[2:]) == [('delivery-wait-end', 'closed by its report'),
                                       ('delivery-wait-end', 'in a launch opening')], 'one end each'
    assert journal(w) == set()


def test_the_closure_changes_no_delivery_and_reads_the_post_no_more(tmp_path, monkeypatch):
    """The same walk with the log's scope and without it: the same deliveries, attempts and store reads."""
    from quarterdeck import delivery_wait
    outcomes = []
    for logged in (True, False):
        w = two_seats(tmp_path / str(logged), monkeypatch)
        closed, still = own_handoff(w, 'closed'), own_handoff(w, 'open')
        closes(w, closed)
        held = w.svc.store.new('order', 'operator', 'worker', 'a task behind a closed door')
        taken = w.svc.store.new('order', 'operator', 'writer', 'a task taken at once')
        reads = []
        with monkeypatch.context() as patch:
            for name in ('_load_current', '_refresh_messages'):
                real = getattr(post.Store, name)
                patch.setattr(post.Store, name, lambda self, *a, _real=real, _name=name, **k: (
                    reads.append(_name), _real(self, *a, **k))[1])
            if not logged:
                patch.setattr(delivery_wait, 'observe', lambda service, seat: None)  # no scope: the read as before
            listed = []
            real_undelivered = post.Attempts.undelivered
            patch.setattr(post.Attempts, 'undelivered', lambda self, *a, **k: (
                lambda found: (listed.append([m.id for m in found]), found)[1])(real_undelivered(self, *a, **k)))
            w.svc.deliveries()
        delivered = sorted(row[1] for row in w.order if row[0] == 'deliver')
        latest = w.svc.attempts.latest()
        outcomes.append((len(listed), [len(ids) for ids in listed], delivered, reads,
                         latest.get(taken.id), latest.get(held.id), latest.get(still.id), latest.get(closed.id)))
    assert outcomes[0] == outcomes[1]


def test_the_host_has_no_inotify_instance_to_give_for_this_file(tmp_path):
    """The shim and the stand-in this file runs under (watch_standin.host_proof)."""
    host_proof(tmp_path)
