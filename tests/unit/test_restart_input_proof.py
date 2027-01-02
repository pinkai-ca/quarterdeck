"""A hand restart or fresh start reads what waits in the seat's program before it ends it (end_proof).

Generated stand-ins only: a synthetic ship, synthetic records and a stand-in tmux whose pane is a dictionary entry.
No live seat, program, account or tmux server is touched. Each test names the route it drives and the state the
program is in; where input waits or cannot be ruled out, the act holds, the old window is never closed, and the
launch and the record are as they were.
"""

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import cli, compaction, credential, delivery_hold, end_proof, handoff_refresh, post, provenance, quota
from quarterdeck import request_queue, seat as seatmod, service, servicectl, write_bound
from quarterdeck.harness import queue_witness, record_file
from quarterdeck.harness.claude import ClaudeHarness
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.synthetic_record import ClaudeShape, CodexShape
from quarterdeck.harness.types import Screen
from quarterdeck.seat import Launched, Seat
from quarterdeck.service import Service
from quarterdeck.ship import ShipError, load
from quarterdeck.tmux import Pane

from .test_codex_180_queue_reader import capture as crew_capture  # the measured crew rows


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures' / 'codex' / '0.166.0'
RESTING = Screen('', '', working=False)
SESSION = 'synthetic-restart-input-session'

# The approved words, asserted exactly.
HELD = 'worker: {undone}; it stays running and this request changed nothing. {why}.'
LOOK = ' It needs you to look: qd watch worker shows what can be read.'
SETTLE = ' Ask again when it has settled.'
DRAFT = {'restart': 'A draft is in its box; a restart now would lose it',
         'fresh': 'A draft is in its box; a fresh start now would lose it'}
BUSY = 'It is busy with a turn, or the ship cannot tell whether it is, so input may be waiting'
UNREAD = 'Its conversation record cannot be read, so input may be waiting in its program'
INSTANT = 'worker: anything typed in the last instant before its program ended, a draft included, could not be kept'
SCREEN_ONLY = ('so only its screen could be checked, and it showed nothing waiting; input its program held without '
               'showing it could not be kept')
TOO_LARGE = f'worker: its conversation had grown too large for the ship to read, {SCREEN_ONLY}'
NO_RECORD = f'worker: it had no conversation record, {SCREEN_ONLY}'
UNDONE = {'restart': 'not restarted', 'fresh': 'not started fresh'}


def held_line(verb, why, tail=LOOK):
    return HELD.format(undone=UNDONE[verb], why=why) + tail


def ship_with(tmp_path, harness, provider, human=False, refresh=False, threshold=False):
    (tmp_path / 'ship.toml').write_text(f'''[ship]
name="synthetic"
[pools.only]
provider="{provider}"
[sessions.crew]
human={'true' if human else 'false'}
[seats.worker]
session="crew"
harness="{harness}"
model="synthetic-model"
pool="only"
{'refresh = true' if refresh else ''}
{'fresh_after_compactions = 2' if threshold else ''}
[seats.desk]
session="crew"
role="desk"
harness="{harness}"
model="synthetic-model"
pool="only"
''')
    return load(tmp_path)


def stand_in(tmp_path, monkeypatch, *, harness='claude', human=False, version='synthetic', rows=24,
             refresh=False, threshold=False):
    """A seat whose program runs in a stand-in pane, its record's last turn closed and its screen at rest."""
    provider = 'anthropic' if harness == 'claude' else 'openai'
    ship = ship_with(tmp_path, harness, provider, human=human, refresh=refresh, threshold=threshold)
    live = {'pane': Pane('%1', 'crew', 'worker', 101, 80, rows, False, False, None), 'killed': [],
            'screens': [RESTING], 'text': '', 'alive': False}

    def kill_window(ident, *, expected_pid=None):
        live['killed'].append(ident)
        live['pane'] = None

    def capture(*args, **kwargs):
        return live['text']

    tmux = SimpleNamespace(pane=lambda ident: live['pane'] if live['pane'] and live['pane'].id == ident else None,
                           kill_window=kill_window, capture=capture)
    seat = Seat(ship, ship.seat('worker'), tmux)
    seat.home.mkdir(parents=True)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    shape = ClaudeShape if harness == 'claude' else CodexShape
    source = shape(seat.home, tmp_path, SESSION, 'synthetic-model')
    source.begin('old synthetic input', 'synthetic-model', 'high')
    source.end('old synthetic reply')
    Launched('%1', 101, (post.now() - timedelta(minutes=1)).isoformat(), 'only', SESSION,
             [harness], version, harness, start='1',
             provider_route=provenance.provider_route(seat.pool)).write(seat.trusted / 'launch.json')
    (seat.trusted / 'record').write_text(str(source.path))
    seat.record()
    launches = []

    def open_window(argv, env, path, attempt=None):
        launches.append(argv)
        live['pane'] = Pane(f'%{len(launches) + 1}', 'crew', 'worker', 101 + len(launches), 80, rows,
                            False, False, None)
        live['screens'] = [RESTING]
        if harness == 'claude' and '--session-id' in argv:
            record = ClaudeShape(seat.home, tmp_path, argv[argv.index('--session-id') + 1], 'synthetic-model')
        elif harness == 'codex' and 'resume' not in argv:
            record = CodexShape(seat.home, tmp_path, f'synthetic-new-{len(launches)}', 'synthetic-model')
        else:
            record = source
        bound = record_file.bound_of(record.path, harness)
        if not record.path.exists() or record.path.stat().st_size <= bound:
            record.begin('new synthetic input', 'synthetic-model', 'high')
            record.end('new synthetic reply')
        return live['pane']

    def screen(adapter_self, text):
        if live['text']:
            return real_screen[harness](adapter_self, text)
        shown = live['screens'][0]
        if len(live['screens']) > 1:
            live['screens'].pop(0)
        return shown

    real_screen = {'claude': ClaudeHarness.screen, 'codex': CodexHarness.screen}
    monkeypatch.setattr(credential, 'reseed', lambda *a, **k: [])
    monkeypatch.setattr(seat, '_open_window', open_window)
    monkeypatch.setattr(seat, '_survives', lambda *a: None)
    monkeypatch.setattr(seatmod.shutil, 'which', lambda *a, **k: '/usr/bin/sh')
    monkeypatch.setattr(seatmod, 'process_start', lambda pid: str(pid))
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: live['alive'])
    for adapter in (ClaudeHarness, CodexHarness):
        monkeypatch.setattr(adapter, 'version', lambda self: version)
        monkeypatch.setattr(adapter, 'screen', screen)
        monkeypatch.setattr(adapter, 'usage', lambda *a: pytest.fail('test queried a real provider'))
    monkeypatch.setattr(service, 'seats', lambda *a: [seat])
    monkeypatch.setattr(service, 'alive', lambda *a: False)
    monkeypatch.setattr(service.machine, 'processes', lambda: {})
    monkeypatch.setattr(quota, 'refresh', lambda *a: None)
    monkeypatch.setattr(quota, 'refresh_declared', lambda *a: None)
    monkeypatch.setattr(cli, 'seat_of', lambda ship_, name: seat)
    monkeypatch.setattr(service, 'request_counted', counted_by_service(ship, seat, monkeypatch))
    return SimpleNamespace(seat=seat, ship=ship, source=source, live=live, launches=launches)


def counted_by_service(ship, seat, monkeypatch):
    """qd fresh files a counted start with the service alone. Here the client is the real one
    (servicectl.request_counted, with the contract qd fresh gives it) and the service is a real one on this stand-in
    seat: once the request is filed or joined, one service pass takes it before the client reads its answer. The pass
    stands in for the service process's own timing alone; nothing is started by the client."""
    real_request, real_file = servicectl.request_counted, request_queue.file_counted

    def filing(runtime, data, context, **kwargs):
        state, found = real_file(runtime, data, context, **kwargs)
        if state != 'settled':
            svc = Service(ship, seat.tmux)
            try:
                monkeypatch.setattr(svc, 'seat', lambda _name: seat)
                svc.requests()
            finally:
                svc.ledger.close()
        return state, found

    def request_counted(runtime, data, context, **kwargs):
        with monkeypatch.context() as during:
            during.setattr(request_queue, 'file_counted', filing)
            during.setattr(servicectl, 'alive', lambda *a: True)
            during.setattr(servicectl, 'stale', lambda *a: False)
            return real_request(runtime, data, context, wait=0, **kwargs)
    return request_counted


@pytest.fixture
def claude_seat(tmp_path, monkeypatch):
    return stand_in(tmp_path, monkeypatch)


@pytest.fixture
def person_seat(tmp_path, monkeypatch):
    return stand_in(tmp_path, monkeypatch, human=True)


