"""Size-only warning episodes for made records and abbreviated headlines."""

from dataclasses import replace
import os
from types import SimpleNamespace

import pytest

from quarterdeck import fresh_handoff, handoff_refresh, headlines, human_wake, post, record_growth, record_owner, server_recovery, trusted_files, watch
from quarterdeck.harness import get, record_file
from quarterdeck.ship import ShipError

from .test_cross_program_failover import running  # noqa: F401


AT = 10_000


def sized(path, mib):
    path.parent.mkdir(parents=True, exist_ok=True)
    # Forecasts need the apparent size; none of the fixture's body is allocated.
    with path.open('wb') as stream:
        stream.truncate(int(mib * record_file.MiB))
        assert os.fstat(stream.fileno()).st_blocks == 0


@pytest.fixture
def world(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    specs = {name: SimpleNamespace(name=name, role=role)
             for name, role in [('operator-desk', 'desk'), ('operator-media', 'office'),
                                ('builder', 'worker'), ('systems-seat', 'systems')]}
    ship = SimpleNamespace(runtime=runtime, seats=specs)
    logs, calls = [], []

    def request(seat, *, reason, expected_launch):
        assert not seat.session.human
        calls.append((seat.name, reason, expected_launch))
        return SimpleNamespace(disposition='staged', proof='synthetic handoff accepted')

    def service():
        return SimpleNamespace(ship=ship, runtime=runtime, store=post.Store(runtime),
                               request_fresh_handoff=request,
                               log=lambda event, **data: logs.append((event, data)))

    def make(name, human):
        seat = SimpleNamespace(name=name, home=runtime / 'seats' / name / 'home',
                               trusted=trusted_files.make(runtime, name),
                               session=SimpleNamespace(human=human),
                               harness=SimpleNamespace(home_variable='SYNTHETIC_HOME'))
        pointer = seat.trusted / trusted_files.RECORD
        seat.lookup_record = (lambda: pytest.fail('human uses only the owned pointer')) if human else (
            lambda: human_wake.owned_record(seat))
        seat.launch = object()
        seat.launched = (lambda: pytest.fail('human forecast uses only record metadata')) if human else (
            lambda: seat.launch)
        seat.record = lambda: pytest.fail('the forecast must not discover conversations')
        return seat, pointer

    monkeypatch.setattr(record_file, 'open_record', lambda *a, **k: pytest.fail('metadata only'))
    return SimpleNamespace(make=make, service=service, logs=logs, calls=calls)


@pytest.mark.parametrize(('mib', 'elapsed', 'warns'), [
    (3.4, 15 * 60, False),
    (40, 15 * 60, False),
    (24, 60 * 60, False),
    (40, 60 * 60, True),
    (96, 15 * 60, True),
], ids=['startup-burst', 'above-floor-too-young', 'old-enough-below-floor', 'measured-growth', 'near-bound'])
def test_forecast_waits_for_time_and_size_unless_near_bound(world, mib, elapsed, warns):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    rate = 144 if mib == 96 else 10.9  # start below half even for the 15-minute near-bound forecast
    sized(record, mib - rate * elapsed / 3600)
    record_growth.observe(service, seat, AT + 60)
    sized(record, mib)
    record_growth.observe(service, seat, AT + 60 + elapsed)
    reports = [message for message in service.store.all() if 'For information' not in message.body]
    assert bool(reports) is warns
    assert bool(world.calls) is warns
    if warns:
        assert f'{rate:.1f} MiB/h' in reports[0].body
    assert bool(record_file.alarms([seat])) is (mib >= 96)


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'operator'])
@pytest.mark.parametrize('first', [True, False], ids=['first-sample', 'crossing'])
@pytest.mark.parametrize('compatibility', [False, True], ids=['ordinary', 'compatibility'])
def test_half_bound_notice_is_information_once_and_growth_warns_separately(world, human, first, compatibility):
    service = world.service()
    if compatibility:
        seat, path = claude_seat(world, human)
    else:
        seat, pointer = world.make('operator-media' if human else 'builder', human)
        path = seat.home / 'synthetic.jsonl'
        pointer.write_text(str(path))
    sized(path, 64 if first else 64 - 1 / record_file.MiB)
    if compatibility:
        usage = projection(path, compatibility=True)
        service.ledger = SimpleNamespace(projection_usage=lambda _: usage)
    if not first:
        record_growth.observe(service, seat, AT)
        assert service.store.all() == [] and world.calls == []
        with path.open('ab') as stream:
            stream.truncate(64 * record_file.MiB)

    record_growth.observe(service, seat, AT + 300)
    [notice] = service.store.all()
    assert notice.to == ('operator-desk' if human else 'systems-seat')
    assert 'record 64.0 MiB of its 128.0 MiB' in notice.body
    assert ('Claude compatibility' in notice.body) == compatibility
    assert 'MiB/h' not in notice.body and 'unknown' not in notice.body
    assert 'For information' in notice.body and 'fresh' not in notice.body and 'Admiral' not in notice.body
    assert world.calls == [], 'size alone stages no handoff'
    observation = getattr(getattr(service, 'ledger', None), 'projection_usage', None)
    assert record_file.alarms([seat], owned=human_wake.owned_record, observation=observation) == []
    restarted = world.service()
    if compatibility:
        restarted.ledger = service.ledger
    record_growth.observe(restarted, seat, AT + 600)
    assert restarted.store.all() == [notice] and world.calls == [], 'the notice is once, across a restart'
    sized(path, 96)
    record_growth.observe(restarted, seat, AT + 3900)
    notice_, warning = restarted.store.all()
    assert notice_ == notice and 'MiB/h' in warning.body and 'natural break' in warning.body
    assert world.calls == ([] if human else [('builder', warning.body.splitlines()[0], seat.launch)])
    record_growth.observe(restarted, seat, AT + 4200)
    assert len(restarted.store.all()) == 2 and len(world.calls) == (0 if human else 1)


