"""Manual subscriptions persist. Older selections remain hints subject to declared pool order."""


import json
from types import SimpleNamespace

import pytest

from quarterdeck import cli, install, ledger, seat as seatmod
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.types import Screen
from quarterdeck.seat import EXPLICIT, Seat, SelectionError, read_seat
from quarterdeck.ship import ShipError
from .test_own_copy_modes import fact, inert_copy, state, vessel  # noqa: F401 (fixtures)
from .test_saved_pool_selection import migrated  # noqa: F401 (fixture)
from .test_cross_program_failover import current_handoff, running, usage  # noqa: F401 (fixture)


def down_on(r, pool):
    """The worker down, its saved choice ``pool``, as failover or an older ship file left it."""
    r.worker.down()
    assert r.worker.launched() is None
    (r.worker.trusted / 'pool').write_text(pool + '\n')
    return Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)


def walls(monkeypatch, *walled):
    """The ledger shows these pools walled, and room known on every other: the reading the service routes by."""
    class Book:
        quota = SimpleNamespace(room_known=lambda name, *, scope=None: True)

        def walled(self, name, ship=None, *, scope=None):
            return name in walled

        def usage_known(self, name, *, scope=None):
            return True

        def catching_up(self):
            return False

        def close(self):
            pass

    monkeypatch.setattr(ledger.Ledger, 'reading', classmethod(lambda cls, path: Book()))


def test_a_saved_later_choice_gives_way_to_the_first_with_room_and_starts_fresh_on_another_program(migrated,
                                                                                                    monkeypatch):
    r = migrated
    walls(monkeypatch)  # room known on both
    seat = down_on(r, 'second')
    assert seat.pool.name == 'second'
    proof = seat.up()
    assert proof.startswith('worker: launched on first (the first declared choice with room, before its saved '
                            'second); its saved choice was second')
    after = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    assert (after.trusted / 'pool').read_text() == 'first\n' and after.pool.name == 'first'
    assert after.launched().pool == 'first' and after.launched().harness == 'codex'
    assert r.launches[-1][:2] == ('codex', 'first')


def test_the_saved_choice_stays_when_every_earlier_choice_is_walled(migrated, monkeypatch):
    r = migrated
    walls(monkeypatch, 'first')
    seat = down_on(r, 'second')
    assert seat.launch_choice() == ('second', 'its saved choice')
    proof = seat.up(resume=False)
    assert proof.startswith('worker up in'), 'a launch on its saved choice is as it always was'
    after = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    assert after.pool.name == 'second' and after.launched().harness == 'claude'


def test_with_every_choice_walled_the_saved_choice_stays(migrated, monkeypatch):
    r = migrated
    walls(monkeypatch, 'first', 'second')
    seat = down_on(r, 'second')
    assert seat.launch_choice() == ('second', 'every declared choice is walled; its saved choice stays')


def test_a_saved_choice_the_ship_file_no_longer_declares_gives_way_only_at_a_launch(migrated):
    r = migrated
    r.worker.down()
    (r.worker.trusted / 'pool').write_text('withdrawn\n')
    with pytest.raises(SelectionError, match="saved pool 'withdrawn' has no declared choice"):
        Seat(r.ship, r.ship.seat('worker'), r.tmux)
    reading = read_seat(r.ship, r.ship.seat('worker'), r.tmux)
    assert 'selection unknown' in str(reading.error), 'every reading still names it'
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    proof = seat.up()
    assert proof.startswith('worker: launched on first')
    assert Seat(r.ship, r.ship.seat('worker'), r.tmux).pool.name == 'first'


def test_an_undeclared_saved_choice_with_a_launch_on_file_is_still_refused(migrated):
    r = migrated
    (r.worker.trusted / 'pool').write_text('withdrawn\n')
    assert r.worker.launched() is not None
    with pytest.raises(SelectionError, match='has no declared choice'):
        Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)