def held_unchanged(r, act, *words, appended=False):
    """The act holds with its words; the old window was never closed; its launch and record are as they were
    (``appended``: the test itself added to the record during the act, and nothing before that was changed)."""
    launch = (r.seat.trusted / 'launch.json').read_bytes()
    record = r.source.path.read_bytes()
    with pytest.raises(end_proof.Held) as held:
        act()
    text = str(held.value)
    assert 'it stays running and this request changed nothing' in text
    for word in words:
        assert word in text
    assert 'qd down' not in text and 'qd up' not in text
    assert r.live['killed'] == [] and r.launches == []
    assert (r.seat.trusted / 'launch.json').read_bytes() == launch
    after = r.source.path.read_bytes()
    assert after.startswith(record) and len(after) > len(record) if appended else after == record
    return text


def direct_restart(r):
    return lambda: cli.relaunch(r.ship, 'worker', resume=True)


def direct_fresh(r):
    return lambda: cli.relaunch(r.ship, 'worker', resume=False)


def service_fresh(r):
    """The counted start dispatched by the real service from its published request, filed with the context qd fresh
    gives it and read with qd fresh's contract for an idle seat, past the CLI's own choices. A client never starts
    a counted handoff itself; that refusal has its own test (test_counted_client_fresh)."""
    candidate, why = handoff_refresh.explicit_handoff(r.seat, post.Store(r.ship.runtime))
    assert candidate is not None, why
    return service.request_counted(r.ship.runtime, dict(seat='worker', resume=False), dict(
        caller=None, origin=request_queue.launch_binding(r.seat), expected_handoff=candidate[1].id,
        counted_request=candidate[0].id, counted_record=handoff_refresh.joined_record(r.seat)), direct=True)


ROUTES = {'qd restart': direct_restart, 'qd fresh': direct_fresh}


# -- nothing waits: the act goes ahead as before ------------------------------------------------------------------

@pytest.mark.parametrize('route', ROUTES)
def test_a_program_with_nothing_waiting_is_ended_and_relaunched(claude_seat, route):
    r = claude_seat
    proof = ROUTES[route](r)()
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1
    assert 'could not be kept' not in proof  # a crew seat: no person's typing to warn of


def test_a_person_seat_with_nothing_waiting_restarts_and_says_what_no_reading_keeps(person_seat):
    r = person_seat
    proof = r.seat.restart()
    assert r.live['killed'] == ['%1']
    assert INSTANT in proof.splitlines()


def test_a_dead_program_relaunches_as_before(claude_seat):
    r = claude_seat
    r.source.queued('typed into a program that has since died')
    r.live['pane'] = replace(r.live['pane'], dead=True)
    r.seat.restart()
    assert len(r.launches) == 1


def test_a_program_alive_without_its_window_holds(claude_seat):
    r = claude_seat
    r.live['pane'] = None
    r.live['alive'] = True
    held_unchanged(r, r.seat.restart, 'window cannot be read')


# -- input waits or cannot be ruled out: every hand route holds ------------------------------------------------------

@pytest.mark.parametrize('route', ROUTES)
def test_a_typed_input_queued_in_the_record_holds(claude_seat, route):
    r = claude_seat
    r.source.queued('typed by a person after the turn ended')
    held_unchanged(r, ROUTES[route](r), 'Input is waiting in its program', 'qd watch worker')


@pytest.mark.parametrize('route', ROUTES)
def test_input_shown_only_on_the_screen_holds(claude_seat, route):
    r = claude_seat
    r.live['screens'] = [Screen('', '', working=False, queued=1)]
    held_unchanged(r, ROUTES[route](r), 'Its screen shows input waiting')


@pytest.mark.parametrize('route', ROUTES)
def test_a_draft_in_the_box_holds(claude_seat, route):
    r = claude_seat
    r.live['screens'] = [Screen('', 'half a sentence', working=False)]
    verb = 'restart' if route == 'qd restart' else 'fresh'
    text = held_unchanged(r, ROUTES[route](r), DRAFT[verb])
    assert text == held_line(verb, DRAFT[verb])
    assert 'clear' not in text  # the draft may be a person's own: never told to clear it


@pytest.mark.parametrize('screen, words', [
    (Screen('', None), 'Its box cannot be read'),
    (Screen('', '', unknown='an unmeasured frame'), 'cannot be read from its screen'),
])
def test_a_screen_that_cannot_be_read_holds(claude_seat, screen, words):
    r = claude_seat
    r.live['screens'] = [screen]
    held_unchanged(r, direct_restart(r), words)


def test_an_unresolved_queue_holds_with_its_reason(claude_seat, monkeypatch):
    r = claude_seat
    reader = ClaudeHarness.state
    monkeypatch.setattr(ClaudeHarness, 'state', lambda self, record: replace(
        reader(record), queue_error='task notification queue unresolved'))
    held_unchanged(r, r.seat.restart, 'cannot be settled (task notification queue unresolved)', 'may be waiting')


def test_a_missing_record_holds(claude_seat, monkeypatch):
    r = claude_seat
    monkeypatch.setattr(Seat, 'record', lambda self: None)
    # a restart first needs its conversation, and that existing hold answers before this proof; a fresh start does not.
    # A crew seat with no record has no word that starts it fresh on its screen alone: it holds.
    held_unchanged(r, r.seat.fresh, 'no joined record')


def past_bound(r, monkeypatch):
    """The record grows one byte past its reader's bound: it is never read again."""
    bound = r.source.path.stat().st_size
    monkeypatch.setattr(record_file, 'CLAUDE_STREAM_BOUND', bound)
    with r.source.path.open('r+b') as stream:
        stream.truncate(bound + 1)


SCREEN_SHOWS = {
    'a queue': (Screen('', '', working=False, queued=1), 'Its screen shows input waiting'),
    'a draft': (Screen('', 'half a sentence', working=False), DRAFT['fresh']),
    'a dialog': (Screen('', None), 'Its box cannot be read'),
    'working': (Screen('', '', working=True), 'not at rest'),
    'an unknown frame': (Screen('', '', unknown='an unmeasured frame'), 'cannot be read from its screen'),
}


@pytest.mark.parametrize('fixture', ['claude_seat', 'person_seat'])
def test_a_fresh_start_past_its_readers_bound_rests_on_two_agreeing_screens_and_names_the_record(
        fixture, request, monkeypatch):
    """qd fresh is the word for a conversation that outgrew its reader, whose record never becomes readable: a fresh
    start whose screen is read twice at rest, its box empty and nothing queued, goes ahead and says what the record
    could not show. The ship's own fresh start of an oversized seat (fresh_handoff) is not this route and is unchanged."""
    r = request.getfixturevalue(fixture)
    past_bound(r, monkeypatch)
    readings = []
    real = end_proof.read
    monkeypatch.setattr(end_proof, 'read', lambda seat, verb: readings.append(real(seat, verb)) or readings[-1])
    proof = r.seat.fresh()
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1
    assert TOO_LARGE in proof.splitlines()
    assert [reading.blind for reading in readings] == [end_proof.PAST_BOUND] * 2
    assert all(reading.record is None and reading.state is None for reading in readings)


@pytest.mark.parametrize('shows', SCREEN_SHOWS)
def test_a_fresh_start_past_its_readers_bound_holds_what_its_screen_shows(claude_seat, monkeypatch, shows):
    r = claude_seat
    past_bound(r, monkeypatch)
    screen, words = SCREEN_SHOWS[shows]
    r.live['screens'] = [screen]
    held_unchanged(r, r.seat.fresh, words)


def test_a_fresh_start_past_its_readers_bound_holds_two_screens_that_differ(claude_seat, monkeypatch):
    r = claude_seat
    past_bound(r, monkeypatch)
    r.live['screens'] = [RESTING, Screen('', 'x', working=False), RESTING]
    held_unchanged(r, r.seat.fresh, 'changed while it was read')


def test_a_restart_past_its_readers_bound_still_holds(claude_seat, monkeypatch):
    """A restart keeps the conversation it cannot read: an oversized record holds it, whatever the screen shows."""
    r = claude_seat
    past_bound(r, monkeypatch)
    assert held_unchanged(r, r.seat.restart, UNREAD) == held_line('restart', UNREAD)


@pytest.mark.parametrize('gone', ['unjoined', 'deleted'])
def test_a_person_fresh_start_with_no_record_rests_on_two_agreeing_screens_and_names_it(
        person_seat, monkeypatch, gone):
    r = person_seat
    if gone == 'unjoined':
        monkeypatch.setattr(Seat, 'record', lambda self: None)
    else:
        r.source.path.unlink()
    proof = r.seat.fresh()
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1
    assert NO_RECORD in proof.splitlines() and INSTANT in proof.splitlines()


@pytest.mark.parametrize('shows', SCREEN_SHOWS)
def test_a_person_fresh_start_with_no_record_holds_what_its_screen_shows(person_seat, monkeypatch, shows):
    r = person_seat
    monkeypatch.setattr(Seat, 'record', lambda self: None)
    screen, words = SCREEN_SHOWS[shows]
    r.live['screens'] = [screen]
    held_unchanged(r, r.seat.fresh, words)