@pytest.mark.parametrize('extra', [0, 1], ids=['at-bound', 'past-bound'])
def test_first_sample_at_or_above_bound_never_stages_handoff(world, extra):
    seat, pointer = world.make('builder', False)
    path = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(path))
    sized(path, 128 + extra / record_file.MiB)
    record_growth.observe(world.service(), seat, AT)
    record_growth.observe(world.service(), seat, AT + 300)
    [notice] = world.service().store.all()
    assert ('Reading is unknown' in notice.body) == bool(extra)
    assert 'MiB/h' not in notice.body and not world.calls


def test_larger_or_projected_bounds_do_not_trigger_half_size_notice(world):
    service = world.service()
    seat, pointer = world.make('builder', False)
    path = seat.home / 'synthetic.db'
    pointer.write_text(str(path))
    sized(path, 256)
    record_growth.observe(service, seat, AT)
    seat, path = claude_seat(world, False)
    sized(path, 64)
    usage = projection(path, lines=record_file.CLAUDE_STREAM_ROWS // 2, retained=1, memory=1)
    service.ledger = SimpleNamespace(projection_usage=lambda _: usage)
    assert record_file.pressure(seat, path, service.ledger.projection_usage).first_bound == record_file.LINES_BOUND
    record_growth.observe(service, seat, AT)
    assert service.store.all() == [] and world.calls == []


def test_record_near_bound_is_visible_on_its_first_sample_as_information(world):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    sized(record, 96)
    record_growth.observe(service, seat, AT)
    alerts, information = watch._growth_gate([seat], None, AT)
    assert alerts == [] and information == [
        'builder: record 96.0 MiB of its 128.0 MiB read bound; no current 12 h growth forecast']
    facts = watch.Facts('ok', 0, 0, 0, record_bounds=alerts, record_sizes=information)
    assert '96.0 MiB' not in facts.line(), 'the operational line carries no information'
    assert information[0] in headlines.details(facts)


def journal(seat):
    key, _ = record_growth._sample(seat)
    return seat.trusted / record_growth.FOLDER / f'{key}.json'


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'operator'])
def test_a_large_idle_record_is_information_and_stages_nothing(world, human):
    seat, pointer = world.make('operator-media' if human else 'builder', human)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    sized(record, 100.9)
    line = (f'{seat.name}: record 100.9 MiB of its 128.0 MiB read bound; no current 12 h growth forecast')
    assert watch._growth_gate([seat], None, AT - 1) == ([], [line]), 'no sample yet: no forecast, asserted as such'
    service = world.service()
    for now in (AT, AT + 3600, AT + 7300, AT + 7600):
        record_growth.observe(service, seat, now)
        assert watch._growth_gate([seat], None, now) == ([], [line])
    [notice] = service.store.all()
    assert 'For information' in notice.body and world.calls == []
    assert record_growth._read(journal(seat))['last'] == [AT + 7600, int(100.9 * record_file.MiB)]
    facts = watch.Facts('ok', 0, 0, 0, record_sizes=[line])
    assert line not in facts.line() and line in headlines.details(facts)


