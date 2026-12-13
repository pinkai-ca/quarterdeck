"""Codex 0.177.1's live settings, in generated screens of the measured forms: no program, pane or network.

Measured live on 12 December, structure only: '/model --speed=fast|standard', '/model
--reasoning=<level>' and '/model <slug>' each apply for the session alone, with one notice row, and the status row of
the matched composer frame shows the model, the effort and the fast tier, or no tier, which is standard. A model or effort
change keeps the tier, and its notice then omits it, so only the status row decides. An invalid value draws an error row
and sends nothing. Before its first turn there is no record, so the screen is the witness. A fresh start takes the
ship file, and a resumed conversation keeps its own settings.
"""
from types import SimpleNamespace

import pytest

from quarterdeck import service, ship as shipmod
from quarterdeck.harness.codex import CodexHarness, FramedScreen

from .test_codex_fast_mode import FOOTER, screen

NATIVE = CodexHarness()
PATH = '~/dev/quarterdeck/work/ws'
MODEL, EFFORT, TIER = (NATIVE.control(name) for name in ('model', 'effort', 'service_tier'))


def status(model='GPT-6.3-Astra', effort='high', fast=False, title=''):
    return (f"  {model} {effort}{' fast' if fast else ''} · {PATH}{title}",)


def framed(**options):
    return NATIVE.screen_at_width(screen(120, status(**options)), 120)


NOTICE = '• Model changed to gpt-6.3-astra medium for this session only'


# ---- what the screen shows ----------------------------------------------------------------------------------------

@pytest.mark.parametrize('fast, tier', [(True, 'fast'), (False, 'standard')])
def test_the_framed_status_row_shows_the_tier(fast, tier):
    read = framed(fast=fast)
    assert isinstance(read, FramedScreen)
    assert read.shows == {'model': 'gpt-6.3-astra', 'effort': 'high', 'service_tier': tier}


def test_an_unframed_screen_shows_no_tier_and_confirms_nothing():
    unframed = '\n'.join(['', '› Ask Codex to do anything', '', *status(fast=False), FOOTER]) + '\n'
    read = NATIVE.screen(unframed)
    assert 'service_tier' not in read.shows
    for control, value in ((TIER, 'standard'), (EFFORT, 'high'), (MODEL, 'gpt-6.3-astra')):
        assert NATIVE.confirms(control, value, read, None) is None


def test_a_cut_or_stale_status_row_confirms_nothing():
    cut = '\n'.join(['', '─' * 120, '› Ask Codex to do anything', '─' * 120, '  GPT-6.3-Astra hi', FOOTER]) + '\n'
    assert NATIVE.confirms(TIER, 'fast', NATIVE.screen_at_width(cut, 120), None) is None
    stale = NATIVE.screen_at_width(screen(120, status(fast=True)), 100)  # a frame of another width than the pane's
    assert NATIVE.confirms(TIER, 'fast', stale, None) is None


@pytest.mark.parametrize('control, value, shown, expected', [
    (TIER, 'fast', dict(fast=True), True),
    (TIER, 'standard', dict(fast=True), False),
    (TIER, 'standard', dict(fast=False), True),
    (EFFORT, 'medium', dict(effort='medium', fast=True), True),  # an effort change kept the tier
    (TIER, 'fast', dict(effort='medium', fast=True), True),
    (EFFORT, 'high', dict(effort='medium'), False),
    (MODEL, 'gpt-6.3-astra', dict(), True),
    (MODEL, 'gpt-6-astra', dict(model='GPT-6-Astra', fast=True), True),
    (MODEL, 'gpt-6.3-astra-mini', dict(), False),  # never a prefix: the whole identity
    (MODEL, 'gpt-6-astra', dict(), False),
    # punctuation is identity: only case folds, and only the measured display map renames
    (MODEL, 'gpt-63-astra', dict(), False),
    (MODEL, 'gpt-6-3-astra', dict(), False),
    (MODEL, 'gpt-6.3-astra', dict(model='GPT-63-Astra'), False),
    (MODEL, 'gpt-63-astra', dict(model='GPT-63-Astra'), True),  # an exact case alias still confirms
])
def test_only_the_status_row_decides(control, value, shown, expected):
    assert NATIVE.confirms(control, value, framed(**shown), None) is expected