def test_a_person_restart_with_no_record_still_holds(person_seat, monkeypatch):
    r = person_seat
    monkeypatch.setattr(Seat, 'record', lambda self: None)
    launch = (r.seat.trusted / 'launch.json').read_bytes()
    with pytest.raises(seatmod.ShipError):
        r.seat.restart()
    assert r.live['killed'] == [] and r.launches == [] and (r.seat.trusted / 'launch.json').read_bytes() == launch


def test_two_screen_captures_that_differ_hold(claude_seat):
    r = claude_seat
    r.live['screens'] = [RESTING, Screen('', 'x', working=False), RESTING]
    held_unchanged(r, r.seat.restart, 'changed while it was read', 'Ask again when it has settled')


def test_a_record_and_screen_that_disagree_hold(claude_seat):
    r = claude_seat
    r.live['screens'] = [Screen('', '', working=True)]
    held_unchanged(r, r.seat.restart, 'disagree')


def test_a_person_typed_input_survives_a_restart_and_a_fresh_start(person_seat):
    r = person_seat
    r.source.queued("the Admiral's own words, typed while the turn ended")
    held_unchanged(r, r.seat.restart, 'Input is waiting')
    held_unchanged(r, r.seat.fresh, 'Input is waiting', 'not started fresh')
    assert "the Admiral's own words" in r.source.path.read_text()


# -- the final proof: what changes while the act prepares, and between its two readings -------------------------------------------

@pytest.mark.parametrize('verb', ['restart', 'fresh'])
def test_input_queued_while_the_act_prepares_holds_at_the_last_step(claude_seat, monkeypatch, verb):
    r = claude_seat
    observe = Seat._observe_selection

    def typed_meanwhile(self, *args, **kwargs):
        r.source.queued('typed while the restart prepared its new launch')
        return observe(self, *args, **kwargs)

    monkeypatch.setattr(Seat, '_observe_selection', typed_meanwhile)
    held_unchanged(r, getattr(r.seat, verb), 'Input is waiting in its program', appended=True)


@pytest.mark.parametrize('verb', ['restart', 'fresh'])
def test_a_turn_taken_between_the_two_readings_holds(claude_seat, monkeypatch, verb):
    """Nothing waits at either reading, but the program took an input between them: they differ, so it holds."""
    r = claude_seat
    read = end_proof.read
    calls = []

    def answered_meanwhile(seat, verb_):
        reading = read(seat, verb_)
        if not calls:
            r.source.begin('typed and taken between the readings', 'synthetic-model', 'high')
            r.source.end('a reply between the readings')
        calls.append(reading)
        return reading

    monkeypatch.setattr(end_proof, 'read', answered_meanwhile)
    held_unchanged(r, getattr(r.seat, verb), 'changed while it was read', 'Ask again when it has settled',
                   appended=True)
    assert len(calls) == 2


def test_a_draft_typed_just_before_the_end_holds(claude_seat, monkeypatch):
    r = claude_seat
    retire = Seat._retire_window
    reached = []

    def draft_then_retire(self, launched):
        reached.append(True)
        return retire(self, launched)

    monkeypatch.setattr(Seat, '_retire_window', draft_then_retire)
    link = seatmod.Seat._down

    def draft_at_down(self, relaunch=False):
        r.live['screens'] = [Screen('', 'typed at the last moment', working=False)]
        return link(self, relaunch)

    monkeypatch.setattr(Seat, '_down', draft_at_down)
    held_unchanged(r, r.seat.restart, DRAFT['restart'])
    assert reached == []  # the final proof runs before the window is retired


def test_the_final_proof_runs_once_for_the_act_and_never_for_a_later_down(claude_seat):
    r = claude_seat
    r.seat.restart()
    assert getattr(r.seat, '_end_proof', None) is None
    r.live['screens'] = [Screen('', 'a draft in the new launch', working=False)]
    assert 'down' in r.seat.down()  # qd down is not this change's route: unchanged


# -- every hand route reaches the one final proof ----------------------------------------------------------------

def test_the_pin_restart_branch_reaches_the_final_proof(claude_seat, monkeypatch):
    r = claude_seat

    def strict_restart(self, program, digest):
        with self._scoped_destination(resume=True):
            return self._relaunch_down()

    monkeypatch.setattr(Seat, '_strict_restart', strict_restart)
    r.live['screens'] = [RESTING, RESTING, Screen('', '', working=False, queued=1)]
    held_unchanged(r, lambda: r.seat.restart(strict=('claude', '0' * 64)), 'Its screen shows input waiting')


def test_the_off_wall_move_inside_a_restart_reaches_the_final_proof(claude_seat, monkeypatch):
    r = claude_seat

    def off_wall(self, *, resume):
        with self._scoped_destination(resume=resume):
            return self._relaunch_down()

    monkeypatch.setattr(Seat, '_relaunch_off_wall', off_wall)
    r.live['screens'] = [RESTING, RESTING, Screen('', '', working=False, queued=1)]
    held_unchanged(r, r.seat.restart, 'Its screen shows input waiting')


def test_the_services_relaunch_holds_input_its_idle_reading_cannot_see(claude_seat, monkeypatch):
    r = claude_seat
    svc = Service(r.ship, r.seat.tmux)
    try:
        r.live['screens'] = [Screen('', '', working=False, queued=1)]
        held_unchanged(r, lambda: svc.relaunch(r.seat, True), 'Its screen shows input waiting')
        held_unchanged(r, lambda: svc.relaunch(r.seat, False), 'not started fresh')
    finally:
        svc.ledger.close()


def test_automatic_recoveries_keep_their_own_rules(claude_seat):
    """Refusal, the drill and the sign-in resume run under end_proof.automatic: Stage 1 leaves their routes as they are."""
    r = claude_seat
    r.live['screens'] = [Screen('', '', working=False, queued=1)]
    with end_proof.automatic():
        r.seat.fresh()
    assert r.live['killed'] == ['%1']


# -- programs whose queue the ship cannot read --------------------------------------------------------------------

def test_a_program_that_does_not_show_its_queue_holds_and_says_the_risk_stays(claude_seat, monkeypatch):
    r = claude_seat
    launched = r.seat.launched()
    monkeypatch.setattr(Seat, 'launched', lambda self: replace(launched, harness='antigravity'))
    monkeypatch.setattr(type(r.seat.harness), 'name', 'antigravity')
    text = held_unchanged(r, lambda: end_proof.require(r.seat, 'restart'), 'does not show whether input is waiting',
                          'not closed for its program')
    assert 'qd watch' not in text


# -- Codex 0.166.0: its exact running executable, and its preview above the composer --------------------------------

@pytest.fixture
def codex_seat(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch, harness='codex', version=queue_witness.CODEX_VERSION)
    r.live['text'] = (FIXTURES / 'idle.txt').read_text()
    monkeypatch.setattr(queue_witness, 'executables', lambda launched: ((4242, (1, 2, 3, 4, 5)),))
    return r


def test_codex_0_166_0_at_rest_on_its_proved_executable_restarts(codex_seat):
    r = codex_seat
    proof = r.seat.restart()
    assert r.live['killed'] == ['%1']
    assert 'input left in another Codex thread of the seat cannot be checked' in proof


@pytest.mark.parametrize('fixture, words', [
    ('model-picker.txt', 'Its box cannot be read'),
    ('working.txt', 'may be waiting'),
    ('paste-6-lines-shown.txt', 'A draft is in its box'),
])
def test_codex_screens_that_do_not_prove_nothing_waits_hold(codex_seat, fixture, words):
    r = codex_seat
    r.live['text'] = (FIXTURES / fixture).read_text()
    held_unchanged(r, r.seat.restart, words)


@pytest.mark.parametrize('header', queue_witness.CODEX_PREVIEW)
def test_codex_preview_of_waiting_input_holds(codex_seat, header):
    r = codex_seat
    lines = (FIXTURES / 'idle.txt').read_text().rstrip('\n').split('\n')
    at = len(lines) - 4  # the composer row: the preview is drawn just above it
    r.live['text'] = '\n'.join(lines[:at - 3] + [f'• {header}', '  ↳ a synthetic queued line', ''] + lines[at:]) + '\n'
    held_unchanged(r, r.seat.restart, 'Its screen shows input waiting')


def test_codex_on_a_pane_shorter_than_measured_holds(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch, harness='codex', version=queue_witness.CODEX_VERSION, rows=20)
    r.live['text'] = (FIXTURES / 'idle.txt').read_text()
    monkeypatch.setattr(queue_witness, 'executables', lambda launched: ((4242, (1, 2, 3, 4, 5)),))
    held_unchanged(r, r.seat.restart, 'shorter than the 24 rows')


def test_codex_whose_running_executable_is_not_proved_holds(codex_seat, monkeypatch):
    r = codex_seat
    monkeypatch.setattr(queue_witness, 'executables', lambda launched: None)
    held_unchanged(r, r.seat.restart, 'not proved to be Codex 0.166.0')


def test_codex_of_another_version_holds(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch, harness='codex', version='0.172.0')
    r.live['text'] = (FIXTURES / 'idle.txt').read_text()
    held_unchanged(r, r.seat.restart, 'Codex 0.172.0',
                   'only Codex 0.166.0 and Codex 0.177.1 and Codex 0.180.0 have been read')


