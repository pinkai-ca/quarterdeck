"""Generated readings for the status table, named watch and down text."""

from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from quarterdeck import check, cli, compaction, drill, ledger, output, service_processes, servicectl, watch
from quarterdeck.door import Reading


ROUTE = Reading(False, "a human's session", "its watch delivers")
WATCH = 'Messages go through the inbox watch'


def displays(door=ROUTE, *, compaction=None):
    row = watch.SeatReading('desk', watch.Activity('idle'), door, None, ledger.Count(), 'demo', 'demo', 'claude',
                            compaction=compaction, wake='human wake pending')
    before = output.value(row)
    table = watch.render_table(dict(service='ok', seats=[row], open_orders=[], usage=[]))
    full = watch.render_full(dict(seat=row, record=None, record_absent=None, record_limits=None,
                                  state=None, screen=None, usage=[]))
    assert output.value(row) == before
    assert before['door'] == output.value(door) and before['compaction'] == compaction
    return row, table, full


def test_route_is_separate_from_wake_and_does_not_open_the_door():
    row, table, full = displays()
    for lines in (table, full):
        assert WATCH in ' '.join(lines)
        assert '  human wake pending' in lines
    assert not row.needs_human and not row.door.open
    assert str(row.door) == "obstructed: a human's session, its watch delivers"
    assert not check.ready_for_probe(None, SimpleNamespace(reading=lambda: row.door, screen=lambda: None))


def test_drill_keeps_the_closed_door_detail(monkeypatch, tmp_path):
    seat = SimpleNamespace(name='desk', is_up=True, session=SimpleNamespace(human=True))
    exercise = drill.Drill(SimpleNamespace(runtime=tmp_path, seats={'desk': seat}), None)
    monkeypatch.setattr(exercise, 'seats', lambda: [seat])
    monkeypatch.setattr(drill.seatmod, 'bring_up', lambda *_: [])
    monkeypatch.setattr(drill.service, 'start', lambda *_: 'generated')
    monkeypatch.setattr(watch, 'reading', lambda _: SimpleNamespace(door=ROUTE))
    exercise.up()
    assert exercise.checks[-1] == drill.Check('every door open', True,
                                            "desk obstructed: a human's session, its watch delivers")


@pytest.mark.parametrize('door', [
    replace(ROUTE, open=True), replace(ROUTE, reason='pending'), replace(ROUTE, clears='needs a human'),
    replace(ROUTE, waiting=True), replace(ROUTE, diagnostic='held'), replace(ROUTE, named_hold=True),
    replace(ROUTE, display_reason='read failed'),
])
def test_other_door_readings_keep_their_own_words(door):
    row, table, full = displays(door)
    for lines in (table, full):
        assert str(door) in ' '.join(lines)
        assert WATCH not in ' '.join(lines)
    assert row.needs_human == (door.clears == 'needs a human')


WAITING = 'Waiting for the first message to count compactions'
UNKNOWN = 'Cannot count compactions from this record yet'


@pytest.mark.parametrize('case,reason', [
    ('fresh', 'new conversation not yet joined'),
    ('dead', 'current fresh launch identity not proved'),
    ('changed', 'launch changed during compaction read'),
    ('missing', 'current record join unknown'),
    ('absent', 'awaiting current record'),
    ('metadata', 'native compaction history unreadable or incomplete'),
    ('origin', 'native compaction history refused at user row: missing native parent history'),
])
def test_only_stable_live_fresh_pending_is_initial(monkeypatch, tmp_path, case, reason):
    launch = SimpleNamespace(resume=None, pane='%1', pid=1, at='generated', harness='fake')
    pane = SimpleNamespace(id='%1', pid=1, dead=case == 'dead')
    saved = None
    if case in ('absent', 'metadata', 'origin'):
        launch = None
        if case != 'absent':
            saved = dict(compaction.new(), reading_unknown=True, reason=reason)

    def join():
        nonlocal launch
        if case == 'changed':
            launch = None
        return SimpleNamespace(record=None, reason='' if case == 'missing' else 'no record yet')

    seat = SimpleNamespace(name='desk', ship=SimpleNamespace(runtime=tmp_path),
                           spec=SimpleNamespace(harness='fake', fresh_after_compactions=2),
                           launched=lambda: launch, pane=lambda: pane, join=join)
    monkeypatch.setattr(compaction, 'load', lambda *_: saved)
    monkeypatch.setattr(compaction, '_asks', lambda _: False)
    reading = compaction.status(seat)
    raw = f"compaction count {'pending' if case == 'fresh' else 'unknown'}: {reason}"
    row, table, full = displays(compaction=reading)
    assert json.loads(json.dumps(output.value(row)))['compaction'] == raw
    for lines in (table, full):
        if case == 'fresh':
            assert f'  {WAITING}' in lines
        else:
            assert f'  {UNKNOWN} · {reason}' in lines and WAITING not in ' '.join(lines)