def test_qd_set_on_a_down_seat_saves_the_choice_across_launches(migrated, monkeypatch):
    r = migrated
    walls(monkeypatch)  # room known on both
    r.worker.down()
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    answer = cli.select(r.ship, seat, ['pool=second'], departure='limit')
    assert answer == 'worker: pool second chosen for its next launch and saved for later starts (it is down); qd up worker launches it there'
    assert (seat.trusted / 'pool').read_text() == 'second\n' and (seat.trusted / EXPLICIT).read_text() == 'second\n'
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    proof = seat.up()
    assert proof.startswith('worker: launched on second (chosen for this launch by qd set)')
    assert not (seat.trusted / EXPLICIT).exists(), 'the next-launch marker is consumed'
    assert Seat(r.ship, r.ship.seat('worker'), r.tmux).launched().pool == 'second'
    r.live.clear()
    again = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    again.down()
    proof = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True).up()
    assert proof.startswith('worker: launched on second (its saved manual choice)')
    assert Seat(r.ship, r.ship.seat('worker'), r.tmux).launched().pool == 'second'


@pytest.mark.parametrize('override', [False, True])
def test_redeclaring_a_down_seat_reconciles_the_actual_pool_and_the_saved_plan(migrated, override):
    from quarterdeck import pool_plan, ship as shipmod
    from .test_pool_choices import declaration
    from .test_saved_pool_selection import CHOICES

    r = migrated
    seat = down_on(r, 'first')
    cli.select(r.ship, seat, ['pool=second'], departure='limit')
    if override:
        seat.up(resume=False, pool='first', pool_once=True)
        seat.down()
    assert pool_plan.read(seat).saved == 'second'
    assert seat._selection_name() == ('first' if override else 'second')

    # With an override the new declaration matches the preference but not
    # the last home. Without one it supersedes a still-pending qd set.
    declared, program = ('second', 'claude') if override else ('first', 'codex')
    text = shipmod.edit(r.ship.file.read_text(), 'seats.worker', 'pool', declared)
    r.ship.file.write_text(shipmod.edit(text, 'seats.worker', 'harness', program))
    changed = shipmod.load(r.ship.folder)
    moved = Seat(changed, changed.seat('worker'), r.tmux, launching=True)
    assert moved._redeclared_while_down()
    expected = 'second' if override else None
    assert pool_plan.read(moved).saved == expected
    moved.up(resume=False)
    assert (moved.launched().pool, moved.launched().harness) == (declared, program)
    assert moved._selection_name() == declared
    assert not (moved.trusted / EXPLICIT).exists()
    moved.down()
    restored = declaration(r.ship.folder, CHOICES)
    again = Seat(restored, restored.seat('worker'), r.tmux, launching=True)
    assert pool_plan.read(again) == pool_plan.Plan(expected)
    assert again.launch_choice()[0] == declared


def test_a_refused_launch_keeps_the_qd_set_choice_and_the_next_up_takes_it(migrated, monkeypatch):
    """A person's choice is used up only by a launch that starts: one refused at a door of _up leaves it as set."""
    from quarterdeck import write_bound
    r = migrated
    walls(monkeypatch)  # room known on both: without the choice the next up would take first
    r.worker.down()
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    cli.select(r.ship, seat, ['pool=second'], departure='limit')
    real = write_bound.require_clear

    def stopped_at_its_bound(seat):
        raise ShipError(f'{seat.name}: stopped at its write bound')
    monkeypatch.setattr(write_bound, 'require_clear', stopped_at_its_bound)
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    launches = len(r.launches)
    with pytest.raises(ShipError, match='stopped at its write bound'):
        seat.up()
    assert seat.launched() is None and len(r.launches) == launches, 'refused before anything was started'
    assert (seat.trusted / EXPLICIT).read_text() == 'second\n', 'a refused launch keeps the choice as the person set it'
    assert (seat.trusted / 'pool').read_text() == 'second\n'
    monkeypatch.setattr(write_bound, 'require_clear', real)
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    assert seat.up().startswith('worker: launched on second (chosen for this launch by qd set)')
    assert not (seat.trusted / EXPLICIT).exists(), 'the launch that started takes the choice'
    assert Seat(r.ship, r.ship.seat('worker'), r.tmux).launched().pool == 'second'