def test_the_executable_proof_reads_the_bytes_the_process_runs(tmp_path, monkeypatch):
    """A process whose executable is not the measured release's bytes is not proved; nor is one replaced since."""
    from quarterdeck import jail_end
    fake = tmp_path / 'codex'
    fake.write_bytes(b'not the release')
    monkeypatch.setattr(jail_end, 'snapshot', lambda launched: {7: '1'})
    links = {'/proc/7/exe': str(fake)}
    real_readlink, real_stat = queue_witness.os.readlink, queue_witness.os.stat
    monkeypatch.setattr(queue_witness.os, 'readlink', lambda path: links.get(path) or real_readlink(path))
    monkeypatch.setattr(queue_witness.os, 'stat', lambda path, *a, **k: real_stat(links.get(path, path), *a, **k))
    monkeypatch.setattr(queue_witness, 'open', lambda path, mode: open(links.get(path, path), mode), raising=False)
    launched = SimpleNamespace(version=queue_witness.CODEX_VERSION)
    assert queue_witness.executables(launched) is None
    links['/proc/7/exe'] = str(fake) + ' (deleted)'
    assert queue_witness.executables(launched) is None
    links['/proc/7/exe'] = str(tmp_path / 'bwrap')
    assert queue_witness.executables(launched) is None  # no Codex process runs: nothing is proved


# -- Codex 0.177.1: the record first, the ship's own unsettled deliveries, two readings a settle apart ---------------
# Its screen forms are read in test_codex_177_queue_witness; here the witness's preview reading passes, so that only
# the record-first steps decide.

@pytest.fixture
def codex_177_seat(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch, harness='codex', version=queue_witness.CODEX_177, rows=77)
    r.live['text'] = (FIXTURES / 'idle.txt').read_text()
    monkeypatch.setattr(queue_witness, 'executables', lambda launched: ((4242, (1, 2, 3, 4, 5)),))
    monkeypatch.setattr(queue_witness, 'preview', lambda *args: None)
    r.sleeps = []
    monkeypatch.setattr(end_proof, 'time', SimpleNamespace(sleep=r.sleeps.append))
    return r


def journals(monkeypatch, *found, error=None):
    from quarterdeck import pending

    def active(seat, include_terminal=False):
        if error is not None:
            raise error
        return [SimpleNamespace(same_launch=lambda seat, same=same: same) for same in found]
    monkeypatch.setattr(pending, 'active', active)


def test_codex_0_177_1_with_nothing_unsettled_restarts_after_two_readings_a_settle_apart(codex_177_seat, monkeypatch):
    r = codex_177_seat
    journals(monkeypatch, False)  # a journal of an earlier launch is not this program's
    proof = r.seat.restart()
    assert r.live['killed'] == ['%1']
    assert r.sleeps and set(r.sleeps) == {queue_witness.SETTLE_SECONDS}
    assert 'input left in another Codex thread of the seat cannot be checked' in proof


def test_codex_0_177_1_with_an_unsettled_delivery_of_its_launch_holds(codex_177_seat, monkeypatch):
    journals(monkeypatch, True)
    held_unchanged(codex_177_seat, codex_177_seat.seat.restart, 'not yet settled by its record')


def test_codex_0_177_1_whose_deliveries_cannot_be_read_holds(codex_177_seat, monkeypatch):
    from quarterdeck.harness.json_record import RecordError
    journals(monkeypatch, error=RecordError('generated unreadable journal'))
    held_unchanged(codex_177_seat, codex_177_seat.seat.restart, 'pending deliveries cannot be read')


def test_codex_0_177_1_with_an_open_turn_holds(codex_177_seat, monkeypatch):
    r = codex_177_seat
    journals(monkeypatch)
    r.source.begin('a turn still running', 'synthetic-model', 'high')
    held_unchanged(r, r.seat.restart, 'may be waiting')


def test_codex_0_166_0_keeps_its_readings_without_a_settle(codex_seat, monkeypatch):
    sleeps = []
    monkeypatch.setattr(end_proof, 'time', SimpleNamespace(sleep=sleeps.append))
    codex_seat.seat.restart()
    assert codex_seat.live['killed'] == ['%1'] and sleeps == []


# -- the approved words for an open turn ------------------------------------------------------------------------------

@pytest.mark.parametrize('verb', ['restart', 'fresh'])
def test_an_open_turn_holds_with_the_approved_words(claude_seat, verb):
    r = claude_seat
    r.source.begin('a turn still running', 'synthetic-model', 'high')
    assert held_unchanged(r, getattr(r.seat, verb), BUSY) == held_line(verb, BUSY, SETTLE)


# -- a fresh start on the seat's handoff that counts (the refresh rule's own check) ------------------------------------

def handed_off(r, *, stale=False, finish=True, clearance='current', legacy=False):
    """The refresh request, and the seat's answer in one turn: its handoff to itself and its report to ship. ``stale``:
    a later turn after them, which the refresh rule's own check calls stale."""
    store = post.Store(r.ship.runtime)
    person = r.seat.session.human
    if r.seat.spec.fresh_after_compactions:
        body = compaction.LEGACY_THRESHOLD_BODY if legacy else compaction.THRESHOLD_BODY
        request = store.new('order', post.SHIP, 'worker', body)
        data = compaction.new()
        data.update(count=2, request=request.to_json())
        compaction.save(r.ship.runtime, 'worker', data)
        owner = 'compaction'
    else:
        request = store.new('order', 'operator', 'worker', handoff_refresh.request_text(person),
                            subject=handoff_refresh.SUBJECT)
        owner = 'refresh'
    r.source.begin(request.body, 'synthetic-model', 'high')
    handoff = store.new('order', 'worker', 'worker', 'synthetic handoff: next steps', re=request.id)
    assert delivery_hold.arm(r.ship.runtime, store, handoff, request, owner=owner, operator='operator', now=post.now())
    statement = ('\n'.join(f'{kind}: none open' for kind in handoff_refresh.OFFICE) if person else
                 'Protected work: none open\nHanded on: none')
    if owner == 'refresh':
        store.new('report', 'worker', post.SHIP, f'Handoff: {handoff.id}\n{statement}', re=request.id)
    elif clearance is not None:
        body = f'Handoff: {handoff.short}\nProtected work: none open'
        if clearance == 'automatic only':
            body = compaction.ATTESTATION_BODY.format(request=request.id, handoff=handoff.id)
        elif clearance == 'open':
            body = handoff_refresh.NOT_READY
        report = store.prepare('report', 'worker', post.SHIP, body, re=request.id)
        if clearance in ('current', 'duplicate'):
            with pytest.MonkeyPatch.context() as patch:
                patch.setattr(delivery_hold, '_seat', lambda *args: r.seat)
                patch.setattr(delivery_hold, '_seat_at', lambda *args: r.seat)
                patch.setattr(request_queue, 'own_proof', lambda name, origin: dict(
                    pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='1'))
                assert delivery_hold.prove(r.ship, report) is not None
                store.write(report)
            assert delivery_hold.load(r.ship.runtime, 'worker')['clear_report'] == delivery_hold.digest(report)
            if clearance == 'duplicate':
                store.new('report', 'worker', post.SHIP, body, re=request.id)
        else:
            store.write(report)
    if finish:
        r.source.end('handed off')
    if stale:
        r.source.begin('a later turn', 'synthetic-model', 'high')
        r.source.end('a later reply')
    return handoff


WAITING = {'a draft': Screen('', 'half a sentence', working=False),
           'a queue on its screen': Screen('', '', working=False, queued=1)}
WAITING_WHY = {'a draft': DRAFT['fresh'],
               'a queue on its screen': 'Its screen shows input waiting in its program; a fresh start now would lose it'}


def went_ahead(handoff):
    return (f'worker: started fresh on its handoff {handoff.id} without checking what waited in its program; '
            'any input in its window or queued in its program, and any draft in its box, was not kept')


@pytest.fixture(params=['crew', 'person'])
def refresh_seat(request, tmp_path, monkeypatch):
    return stand_in(tmp_path, monkeypatch, human=request.param == 'person', refresh=True)


@pytest.fixture(params=['refresh', 'compaction'])
def counting_seat(request, tmp_path, monkeypatch):
    return stand_in(tmp_path, monkeypatch, refresh=request.param == 'refresh',
                    threshold=request.param == 'compaction')


@pytest.mark.parametrize('route', ['qd fresh', 'service'])
@pytest.mark.parametrize('waiting', WAITING)
def test_a_counting_handoff_lets_a_fresh_start_go_ahead_over_waiting_input(refresh_seat, monkeypatch, route, waiting):
    r = refresh_seat
    handoff = handed_off(r)
    r.live['screens'] = [WAITING[waiting]]
    monkeypatch.setattr(end_proof, 'require', lambda *a: pytest.fail('the input proof ran on a counting handoff'))
    proof = direct_fresh(r)() if route == 'qd fresh' else service_fresh(r)
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1
    lines = proof.splitlines()
    assert went_ahead(handoff) in lines
    assert (INSTANT in lines) is r.seat.session.human