def test_a_missing_model_identity_confirms_nothing():
    from dataclasses import replace
    read = framed()
    for shown in (None, '', ' gpt-6.3-astra', 'gpt-6.3-astra\x00'):
        assert NATIVE.confirms(MODEL, 'gpt-6.3-astra', replace(read, shows={**read.shows, 'model': shown}), None) is None
    assert NATIVE.confirms(MODEL, 'gpt-6.3-astra\x00', read, None) is None


def test_the_notice_alone_never_confirms_a_tier():
    # After '/model --reasoning=medium' with fast on: the notice names no tier, the status row still does.
    text = screen(120, status(effort='medium', fast=True), above=NOTICE)
    read = NATIVE.screen_at_width(text, 120)
    assert NATIVE.confirms(TIER, 'fast', read, None) is True and NATIVE.confirms(TIER, 'standard', read, None) is False


# ---- what may be typed ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize('control, value, command', [
    (TIER, 'fast', '/model --speed=fast'),
    (TIER, 'standard', '/model --speed=standard'),
    (EFFORT, 'xhigh', '/model --reasoning=xhigh'),
    (MODEL, 'gpt-6.3-astra', '/model gpt-6.3-astra'),
])
def test_the_measured_command_is_typed_on_0_177_1_alone(control, value, command):
    assert NATIVE.session_command(control, value, '0.177.1') == command
    for version in ('0.166.0', None, '0.177.2'):
        assert NATIVE.session_command(control, value, version) is None


@pytest.mark.parametrize('control, value', [
    (TIER, 'off'), (TIER, 'priority'), (TIER, 'fast --reasoning=low'), (TIER, ''),
    (EFFORT, 'turbo'), (EFFORT, 'high --speed=fast'), (EFFORT, 'persistent'),
    (MODEL, 'gpt 6'), (MODEL, 'gpt-6.3-astra --speed=fast'), (MODEL, '--speed=fast'), (MODEL, 'GPT-6.3-Astra'),
    (MODEL, ''), (MODEL, 'x' * 65),
])
def test_a_value_outside_its_declared_choices_is_never_interpolated(control, value):
    assert NATIVE.control_value_error(control, value) is not None
    assert NATIVE.session_command(control, value, '0.177.1') is None
    # what may be written is the launch's to judge for an effort; a model and a tier are checked before writing
    assert (NATIVE.written_value_error(control, value) is None) is (control is EFFORT)


def test_the_ship_file_form_of_the_tier():
    assert NATIVE.declared_setting('service_tier', 'fast') == 'fast'
    assert NATIVE.declared_setting('service_tier', 'standard') is shipmod.REMOVED  # its absence: measured standard
    assert NATIVE.declared_setting('model_verbosity', 'low') is None
    with pytest.raises(shipmod.ShipError, match='fast, standard'):
        NATIVE.declared_setting('service_tier', 'flex')


def test_a_removed_setting_leaves_the_rest_of_its_table():
    text = '[seats.w.settings]\nservice_tier = "fast"  # by hand\nother = 1\n\n[seats.x]\nrole = "worker"\n'
    edited = shipmod.edit(text, 'seats.w.settings', 'service_tier', shipmod.REMOVED)
    assert edited == '[seats.w.settings]\nother = 1\n\n[seats.x]\nrole = "worker"\n'
    assert shipmod.edit(edited, 'seats.w.settings', 'service_tier', shipmod.REMOVED) == edited
    assert shipmod.edit('[ship]\nname = "x"\n', 'seats.w.settings', 'service_tier', shipmod.REMOVED) == \
        '[ship]\nname = "x"\n'
    assert shipmod.literal(shipmod.REMOVED) == '(removed)'


# ---- the service's live path, on stand-ins -------------------------------------------------------------------------

class Door:
    def __init__(self, world):
        self.world = world

    def screen(self):
        return self.world.screens.pop(0) if len(self.world.screens) > 1 else self.world.screens[0]

    def deliver(self, command, confirm=False):
        meta = self.world.saved[-1] if self.world.saved else None
        self.world.typed.append((command, meta))  # what was on record when it was typed
        return SimpleNamespace(result='typed')

    def clear_known(self):
        pass


