"""A private, synthetic service with an independently stoppable real status reader."""

from dataclasses import replace
import json
import os
import select
import signal
import time
from types import SimpleNamespace

import pytest

from quarterdeck import lifecycle, post, post_reads, presentation, service, servicectl, ship, status_snapshot, status_worker


@pytest.fixture
def owner(tmp_path, tmux, monkeypatch, request):
    declaration = '[ship]\ncode="checkout"\nname="synthetic"\n'
    if getattr(request, 'param', None):
        declaration += '[pools.fake]\nprovider="synthetic"\n[sessions.crew]\ntitle="Crew"\n'
        for name in request.param:
            declaration += (f'[seats.{name}]\nsession="crew"\nrole="worker"\nharness="fake"\n'
                            'pool="fake"\nmodel="fake-1"\n')
    (tmp_path / 'ship.toml').write_text(declaration)
    current = ship.load(tmp_path)
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.setenv('QD_SHIP', str(tmp_path))
    tmux.new_session('Synthetic')
    svc = service.Service(current, tmux)
    lock = servicectl.acquire_lock(current.runtime)
    reader = svc.status_reader = status_worker.Reader()
    try:
        svc.first_beat()
        svc.heartbeat()
        assert status_snapshot.request(current)
        yield svc
    finally:
        child = reader.process
        assert reader.close()
        if child is not None:
            assert child.returncode is not None
        lock.close()
        svc.ledger.close()


def finish(svc):
    reader = svc.status_reader
    assert reader.job is not None
    assert select.select([reader.process.stdout], [], [], 45)[0], 'reader did not answer'
    svc.heartbeat()
    svc.status_due()
    assert reader.job is None, 'the completion was not consumed'


def start(svc):
    svc.status_checked = None
    svc.status_refresh = 0
    svc.status_due()
    assert svc.status_reader.job is not None


def test_reader_only_prepares_one_generation_and_the_service_owns_publication(owner):
    svc = owner
    start(svc)
    reader = svc.status_reader
    child = reader.process
    path = status_snapshot.path(svc.runtime)
    assert select.select([child.stdout], [], [], 45)[0]
    assert not path.exists() and not (svc.runtime / presentation.NAME).exists()
    finish(svc)
    assert reader.process is child
    line = json.loads((svc.runtime / presentation.NAME).read_text())
    whole = json.loads(path.read_text())
    assert whole['pid'] == line['pid'] == os.getpid() != child.pid
    assert whole['wall'] == line['wall'] and whole['monotonic'] == line['monotonic']
    assert svc.status_inputs is not None and svc.status_refresh > 0
    assert not svc.status_whole_stale
    start(svc)
    assert reader.process is child and not path.exists()
    finish(svc)
    assert json.loads(path.read_text())['wall'] > whole['wall']


def discarded(svc):
    """Totals over the summary's discarded (failed) status_work rows: answers charged, superseded and late."""
    rows = [row for modes in svc.timings().status_work.values() for outcomes in modes.values()
            for outcome, row in outcomes.items() if outcome == 'failed']
    return dict(charged=sum(row.get('work_states', {}).get('charged', 0) for row in rows),
                superseded=sum(row.get('superseded', 0) for row in rows), late=sum(row.get('late', 0) for row in rows))


def test_finished_but_unpublished_reading_cannot_outlive_a_loss_or_return(owner, tmp_path):
    svc = owner
    source = tmp_path / 'synthetic-record'
    source.write_text('generated')
    with svc.ledger.record_pass() as book:
        book.mark_accounted(source, 'synthetic checkpoint')
    line = svc.runtime / presentation.NAME
    whole = status_snapshot.path(svc.runtime)
    for index, lost in enumerate((True, False)):
        start(svc)
        reader = svc.status_reader
        job = reader.job
        assert select.select([reader.process.stdout], [], [], 45)[0], 'old reading ready for the publisher'
        if lost:
            source.unlink()
        else:
            source.write_text('returned')
        with svc.ledger.record_pass() as book:
            if lost:
                assert book.note_absence(source, 'worker', 'fake')[1]
            else:
                book.mark_record(source, 'worker', 'fake', None, commit=False)
            assert not reader.job.obsolete
        assert reader.job is job and job.obsolete and job.superseded and not job.late
        assert discarded(svc) == dict(charged=index, superseded=index, late=0)
        finish(svc)
        assert not line.exists() and not whole.exists()
        # The discarded answer: superseded by the source change, not late, its work charged exactly once.
        assert discarded(svc) == dict(charged=index + 1, superseded=index + 1, late=0)
        svc.status_due()
        finish(svc)
        assert discarded(svc) == dict(charged=index + 1, superseded=index + 1, late=0)
        publication = json.loads(line.read_text())
        reading = json.loads(whole.read_text())['reading']
        assert publication['line'].count('record source newly gone') == int(lost)
        assert 'native records' not in publication['line']
        assert reading['facts']['source_loss'] is lost
        assert reading['native_records']['newly_gone'] == int(lost)
        public = json.loads(status_snapshot.path(svc.runtime, status_snapshot.PUBLIC).read_text())
        assert set(public['reading']) == status_snapshot.PUBLIC_TOP


