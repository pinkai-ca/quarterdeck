"""Generated crew and narrow frames, one synthetic completed turn and a stub qualification driver."""

from contextlib import contextmanager
from dataclasses import replace
from types import SimpleNamespace

import pytest

from quarterdeck import idle, move_hold, release_qualification as qualification
from quarterdeck.harness import codex_cases as cases, codex_release as release
from .test_codex_background_180 import ONE, STATUS, VERSION, rows, unread
from .test_codex_background_180_crew import crew_seat, status, text


WIDTH, HEIGHT = 318, 71


def frame(**options):
    return text(WIDTH, HEIGHT, **options)


@pytest.mark.parametrize(('version', 'size'), [
    (VERSION, (318, 71)), (VERSION, (80, 50)), (VERSION, (319, 77)), (VERSION, None),
    ('0.177.1', (80, 50)), ('0.180.1', (80, 50)),
])
def test_setup_before_one_bounded_probe(monkeypatch, tmp_path, version, size):
    crew = version == VERSION
    like = cases.SeatSpec('example', 'example', 'worker', 'codex', ('pool',), model='generated',
                          model_mode='named', effort_mode='program-default')
    ship = SimpleNamespace(seats={'example': like}, workspace=tmp_path)
    events = []
    server = SimpleNamespace(socket='private', run=lambda *args: events.append(args))
    candidate = SimpleNamespace(version=version, bundle_digest='a' * 64)
    selected = SimpleNamespace(program_pin=SimpleNamespace(sha256=candidate.bundle_digest), version=lambda: version)
    state = unread()

    @contextmanager
    def temporary(copied, tmux, spec, orders, purpose, *, installed_version, check_inbox):
        assert copied is ship and tmux is server and installed_version == version and check_inbox
        assert spec.cwd == ship.workspace and spec.model == like.model and spec.model_mode == like.model_mode
        assert spec.pools == like.pools and spec.sandbox == like.sandbox
        assert (spec.effort, spec.effort_mode) == (('high', 'named') if crew else (None, 'program-default'))
        events.append(spec.session)
        seat = crew_seat(frame(), WIDTH, HEIGHT, version=version)
        seat.ship = ship
        seat.record = lambda: state
        launch = seat.launched()
        launch.when = launch.at
        seat.launched = lambda: launch
        if size != (WIDTH, HEIGHT):
            seat.pane = lambda: None if size is None else SimpleNamespace(
                width=size[0], height=size[1], dead=False, in_mode=False)
        monkeypatch.setattr(type(seat.harness), 'read', lambda self, record: (state, state.completed_turns))
        yield seat

    def probe(copied, seat, orders, *, minimal, input_bytes, patience, observe):
        assert copied is ship and minimal and input_bytes == seat._startup_input_bytes == 1024 and patience == 90
        assert len(events) == (2 if crew else 1)
        if crew:
            assert events[1] == ('set-option', '-t', f'={events[0]}:', 'default-size', '318x71')
        events.append('probe')
        observe('delivery', [])
        events.append('delivered')
        orders.append(object())
        return [SimpleNamespace(passed=True)]

    monkeypatch.setattr(cases.disposable_lease, 'refusal', lambda ship: None)
    monkeypatch.setattr(cases, 'program_adapter', lambda ship, adapter: selected)
    monkeypatch.setattr(cases.check, 'check_pool', lambda *args: (SimpleNamespace(name='pool'), None))
    monkeypatch.setattr(cases, 'temporary_seat', temporary)
    monkeypatch.setattr(cases.check, 'probe', probe)
    monkeypatch.setattr(cases, '_task_turns', lambda *args: state.completed_turns)
    env = {'QD_TMUX_SOCKET': server.socket}
    with cases.driver(ship, server, candidate, None, env) as (prepare, measure, _):
        prepare('screen', ship, server, None, env)
        if crew and size != (WIDTH, HEIGHT):
            with pytest.raises(qualification.Held, match='check pane geometry'):
                measure('screen', ship, server, None, env)
            assert 'delivered' not in events
        else:
            measure('screen', ship, server, None, env)
            measure('queued-input', ship, server, None, env)
            assert events.count('delivered') == 1
    assert events.count('probe') == 1