def test_qd_set_never_writes_a_choice_while_a_launch_is_on_file(migrated):
    r = migrated
    r.live.clear()  # the pane is gone, its launch still on file
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    assert not seat.is_up and seat.launched() is not None
    with pytest.raises(ShipError, match='its last launch is still on file'):
        cli.select(r.ship, seat, ['pool=second'], departure='limit')
    assert not (seat.trusted / EXPLICIT).exists() and not (seat.trusted / 'pool').exists()


def test_qd_set_on_an_up_seat_still_asks_the_service(migrated, monkeypatch):
    r = migrated
    asked = []
    monkeypatch.setattr(cli.service, 'request', lambda runtime, kind, **data: asked.append((kind, data)) or 'asked')
    assert cli.select(r.ship, r.worker, ['pool=second'], departure='limit') == 'asked'
    from quarterdeck.request_queue import launch_binding
    assert asked == [('select', {'seat': 'worker', 'pool': 'second', 'origin': launch_binding(r.worker), 'departure': 'limit'})]
    assert not (r.worker.trusted / EXPLICIT).exists()


def test_qd_up_pool_saves_a_declared_choice_and_refuses_another(migrated):
    r = migrated
    seat = down_on(r, 'first')
    with pytest.raises(ShipError, match="--pool 'elsewhere' is not one of its declared choices"):
        seat.up(pool='elsewhere')
    assert seat.launched() is None
    proof = seat.up(pool='second')
    assert proof.startswith('worker: launched on second (chosen for this launch by qd up --pool); its saved '
                            'choice was first')


def test_qd_up_pool_names_a_seat(migrated):
    r = migrated
    with pytest.raises(ShipError, match='--pool names one seat: give the seat'):
        cli.cmd_up(SimpleNamespace(ship=str(r.ship.folder), seat=None, pool='second', fresh=False))


def test_a_seat_that_is_up_is_never_moved_by_its_launch_choice(migrated):
    r = migrated
    assert r.worker.is_up
    with pytest.raises(ShipError, match='is up in %1'):
        r.worker.up()
    with pytest.raises(ShipError, match='is up in %1'):
        r.worker.up(pool='second')
    assert not (r.worker.trusted / 'pool').exists() and r.worker.launched().pool == 'first'


def test_bring_up_launches_down_seats_by_the_ship_file(migrated, monkeypatch):
    r = migrated
    walls(monkeypatch)  # room known on both
    down_on(r, 'second')
    monkeypatch.setattr(seatmod.shipmod, 'fence', lambda ship: 'fenced')
    proofs = seatmod.bring_up(r.ship, r.tmux)
    assert any(line.startswith('worker: launched on first') for line in proofs), proofs


def test_the_delegated_up_carries_the_pool_and_never_drops_it(vessel, monkeypatch):  # noqa: F811
    inert_copy(vessel.runtime / 'venv', 'installed')
    state(vessel, fact())
    monkeypatch.setattr(install, 'running_from', lambda path: True)
    calls = []
    monkeypatch.setattr(install.subprocess, 'run', lambda argv, **kwargs: calls.append(argv) or SimpleNamespace(
        returncode=0, stdout=json.dumps(['synthetic launched'])))
    assert install.delegate_up(vessel, seat='synthetic-worker', fresh=False, reload_required=True,
                               pool='synthetic-choice') == ['synthetic launched']
    assert calls[0][-3:] == ['synthetic-worker', '--pool', 'synthetic-choice']
    install.delegate_up(vessel, seat='synthetic-worker', fresh=True, reload_required=True)
    assert '--pool' not in calls[1]
    install.delegate_up(vessel, seat='synthetic-worker', fresh=True, reload_required=True,
                        pool='synthetic-choice', pool_once=True)
    assert calls[2][-4:] == ['synthetic-worker', '--fresh', '--pool-once', 'synthetic-choice']


def test_qd_set_on_a_down_seat_through_the_cli_keeps_the_ship_file(migrated, capsys, monkeypatch):
    r = migrated
    r.worker.down()
    r.ship.file.write_text(r.ship.file.read_text().replace('[ship]', '[ship]\ncode="checkout"', 1))
    before = r.ship.file.read_bytes()
    monkeypatch.setattr(cli.service, 'request', lambda *a, **k: pytest.fail('a down seat needs no service request'))
    assert cli.main(['--ship', str(r.ship.folder), 'set', 'worker', 'pool=second', '--departure', 'limit']) == 0
    out, err = capsys.readouterr()
    assert not err and 'pool second chosen for its next launch' in out
    assert r.ship.file.read_bytes() == before
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    assert seat.up().startswith('worker: launched on second (chosen for this launch by qd set)')


