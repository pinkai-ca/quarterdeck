"""A live model or effort change on a Claude Code version whose control is not bound is held at once by name
(ClaudeHarness.live_control_hold): by qd set before the service is asked, and by the service before it waits on the
seat's activity or makes a transport. The declaration stands, nothing is typed and nothing restarts the seat. The
bound 2.1.331 and 2.1.317 paths go on as before; every other adapter declares no such hold.

Generated stand-ins only: no live seat, program, account or tmux server is touched.
"""

from types import SimpleNamespace

import pytest

from quarterdeck import cli, recovery, service as servicemod
from quarterdeck.harness.claude import CONTROL_VERSIONS, ClaudeHarness
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.service import LIVE_DEFERRED as DEFERRED, Service

UNBOUND = ['2.1.357', '2.1.332', '2.1.316', None]
SETTINGS = [('model', 'claude-sonnet-5-5'), ('effort', 'high')]


def test_the_adapter_names_the_missing_binding_on_every_unbound_version_and_none_on_a_bound_one():
    harness = ClaudeHarness()
    for name, value in SETTINGS:
        control = harness.control(name)
        for version in UNBOUND:
            missing = harness.live_control_hold(control, value, version)
            assert missing is not None and f'no bound live {name} control' in missing
            assert (version or '(version unknown)') in missing and 'request, display, answer and confirmation' in missing
        for version in sorted(CONTROL_VERSIONS):
            assert harness.live_control_hold(control, value, version) is None, version


def test_no_other_adapter_declares_the_hold():
    from quarterdeck import harness as harnesses
    declared = [name for name in harnesses.NAMES if hasattr(harnesses.get(name), 'live_control_hold')]
    assert declared == ['claude']
    assert not hasattr(CodexHarness(), 'live_control_hold')


def stand_in(tmp_path, version, *, working=False, human=False, up=True):
    """A Claude crew seat whose activity, door and restart must not be reached while its change is held."""
    def untouched(what):
        def fail(*args, **kwargs):
            pytest.fail(f'a held change reached {what}')
        return fail

    launched = SimpleNamespace(pane='%synthetic', pid=101, at='2026-12-23T00:00:00+00:00', harness='claude',
                               version=version)
    return SimpleNamespace(
        name='worker', harness=ClaudeHarness(), session=SimpleNamespace(human=human), is_up=up,
        ship=SimpleNamespace(runtime=tmp_path, folder=tmp_path),
        spec=SimpleNamespace(pool_choices=(), model='claude-opus-5-5', model_mode='named', effort='medium',
                             effort_mode='named'),
        launched=lambda: launched, is_working=lambda: working if version in CONTROL_VERSIONS else untouched('activity')(),
        record=untouched('the record'), pane=untouched('the pane'), restart=untouched('a restart'),
        fresh=untouched('a fresh start'))


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(recovery, 'held', lambda seat: None)
    reached = []

    class Door:
        def __init__(self, seat):
            reached.append('door')

        def deliver(self, text, confirm=True):
            reached.append(text)
            return SimpleNamespace(result='synthetic stop before typing')

    monkeypatch.setattr(servicemod, 'Door', Door)
    return reached


@pytest.mark.parametrize('working', [False, True], ids=['idle', 'working'])
@pytest.mark.parametrize('version', UNBOUND, ids=lambda v: v or 'unknown')
@pytest.mark.parametrize('name, value', SETTINGS, ids=[name for name, _ in SETTINGS])
def test_the_service_holds_an_unbound_change_at_once_idle_or_working(tmp_path, quiet, name, value, version, working):
    owner = SimpleNamespace(request_path=tmp_path / 'synthetic.json', request_metadata={},
                            begin_model_control=lambda *a: pytest.fail('a held change began a transport'))
    result = Service.control(owner, stand_in(tmp_path, version, working=working), name, value)
    assert result.startswith(f'{name} held: Claude Code {version or "(version unknown)"} has no bound live {name} control')
    assert f'the ship file keeps {name}={value}, nothing is typed later and nothing restarts the seat: {DEFERRED}' in result
    assert 'qd restart' not in result and 'applies it' not in result, 'no unmeasured resumed effect is promised'
    assert quiet == [] and not hasattr(owner, 'request_wait'), 'no door, no wait: named at once'


def test_without_a_durable_owner_it_is_held_the_same(tmp_path, quiet):
    result = Service.control(None, stand_in(tmp_path, '2.1.357'), 'effort', 'high')
    assert result.startswith('effort held: Claude Code 2.1.357 has no bound live effort control') and quiet == []