@pytest.mark.parametrize(('before', 'after', 'rate'), [(24, 48, 24.0), (80, 100, 20.0)], ids=['below-75', 'near'])
def test_a_growing_record_asks_on_status_and_warns_once(world, before, after, rate):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    sized(record, before)
    record_growth.observe(service, seat, AT)
    sized(record, after)
    if after < 96:
        assert record_file.alarms([seat]) == [], 'size alone would say nothing'
    [ask], information = watch._growth_gate([seat], None, AT + 3600)
    assert information == [] and f'growing {rate:.1f} MiB/h' in ask and 'start it fresh at a natural break' in ask
    record_growth.observe(service, seat, AT + 3600)
    record_growth.observe(service, seat, AT + 3900)
    warnings = [message for message in service.store.all() if 'MiB/h' in message.body]
    assert len(warnings) == 1 and len(world.calls) == 1
    assert world.calls[0][1] == warnings[0].body.splitlines()[0]


def test_growth_after_the_size_notice_warns_and_stages_once(world):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    sized(record, 64)
    record_growth.observe(service, seat, AT)
    record_growth.observe(service, seat, AT + 3600)
    assert len(service.store.all()) == 1 and world.calls == []
    assert watch._growth_gate([seat], None, AT + 3600) == ([], [])  # 64 MiB is below the status line's information
    sized(record, 100)
    [ask], _ = watch._growth_gate([seat], None, AT + 7200)
    assert 'growing 18.0 MiB/h' in ask
    record_growth.observe(service, seat, AT + 7200)
    sized(record, 104)
    record_growth.observe(service, seat, AT + 7500)
    notice, warning = service.store.all()
    assert 'For information' in notice.body and '18.0 MiB/h' in warning.body
    assert world.calls == [('builder', warning.body.splitlines()[0], seat.launch)]


def test_a_deferred_handoff_is_not_retried_once_its_forecast_is_stale(world):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    calls = []

    def held(target, *, reason, expected_launch):
        calls.append(expected_launch)
        return SimpleNamespace(disposition='held', proof='synthetic hold')

    service.request_fresh_handoff = held
    sized(record, 90)
    record_growth.observe(service, seat, AT)
    sized(record, 100)
    for now in (AT + 3600, AT + 3900):  # the forecast stands: the deferred handoff is retried
        record_growth.observe(service, seat, now)
    assert len(calls) == 2
    for now in (AT + 7300, AT + 7600, AT + 9000):  # idle past the window: no current forecast, no retry
        record_growth.observe(service, seat, now)
        assert watch._growth_gate([seat], None, now) == ([], [
            'builder: record 100.0 MiB of its 128.0 MiB read bound; no current 12 h growth forecast'])
    assert len(calls) == 2 and len(service.store.all()) == 2
    assert record_growth._read(journal(seat))['last'] == [AT + 9000, 100 * record_file.MiB], 'sampling goes on'


def test_an_exhausted_report_stages_nothing_after_recovery(world):
    seat, path = claude_seat(world, False)
    sized(path, 100)
    service = world.service()
    usage = [projection(path, exhausted='physical lines')]
    service.ledger = SimpleNamespace(projection_usage=lambda _: usage[0])
    record_growth.observe(service, seat, AT)
    usage[0] = projection(path, lines=1000, retained=1000, memory=1000)
    for now in (AT + 300, AT + 3600, AT + 3900):
        record_growth.observe(service, seat, now)
    [report] = service.store.all()
    assert 'exceeded its physical lines limit' in report.body and world.calls == []


def legacy(seat, service, body, **fields):
    data = dict(version=1, first=[AT, 64 * record_file.MiB], last=[AT, 64 * record_file.MiB], published=True,
                crew_accepted=False, report=service.store.prepare('report', post.SHIP, 'systems-seat', body).to_json())
    data.update(fields)
    record_growth._save(journal(seat), data)