@pytest.mark.parametrize('waiting', WAITING)
def test_a_stale_handoff_with_the_same_input_holds(refresh_seat, waiting):
    r = refresh_seat
    handed_off(r, stale=True)
    r.live['screens'] = [WAITING[waiting]]
    with pytest.raises(end_proof.Held, match='handoff is stale'):
        service_fresh(r)
    assert r.live['killed'] == [] and r.launches == []


def test_a_counting_handoff_does_not_lift_the_proof_from_a_restart(refresh_seat):
    r = refresh_seat
    handed_off(r)
    r.live['screens'] = [WAITING['a draft']]
    assert held_unchanged(r, r.seat.restart, DRAFT['restart']) == held_line('restart', DRAFT['restart'])


def test_a_handoff_on_a_seat_without_refresh_does_not_count(person_seat):
    """The refresh rule's own check: a seat whose declaration does not set refresh = true takes no refresh handoff."""
    r = person_seat
    handed_off(r)
    r.live['screens'] = [WAITING['a draft']]
    assert held_unchanged(r, r.seat.fresh, DRAFT['fresh']) == held_line('fresh', DRAFT['fresh'])


def queued_request(r, name):
    """A relaunch request of the seat as the service holds it while it runs: its file and its claim."""
    folder = r.ship.runtime / 'requests'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f'{name}.json'
    for each in (path, path.with_suffix('.claimed')):
        each.write_text('{"kind": "relaunch", "seat": "worker", "resume": false}')
    return path


def queue_own_fresh(r, monkeypatch, *, release=False):
    monkeypatch.setattr(request_queue, 'own_proof', lambda name, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='1'))
    return request_queue.enqueue(r.ship.runtime, 'relaunch', dict(seat='worker', resume=False, release=release,
                                 caller='worker', origin=request_queue.launch_binding(r.seat)), name='worker-fresh')


def queue_outside_fresh(r, monkeypatch, *, caller=None):
    from quarterdeck import caller_seat, servicectl

    monkeypatch.delenv('QD_SEAT', raising=False)
    monkeypatch.setattr(caller_seat, 'read', lambda *a: SimpleNamespace(kind='seat' if caller else 'terminal',
                                                                      name=caller))
    monkeypatch.setattr(service, 'alive', lambda *a: True)
    monkeypatch.setattr(servicectl, 'alive', lambda *a: True)
    monkeypatch.setattr(servicectl, 'stale', lambda *a: False)
    monkeypatch.setattr(servicectl, 'ANSWER_SECONDS', 0)
    answer = direct_fresh(r)()
    assert 'waiting' in answer or 'pending' in answer
    [path] = (r.ship.runtime / 'requests').glob('*.json')
    return path


@pytest.mark.parametrize('outcome', ['applied', 'later turn', 'later open turn', 'different record', 'missing report'])
def test_outside_fresh_queues_the_counted_handoff(tmp_path, monkeypatch, outcome):
    r = stand_in(tmp_path, monkeypatch, threshold=True)
    handoff = handed_off(r, finish=False, clearance=None if outcome == 'missing report' else 'current',
                         legacy=outcome == 'applied')
    path = queue_outside_fresh(r, monkeypatch)
    assert request_queue.metadata(path)['expected_handoff'] == handoff.id
    svc = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(svc, 'seat', lambda _: r.seat)
    try:
        svc.requests()
        meta = request_queue.metadata(path)
        assert (meta['counted_handoff'], meta['waiting']['dimension']) == (handoff.id, 'turn-open')
        assert meta['counted_record'][0] == str(r.source.path)
        assert not r.live['killed']
        r.source.end('handed off')
        r.source.queued('A synthetic line still in the queue')
        if outcome in ('later turn', 'later open turn'):
            r.source.begin('Synthetic later input that must stay private', 'synthetic-model', 'high')
            if outcome == 'later turn':
                r.source.end('Synthetic later answer')
                turn = r.seat.harness.state(r.source.path).completed_turns[-1]
                why = 'handoff is stale: a later turn began at ' + turn.started.isoformat()
            else:
                state = r.seat.harness.state(r.source.path)
                why = 'handoff is stale: a later turn took input at ' + state.last_input_at.isoformat()
        elif outcome == 'different record':
            replacement = r.source.path.with_suffix('.new')
            replacement.write_bytes(r.source.path.read_bytes())
            replacement.replace(r.source.path)
            why = 'joined record changed'
        elif outcome == 'missing report':
            why = 'needs exactly one report from the seat to ship clearing protected work'
        before = saved_fresh_files(r)
        svc.requests()
        answer = path.with_suffix('.done').read_text()
        assert 'Synthetic later input' not in answer
        if outcome == 'applied':
            assert went_ahead(handoff) in answer and r.live['killed'] == ['%1']
            assert post.Store(r.ship.runtime).get(handoff.re).body == compaction.LEGACY_THRESHOLD_BODY
        else:
            assert why in answer and not r.live['killed']
            assert saved_fresh_files(r) == before
    finally:
        svc.ledger.close()


@pytest.mark.parametrize('caller', [None, 'desk'])
def test_outside_counted_fresh_keeps_the_person_caller_boundary(tmp_path, monkeypatch, caller):
    r = stand_in(tmp_path, monkeypatch, human=True, refresh=True)
    handoff = handed_off(r, finish=False)
    path = queue_outside_fresh(r, monkeypatch, caller=caller)
    svc = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(svc, 'seat', lambda _: r.seat)
    try:
        svc.requests()
        if caller is not None:
            assert 'immediate break' in path.with_suffix('.done').read_text()
            assert not r.live['killed']
        else:
            assert request_queue.metadata(path)['counted_handoff'] == handoff.id
            r.source.end('handed off')
            r.source.queued('Synthetic waiting input')
            svc.requests()
            assert went_ahead(handoff) in path.with_suffix('.done').read_text()
            assert r.live['killed'] == ['%1']
    finally:
        svc.ledger.close()


def test_ordinary_outside_request_does_not_adopt_a_later_handoff(counting_seat, monkeypatch):
    r = counting_seat
    r.source.begin('Synthetic turn was running when asked', 'synthetic-model', 'high')
    path = queue_outside_fresh(r, monkeypatch)
    assert 'expected_handoff' not in request_queue.metadata(path)
    r.source.end('Synthetic asking turn ended')
    handed_off(r)
    r.source.queued('Synthetic waiting input')
    svc = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(svc, 'seat', lambda _: r.seat)
    try:
        svc.requests()
        assert request_queue.metadata(path)['waiting']['dimension'] == 'queue-pending'
        assert not r.live['killed']
    finally:
        svc.ledger.close()


@pytest.mark.parametrize('clearance', [None, 'automatic only', 'open', 'no posting proof', 'duplicate'])
def test_direct_threshold_fresh_requires_its_exact_clear_report(tmp_path, monkeypatch, clearance):
    r = stand_in(tmp_path, monkeypatch, threshold=True)
    handed_off(r, clearance=clearance)
    r.live['screens'] = [WAITING['a draft']]
    before = saved_fresh_files(r)
    with pytest.raises(end_proof.Held, match='protected work'):
        direct_fresh(r)()
    assert saved_fresh_files(r) == before and not r.live['killed']


def test_direct_outside_fresh_names_the_proved_later_turn(counting_seat):
    r = counting_seat
    handed_off(r, stale=True)
    r.live['screens'] = [WAITING['a draft']]
    turn = r.seat.harness.state(r.source.path).completed_turns[-1]
    with pytest.raises(end_proof.Held, match='handoff is stale: a later turn began at ') as error:
        direct_fresh(r)()
    assert turn.started.isoformat() in str(error.value)
    assert 'a later reply' not in str(error.value) and 'a later turn,' not in str(error.value)
    assert not r.live['killed']


def lifecycle_request(r, store):
    if r.seat.spec.fresh_after_compactions:
        order = store.new('order', post.SHIP, 'worker', compaction.THRESHOLD_BODY)
        data = compaction.new()
        data.update(count=2, request=order.to_json())
        compaction.save(r.ship.runtime, 'worker', data)
        return order
    return store.new('order', 'operator', 'worker', handoff_refresh.request_text(False),
                     subject=handoff_refresh.SUBJECT)