def test_late_result_cannot_overwrite_newer_evidence_and_a_retry_uses_new_inputs(owner):
    svc = owner
    start(svc)
    reader = svc.status_reader
    path = svc.runtime / presentation.NAME
    path.write_text('newer publication')
    (svc.runtime / 'seat-holds.json').write_text('{"crew":{"pending":"synthetic hold"}}')
    finish(svc)
    assert path.read_text() == 'newer publication'
    assert not status_snapshot.path(svc.runtime).exists()
    assert svc.status_inputs is None and reader.reuse is None
    svc.status_due()
    finish(svc)
    assert reader.generation == reader.reuse == 2
    assert 'synthetic hold' in status_snapshot.path(svc.runtime).read_text()


def test_stopped_reader_never_blocks_intake_or_queues_jobs_and_is_reaped_before_retry(owner):
    svc = owner
    start(svc)
    finish(svc)
    reader = svc.status_reader
    child = reader.process
    os.kill(child.pid, signal.SIGSTOP)
    assert os.waitid(os.P_PID, child.pid, os.WSTOPPED).si_code == os.CLD_STOPPED
    start(svc)
    current = reader.job
    message = svc.store.prepare('report', 'operator', 'ship', 'Synthetic post')
    post.write_drop(svc.runtime, message)
    for _ in range(32):
        svc.drain_drops()
        svc.next_status = 0
        svc.status_due()
        if svc.drop_filer.steps is None:
            break
    assert svc.store.get(message.id) == message
    assert current.traffic and not current.obsolete
    (svc.runtime / 'seat-holds.json').write_text('{"crew":{"pending":"new alarm"}}')
    svc.next_status = 0
    svc.status_due()
    assert reader.job is current and current.obsolete and reader.generation == 2
    current.started = time.monotonic() - status_worker.LIMIT
    svc.status_due()
    assert reader.job is current and current.late and reader.process is child and child.returncode is None
    current.started = time.monotonic() - status_worker.HANG
    svc.status_due()
    assert reader.process is None and reader.job is None and child.returncode == -signal.SIGKILL
    with pytest.raises(ProcessLookupError):
        os.killpg(child.pid, 0)
    start(svc)
    finish(svc)
    assert reader.reuse == reader.generation == 3
    assert status_snapshot.path(svc.runtime).is_file()


def kept_notes(svc):
    rows = [json.loads(text) for text in svc.log_path.read_text().splitlines()] if svc.log_path.exists() else []
    return [row for row in rows if row.get('step') == 'publish_status' and row.get('reader') == 'kept']


def test_a_cold_first_reading_that_answers_late_is_dropped_and_the_same_reader_publishes_next(owner):
    svc = owner
    start(svc)
    reader = svc.status_reader
    child, job = reader.process, reader.job
    assert select.select([child.stdout], [], [], 45)[0], 'reader did not answer'
    # The answer is ready, but older than a publication may be: it is read and dropped, never published.
    job.started = time.monotonic() - status_worker.LIMIT - 1
    svc.heartbeat()
    svc.status_due()
    assert reader.job is None and job.late and job.obsolete
    assert reader.process is child and child.poll() is None
    assert not (svc.runtime / presentation.NAME).exists() and not status_snapshot.path(svc.runtime).exists()
    assert svc.status_inputs is None and reader.reuse is None and svc.status_refresh == 0
    assert len(kept_notes(svc)) == 1
    svc.status_due()  # a fresh reading at once, from the same warm child
    assert reader.job is not None and reader.generation == 2 and reader.process is child
    finish(svc)
    assert reader.process is child and reader.reuse == 2 and svc.status_inputs is not None
    assert status_snapshot.path(svc.runtime).is_file() and (svc.runtime / presentation.NAME).is_file()
    assert len(kept_notes(svc)) == 1