def test_a_launch_after_the_pane_exits_reseeds_its_old_pool_before_selection(running):
    r = running
    current_handoff(r)
    r.svc.account()
    r.svc.failover()
    assert r.seat.pool.name == 'second'
    r.seat.tmux.kill_window(r.seat.launched().pane)
    usage(r.svc, 'first', 0.2)
    r.reseeds.clear()
    proof = r.seat.up()
    assert proof.startswith('worker: launched on first')
    assert r.reseeds and all(pool == launched for pool, harness, launched in r.reseeds)
    assert r.reseeds[0] == ('second', 'claude', 'second')
    assert r.seat.launched().pool == 'first' and r.seat.launched().harness == 'codex'


def walled_now(monkeypatch, *walled):
    """The ledger shows these pools walled for the running seat."""
    from quarterdeck import quota
    monkeypatch.setattr(quota, 'current_walled', lambda seat, book, **kwargs: seat.pool.name in walled)
    walls(monkeypatch, *walled)


@pytest.mark.parametrize('how', ['restart', 'fresh'])
@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_a_relaunch_off_a_walled_pool_takes_the_first_declared_choice_with_room(migrated, monkeypatch, how):
    r = migrated
    walled_now(monkeypatch, 'first')
    assert r.worker.is_up and r.worker.launched().pool == 'first'
    # program_at_rest covers the ordinary input proof. The subscription crossing
    # also reads the actual composer at final admission.
    monkeypatch.setattr(CodexHarness, 'screen', lambda *a: Screen('', '', working=False))
    handoff = current_handoff(SimpleNamespace(seat=r.worker, source=r.source))
    proof = getattr(r.worker, how)()
    assert 'worker: relaunched on second, not on its walled first' in proof
    after = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    assert after.pool.name == 'second' and after.launched().pool == 'second'
    [(program, pool, argv)] = r.launches
    assert (program, pool) == ('claude', 'second') and handoff.id in argv[-1]


@pytest.mark.parametrize('how', ['restart', 'fresh'])
@pytest.mark.usefixtures('program_at_rest')
def test_a_program_change_with_unknown_activity_keeps_the_old_launch(migrated, monkeypatch, how):
    r = migrated
    walled_now(monkeypatch, 'first')
    launch = r.worker.launched()
    current_handoff(SimpleNamespace(seat=r.worker, source=r.source))
    with pytest.raises(ShipError, match='subscription departure evidence changed before retirement'):
        getattr(r.worker, how)()
    assert r.worker.is_up and r.worker.launched() == launch and not r.launches
    assert not r.worker._retirement_attempted


@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_a_relaunch_on_a_pool_with_room_stays_where_it_is(migrated, monkeypatch):
    r = migrated
    walled_now(monkeypatch)  # nothing walled
    proof = r.worker.restart()
    assert 'relaunched on' not in proof
    assert Seat(r.ship, r.ship.seat('worker'), r.tmux).launched().pool == 'first'


@pytest.mark.usefixtures('program_at_rest')  # its subject is not what waits in the program
def test_a_relaunch_with_every_choice_walled_stays_where_it_is(migrated, monkeypatch):
    r = migrated
    walled_now(monkeypatch, 'first', 'second')
    proof = r.worker.restart()
    assert 'relaunched on' not in proof
    assert Seat(r.ship, r.ship.seat('worker'), r.tmux).launched().pool == 'first'