def publish_reply(r, store, order, monkeypatch, *, clearance=True, proved=True, full_id=False):
    monkeypatch.setattr(delivery_hold, '_seat', lambda *a: r.seat)
    monkeypatch.setattr(delivery_hold, '_seat_at', lambda *a: r.seat)
    monkeypatch.setattr(request_queue, 'own_proof', lambda name, origin: dict(
        pane=origin['pid'], pane_start=origin['start'], filer=4242, filer_start='1'))
    r.source.begin('Generated handoff posting turn', 'synthetic-model', 'high')
    handoff = store.prepare('order', 'worker', 'worker', 'Generated handoff', re=order.id)
    if proved:
        assert delivery_hold.prove(r.ship, handoff) is not None
    store.write(handoff)
    if clearance:
        body = f'Handoff: {handoff.id if full_id else handoff.short}\nProtected work: none open'
        if not r.seat.spec.fresh_after_compactions:
            body += '\nHanded on: none'
        report = store.prepare('report', 'worker', post.SHIP, body, re=order.id)
        assert delivery_hold.prove(r.ship, report) is not None or not r.seat.spec.fresh_after_compactions
        store.write(report)
    return handoff


@pytest.mark.parametrize('outcome', ['current', 'active hold', 'stale', 'bound to first', 'unproved second',
                                     'unclear report', 'taken', 'unsettled'])
def test_a_new_proved_handoff_on_the_same_lifecycle_request(counting_seat, monkeypatch, outcome):
    r = counting_seat
    runtime = r.ship.runtime
    store = post.Store(runtime)
    order = lifecycle_request(r, store)
    first = publish_reply(r, store, order, monkeypatch)
    original = delivery_hold.load(runtime, 'worker')
    assert store.closing_report(order) is not None
    if outcome == 'bound to first':
        path = queue_outside_fresh(r, monkeypatch)
        svc = Service(r.ship, r.seat.tmux)
        monkeypatch.setattr(svc, 'seat', lambda _: r.seat)
        svc.requests()
        assert request_queue.metadata(path)['counted_handoff'] == first.id
    r.source.end('Generated first end')
    if outcome == 'taken':
        assert delivery_hold.take_over(runtime, store, 'worker', now=post.now()) is not None
    if outcome == 'unsettled':
        handoff_refresh._save(runtime, dict(version=1, seat='worker', order=order.id, handoff=first.id,
                                          phase='starting', at=post.now().isoformat(),
                                          launch=compaction.launch_key(r.seat), why='asked'))
    # The ordinary cancel command retires queued requests too. To keep the already-admitted request for the
    # substitution check, publish its successor while the first delivery window still runs.
    active = outcome in ('active hold', 'bound to first', 'unproved second')
    if not active:
        cli.relaunch(r.ship, 'worker', resume=False, cancel='*')
    second = publish_reply(r, store, order, monkeypatch, clearance=outcome != 'unclear report',
                           proved=outcome != 'unproved second')
    if outcome == 'current':
        before = delivery_hold.load(runtime, 'worker')
        assert delivery_hold.prove(r.ship, first) is not None
        with post.admission(runtime, 'worker'):
            delivery_hold.admitting(runtime, store, first)
        assert delivery_hold.load(runtime, 'worker') == before
    r.source.end('Generated second end')
    later = delivery_hold.load(runtime, 'worker')
    assert (later['handoff'], later['until']) == (first.id, original['until'])
    assert later['state'] == ('holding' if active else 'cancelled')
    assert not store.is_open(order)
    if outcome == 'unproved second':
        assert delivery_hold.publication(later, second.id) is None
        r.live['screens'] = [WAITING['a draft']]
        with pytest.raises(end_proof.Held, match=DRAFT['fresh']):
            direct_fresh(r)()
        assert not r.live['killed']
        return
    if outcome in ('taken', 'unsettled'):
        assert delivery_hold.publication(later, second.id) is None
        with pytest.raises(end_proof.Held, match='unsettled fresh start'):
            direct_fresh(r)()
        assert not r.live['killed']
        return
    assert delivery_hold.publication(later, first.id) is None
    proof = delivery_hold.publication(later, second.id)
    assert proof['request'] == order.id and proof['digest'] == delivery_hold.digest(second)
    assert proof['turn']['record'] == str(r.source.path)
    if outcome == 'bound to first':
        try:
            svc.requests()
            answer = path.with_suffix('.done').read_text()
            assert 'counted handoff' in answer and not r.live['killed']
        finally:
            svc.ledger.close()
        return
    r.live['screens'] = [WAITING['a draft']]
    if outcome == 'stale':
        r.source.begin('Generated later input', 'synthetic-model', 'high')
        r.source.end('Generated later end')
        turn = r.seat.harness.state(r.source.path).completed_turns[-1]
        with pytest.raises(end_proof.Held, match='handoff is stale: a later turn began at ') as refused:
            direct_fresh(r)()
        assert turn.started.isoformat() in str(refused.value)
    elif outcome == 'unclear report':
        store.new('report', 'worker', post.SHIP, 'Generated unclear current answer', re=order.id)
        with pytest.raises(end_proof.Held, match='report'):
            direct_fresh(r)()
    else:
        assert went_ahead(second) in direct_fresh(r)().splitlines()
        [use] = handoff_refresh.records(runtime)
        assert use['handoff'] == second.id and use['phase'] == 'done'
        if active:
            assert delivery_hold.load(runtime, 'worker')['state'] == 'done'
        return
    assert not r.live['killed']


@pytest.mark.parametrize('case', ['renewed', 'missing', 'duplicate', 'wrong author', 'wrong digest',
                                  'malformed earlier', 'other request', 'ambiguous', 'full collision', 'late earlier'])
def test_only_the_latest_threshold_reply_can_clear_a_renewal(tmp_path, monkeypatch, case):
    r = stand_in(tmp_path, monkeypatch, threshold=True)
    runtime = r.ship.runtime
    store = post.Store(runtime)
    order = lifecycle_request(r, store)
    task = store.new('order', 'desk', 'worker', 'Generated status request')
    earlier = []
    for index in range(4):
        old = publish_reply(r, store, order, monkeypatch, full_id=True)
        earlier.append(old)
        store.new('report', 'worker', post.SHIP, compaction.ATTESTATION_BODY.format(
            request=order.id, handoff=old.id), re=order)
        r.source.end(f'Generated earlier end {index}')
    if case == 'malformed earlier':
        store.new('report', 'worker', post.SHIP, f'Handoff: {old.id}\nProtected work: uncertain', re=order)
    if case == 'other request':
        other = store.new('order', 'desk', 'worker', 'Generated unrelated order')
        unrelated = store.new('order', 'worker', 'worker', 'Generated note', re=other)
        store.new('report', 'worker', post.SHIP, f'Handoff: {unrelated.id}\nProtected work: finished', re=order)
    latest = publish_reply(r, store, order, monkeypatch, clearance=case != 'missing', full_id=case != 'ambiguous')
    for reply in earlier:
        store.new('report', 'worker', post.SHIP, 'Superseded by the current notes', re=reply)
        assert not store.is_open(reply)
    store.new('report', 'worker', 'desk', 'Generated status', re=task)
    assert store.is_open(latest)
    if case == 'late earlier':
        store.new('report', 'worker', post.SHIP, f'Handoff: {old.id}\nProtected work: finished', re=order)
    if case in ('duplicate', 'wrong author'):
        sender = 'worker' if case == 'duplicate' else 'desk'
        store.new('report', sender, post.SHIP, f'Handoff: {latest.id}\nProtected work: finished', re=order)
    if case in ('ambiguous', 'full collision'):
        # A later collision means the proved short reference no longer selects exactly one message.
        collision = store.prepare('order', 'desk', 'worker', 'Generated unrelated order')
        store.write(replace(collision, id=f'ord-other-{latest.short[4:]}'))
    r.source.end('Generated renewal end')
    held = delivery_hold.load(runtime, 'worker')
    assert held['publication']['handoff'] == latest.id
    assert ('clear_report' in held['publication']) == (case != 'missing')
    if case in ('renewed', 'missing'):
        reports = [m for m in store.replies(order) if m.kind == 'report']
        assert len(reports) == (9 if case == 'renewed' else 8)
        refs = [compaction.clear_report_handoff(m) for m in reports]
        assert [ref for ref in refs if ref] == [m.id for m in earlier] + ([latest.id] if case == 'renewed' else [])
    if case == 'wrong digest':
        held['publication']['clear_report'] = held['clear_report']
        delivery_hold.save(runtime, 'worker', held)
    r.live['screens'] = [WAITING['a draft']]
    if case in ('renewed', 'full collision'):
        assert went_ahead(latest) in direct_fresh(r)().splitlines()
        [use] = handoff_refresh.records(runtime)
        assert use['handoff'] == latest.id and use['phase'] == 'done'
    else:
        with pytest.raises(end_proof.Held, match='report'):
            direct_fresh(r)()
        assert not r.live['killed']


@pytest.mark.parametrize('other', [False, True])
def test_the_services_fresh_start_counts_the_handoff_without_its_own_request(refresh_seat, other):
    """The service's relaunch runs with its own request still queued: that request is not another change of the seat.
    Another request of the seat still is, and the proof then runs and holds."""
    r = refresh_seat
    handoff = handed_off(r)
    r.live['screens'] = [WAITING['a draft']]
    svc = Service(r.ship, r.seat.tmux)
    try:
        svc.request_path = queued_request(r, 'own-request')
        if other:
            queued_request(r, 'another-request')
            assert 'a request that could change it is pending' in svc.relaunch(r.seat, False, counted=handoff.id)
            assert r.live['killed'] == []
        else:
            proof = svc.relaunch(r.seat, False, counted=handoff.id)
            assert r.live['killed'] == ['%1'] and went_ahead(handoff) in proof.splitlines()
    finally:
        svc.ledger.close()