@pytest.fixture
def world(tmp_path, monkeypatch):
    world = SimpleNamespace(screens=[], typed=[], saved=[], clock=[0.0])
    (tmp_path / 'requests').mkdir()
    seat = SimpleNamespace(
        name='worker5', harness=NATIVE, is_up=True, spec=SimpleNamespace(pool_choices=None),
        ship=SimpleNamespace(runtime=tmp_path), launched=lambda: SimpleNamespace(version=world.version),
        is_working=lambda: False, record=lambda: None, pane=lambda: SimpleNamespace(id='%5'))
    world.seat, world.version = seat, '0.177.1'
    monkeypatch.setattr(service, 'Door', lambda seat: Door(world))
    monkeypatch.setattr(service.recovery, 'held', lambda seat: None)
    monkeypatch.setattr(service.record_owner, 'launch_reader', lambda launched: 'codex')
    monkeypatch.setattr(service.idle, 'reading', lambda seat: (SimpleNamespace(pending_tools=()), None))
    monkeypatch.setattr(service, 'validate_effort', lambda *args, **kwargs: None)
    import quarterdeck.request_queue as queue
    monkeypatch.setattr(queue, 'save_metadata', lambda path, meta: world.saved.append(dict(meta)))

    def tick(seconds=0):
        world.clock[0] += max(seconds, 0.2)
    monkeypatch.setattr(service, 'time', SimpleNamespace(sleep=tick, monotonic=lambda: world.clock[0]))
    owner = object.__new__(service.Service)
    owner.request_path, owner.request_metadata, owner.request_wait = tmp_path / 'requests' / 'r.json', {}, None
    world.owner = owner
    return world


def control(world, name, value):
    return world.owner.control(world.seat, name, value)


def test_a_setting_already_shown_is_never_typed(world):
    world.screens = [framed(fast=True)]
    said = control(world, 'service_tier', 'fast')
    assert said.startswith('service_tier = fast · already in effect in %5; nothing typed')
    assert world.typed == [] and world.saved == []


def test_an_obscured_current_value_holds_and_nothing_is_typed(world):  # law: one-door
    world.screens = [NATIVE.screen('\n'.join(['', '› Ask Codex to do anything', '', *status(), FOOTER]) + '\n')]
    said = control(world, 'service_tier', 'fast')
    assert said.startswith('service_tier held: the screen does not show the current service_tier whole; nothing typed')
    assert said.endswith('a fresh start takes it from the ship file, and a resumed conversation may keep its own')
    assert world.typed == []


def test_an_invalid_value_holds_before_it_is_interpolated(world):
    world.screens = [framed()]
    assert control(world, 'service_tier', 'fast --reasoning=low').startswith('service_tier held: service_tier is one of')
    assert world.typed == []


def test_another_version_types_nothing_and_says_the_next_start_applies_it(world):
    world.version = '0.166.0'
    world.screens = [framed()]
    said = control(world, 'service_tier', 'fast')
    assert said == ('service_tier written; codex 0.166.0 has no measured live form of service_tier=fast: a fresh '
                    'start takes it from the ship file, and a resumed conversation may keep its own')
    assert world.typed == []


LAUNCH_ONLY = ('none', 'minimal', 'persistent', 'custom-example', 'turbo', 'high --speed=fast')


@pytest.mark.parametrize('effort', LAUNCH_ONLY)
def test_a_launch_only_effort_on_a_running_0_177_1_is_deferred_never_typed(world, effort):
    world.screens = [framed()]
    world.seat.is_working = lambda: True  # deferred before the seat is waited for, not after
    said = control(world, 'effort', effort)
    assert said == (f'effort written; codex 0.177.1 has no measured live form of effort={effort}: a fresh start '
                    'takes it from the ship file, and a resumed conversation may keep its own')
    assert world.typed == [] and world.saved == []


@pytest.mark.parametrize('version', ['0.166.0', '0.177.2', None])
@pytest.mark.parametrize('effort', ['high', 'minimal'])
def test_another_or_unknown_version_never_types_an_effort(world, version, effort):
    world.version = version
    world.screens = [framed()]
    said = control(world, 'effort', effort)
    assert said.startswith(f"effort written; codex {version or '(version unknown)'} has no measured live form of "
                           f"effort={effort}: a fresh start takes it")
    assert world.typed == [] and world.saved == []