@pytest.mark.parametrize('walled', [('first',), ()], ids=['first-spent', 'first-open'])
@pytest.mark.parametrize('switching', [False, True], ids=['order', 'with-harness'])
def test_a_dropped_running_pool_names_the_launch_choice_not_always_the_first(tmp_path, monkeypatch, walled, switching):
    from quarterdeck.ship import load

    def declaration(_, pools):
        (tmp_path / 'ship.toml').write_text(
            '[ship]\nname="synthetic"\n' + ''.join(f'[pools.{name}]\nprovider="openai"\n'
                                                   for name in ('first', 'second', 'third'))
            + '[sessions.crew]\n[seats.worker]\nsession="crew"\nharness="codex"\nmodel="synthetic-source"\n'
            + f'pool={pools}\n')
        return load(tmp_path)

    ship = declaration(tmp_path, '["first", "second", "third"]')
    running = Seat(ship, ship.seat('worker'), SimpleNamespace(pane=lambda ident: None))
    running.trusted.mkdir(parents=True, exist_ok=True)
    seatmod.Launched('%1', 101, '2026-11-24T00:00:00+00:00', 'third', None, ['codex'], 'synthetic',
                     'codex').write(running.trusted / 'launch.json')
    declaration(tmp_path, '["first", "second"]')  # the edit the answer describes: third is dropped
    walls(monkeypatch, *walled)
    seat = SimpleNamespace(name='worker', is_up=True, pool=SimpleNamespace(name='third'))
    said = cli.pool_order_guidance(ship, seat, 'first,second', switching=switching)
    choice = 'second (' if walled else 'first ('  # Seat.launch_choice: first spent, second has room
    if switching:  # qd fresh decides its own pool: no prediction is appended
        assert said == '  pool written; qd fresh worker applies it with the harness'
    else:
        assert said.startswith('  pool order written; third is no longer declared: worker keeps running there, '
                               f'and its next launch takes {choice}')


def test_selecting_the_running_override_saves_it_only_for_the_matching_launch(running):
    from quarterdeck import pool_plan, request_queue
    r = running
    usage(r.svc, 'first', 0.1)
    previous = request_queue.launch_binding(r.seat)
    r.seat.down()
    cli.select(r.seat.ship, r.seat, ['pool=first'])
    r.seat.up(resume=False, pool='second', pool_once=True)
    current = request_queue.launch_binding(r.seat)
    assert 'changed or ended' in r.svc.select_request(r.seat, 'second', dict(origin=previous))
    assert pool_plan.read(r.seat) == pool_plan.Plan('first', once='first')
    assert 'saved for later starts' in r.svc.select_request(r.seat, 'second', dict(origin=current))
    assert request_queue.launch_binding(r.seat) == current
    assert pool_plan.read(r.seat) == pool_plan.Plan('second')
    r.seat.down()
    assert r.seat.launch_choice() == ('second', 'its saved manual choice')


def test_live_selection_moves_its_preference_only_after_successful_failover(running):
    from quarterdeck import pool_plan
    r = running
    usage(r.svc, 'first', 0.1)
    r.svc.select(r.seat, 'second')
    assert r.seat.launched().pool == pool_plan.read(r.seat).saved == 'second'
    usage(r.svc, 'second', 1.0)
    usage(r.svc, 'third', 1.0)
    usage(r.svc, 'first', 1.0)
    r.svc.failover()
    assert r.seat.launched().pool == pool_plan.read(r.seat).saved == 'second'
    usage(r.svc, 'third', 0.2)
    r.svc.failover()
    assert r.seat.launched().pool == pool_plan.read(r.seat).saved == 'third'
    usage(r.svc, 'first', 0.1)
    assert r.seat.launch_choice() == ('third', 'its saved manual choice')


@pytest.mark.parametrize('how', ['set', 'up', 'once', 'live'])
def test_explicit_key_launch_preserves_saved_subscription(running, key_file, how):
    from quarterdeck import pool_plan
    from .test_key_pool_doors import KEY, keyed
    r = running
    key_file.write(paid=KEY)
    keyed(r, 'third')
    usage(r.svc, 'first', 0.1)
    r.svc.select(r.seat, 'second')
    assert pool_plan.read(r.seat).saved == 'second'
    if how == 'live':
        r.svc.select(r.seat, 'third')
    else:
        r.seat.down()
        if how == 'set':
            cli.select(r.seat.ship, r.seat, ['pool=third'])
            r.seat.up(resume=False)
        else:
            r.seat.up(resume=False, pool='third', pool_once=how == 'once')
    launch = r.seat.launched()
    assert launch.pool == launch.pool_selected == 'third'
    assert not (r.seat.trusted / EXPLICIT).exists()
    assert pool_plan.read(r.seat).saved == 'second'
    r.seat.down()
    assert r.seat.launch_choice() == ('second', 'its saved manual choice')
    r.seat.up(resume=False)
    assert r.seat.launched().pool == 'second'