@pytest.mark.parametrize('accepted', [False, True], ids=['not-staged', 'staged'])
def test_an_earlier_size_only_report_becomes_the_notice(world, accepted):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    sized(record, 64)
    service = world.service()
    legacy(seat, service, 'builder: record 64.0 MiB of its 128.0 MiB read bound.\n'
           'Allow time for the crew handoff and a fresh start at a natural break.', crew_accepted=accepted)
    record_growth.observe(service, seat, AT + 1800)
    assert service.store.all() == [] and world.calls == [], 'neither reposted nor staged on size alone'
    data = record_growth._read(journal(seat))
    assert data['notice'] and data['notice_published'] and data['report'] is None
    sized(record, 100)
    record_growth.observe(service, seat, AT + 3600)
    [warning] = service.store.all()
    assert 'MiB/h' in warning.body
    assert len(world.calls) == (0 if accepted else 1), 'a handoff it already staged is not staged twice'


def test_an_earlier_growth_report_keeps_its_slot_and_stages_only_on_a_current_forecast(world):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    sized(record, 70)
    service = world.service()
    legacy(seat, service, 'builder: record 64.0 MiB of its 128.0 MiB read bound. It grew at 9.0 MiB/h over 1.00 h. '
           'At that rate it could reach the bound in 7.1 h.\nAllow time for the crew handoff and a fresh start.')
    record_growth.observe(service, seat, AT + 7300)  # its window is stale: nothing current to stage on
    assert world.calls == []
    sized(record, 100)
    record_growth.observe(service, seat, AT + 7300 + 3600)
    assert service.store.all() == [] and len(world.calls) == 1


@pytest.mark.parametrize('report', ['not json', '{"kind": "report"}'], ids=['unparsed', 'incomplete'])
def test_a_malformed_earlier_report_is_unsupported_and_keeps_status_up(world, report):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    sized(record, 100)
    service = world.service()
    record_growth._save(journal(seat), dict(version=1, first=[AT, 1], last=[AT, 1], published=False,
                                            crew_accepted=False, report=report))
    with pytest.raises(ShipError, match='unsupported'):
        record_growth.observe(service, seat, AT + 300)
    [alert], information = watch._growth_gate([seat], None, AT + 300)
    assert alert == 'builder: record 100.0 MiB of its 128.0 MiB read bound; its growth forecast is unreadable'
    assert information == [] and 'fresh' not in alert


def test_status_at_or_past_the_bound_keeps_its_alerts(world):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    for mib in (128, 129):
        sized(record, mib)
        alerts, information = watch._growth_gate([seat], None, AT)
        assert alerts == record_file.alarms([seat]) != [] and information == []


@pytest.mark.parametrize(('name', 'human', 'recipient'), [
    ('operator-desk', True, 'operator-desk'),
    ('operator-media', True, 'operator-desk'),
    ('builder', False, 'systems-seat'),
])
def test_growing_current_record_warns_before_threshold_and_routes_once(world, name, human, recipient):
    seat, pointer = world.make(name, human)
    record = seat.home / 'synthetic-private-record.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    sized(record, 24)
    record_growth.observe(service, seat, AT)
    sized(record, 48)
    record_growth.observe(service, seat, AT + 3600)
    [report] = service.store.all()
    assert (report.to, report.sender, report.kind) == (recipient, post.SHIP, 'report')
    assert 'record 48.0 MiB of its 128.0 MiB read bound' in report.body
    assert '24.0 MiB/h over 1.00 h' in report.body and 'in 3.3 h' in report.body
    assert record.name not in report.body and str(seat.home) not in report.body
    assert 'natural break' in report.body
    if human:
        assert 'Ask the Admiral for his yes' in report.body
        assert world.calls == []
    else:
        assert world.calls == [(name, report.body.splitlines()[0], seat.launch)]

    restarted = world.service()
    sized(record, 65)  # the earlier forecast already warned for this record; only the half-size notice is new
    record_growth.observe(restarted, seat, AT + 7200)
    first, notice = restarted.store.all()
    assert first.id == report.id and 'record 65.0 MiB' in notice.body and 'For information' in notice.body
    assert len(world.calls) == (0 if human else 1)

    second = record.with_name('synthetic-next.jsonl')
    sized(second, 54)
    pointer.write_text(str(second))
    seat.launch = object()
    record_growth.observe(restarted, seat, AT + 7201)
    sized(second, 61)  # 7 MiB/h, in the range of the observed growth episode
    record_growth.observe(restarted, seat, AT + 10_801)
    assert len(restarted.store.all()) == 3
    assert len(world.calls) == (0 if human else 2)
    pointer.write_text(str(record))  # a resumed older record retains its original notification
    seat.launch = object()
    record_growth.observe(restarted, seat, AT + 10_802)
    assert len(restarted.store.all()) == 3
    assert len(world.calls) == (0 if human else 2)