def test_it_is_recorded_before_it_is_typed_once_and_confirmed_by_the_status_row(world):  # law: one-door
    world.screens = [framed(), framed(fast=True)]
    said = control(world, 'service_tier', 'fast')
    assert said == ('service_tier = fast · applied by /model --speed=fast in %5 · confirmed by screen · the ship file '
                    'keeps it for the next start')
    [(command, recorded)] = world.typed
    assert command == '/model --speed=fast'
    assert recorded['control_typed'] == dict(name='service_tier', value='fast', command=command,
                                             at=recorded['control_typed']['at'])


def test_an_unconfirmed_change_holds_and_is_never_typed_again(world):  # law: one-door
    world.screens = [framed()]  # the status row never shows the tier asked for
    said = control(world, 'service_tier', 'fast')
    assert said == ('service_tier = fast · typed /model --speed=fast once in %5 · not confirmed by the screen; held, '
                    'and never typed again by itself')
    assert len(world.typed) == 1


def test_a_model_change_on_codex_is_confirmed_by_its_screen_not_a_continuation(world):
    world.screens = [framed(model='GPT-6-Astra'), framed()]
    said = control(world, 'model', 'gpt-6.3-astra')
    assert said.startswith('model = gpt-6.3-astra · applied by /model gpt-6.3-astra in %5 · confirmed by screen')
    assert [command for command, _ in world.typed] == ['/model gpt-6.3-astra']


def test_a_punctuation_twin_is_never_already_in_effect_nor_confirmed(world):  # law: one-door
    world.screens = [framed()]  # the row shows gpt-6.3-astra throughout
    said = control(world, 'model', 'gpt-63-astra')
    assert 'already in effect' not in said and 'confirmed by screen' not in said
    assert said == ('model = gpt-63-astra · typed /model gpt-63-astra once in %5 · not confirmed by the screen; held, '
                    'and never typed again by itself')
    assert [command for command, _ in world.typed] == ['/model gpt-63-astra']


@pytest.mark.parametrize('change', ['model=GPT 6', 'model=gpt-6.3-astra --speed=fast', 'model=gpt-6.3-astra\x00',
                                    'service_tier=flex', 'settings.service_tier=off'])
@pytest.mark.parametrize('up', [True, False])
def test_a_malformed_control_is_refused_before_anything_is_written(change, up, monkeypatch):
    from quarterdeck import cli
    seat = SimpleNamespace(name='worker5', harness=NATIVE, is_up=up, spec=SimpleNamespace(pool_choices=None),
                           declaration=SimpleNamespace(pool_choices=None), withdrawn_pool=None)
    monkeypatch.setattr(cli, 'this_seat', lambda ship, name: name)
    monkeypatch.setattr(cli, 'seat_of', lambda ship, name: seat)
    monkeypatch.setattr(shipmod, 'set_values', lambda *a, **k: pytest.fail('a malformed control was written'))
    monkeypatch.setattr(shipmod, 'fence', lambda *a, **k: pytest.fail('a malformed control reached the write'))
    with pytest.raises(shipmod.ShipError, match="declared choices.*nothing was written"):
        cli.set_seat(SimpleNamespace(runtime=None), 'worker5', [change])


def test_a_program_switch_is_checked_against_the_program_it_switches_to(monkeypatch):
    from quarterdeck import cli
    from quarterdeck.harness.claude import ClaudeHarness
    seat = SimpleNamespace(name='worker5', harness=ClaudeHarness(), is_up=False,
                           spec=SimpleNamespace(pool_choices=None), declaration=SimpleNamespace(pool_choices=None),
                           withdrawn_pool=None)
    monkeypatch.setattr(cli, 'this_seat', lambda ship, name: name)
    monkeypatch.setattr(cli, 'seat_of', lambda ship, name: seat)
    monkeypatch.setattr(shipmod, 'set_values', lambda *a, **k: pytest.fail('a malformed control was written'))
    with pytest.raises(shipmod.ShipError, match="codex's declared choices"):
        cli.set_seat(SimpleNamespace(runtime=None), 'worker5', ['harness=codex', 'service_tier=flex'])


# ---- an effort the launch takes: written, kept, launched, never a live command --------------------------------------

def codex_seat(world_version, *, up, human=False):
    return SimpleNamespace(
        name='worker5', harness=NATIVE, is_up=up, session=SimpleNamespace(human=human),
        launched=lambda: SimpleNamespace(version=world_version) if up else None)