def test_a_missed_deadline_keeps_even_a_warm_reader_coalesces_and_its_next_reading_publishes(owner):
    svc = owner
    start(svc)
    finish(svc)
    reader = svc.status_reader
    child = reader.process
    line = svc.runtime / presentation.NAME
    whole = status_snapshot.path(svc.runtime)
    first = json.loads(whole.read_text())
    os.kill(child.pid, signal.SIGSTOP)
    assert os.waitid(os.P_PID, child.pid, os.WSTOPPED).si_code == os.CLD_STOPPED
    start(svc)  # periodic: the healthy line stays while the reading runs
    job = reader.job
    assert job.generation == 2 and line.exists() and not whole.exists()
    job.started = time.monotonic() - status_worker.LIMIT
    svc.next_status = 0
    svc.status_due()
    # Late: never to be published, the old line withdrawn as a closed reader's was, the child kept.
    assert reader.job is job and job.late and job.obsolete
    assert reader.process is child and child.poll() is None
    assert not line.exists() and not whole.exists() and len(kept_notes(svc)) == 1
    for _ in range(3):  # one job at a time: no second job, child or note while it runs
        svc.next_status = 0
        svc.status_due()
        assert reader.job is job and reader.generation == 2 and reader.process is child
    assert len(kept_notes(svc)) == 1
    os.kill(child.pid, signal.SIGCONT)
    finish(svc)
    assert reader.process is child and child.poll() is None
    assert not line.exists() and not whole.exists()
    assert svc.status_checked is None and svc.status_refresh == 0 and reader.reuse == 1
    svc.status_due()
    assert reader.generation == 3 and reader.process is child
    finish(svc)
    assert reader.process is child and reader.reuse == 3
    assert json.loads(whole.read_text())['wall'] > first['wall'] and line.exists()


def test_close_reaps_even_an_uncollected_job(owner):
    svc = owner
    start(svc)
    reader = svc.status_reader
    child = reader.process
    assert reader.close() and reader.close()
    assert child.returncode is not None and reader.job is None and reader.channel is None
    assert not status_snapshot.path(svc.runtime).exists()


@pytest.mark.parametrize('owner', [('crew',)], indirect=True)
def test_traffic_after_every_reading_still_publishes_alarms_and_whole_demand(owner, monkeypatch):
    svc = owner
    reader = svc.status_reader
    line = svc.runtime / presentation.NAME
    whole = status_snapshot.path(svc.runtime)
    public = status_snapshot.path(svc.runtime, status_snapshot.PUBLIC)
    svc.store.new('report', 'operator', 'ship', 'seed store')
    start(svc)

    def change_before_commit():
        # The child has finished its view. Nothing written here can be part of that view.
        assert select.select([reader.process.stdout], [], [], 45)[0]
        message = svc.store.new('order', 'operator', 'crew', 'after collection')
        finish(svc)
        return message

    first = change_before_commit()
    original = json.loads(whole.read_text())
    assert json.loads(public.read_text())['wall'] == original['wall']
    assert original['reading']['open_orders'] == []
    assert 'post alerts updating' in json.loads(line.read_text())['line']
    assert reader.pending_post and reader.reuse == 1
    svc.next_status = 0
    svc.status_due()
    assert line.exists() and svc.status_request[0] == 'post'
    assert select.select([reader.process.stdout], [], [], 45)[0]
    svc.attempts.close(svc.attempts.open(first, 'crew', None, None, None), 'blind')
    finish(svc)
    assert reader.pending_post and reader.reuse == 2
    svc.next_status = 0
    svc.status_due()
    assert line.exists()
    assert select.select([reader.process.stdout], [], [], 45)[0]
    receipt = post_reads.receipts_path(svc.runtime, 'crew')
    receipt.parent.mkdir(parents=True, exist_ok=True)
    post_reads.record(svc.runtime, 'crew', [first.id])
    assert post_reads.take(svc.runtime, 'crew', lambda: [first.id]) == 1
    finish(svc)
    assert reader.pending_post and reader.reuse == 3
    assert 'blind' in line.read_text() and 'post alerts updating' in presentation.published_line(svc.ship.folder)
    assert 'post alerts updating' in presentation._peer_publication(svc.ship, (os.getpid(), 0))
    # A hard alarm still fences a stale answer. Demand and all earlier traffic survive this discard.
    svc.next_status = 0
    svc.status_due()
    (svc.runtime / 'seat-holds.json').write_text('{"crew":{"pending":"synthetic hold"}}')
    assert status_snapshot.request(svc.ship)
    change_before_commit()
    assert not line.exists() and reader.reuse == 3
    svc.status_due()
    assert not reader.job.line_only and not whole.exists()
    later = change_before_commit()
    current = json.loads(whole.read_text())
    projection = json.loads(public.read_text())
    assert projection['wall'] == current['wall'] and projection['reading']['open_orders'] == 2
    assert current['wall'] > original['wall'] and current['wall'] == json.loads(line.read_text())['wall']
    assert 'synthetic hold' in whole.read_text() and 'synthetic hold' in line.read_text()
    assert current['reading']['facts']['blind'] == 1
    ids = {order['id'] for order in current['reading']['open_orders']}
    assert first.id in ids and later.id not in ids
    assert reader.pending_post and reader.reuse == 5
    # The warning never extends the lifetime of the known alerts or either whole projection.
    with monkeypatch.context() as clock:
        age = max(4 * svc.ship.status_refresh * 10**9, status_snapshot.PUBLIC_MAX_AGE_NS)
        future = SimpleNamespace(time_ns=lambda: time.time_ns() + age, monotonic_ns=lambda: time.monotonic_ns() + age)
        clock.setattr(presentation, 'time', future)
        clock.setattr(status_snapshot, 'time', future)
        assert presentation.published_line(svc.ship.folder) is None
        assert presentation._peer_publication(svc.ship, (os.getpid(), 0)) is None
        assert status_snapshot._clock_refusal(current, status_snapshot.MAX_AGE_NS) == 'aged'
        assert status_snapshot._clock_refusal(projection, status_snapshot.PUBLIC_MAX_AGE_NS) == 'aged'
    svc.next_status = 0
    svc.status_due()
    finish(svc)
    assert not reader.pending_post and 'post alerts updating' not in line.read_text()