def test_crew_rechecks_launch_and_retries_temporary_holds_without_reposting(world):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    sized(record, 48)
    record_growth.observe(service, seat, AT)
    sized(record, 56)
    old_launch = seat.launch
    replacement = object()
    outcomes = iter(('changed-launch', 'held', 'already-staged'))
    calls = []

    def request(target, *, reason, expected_launch):
        assert target is seat
        calls.append((reason, expected_launch))
        outcome = next(outcomes)
        if outcome == 'changed-launch':
            seat.launch = replacement
        return SimpleNamespace(disposition=outcome, proof='synthetic crew handoff disposition')

    service.request_fresh_handoff = request
    record_growth.observe(service, seat, AT + 3600)
    [report] = service.store.all()
    restarted = world.service()
    restarted.request_fresh_handoff = request
    for now in (AT + 3900, AT + 4200, AT + 4500):
        record_growth.observe(restarted, seat, now)
    assert restarted.store.all() == [report]
    assert calls == [(report.body.splitlines()[0], launch) for launch in (old_launch, replacement, replacement)]


def test_pending_forecast_cannot_stage_after_the_record_crosses_its_bound(world):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    sized(record, 48)
    record_growth.observe(service, seat, AT)
    sized(record, 56)
    service.request_fresh_handoff = lambda *a, **k: SimpleNamespace(disposition='held', proof='synthetic hold')
    record_growth.observe(service, seat, AT + 3600)
    [report] = service.store.all()
    restarted = world.service()
    sized(record, 129)
    record_growth.observe(restarted, seat, AT + 3900)
    assert restarted.store.all() == [report]
    assert world.calls == []


def test_retries_a_shared_handoff_if_its_local_acceptance_was_interrupted(world, monkeypatch):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    sized(record, 48)
    record_growth.observe(service, seat, AT)
    sized(record, 56)
    prompts = set()
    attempts = []

    def request(target, *, reason, expected_launch):
        assert target is seat
        attempts.append(expected_launch)
        disposition = 'already-staged' if expected_launch in prompts else 'staged'
        prompts.add(expected_launch)
        return SimpleNamespace(disposition=disposition, proof='synthetic durable handoff')

    save = record_growth._save

    def interrupted(path, data):
        if data['crew_accepted']:
            raise OSError('synthetic interruption after shared acceptance')
        save(path, data)

    service.request_fresh_handoff = request
    with monkeypatch.context() as cut:
        cut.setattr(record_growth, '_save', interrupted)
        with pytest.raises(OSError, match='after shared acceptance'):
            record_growth.observe(service, seat, AT + 3600)
    [report] = service.store.all()
    restarted = world.service()
    restarted.request_fresh_handoff = request
    record_growth.observe(restarted, seat, AT + 3900)
    record_growth.observe(restarted, seat, AT + 4200)
    assert restarted.store.all() == [report]
    assert attempts == [seat.launch, seat.launch]
    assert prompts == {seat.launch}


def test_published_notice_is_not_repeated_if_its_final_save_was_interrupted(world, monkeypatch):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    sized(record, 48)
    record_growth.observe(service, seat, AT)
    sized(record, 56)
    save = record_growth._save

    def interrupted(path, data):
        if data['published']:
            raise OSError('synthetic interruption after the immutable post')
        save(path, data)

    with monkeypatch.context() as cut:
        cut.setattr(record_growth, '_save', interrupted)
        with pytest.raises(OSError, match='synthetic interruption'):
            record_growth.observe(service, seat, AT + 3600)
    [report] = service.store.all()
    restarted = world.service()
    record_growth.observe(restarted, seat, AT + 3601)
    assert [report.id] == [message.id for message in restarted.store.all()]
    record_growth.observe(restarted, seat, AT + 3602)
    assert [report.id] == [message.id for message in restarted.store.all()]