@pytest.mark.parametrize('once', [False, True])
def test_refused_named_start_retains_the_previous_manual_choice(migrated, monkeypatch, once):
    from quarterdeck import write_bound
    r = migrated
    walls(monkeypatch)
    seat = down_on(r, 'first')
    cli.select(r.ship, seat, ['pool=second'], departure='limit')
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    with monkeypatch.context() as patch:
        def refuse(_):
            raise ShipError('synthetic refusal')
        patch.setattr(write_bound, 'require_clear', refuse)
        with pytest.raises(ShipError, match='synthetic refusal'):
            seat.up(pool='first', pool_once=once)
    after = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    assert after.pool.name == after.launch_choice()[0] == 'second'
    assert after.launched() is None
    after.up(resume=False)
    assert after.launched().pool == 'second'


@pytest.mark.parametrize('once', [False, True])
def test_cut_after_start_decision_remembers_exactly_what_was_chosen(migrated, monkeypatch, once):
    from quarterdeck import pool_plan
    r = migrated
    walls(monkeypatch)
    seat = down_on(r, 'first')
    cli.select(r.ship, seat, ['pool=first'])
    go = seat._go

    def cut(*args):
        go(*args)
        raise SystemExit('synthetic interruption')

    monkeypatch.setattr(seat, '_go', cut)
    with pytest.raises(SystemExit, match='synthetic interruption'):
        seat.up(pool='second', pool_once=once)
    current = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    assert current.launched().pool == 'second'
    expected = 'first' if once else 'second'
    assert pool_plan.read(current).saved == expected
    current.down()
    assert pool_plan.read(current).saved == expected
    assert current.launch_choice()[0] == expected


def test_flags_are_exclusive_and_help_names_both(capsys):
    parser = cli.build_parser()
    with pytest.raises(SystemExit) as error:
        parser.parse_args(['up', 'worker', '--pool', 'second', '--pool-once', 'first'])
    assert error.value.code == 2
    with pytest.raises(SystemExit) as help_exit:
        parser.parse_args(['up', '--help'])
    assert help_exit.value.code == 0
    help_text = ' '.join(capsys.readouterr().out.split())
    assert '--pool CHOICE' in help_text and 'save its declared pool' in help_text
    assert 'a key applies only to this launch' in help_text
    assert '--pool-once CHOICE' in help_text and 'this launch only' in help_text


@pytest.mark.parametrize('how', ['restart', 'fresh'])
@pytest.mark.usefixtures('program_at_rest')
def test_ordinary_relaunch_ends_the_override_and_uses_the_saved_subscription(migrated, monkeypatch, how):
    from quarterdeck import pool_plan
    r = migrated
    walled_now(monkeypatch)
    seat = down_on(r, 'first')
    cli.select(r.ship, seat, ['pool=second'], departure='limit')
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    seat.up(resume=False, pool='first', pool_once=True)
    assert seat.launched().pool == 'first'
    assert pool_plan.read(seat).saved == 'second'
    proof = getattr(seat, how)()
    assert 'one-launch choice ended' in proof
    assert seat.launched().pool == 'second'
    assert pool_plan.read(seat) == pool_plan.Plan(
        'second', departure=dict(home='codex', away='claude', reason='limit'))


def test_temporary_choice_never_turns_a_legacy_hint_into_a_preference(migrated, monkeypatch):
    from quarterdeck import pool_plan
    r = migrated
    walls(monkeypatch)
    seat = down_on(r, 'second')
    seat.up(resume=False, pool='first', pool_once=True)
    assert seat.launched().pool == 'first'
    seat.down()
    assert seat._saved_name() == 'second'
    assert pool_plan.read(seat).saved is None
    assert seat.launch_choice()[0] == 'first'