@pytest.mark.parametrize('name, value', SETTINGS, ids=[name for name, _ in SETTINGS])
def test_bound_2_1_331_goes_on_to_its_request_bound_continuation(tmp_path, quiet, monkeypatch, name, value):
    from quarterdeck import idle
    monkeypatch.setattr(idle, 'reading', lambda seat: (SimpleNamespace(pending_tools=()), None))
    begun = []
    owner = SimpleNamespace(request_path=tmp_path / 'synthetic.json', request_metadata={},
                            begin_model_control=lambda seat, control, value, door: begun.append(control.name) or 'begun')
    assert Service.control(owner, stand_in(tmp_path, '2.1.331'), name, value) == 'begun'
    assert begun == [name] and quiet == ['door']


def test_2_1_317_effort_keeps_its_own_typed_path(tmp_path, quiet, monkeypatch):
    from quarterdeck import idle
    monkeypatch.setattr(idle, 'reading', lambda seat: (SimpleNamespace(pending_tools=()), None))
    seat = stand_in(tmp_path, '2.1.317')
    seat.pane = lambda: SimpleNamespace(id='%synthetic')
    result = Service.control(None, seat, 'effort', 'high')
    assert quiet == ['door', '/effort high'] and 'not typed again' in result


def test_a_bound_seat_still_waits_for_its_turn_to_end(tmp_path, quiet):
    owner = SimpleNamespace(request_path=tmp_path / 'synthetic.json', request_metadata={})
    assert Service.control(owner, stand_in(tmp_path, '2.1.331', working=True), 'model', 'claude-sonnet-5-5') is None
    assert owner.request_wait == ('turn-open', 'a turn is open') and quiet == []


def test_a_kept_continuation_is_still_its_own_launch_bindings_to_settle(tmp_path, quiet):
    resumed = []
    owner = SimpleNamespace(request_metadata={'control_confirmation': {}},
                            continue_model_control=lambda seat, name, value: resumed.append(name) or 'resumed')
    assert Service.control(owner, stand_in(tmp_path, '2.1.357'), 'model', 'claude-sonnet-5-5') == 'resumed'
    assert resumed == ['model'] and quiet == []


# -- qd set ----------------------------------------------------------------------------------------------------------


@pytest.fixture
def asked(monkeypatch):
    calls = []
    monkeypatch.setattr(cli.service, 'request', lambda runtime, kind, **data: calls.append((kind, data)) or 'queued')
    return calls


@pytest.mark.parametrize('version', UNBOUND, ids=lambda v: v or 'unknown')
@pytest.mark.parametrize('name, value', SETTINGS, ids=[name for name, _ in SETTINGS])
def test_qd_set_holds_an_unbound_change_by_name_and_asks_the_service_nothing(tmp_path, asked, name, value, version):
    seat = stand_in(tmp_path, version)
    result = cli.apply_control(seat.ship, seat, name, value)
    assert result.startswith(f'  {name} written; its live change is held: Claude Code')
    assert f'no bound live {name} control' in result
    assert result.endswith(f'nothing is typed later and nothing restarts worker: {DEFERRED}')
    assert 'qd restart' not in result, 'no unmeasured resumed effect is promised'
    assert asked == []


@pytest.mark.parametrize('version', sorted(CONTROL_VERSIONS))
def test_qd_set_hands_a_bound_change_to_the_service_as_before(tmp_path, asked, version):
    seat = stand_in(tmp_path, version)
    assert cli.apply_control(seat.ship, seat, 'model', 'claude-sonnet-5-5') == '  queued'
    assert [kind for kind, _ in asked] == ['control']


@pytest.mark.parametrize('version', UNBOUND, ids=lambda v: v or 'unknown')
def test_a_persons_seat_on_an_unbound_version_is_told_only_what_is_known_and_nothing_is_held(tmp_path, asked, version):
    seat = stand_in(tmp_path, version, human=True)
    result = cli.apply_control(seat.ship, seat, 'effort', 'high')
    assert result == (f"  effort written; the ship sends no controls into a human's session: {DEFERRED}, "
                      "or type /effort high there")
    assert 'held' not in result and 'qd restart' not in result and asked == []


@pytest.mark.parametrize('version', sorted(CONTROL_VERSIONS))
def test_a_persons_seat_on_a_bound_version_keeps_its_words(tmp_path, asked, version):
    seat = stand_in(tmp_path, version, human=True)
    assert cli.apply_control(seat.ship, seat, 'model', 'claude-sonnet-5-5') == (
        "  model written; the ship sends no controls into a human's session: qd restart worker applies it, "
        "or type /model claude-sonnet-5-5 there")
    assert asked == []