def test_sparse_oversize_record_is_visible_without_a_forecast_or_move_hold(world):
    seat, pointer = world.make('operator-media', True)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    sized(record, 295)
    service = world.service()
    record_growth.observe(service, seat, AT)
    [report] = service.store.all()
    assert report.to == 'operator-desk' and 'Reading is unknown' in report.body
    assert 'MiB/h' not in report.body and not world.calls
    [alarm] = record_file.alarms([seat], owned=human_wake.owned_record)
    facts = watch.Facts('ok', 0, 0, 0, record_bounds=[alarm],
                        needs_human=[f'synthetic-long-seat-{i}' for i in range(15)])
    assert 'qd status' in facts.line()  # the abbreviated route
    assert 'operator-media: record past the read bound (295.0 MiB, bound 128.0 MiB)' in facts.line()
    facts = replace(facts, move_holds=['builder: move held: its record is unavailable'])
    line = facts.line()
    move = next(item for item in (facts.move_holds[0], '1 move alert', '+1 more') if item in line)
    assert line.index(alarm) < line.index(move)


def claude_seat(world, human):
    seat, pointer = world.make('operator-media' if human else 'builder', human)
    seat.harness = get('claude')
    path = seat.home / 'synthetic-claude.jsonl'
    pointer.write_text(str(path))
    record_owner.register(seat.trusted, path, 'claude')
    return seat, path