def compare(monkeypatch, value, expected, *, state=None, again=None, size=(WIDTH, HEIGHT), **options):
    """Both production paths read the same state and door. Only persistence and the inputs are substituted."""
    state = unread() if state is None else state
    seat = crew_seat(value, *size, **options)
    calls = []
    pane = seat.read_pane()[0]

    def capture():
        calls.append('screen')
        return pane, again if again is not None and calls.count('screen') == 2 else value

    seat.read_pane = capture
    seat.record = lambda: state
    monkeypatch.setattr(type(seat.harness), 'state', lambda self, record: calls.append('record') or record)
    monkeypatch.setattr(move_hold, 'generation', lambda seat: None)
    monkeypatch.setattr(move_hold, 'publish', lambda *args: None)
    live = idle.reading(seat)
    assert (live.hold.dimension if live.hold else None) == expected
    assert calls[0] == 'record'
    live_reads = calls.copy()
    calls.clear()
    details = {}
    try:
        cases._case('quiet', seat, None, None, state, None, None, None, observe=details.__setitem__)
    except qualification.Held:
        passed = False
    else:
        passed = True
    assert passed == (expected is None and again is None)
    detail = details['quiet']
    assert detail['verdict']['hold'] == expected
    assert calls == live_reads + (['screen'] if expected is None else [])
    return detail, live_reads


@pytest.mark.parametrize('value', [frame(), frame(state=status('/tmp/' + 'x' * 116))], ids=['short', 'long'])
def test_fixed_and_live_settle_only_opaque_tools(monkeypatch, value):
    detail, reads = compare(monkeypatch, value, None)
    assert reads == ['record', 'screen']
    assert detail['record_hold'] == 'tools-unknown' and detail['verdict']['witness'] == 'record-and-screen'
    assert detail['background'] == dict(result='rest', first_failed='passed')


def test_double_wrap_still_holds_in_both_paths(monkeypatch):
    lines = rows(status=STATUS[:-1], tail='  ' + 'x' * 75)[1:]
    lines.insert(48, '  ' + 'y' * 14)
    detail, _ = compare(monkeypatch, '\n'.join(lines) + '\n', 'tools-unknown', size=(80, 50))
    assert detail['footer'] == dict(width=80, status=76, count=2, rows=[
        dict(cls='indented-2', cells=77), dict(cls='indented-2', cells=16)])
    assert detail['background'] == dict(result='none', first_failed='placeholder')


@pytest.mark.parametrize('value', [
    frame(state=status(effort='medium')), frame(wrapped='  continuation'),
    frame(box='different hint'), frame(box='draft'), frame(last='  short'),
])
def test_unproved_crew_frames_still_hold(monkeypatch, value):
    compare(monkeypatch, value, 'tools-unknown')


def test_named_work_still_holds(monkeypatch):
    compare(monkeypatch, frame(background=ONE), 'tools-pending')


@pytest.mark.parametrize('options', [
    dict(no_launch=True), dict(version='0.180.1'), dict(launch_pane='%8'), dict(launch_pid=123),
    dict(after=dict(width=81)), dict(after=dict(pid=123)), dict(after=dict(in_mode=True)), dict(after=lambda: None),
])
def test_fixed_and_live_leave_unbound_evidence_unknown(monkeypatch, options):
    compare(monkeypatch, frame(), 'tools-unknown', **options)


@pytest.mark.parametrize(('change', 'hold'), [
    (dict(turn_open=True), 'turn-open'), (dict(pending_tools=('exec',)), 'tools-pending'),
    (dict(queued=('next',)), 'queue-pending'), (dict(completed_turns=()), 'tools-unknown'),
])
def test_fixed_and_live_keep_independent_record_holds(monkeypatch, change, hold):
    _, reads = compare(monkeypatch, frame(), hold, state=replace(unread(), **change))
    assert reads == ['record']


def test_fixed_still_requires_its_own_last_rest(monkeypatch):
    detail, _ = compare(monkeypatch, frame(), None, again=frame(box='draft'))
    assert detail['first_failed'] == 'composer-not-at-rest'


def test_operator_uses_the_current_fixed_contract_and_original_spend(monkeypatch, tmp_path):
    tag, target, archive = release.AUTHORIZED[1]
    monkeypatch.setattr(release, '_target', lambda: target)
    ship = SimpleNamespace(runtime=tmp_path)
    with pytest.raises(release.Refused, match='no reviewed authorization'):
        release.qualify_authorized(ship, tag, archive[:8])
    row = dict(version=tag.removeprefix('rust-v'), target=target, release_identity='a' * 64, bundle_digest='b' * 64)
    pin = object()
    events = []

    def fixed(origin, scratch, candidate, campaign, **options):
        assert candidate == release.release(row, cases.contract())
        assert options['discovered'] is pin and options['reviewed_attempt'] is None
        claim = qualification._batch_claim(options['claimed_day'], options['consume'])
        events.append(candidate)
        claim(qualification.State({}, []), None, lambda state: events.append(state.result))
        return 'held'

    monkeypatch.setattr(qualification, 'qualify_fixed', fixed)
    result = release._qualify_once(ship, row, pin, '2032-04-05', lambda: events.append('spent'))
    assert result == 'held' and events == [release.release(row, cases.contract()), 'spent', 'attempting']