@pytest.mark.parametrize('effort', LAUNCH_ONLY)
def test_qd_set_files_no_request_for_a_launch_only_effort_on_a_running_seat(effort, monkeypatch):
    from quarterdeck import cli
    import quarterdeck.record_owner as record_owner
    monkeypatch.setattr(record_owner, 'launch_reader', lambda launched: 'codex')
    monkeypatch.setattr(cli.service, 'request', lambda *a, **k: pytest.fail('a launch-only effort was sent live'))
    said = cli.apply_control(SimpleNamespace(runtime=None), codex_seat('0.177.1', up=True), 'effort', effort)
    assert said == (f"  effort written; worker5's program has no measured live form of effort={effort}: a fresh start "
                    "of worker5 takes it, and a resumed conversation may keep its own")


@pytest.mark.parametrize('effort, version, guidance', [
    ('high', '0.177.1', ', or type /model --reasoning=high there'),
    ('minimal', '0.177.1', ''), ('persistent', '0.177.1', ''), ('custom-example', '0.177.1', ''),
    ('high', '0.166.0', ''), ('high', None, ''),
])
@pytest.mark.parametrize('up', [True, False])
def test_a_human_session_is_told_only_a_command_its_version_may_carry(effort, version, guidance, up, monkeypatch):
    from quarterdeck import cli
    import quarterdeck.record_owner as record_owner
    monkeypatch.setattr(record_owner, 'launch_reader', lambda launched: 'codex')
    monkeypatch.setattr(cli.service, 'request', lambda *a, **k: pytest.fail("a control reached a human's session"))
    said = cli.apply_control(SimpleNamespace(runtime=None), codex_seat(version, up=up, human=True), 'effort', effort)
    assert said == ("  effort written; the ship sends no controls into a human's session: a fresh start of worker5 "
                    "takes it, and a resumed conversation may keep its own" + (guidance if up else ''))
    assert '/model' not in said or (up and guidance)


@pytest.mark.parametrize('effort', ('none', 'minimal', 'persistent', 'custom-example'))
def test_qd_set_on_a_down_codex_seat_keeps_a_launch_effort_through_the_ordinary_launch(effort, tmp_path, monkeypatch):
    """Written as given, read back, and launched as given on the measured 0.166.0 vocabulary: no program runs."""
    from quarterdeck import cli, seat as seatmod
    from .test_codex_effort_levels import LEVELS, codex_ship, launch_selection
    ship = codex_ship(tmp_path, 'high')
    monkeypatch.setattr(seatmod.Seat, 'is_up', property(lambda self: False))
    monkeypatch.setattr(cli, 'seat_of', lambda ship, name, **k: seatmod.Seat(ship, ship.seat(name), tmux=None))
    monkeypatch.setattr(cli.service, 'request', lambda *a, **k: pytest.fail('a down seat was sent a control'))
    proofs = cli.set_seat(ship, 'worker-example', [f'effort={effort}'])
    assert proofs[-1] == ("  effort written; worker-example is down: a fresh start of worker-example takes it, and a "
                          "resumed conversation may keep its own")
    assert f'effort = "{effort}"' in ship.file.read_text()
    reread = shipmod.load(tmp_path)
    spec = reread.seat('worker-example')
    assert spec.effort == effort
    observed, note = launch_selection(reread, monkeypatch, '0.166.0')
    assert observed == '0.166.0'
    assert note == (None if effort in LEVELS else
                    f"{effort!r} is not one of codex 0.166.0's named efforts ({', '.join(LEVELS)}); the program "
                    "takes it as a custom effort; unchecked")
    brief = tmp_path / 'brief.md'
    brief.write_text('brief')
    launch = NATIVE.launch(spec, reread.pool('pool-example'), tmp_path / 'home', brief, None, None)
    at = launch.argv.index(f'model_reasoning_effort="{effort}"')
    assert launch.argv[at - 1] == '-c'
    assert not any(arg.startswith('/model') for arg in launch.argv)


def test_the_desk_word_belongs_to_a_tended_route_alone(tmp_path):
    from quarterdeck import cli
    args = cli.build_parser().parse_args(['set', 'worker5', 'model=gpt-6.3-astra', '--on-operator-word'])
    with pytest.raises(shipmod.ShipError, match="the desk's, on a tended ship alone"):
        cli.cmd_set(args)