def test_a_persons_down_seat_keeps_its_words(tmp_path, asked):
    seat = stand_in(tmp_path, '2.1.357', human=True, up=False)
    assert cli.apply_control(seat.ship, seat, 'effort', 'high') == (
        "  effort written; the ship sends no controls into a human's session: qd restart worker applies it")
    assert asked == []


def test_qd_set_reads_the_running_version_once(tmp_path, asked, monkeypatch):
    seat = stand_in(tmp_path, '2.1.357')
    reads = []
    real = seat.harness.running_version
    monkeypatch.setattr(seat.harness, 'running_version', lambda s: reads.append(s.name) or real(s))
    cli.apply_control(seat.ship, seat, 'model', 'claude-sonnet-5-5')
    assert reads == ['worker']


def test_another_adapters_live_words_are_unchanged(tmp_path, asked):
    seat = stand_in(tmp_path, '9.9.9')
    seat.harness = CodexHarness()
    seat.launched = lambda: SimpleNamespace(pane='%synthetic', pid=101, at='2026-12-23T00:00:00+00:00',
                                            harness='codex', version='9.9.9')
    assert cli.apply_control(seat.ship, seat, 'model', 'synthetic-model') == (
        "  model written; worker's program has no measured live form of model=synthetic-model: "
        "a fresh start of worker takes it, and a resumed conversation may keep its own")
    assert asked == []


def test_a_down_seat_keeps_its_words(tmp_path, asked):
    seat = stand_in(tmp_path, '2.1.357', up=False)
    assert cli.apply_control(seat.ship, seat, 'model', 'claude-sonnet-5-5') == \
        '  model written; worker is down, so qd up worker applies it'
    assert asked == []


# -- one up reading decides the whole outcome ---------------------------------------------------------------------


def flickering(seat, *readings):
    """SEAT whose is_up gives READINGS in turn, then the last one again; every reading is counted."""
    taken = []

    def is_up(_self):
        value = readings[min(len(taken), len(readings) - 1)]
        taken.append(value)
        return value

    fields = {key: value for key, value in vars(seat).items() if key != 'is_up'}
    changing = type('Changing', (SimpleNamespace,), {'is_up': property(is_up)})(**fields)
    return changing, taken


@pytest.mark.parametrize('readings', [(True, False), (False, True), (True, True), (False, False)],
                         ids=['up then down', 'down then up', 'up', 'down'])
@pytest.mark.parametrize('version', UNBOUND, ids=lambda v: v or 'unknown')
def test_a_missing_binding_never_files_whatever_the_pane_does_next(tmp_path, asked, version, readings):
    seat, taken = flickering(stand_in(tmp_path, version), *readings)
    result = cli.apply_control(seat.ship, seat, 'effort', 'high')
    assert asked == [] and len(taken) == 1, 'one reading, and nothing filed'
    if readings[0]:
        assert result.startswith('  effort written; its live change is held:')
    else:
        assert result == '  effort written; worker is down, so qd up worker applies it'


@pytest.mark.parametrize('readings', [(True, False), (False, True)], ids=['up then down', 'down then up'])
def test_a_persons_seat_is_decided_on_its_first_reading(tmp_path, asked, readings):
    seat, taken = flickering(stand_in(tmp_path, '2.1.357', human=True), *readings)
    result = cli.apply_control(seat.ship, seat, 'model', 'claude-sonnet-5-5')
    assert asked == [] and len(taken) == 1
    if readings[0]:
        assert result == (f"  model written; the ship sends no controls into a human's session: {DEFERRED}, "
                          "or type /model claude-sonnet-5-5 there")
    else:
        assert result == "  model written; the ship sends no controls into a human's session: qd restart worker applies it"


@pytest.mark.parametrize('readings', [(True, False), (False, True)], ids=['up then down', 'down then up'])
def test_a_bound_version_files_only_when_its_one_reading_is_up(tmp_path, asked, readings):
    seat, taken = flickering(stand_in(tmp_path, '2.1.331'), *readings)
    result = cli.apply_control(seat.ship, seat, 'model', 'claude-sonnet-5-5')
    assert len(taken) == 1
    if readings[0]:
        assert result == '  queued' and [kind for kind, _ in asked] == ['control'], 'the service checks it live again'
    else:
        assert result == '  model written; worker is down, so qd up worker applies it' and asked == []