@pytest.mark.parametrize('owner', [('east', 'west')], indirect=True)
def test_long_open_batch_releases_claim_and_yields_even_when_first_item_is_held(owner, monkeypatch):
    svc = owner
    svc.delivery_ready = True
    svc.needs_human = lambda seat, **kwargs: None
    monkeypatch.setattr(service, 'Door', lambda seat: SimpleNamespace(reading=lambda: SimpleNamespace(open=True)))
    monkeypatch.setattr(type(svc.seat('east')), 'is_up', property(lambda self: True))
    sent = []

    def submit(seat, message, resend, head):
        with pytest.raises(lifecycle.Busy), lifecycle.claim(svc.runtime, seat.name):
            pytest.fail('door outside lifecycle claim')
        other = 'west' if seat.name == 'east' else 'east'
        with lifecycle.claim(svc.runtime, other):  # no other recipient's claim survives
            sent.append(message.body)
        if message.body != 'held':
            svc.attempts.close(svc.attempts.open(message, seat.name, None, None, None), 'delivered')
        return 'synthetic'

    svc._deliver_current = submit
    with post.service_pass(filed=(svc.runtime, svc.filed_recipients)):
        for label in ('held', 'second', 'settled', 'last'):
            svc.store.new('order', 'operator', 'east', label)
        west = svc.store.new('order', 'operator', 'west', 'other')
        svc.drain_deliveries()
        assert sent == ['held'] and list(svc.filed_recipients) == ['west', 'east']
        svc.drain_deliveries()
        assert sent == ['held', west.body]
        settled = next(message for message in svc.store.all() if message.body == 'settled')
        svc.attempts.close(svc.attempts.open(settled, 'east', None, None, None), 'delivered')
        for _ in range(3):
            if not svc.filed_recipients:
                break
            svc.drain_deliveries()
        assert sent == ['held', 'other', 'second', 'last']
        assert not svc.filed_recipients and not svc.batch_tried


def test_post_directory_replacement_fences_an_in_flight_reading(owner):
    svc = owner
    svc.store.new('report', 'operator', 'ship', 'seed')
    start(svc)
    assert select.select([svc.status_reader.process.stdout], [], [], 45)[0]
    folder = svc.runtime / 'post/store'
    folder.rename(folder.with_name('previous'))
    folder.mkdir()
    finish(svc)
    assert svc.status_inputs is None and not status_snapshot.path(svc.runtime).exists()