def projection(path, **usage):
    info = path.stat()
    stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    return record_file.ProjectionUsage(stamp, **usage)


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'operator'])
@pytest.mark.parametrize('resource', ['physical lines', 'retained bytes'])
def test_forecast_and_status_warn_for_the_first_claude_resource(world, monkeypatch, human, resource):
    seat, path = claude_seat(world, human)
    service = world.service()
    if resource == 'retained bytes':
        monkeypatch.setattr(record_file, 'CLAUDE_STREAM_BYTES', 160 * record_file.MiB)
        evidence = lambda size: projection(path, lines=100, retained=size * record_file.MiB // 2, memory=1000)
    else:
        evidence = lambda size: projection(path, lines=size * record_file.CLAUDE_STREAM_ROWS // 320, retained=100, memory=1000)

    def update(size):
        sized(path, size)
        service.ledger = SimpleNamespace(projection_usage=lambda _: evidence(size))
        return service.ledger.projection_usage

    first = update(224)
    assert record_file.alarms([seat], owned=human_wake.owned_record, observation=first) == []
    record_growth.observe(service, seat, AT)
    later = update(250)
    [alarm] = record_file.alarms([seat], owned=human_wake.owned_record, observation=later)
    assert resource in alarm and '320.0 MiB' in alarm
    record_growth.observe(service, seat, AT + 3600)
    record_growth.observe(service, seat, AT + 3900)
    [report] = service.store.all()
    assert report.to == ('operator-desk' if human else 'systems-seat')
    assert resource in report.body and '320.0 MiB' in report.body and '2.7 h' in report.body
    assert len(world.calls) == (0 if human else 1)


def test_claude_density_forecasts_below_the_compatibility_bound(world):
    seat, path = claude_seat(world, False)
    sized(path, 48)
    usage = projection(path, lines=record_file.CLAUDE_STREAM_ROWS * 3 // 4, retained=1, memory=1)
    observe = lambda _: usage
    pressure = record_file.pressure(seat, path, observe)
    assert pressure.first_bound == 64 * record_file.MiB
    assert pressure.raw_bound == record_file.CLAUDE_STREAM_BOUND
    [alarm] = record_file.alarms([seat], observation=observe)
    assert 'Claude physical lines may reach its limit at about 64.0 MiB' in alarm

    # A same-sized rewrite invalidates the measured density.
    with path.open('r+b') as stream:
        stream.write(b'\n')
    assert record_file.alarms([seat], observation=observe) == []


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'operator'])
def test_past_projection_limit_reports_once_from_accounted_scalars(world, human):
    seat, path = claude_seat(world, human)
    sized(path, 100)
    # Older accounting could mark a failed aggregate fallback as compatibility.
    usage = projection(path, exhausted='physical lines', compatibility=True)
    service = world.service()
    service.ledger = SimpleNamespace(projection_usage=lambda _: usage)
    [alarm] = record_file.alarms([seat], owned=human_wake.owned_record, observation=service.ledger.projection_usage)
    assert 'Claude physical lines limit exceeded' in alarm and 'Reading unknown' in alarm
    near = 'synthetic-other: Claude retained bytes may reach its limit at about 301.4 MiB'
    facts = watch.Facts('down', 3, 2, 1, needs_human=['synthetic-human'], held=['synthetic-limited'],
                        sign_in_failures=['synthetic-account: sign-in failed'], disks=[('synthetic-disk', 97)],
                        login=[('synthetic-login', 'tomorrow')], record_bounds=[near, alarm])
    assert '1 past read bound' in facts.line()
    assert alarm in headlines.details(facts)
    assert any(near in group.details for group in headlines.sections(facts).lower)
    record_growth.observe(service, seat, AT)
    record_growth.observe(service, seat, AT + 300)
    [report] = service.store.all()
    assert report.to == ('operator-desk' if human else 'systems-seat')
    assert 'exceeded its physical lines limit' in report.body
    assert world.calls == []


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'operator'])
def test_compatibility_forecast_and_96_mib_warning_follow_appends(world, human):
    seat, path = claude_seat(world, human)
    service = world.service()
    sized(path, 60)  # below the independent size trigger, so the forecast gets a real second sample
    usage = projection(path, compatibility=True)
    service.ledger = SimpleNamespace(projection_usage=lambda _: usage)

    def alarms():
        return record_file.alarms([seat], owned=human_wake.owned_record, observation=service.ledger.projection_usage)

    def extend(mib):
        with path.open('ab') as stream:
            stream.truncate(mib * record_file.MiB)

    record_growth.observe(service, seat, AT)
    extend(95)
    assert alarms() == []
    extend(96)
    [alarm] = alarms()
    assert '96.0 MiB of its 128.0 MiB Claude compatibility read bound' in alarm
    record_growth.observe(service, seat, AT + 3600)
    record_growth.observe(service, seat, AT + 3900)
    notice, report = service.store.all()
    assert 'For information' in notice.body and 'MiB/h' not in notice.body
    assert report.to == ('operator-desk' if human else 'systems-seat')
    assert '96.0 MiB of its 128.0 MiB Claude compatibility read bound' in report.body
    assert '36.0 MiB/h' in report.body and 'in 0.9 h' in report.body
    assert len(world.calls) == (0 if human else 1)

    extend(128)
    assert '128.0 MiB of its 128.0 MiB' in alarms()[0]
    with path.open('ab') as stream:
        stream.write(b'\n')
    [alarm] = alarms()
    assert 'record past the read bound' in alarm and 'Reading unknown' in alarm
    assert '128.0 MiB' in alarm
    record_growth.observe(service, seat, AT + 4200)
    assert len(world.calls) == (0 if human else 1)

    usage = projection(path, lines=1000, retained=1000, memory=1000)
    assert alarms() == []  # a later guarded stream supersedes the fallback
    usage = projection(path, compatibility=True)
    replacement = path.with_suffix('.replacement')
    sized(replacement, 130)
    replacement.replace(path)
    assert alarms() == []  # the old inode can no longer define the first bound


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'operator'])
@pytest.mark.parametrize('resource', ['native projection', 'retained bytes per row'])
def test_row_exhaustion_has_an_immediate_compatibility_warning(world, human, resource):
    seat, path = claude_seat(world, human)
    service = world.service()
    sized(path, 295)
    usage = projection(path, exhausted=resource)
    service.ledger = SimpleNamespace(projection_usage=lambda _: usage)
    record_growth.observe(service, seat, AT)
    record_growth.observe(service, seat, AT + 300)
    [report] = service.store.all()
    assert report.to == ('operator-desk' if human else 'systems-seat')
    assert '295.0 MiB exceeds its 128.0 MiB Claude compatibility read bound. Reading is unknown.' in report.body
    assert world.calls == []