def test_only_the_acts_own_relaunch_intent_is_excused(refresh_seat, monkeypatch):
    from quarterdeck import relaunch_intent
    r = refresh_seat
    intent = dict(owner='synthetic-owner', at='2026-12-06T00:00:00+00:00', kind='relaunch')
    monkeypatch.setattr(relaunch_intent, 'pending', lambda seat: True)
    acting = SimpleNamespace(request=None)
    token = relaunch_intent._active.set((r.seat, intent))
    try:
        monkeypatch.setattr(relaunch_intent, 'read', lambda *a: dict(intent))
        assert not handoff_refresh.lifecycle_hold(r.seat, acting=acting)
        assert handoff_refresh.lifecycle_hold(r.seat) == 'a relaunch of it is pending'
        monkeypatch.setattr(relaunch_intent, 'read', lambda *a: dict(intent, at='2026-12-06T00:00:01+00:00'))
        assert handoff_refresh.lifecycle_hold(r.seat, acting=acting) == 'a relaunch of it is pending'
    finally:
        relaunch_intent._active.reset(token)
    monkeypatch.setattr(relaunch_intent, 'read', lambda *a: dict(intent))
    assert handoff_refresh.lifecycle_hold(r.seat, acting=acting) == 'a relaunch of it is pending'


def saved_fresh_files(r):
    paths = [compaction.path(r.ship.runtime, 'worker'), delivery_hold.path(r.ship.runtime, 'worker')]
    return {path: path.read_bytes() if path.exists() else None for path in paths}


def test_the_two_counted_handoffs_take_over_deliveries_and_report_once(counting_seat, monkeypatch):
    r = counting_seat
    handoff = handed_off(r)
    r.live['screens'] = [WAITING['a draft']]
    r.source.queued('Synthetic input still waiting behind the completed handoff turn')
    store = post.Store(r.ship.runtime)
    older = store.new('order', 'desk', 'worker', 'Synthetic deferred delivery')
    monkeypatch.setattr(end_proof, 'require', lambda *a: pytest.fail('waiting-input proof ran'))
    retire = r.seat._retire_window
    launch = r.seat._open_window

    def at_stop(launched):
        assert post.admission_owner(r.ship.runtime, 'worker') is not None
        assert delivery_hold.load(r.ship.runtime, 'worker')['state'] == 'holding'
        assert older.id in delivery_hold.for_successor(r.ship.runtime, store, 'worker')
        [use] = handoff_refresh.records(r.ship.runtime)
        assert use['phase'] == 'starting'
        assert handoff.id in use['notices'][0] and 'may be lost' in use['notices'][0]
        assert any(handoff.id in line for line in handoff_refresh.status(r.ship, lambda _: r.seat))
        retire(launched)

    def at_launch(*args, **kwargs):
        assert post.admission_owner(r.ship.runtime, 'worker') is not None
        assert delivery_hold.load(r.ship.runtime, 'worker')['state'] == 'taken'
        return launch(*args, **kwargs)

    monkeypatch.setattr(r.seat, '_retire_window', at_stop)
    monkeypatch.setattr(r.seat, '_open_window', at_launch)
    assert went_ahead(handoff) in direct_fresh(r)().splitlines()
    [use] = handoff_refresh.records(r.ship.runtime)
    assert (use['handoff'], use['phase']) == (handoff.id, 'done')
    assert delivery_hold.load(r.ship.runtime, 'worker')['state'] == 'done'
    notices = [note.body for note in store.for_seat('desk') if note.kind == 'report']
    assert any('starts fresh now' in line and handoff.id in line for line in notices)
    assert any('not yet confirmed' in line and handoff.id in line for line in notices)
    assert all(handoff.body not in line for line in notices)
    assert store.is_open(handoff)
    with pytest.raises(end_proof.Held, match='counted handoff'):
        r.seat.fresh(counted=handoff.id)
    assert len(r.launches) == 1


@pytest.mark.parametrize('release', [False, True])
@pytest.mark.parametrize('outcome', ['current', 'later turn', 'tools'])
def test_own_fresh_rechecks_the_exact_handoff_after_a_hold(counting_seat, monkeypatch, release, outcome):
    r = counting_seat
    handoff = handed_off(r, finish=False)
    svc = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(svc, 'seat', lambda _: r.seat)
    path = queue_own_fresh(r, monkeypatch, release=release)
    try:
        svc.requests()
        meta = request_queue.metadata(path)
        assert meta['counted_handoff'] == handoff.id and meta['waiting']['dimension'] == 'turn-open'
        assert r.live['killed'] == []
        r.source.end('handed off')
        r.live['screens'] = [WAITING['a queue on its screen']]
        if outcome == 'later turn':
            r.source.begin('synthetic later input', 'synthetic-model', 'high')
            r.source.end('later end')
        else:
            # The native end is known. Only what waits in the program is unsettled.
            read_state = r.seat.harness.state
            read = r.seat.harness.read

            def queued_state(state):
                return replace(state, queued=None, queue_error='synthetic queue unresolved',
                               pending_tools=('Bash',) if outcome == 'tools' else state.pending_tools)

            def queued_read(path):
                state, turns = read(path)
                return queued_state(state), turns
            monkeypatch.setattr(r.seat.harness, 'state', lambda path: queued_state(read_state(path)))
            monkeypatch.setattr(r.seat.harness, 'read', queued_read)
        svc.requests()
        if outcome == 'tools' and not release:
            meta = request_queue.metadata(path)
            assert meta['counted_handoff'] == handoff.id and meta['waiting']['dimension'] == 'tools-pending'
            assert r.live['killed'] == []
            return
        answer = path.with_suffix('.done').read_text()
        if outcome == 'later turn':
            assert 'handoff is stale' in answer
            assert r.live['killed'] == []
        else:
            assert went_ahead(handoff) in answer and r.live['killed'] == ['%1']
    finally:
        svc.ledger.close()


@pytest.mark.parametrize('when', ['before admission', 'during dispatch', 'while held'])
def test_ordinary_queued_fresh_cannot_pick_up_a_later_handoff(counting_seat, monkeypatch, when):
    r = counting_seat
    svc = Service(r.ship, r.seat.tmux)
    monkeypatch.setattr(svc, 'seat', lambda _: r.seat)
    if when == 'while held':
        r.source.begin('Synthetic asking turn', 'synthetic-model', 'high')
    path = queue_own_fresh(r, monkeypatch)
    asked = datetime.fromisoformat(request_queue.metadata(path)['created_at'])

    def post_later_handoff():
        handoff = handed_off(r)
        assert asked < handoff.at
        proof, why = handoff_refresh.explicit_handoff(r.seat)
        assert why is None and proof[1] == handoff

    try:
        if when == 'during dispatch':
            relaunch = svc.relaunch

            def with_later_handoff(*args, **kwargs):
                post_later_handoff()
                r.live['screens'] = [WAITING['a draft']]
                return relaunch(*args, **kwargs)

            monkeypatch.setattr(svc, 'relaunch', with_later_handoff)
            svc.requests()
            assert DRAFT['fresh'] in path.with_suffix('.done').read_text()
        else:
            if when == 'while held':
                svc.requests()
                meta = request_queue.metadata(path)
                assert meta['counted_handoff'] is None and meta['waiting']['dimension'] == 'turn-open'
                r.source.end('Synthetic asking turn ended')
            post_later_handoff()
            r.source.queued('Synthetic input still waiting')
            svc.requests()
            meta = request_queue.metadata(path)
            assert meta['counted_handoff'] is None and meta['waiting']['dimension'] == 'queue-pending'
        assert not r.live['killed'] and not r.launches
        assert not handoff_refresh.records(r.ship.runtime)
    finally:
        svc.ledger.close()


@pytest.mark.parametrize('hold', ['protected', 'unreadable', 'delivery', 'write bound'])
def test_an_independent_hold_refuses_without_disarming(counting_seat, hold):
    r = counting_seat
    handed_off(r)
    r.live['screens'] = [WAITING['a draft']]
    if hold in ('protected', 'unreadable'):
        other = queued_request(r, 'blocked-change')
        other.write_text('{"kind":"control","seat":"worker"}' if hold == 'protected' else '{')
        why = ('request that could change it is pending' if hold == 'protected' else
               'request inventory unreadable')
    elif hold == 'delivery':
        incoming = post.Store(r.ship.runtime).new('order', 'desk', 'worker', 'Synthetic in-flight delivery')
        launch = r.seat.launched()
        post.Attempts(r.ship.runtime).open(incoming, 'worker', launch.pane, launch.pid, launch.at)
        why = 'delivery to it is in progress'
    else:
        target = write_bound.path(r.ship.runtime, 'worker')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('{}')
        why = 'write bound'
    before = saved_fresh_files(r)
    with pytest.raises(ShipError, match=why):
        direct_fresh(r)()
    assert saved_fresh_files(r) == before
    assert not r.live['killed']