def test_claim_and_handoff_warning_stay_visible(monkeypatch, tmp_path):
    seat = SimpleNamespace(name='desk', ship=SimpleNamespace(runtime=tmp_path),
                           spec=SimpleNamespace(fresh_after_compactions=2))
    data = dict(compaction.new(), transition={'claimed': True})
    monkeypatch.setattr(compaction, 'load', lambda *_: data)
    monkeypatch.setattr(compaction, 'fresh_record_status', lambda *_: ('new conversation not yet joined', True))
    claimed = 'fresh transition claimed; compaction count pending: new conversation not yet joined'
    for lines in displays(compaction=compaction.status(seat))[1:]:
        assert '  ' + claimed in lines and WAITING not in ' '.join(lines)
    data['transition'] = None
    monkeypatch.setattr(compaction, 'fresh_record_status', lambda *_: ('ambiguous', False))

    def asks(_):
        return True

    asks.suffix = compaction._asks.suffix
    monkeypatch.setattr(compaction, '_asks', asks)
    assert compaction.status(seat, alerts_only=True) == 'compaction count unknown: ambiguous' + asks.suffix
    for lines in displays(compaction=compaction.status(seat))[1:]:
        assert f'  {UNKNOWN} · ambiguous{asks.suffix}' in lines


ABSENT = 'service stopped; no private service scope found'
UNREAD = 'could not read the service scope'
UNIT = 'qd-service-Demo-01234567.scope'


@pytest.mark.parametrize('path,summary,error', [
    ('/', ABSENT, 'ValueError'),
    ('/user.slice/session-1.scope', ABSENT, 'ValueError'),
    ('relative', UNREAD, 'ValueError'),
    (None, UNREAD, 'FileNotFoundError'),
    ('/' + UNIT, None, None),
])
def test_down_only_explains_the_confirmed_fallback(tmp_path, monkeypatch, path, summary, error):
    from quarterdeck import relaunch_intent, scratch_teardown, shutdown, stop_barrier, write_bound

    proc = tmp_path / 'proc'
    (proc / '123').mkdir(parents=True)
    if path is not None:
        (proc / '123/cgroup').write_text(f'0::{path}\n')
    group = tmp_path / UNIT
    group.mkdir()
    (group / 'cgroup.procs').write_text('')
    (group / 'cgroup.events').write_text('populated 0\n')
    monkeypatch.setattr(service_processes, 'PROC', proc)
    monkeypatch.setattr(service_processes, 'CGROUPS', tmp_path)
    monkeypatch.setattr(service_processes, 'process', lambda _: ('S', '100', 123, 123))
    monkeypatch.setattr(servicectl, 'alive', lambda _: True)
    monkeypatch.setattr(servicectl, 'locked', lambda _: False)
    monkeypatch.setattr(servicectl, 'holder', lambda _: 123)
    monkeypatch.setattr(servicectl, 'read_heartbeat', lambda _: None)
    monkeypatch.setattr(servicectl, 'time', SimpleNamespace(monotonic=lambda: 1))
    monkeypatch.setattr(write_bound, 'tree', lambda *a, **k: {})
    monkeypatch.setattr(shutdown, 'process_start', lambda _: '100')
    monkeypatch.setattr(shutdown, 'process_gone', lambda _: True)
    monkeypatch.setattr(shutdown, 'owner', lambda *_: None)
    monkeypatch.setattr(shutdown, 'inflight', lambda *_: None)
    monkeypatch.setattr(shutdown, 'annotate', lambda *a, **k: 'generated detail')
    monkeypatch.setattr(stop_barrier, 'read', lambda _: None)
    monkeypatch.setattr(stop_barrier, 'retain', lambda *_: None)
    monkeypatch.setattr(stop_barrier, 'require_clear', lambda _: None)
    monkeypatch.setattr(relaunch_intent, 'held_by', lambda *_: False)
    monkeypatch.setattr(relaunch_intent, 'clear_all', lambda *_: None)
    monkeypatch.setattr(cli, 'load_ship', lambda _: SimpleNamespace(runtime=tmp_path))
    monkeypatch.setattr(cli, 'caller_of', lambda _: 'operator')
    monkeypatch.setattr(scratch_teardown, 'bound_root', lambda _: None)
    monkeypatch.setattr(cli.Tmux, 'for_ship', lambda _: SimpleNamespace(legacy=False))
    monkeypatch.setattr(cli.seatmod, 'bring_down', lambda *_: ['seats down'])
    detail = (f'session 123 (service cgroup unavailable: {error})' if error else f'cgroup {UNIT}')
    raw = f'service stopped · pid 123 · processes re-read: {detail} · generated detail'
    assert servicectl.stop(tmp_path) == raw
    machine = cli.cmd_down(SimpleNamespace(seat=None, json=True))
    assert json.dumps(output.value(machine)) == json.dumps(['seats down', raw])
    text = cli.cmd_down(SimpleNamespace(seat=None, json=False))
    assert text == ['seats down', f'{summary}\n  {raw}' if summary else raw]