@pytest.mark.parametrize('human', [False, True], ids=['crew', 'operator'])
def test_claude_raw_alarm_warns_at_three_quarters_of_stream_bound(world, monkeypatch, human):
    monkeypatch.setattr(record_file, 'CLAUDE_STREAM_BOUND', 4 * record_file.MiB)
    seat, path = claude_seat(world, human)

    def alarms():
        return record_file.alarms([seat], owned=human_wake.owned_record,
                                  observation=lambda _: projection(path, lines=1000, retained=1000, memory=1000))

    sized(path, 3)
    with path.open('r+b') as stream:
        stream.truncate(3 * record_file.MiB - 1)
    assert alarms() == []
    sized(path, 3)
    [near] = alarms()
    assert '3.0 MiB of its 4.0 MiB read bound' in near
    sized(path, 4)
    [at_bound] = alarms()
    assert '4.0 MiB of its 4.0 MiB read bound' in at_bound
    with path.open('ab') as stream:
        stream.write(b'\n')
    [past] = alarms()
    assert 'past the read bound' in past


def test_unmeasured_claude_shape_assumes_dense_evidence(world):
    seat, path = claude_seat(world, True)
    sized(path, 250)
    pressure = record_file.pressure(seat, path)
    assert pressure.raw_bound == record_file.CLAUDE_STREAM_BOUND
    assert pressure.resource == 'retained bytes' and 301 * record_file.MiB < pressure.first_bound < 302 * record_file.MiB
    [alarm] = record_file.alarms([seat], owned=human_wake.owned_record)
    assert 'Claude retained bytes may reach its limit' in alarm


def test_forecast_requires_a_recent_positive_rate_for_the_same_file(world):
    seat, pointer = world.make('builder', False)
    record = seat.home / 'synthetic.jsonl'
    pointer.write_text(str(record))
    service = world.service()
    sized(record, 48)
    record_growth.observe(service, seat, AT)
    sized(record, 50)
    record_growth.observe(service, seat, AT + 300)  # short-lived growth is not yet a measured trend
    sized(record, 45)
    record_growth.observe(service, seat, AT + 900)  # a reduction starts a new sample baseline
    sized(record, 55)
    record_growth.observe(service, seat, AT + 12_000)  # the reading gap is too long to project
    assert service.store.all() == []


@pytest.mark.parametrize('live', [True, False], ids=['live-crew', 'stopped-crew'])
@pytest.mark.parametrize('size_only', [False, True], ids=['forecast', 'size'])
def test_warning_uses_the_real_service_handoff_entry(running, monkeypatch, live, size_only):
    r = running
    seat, service = r.seat, r.svc
    systems = 'synthetic-systems'
    seat.ship.seats[systems] = replace(seat.spec, name=systems, role='systems')
    launch = seat.launched()
    record = seat.lookup_record()
    assert record == r.source.path
    clock = [AT]
    monkeypatch.setattr(record_growth, 'time', SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0]))
    monkeypatch.setattr(seat.harness, 'state', lambda *a: pytest.fail('the forecast and staging only need metadata'))

    if not size_only:
        sized(record, 48)
        service.record_growth()
    sized(record, 64 if size_only else 56)
    if not live:
        r.live['pane'] = None
        monkeypatch.setattr(server_recovery, 'pid_dead', lambda pid: True)
    for now in (AT + 3600, AT + 3900):
        clock[0] = now
        service.record_growth()

    [notice] = service.store.for_seat(systems)
    detail = '64.0 MiB of its 128.0 MiB' if size_only else '8.0 MiB/h'
    assert notice.kind == 'report' and detail in notice.body
    orders = service.store.for_seat(seat.name)
    episode = fresh_handoff.load(service.runtime, seat.name)
    if size_only:  # the half-size notice is information: no handoff is staged on size alone
        assert orders == [] and episode is None and 'For information' in notice.body
    elif live:
        [order] = orders
        assert order.kind == 'order' and order.subject == fresh_handoff.RECORD_SUBJECT
        assert order.body.startswith(handoff_refresh.RECORD_SIZE_LEAD) and detail in order.body
        assert handoff_refresh.ship_request(order) == 'record-size'
        assert episode['phase'] == 'waiting' and episode['launch']['at'] == launch.at
    else:
        assert orders == [] and episode is None
    assert seat.launched() == launch and r.launches == []