def test_another_seats_handoff_does_not_authorize_fresh(counting_seat):
    r = counting_seat
    handed_off(r)
    store = post.Store(r.ship.runtime)
    other = store.new('order', 'desk', 'desk', 'A different seat’s handoff')
    before = saved_fresh_files(r)
    with pytest.raises(end_proof.Held, match='no longer has the exact posting proof'):
        r.seat.fresh(counted=other.id)
    assert saved_fresh_files(r) == before and not r.live['killed']


def test_a_later_turn_at_the_last_check_preserves_the_handoff(counting_seat, monkeypatch):
    r = counting_seat
    handoff = handed_off(r)
    before = saved_fresh_files(r)
    observe = r.seat._observe_selection

    def advance(*args, **kwargs):
        r.source.begin('synthetic input after the before notice', 'synthetic-model', 'high')
        r.source.end('synthetic later turn end')
        return observe(*args, **kwargs)

    monkeypatch.setattr(r.seat, '_observe_selection', advance)
    with pytest.raises(end_proof.Held, match='handoff is stale'):
        direct_fresh(r)()
    assert saved_fresh_files(r) == before and not r.live['killed']
    [use] = handoff_refresh.records(r.ship.runtime)
    assert use['phase'] == 'refused' and use['unspent'] is True
    store = post.Store(r.ship.runtime)
    assert delivery_hold.active(r.ship.runtime, store, 'worker', now=post.now())['handoff'] == handoff.id


def test_a_dequeue_after_the_handoff_turn_is_unproved(counting_seat):
    r = counting_seat
    handed_off(r)
    r.source.queued('Synthetic later queue row')
    r.source.dequeued('Synthetic later queue row')
    before = saved_fresh_files(r)
    with pytest.raises(end_proof.Held, match='after the end of its turn'):
        direct_fresh(r)()
    assert saved_fresh_files(r) == before and not r.live['killed']


# -- the read between the two readings: only for the program whose first reading needs it ----------------------------

def between_readings(r, monkeypatch, *, unreadable=False):
    """What end_proof.require does between its two whole readings, in order: each launch read, each settle and each
    reading's start and end, and whether the act held. UNREADABLE makes a launch read between the readings fail."""
    from quarterdeck.seat import LaunchUnreadable
    events = []
    real_read, real_launched = end_proof.read, Seat.launched

    def read(seat, verb):
        events.append('read')
        try:
            return real_read(seat, verb)
        finally:
            events.append('read-end')

    def launched(self, *args, **kwargs):
        if events.count('read-end') == 1 and events[-1] != 'read':
            events.append('launched')
            if unreadable:
                raise LaunchUnreadable(f'{self.name}: generated unreadable launch')
        return real_launched(self, *args, **kwargs)
    monkeypatch.setattr(end_proof, 'read', read)
    monkeypatch.setattr(Seat, 'launched', launched)
    monkeypatch.setattr(end_proof, 'time', SimpleNamespace(sleep=lambda seconds: events.append(('sleep', seconds))))
    try:
        end_proof.require(r.seat, 'restart')
        outcome = 'proved'
    except LaunchUnreadable:
        outcome = 'held: launch unreadable'
    reads = (2, 2) if outcome == 'proved' else (1, 1)  # both whole readings, or only the first before the refusal
    assert (events.count('read'), events.count('read-end')) == reads, events
    first_end = events.index('read-end')
    second = events.index('read', first_end) if outcome == 'proved' else len(events)
    return events[first_end + 1:second], outcome


def test_a_claude_restart_reads_no_launch_between_its_readings(claude_seat, monkeypatch):
    assert between_readings(claude_seat, monkeypatch) == ([], 'proved')


def test_a_claude_restart_never_meets_an_unreadable_launch_between_its_readings(claude_seat, monkeypatch):
    assert between_readings(claude_seat, monkeypatch, unreadable=True) == ([], 'proved')


def test_codex_0_166_0_reads_no_launch_and_does_not_settle(codex_seat, monkeypatch):
    assert between_readings(codex_seat, monkeypatch) == ([], 'proved')


def test_codex_0_177_1_reads_its_launch_once_then_settles(codex_177_seat, monkeypatch):
    journals(monkeypatch)
    assert between_readings(codex_177_seat, monkeypatch) == (
        ['launched', ('sleep', queue_witness.SETTLE_SECONDS)], 'proved')


def test_codex_0_177_1_with_an_unreadable_launch_between_its_readings_holds(codex_177_seat, monkeypatch):
    journals(monkeypatch)
    assert between_readings(codex_177_seat, monkeypatch, unreadable=True) == (['launched'], 'held: launch unreadable')


# -- Codex 0.180.0: the measured crew rest after drain, read end to end through the real acts ---------------------
# Its screen forms are read in test_codex_180_queue_reader; here the real witness (_preview_180) decides, at the one
# measured size, after the record first, the ship's own unsettled deliveries and two readings a settle apart.

CREW_SIZE = queue_witness.CODEX_180_SIZE


def crew_text(**options):
    seat, _, _, _ = crew_capture(**options)
    return seat.read_pane()[1]


def crew_pane(size=CREW_SIZE):
    width, height = size
    return Pane('%1', 'crew', 'worker', 101, width, height, False, False, None)


@pytest.fixture
def codex_180_seat(tmp_path, monkeypatch):
    r = stand_in(tmp_path, monkeypatch, harness='codex', version=queue_witness.CODEX_180, rows=CREW_SIZE[1])
    r.live['pane'] = crew_pane()
    r.live['text'] = crew_text()
    monkeypatch.setattr(queue_witness, 'executables', lambda launched: ((4242, (1, 2, 3, 4, 5)),))
    r.sleeps = []
    monkeypatch.setattr(end_proof, 'time', SimpleNamespace(sleep=r.sleeps.append))
    journals(monkeypatch, False)
    return r


def waiting(text):
    return 'so input may be waiting' in text or 'would lose it' in text


@pytest.mark.parametrize('verb', ['restart', 'fresh'])
def test_codex_0_180_0_at_its_measured_crew_rest_goes_ahead_after_two_readings_a_settle_apart(codex_180_seat, verb):
    r = codex_180_seat
    proof = getattr(r.seat, verb)()
    assert r.live['killed'] == ['%1'] and len(r.launches) == 1, proof
    assert r.sleeps and set(r.sleeps) == {queue_witness.SETTLE_SECONDS}, 'record first: a second reading a settle later'


@pytest.mark.parametrize('verb', ['restart', 'fresh'])
def test_codex_0_180_0_with_a_queued_follow_up_in_its_preview_holds(codex_180_seat, verb):
    r = codex_180_seat
    r.live['text'] = crew_text(preview=True)
    assert waiting(held_unchanged(r, getattr(r.seat, verb)))


def test_codex_0_180_0_whose_first_input_is_still_in_its_frame_holds(codex_180_seat):
    r = codex_180_seat
    r.live['text'] = crew_text(initial=True)  # submitted, not yet the ended rest: no completion proved
    assert waiting(held_unchanged(r, r.seat.restart))


def test_codex_0_180_0_at_an_initial_screen_with_no_joined_record_holds(codex_180_seat, monkeypatch):
    r = codex_180_seat
    r.live['text'] = crew_text(initial=True)
    # end_proof reads the seat's record through Seat.record alone, and every binding joins there: the record pointer,
    # the retained registry and the launch's discovery. With it None no binding joins a record, whatever the Codex
    # version. A restart first needs its conversation, and that earlier hold answers before this proof; a fresh start
    # of a crew seat reaches it, as test_a_missing_record_holds shows for Claude.
    monkeypatch.setattr(Seat, 'record', lambda self: None)
    held_unchanged(r, r.seat.fresh, 'no joined record')


def test_codex_0_180_0_at_another_size_holds(codex_180_seat):
    r = codex_180_seat
    r.live['pane'] = crew_pane((319, 77))
    r.live['text'] = crew_text(size=(319, 77))
    assert waiting(held_unchanged(r, r.seat.restart))


def test_codex_0_180_0_with_an_unsettled_delivery_of_its_launch_holds(codex_180_seat, monkeypatch):
    journals(monkeypatch, True)
    held_unchanged(codex_180_seat, codex_180_seat.seat.restart, 'not yet settled by its record')


def test_codex_0_180_0_whose_two_readings_differ_holds(codex_180_seat, monkeypatch):
    r = codex_180_seat

    def settle(seconds):  # a follow-up surfaces between the two readings
        r.sleeps.append(seconds)
        r.live['text'] = crew_text(preview=True)
    monkeypatch.setattr(end_proof, 'time', SimpleNamespace(sleep=settle))
    assert waiting(held_unchanged(r, r.seat.restart)) and r.sleeps == [queue_witness.SETTLE_SECONDS]