@pytest.mark.parametrize('owner', [('busy', 'east', 'west')], indirect=True)
def test_thirty_drops_make_fair_bounded_progress_while_reader_is_stopped(owner):
    svc = owner
    start(svc)
    finish(svc)
    reader = svc.status_reader
    os.kill(reader.process.pid, signal.SIGSTOP)
    assert os.waitid(os.P_PID, reader.process.pid, os.WSTOPPED).si_code == os.CLD_STOPPED
    start(svc)
    job = reader.job
    svc.drop_filer = post.FilingSlice(operations=3)
    svc.delivery_ready = True
    svc.drain_accounting = svc.drain_requests = lambda: None
    svc.resolved_seats = lambda: pytest.fail('unexpected full walk')
    svc.needs_human = lambda seat, **kwargs: None
    svc.seat = lambda name: SimpleNamespace(name=name, spec=svc.ship.seat(name), ship=svc.ship, is_up=True,
                                            session=SimpleNamespace(human=False), launched=lambda: None)
    addresses = list(svc.ship.seats)
    messages = []
    for number in range(30):
        message = svc.store.prepare('order', 'operator', addresses[number % 3], str(number))
        message = replace(message, id=f'ord-20260101-0000-operator-{number:06x}')
        messages.append(message)
        post.write_drop(svc.runtime, message)
    turns, delivered = [], []

    def deliver(seat, batch):
        turns.append(seat.name)
        if seat.name == 'busy':
            return
        for item in batch:
            svc.attempts.close(svc.attempts.open(item, seat.name, None, None, None), 'delivered')
            delivered.append(item.id)

    svc.deliver = deliver
    with post.service_pass(filed=(svc.runtime, svc.filed_recipients)):
        for _ in range(150):
            previous, count = len(turns), len(svc.store.all())
            svc._drain_between_duties()
            assert len(svc.store.all()) - count <= 3 and len(turns) - previous <= 1
            svc.next_status = 0
            svc.status_due()
            assert reader.job is job and reader.generation == 2
            if svc.drop_filer.steps is None and not svc.filed_recipients:
                break
    assert svc.drop_filer.steps is None and not svc.filed_recipients
    assert len(svc.store.all()) == 30 and turns[:3] == addresses
    assert len(delivered) == 20
    for name in ('east', 'west'):
        expected = [item.id for item in messages if item.to == name]
        assert [item for item in delivered if item in expected] == expected
    assert job.traffic and not job.obsolete
    os.kill(reader.process.pid, signal.SIGCONT)
    finish(svc)
    assert reader.pending_post and reader.reuse == 2


def test_whole_demand_during_line_collection_survives_and_rejects_the_line(owner):
    svc = owner
    svc.ship = replace(svc.ship, tended_by='synthetic-tender')
    status_snapshot.path(svc.runtime, status_snapshot.DEMAND).unlink()
    start(svc)
    assert svc.status_reader.job.line_only
    svc.store.new('order', 'operator', 'ship', 'during line')
    assert status_snapshot.request(svc.ship)
    finish(svc)
    assert svc.status_inputs is None and not (svc.runtime / presentation.NAME).exists()
    svc.status_due()
    assert not svc.status_reader.job.line_only
    svc.store.new('order', 'operator', 'ship', 'during whole')
    finish(svc)
    assert status_snapshot.path(svc.runtime).is_file() and svc.status_reader.pending_post


def test_unpublished_alarm_displaces_previous_healthy_line_while_reader_is_busy(owner):
    svc = owner
    start(svc)
    finish(svc)
    path = svc.runtime / presentation.NAME
    assert path.exists()
    child = svc.status_reader.process
    os.kill(child.pid, signal.SIGSTOP)
    assert os.waitid(os.P_PID, child.pid, os.WSTOPPED).si_code == os.CLD_STOPPED
    svc.next_status = svc.status_refresh = 0
    svc.status_due()
    assert path.exists()
    (svc.runtime / 'seat-holds.json').write_text('{"crew":{"pending":"synthetic hold"}}')
    svc.next_status = 0
    svc.status_due()
    assert not path.exists() and svc.status_reader.job.obsolete
    os.kill(child.pid, signal.SIGCONT)
    finish(svc)
    assert not path.exists()
    svc.status_due()
    finish(svc)
    assert 'synthetic hold' in path.read_text()


def test_stopping_reader_ends_a_blocked_descendant_too(owner, monkeypatch):
    import sys

    # Only this generated child and its parent have the writer. EOF proves both released it.
    code = ("import signal,subprocess,sys; "
            "subprocess.Popen([sys.executable,'-I','-c','import signal; print(1,flush=True); signal.pause()']); "
            "signal.pause()")
    monkeypatch.setattr(status_worker, 'COMMAND', (sys.executable, '-I', '-c', code))
    start(owner)
    reader = owner.status_reader
    with os.fdopen(os.dup(reader.process.stdout.fileno()), 'rb', buffering=0) as output:
        assert select.select([output], [], [], 30)[0]
        assert output.read(2) == b'1\n'
        assert reader.close()
        assert select.select([output], [], [], 30)[0] and output.read(1) == b''


@pytest.mark.parametrize('owner', [('synthetic-alpha', 'synthetic-bravo')], indirect=True)
def test_a_reader_job_returns_its_counted_work_and_the_service_charges_it_once(owner):
    """The real reader child counts its job (status_work) and returns it in the packet; the service charges it to
    the request's own bucket. Counts and categories only."""
    from quarterdeck import status_work
    svc = owner
    start(svc)
    finish(svc)
    row = svc.timings().status_work['first_collection']['full']['ok']
    assert row['work_states'] == {'charged': 1} and 'work_partial' not in row
    counted = row['work']
    assert set(counted) == set(status_work.FIELDS)
    assert (counted['prepares'], counted['collections'], counted['whole_readings']) == (1, 1, 1)
    assert counted['seats_selected'] == 2 and counted['seats_readable'] <= 2
    assert counted['post_refreshes'] == counted['door_seats'] == 0
    assert counted['record_requests'] == counted['memo_hits'] + counted['loads_kept'] + counted['loads_unkept']


def test_a_reader_that_dies_mid_job_is_charged_as_absent_work_never_as_zero(owner):
    svc = owner
    start(svc)
    os.killpg(svc.status_reader.process.pid, signal.SIGKILL)
    finish(svc)
    row = svc.timings().status_work['first_collection']['full']['failed']
    assert row['work_states'] == {'absent': 1} and 'work' not in row


def dropped(svc):
    """The one dropped request's row in the summary's status_work section, wherever its trigger and mode put it."""
    rows = [row for modes in svc.timings().status_work.values() for outcomes in modes.values()
            for outcome, row in outcomes.items() if outcome == 'failed']
    assert len(rows) == 1
    return rows[0]


def test_an_answer_dropped_for_its_age_alone_is_late_not_superseded_and_its_work_is_charged(owner):
    svc = owner
    start(svc)
    reader = svc.status_reader
    job = reader.job
    assert select.select([reader.process.stdout], [], [], 45)[0], 'reader did not answer'
    job.started = time.monotonic() - status_worker.LIMIT - 1
    svc.heartbeat()
    svc.status_due()
    assert reader.job is None and job.obsolete and job.late and not job.superseded
    row = dropped(svc)
    assert row.get('late') == 1 and 'superseded' not in row and row['work_states'] == {'charged': 1}


def test_an_answer_whose_inputs_changed_is_superseded_not_late_and_its_work_is_charged(owner):
    svc = owner
    start(svc)
    reader = svc.status_reader
    job = reader.job
    (svc.runtime / 'seat-holds.json').write_text('{"crew":{"pending":"new alarm"}}')
    finish(svc)
    assert job.obsolete and job.superseded and not job.late
    row = dropped(svc)
    assert row.get('superseded') == 1 and 'late' not in row and row['work_states'] == {'charged': 1}


def test_an_answer_superseded_and_then_late_counts_both_and_its_work_once(owner):
    svc = owner
    start(svc)
    reader = svc.status_reader
    child, job = reader.process, reader.job
    os.kill(child.pid, signal.SIGSTOP)
    assert os.waitid(os.P_PID, child.pid, os.WSTOPPED).si_code == os.CLD_STOPPED
    (svc.runtime / 'seat-holds.json').write_text('{"crew":{"pending":"new alarm"}}')
    svc.next_status = 0
    svc.status_due()
    assert reader.job is job and job.obsolete and job.superseded and not job.late
    job.started = time.monotonic() - status_worker.LIMIT
    svc.next_status = 0
    svc.status_due()
    assert reader.job is job and job.superseded and job.late and reader.process is child
    os.kill(child.pid, signal.SIGCONT)
    finish(svc)
    row = dropped(svc)
    assert (row.get('superseded'), row.get('late')) == (1, 1) and row['work_states'] == {'charged': 1}
