"""Remote control at the actual launch: a real seat keeps its declared link; a test seat starts without it, at every
start, unless one agreed test's claim names it; the command line itself is the last check. The synthetic program is
given Remote Control here so the link's flag can reach its command line; it opens nothing to any phone."""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path

import pytest

from quarterdeck import cli, daily_live, post, remote_test, seat as seatmod, ship as shipmod
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.ship import ShipError
from quarterdeck.tmux import Tmux, TmuxError

from .waiting import wait_for



@pytest.fixture(autouse=True)
def synthetic_link(monkeypatch):
    """The synthetic adapter offers Remote Control and passes its flag as Claude's does (claude.py launch). Returns
    each command line the adapter made, by seat."""
    launch = FakeHarness.launch
    made_for: dict[str, list] = {}

    def with_link(self, seat, *args, **kwargs):
        made = launch(self, seat, *args, **kwargs)
        made = replace(made, argv=(*made.argv, remote_test.FLAG, seat.display)) if seat.remote_control else made
        made_for.setdefault(seat.name, []).append(list(made.argv))
        return made
    monkeypatch.setattr(FakeHarness, 'remote_control', True)
    monkeypatch.setattr(FakeHarness, 'launch', with_link)
    return made_for


def talked(seat, tmux):
    """One turn taken, so a restart has a conversation to resume (test_seat._talked)."""
    wait_for(lambda: seat.harness.screen(tmux.capture(seat.pane().id)).box is not None)
    tmux.paste(seat.pane().id, 'hello')
    tmux.keys(seat.pane().id, 'Enter')
    record = wait_for(seat.record)
    wait_for(lambda: seat.harness.state(record).turns >= 1)


@pytest.fixture
def ship(drydock: Path) -> shipmod.Ship:
    text = (drydock / 'ship.toml').read_text() + '\n[seats.captain.settings]\nstep_seconds = "0.05"\n'
    (drydock / 'ship.toml').write_text(text)
    return shipmod.load(drydock)


def linked(seat) -> bool:
    return remote_test.FLAG in seat.launched().argv


def test_a_real_seat_keeps_its_declared_link_byte_for_byte_and_writes_nothing(ship, tmux):
    seat = seatmod.Seat(ship, replace(ship.seat('captain'), remote_control=True), tmux)
    seat.up()
    argv = seat.launched().argv
    assert argv[argv.index(remote_test.FLAG) + 1] == seat.spec.display
    assert not (seat.folder / remote_test.RECORD).exists()
    talked(seat, tmux)
    seat.restart()
    assert linked(seat), 'a restart of a real seat keeps it'
    plain = seatmod.Seat(ship, ship.seat('worker-1'), tmux)
    plain.up()
    assert not linked(plain), 'a real seat that declares none gets none'


def test_a_temporary_seat_on_a_real_ship_starts_without_the_link(ship, tmux, synthetic_link):
    spec = replace(ship.seat('captain'), name='check-remote', session='qd-check-remote', remote_control=True)
    with seatmod.temporary_seat(ship, tmux, spec, [], 'synthetic check') as seat:
        seat.up(resume=False)  # the caller starts what temporary_seat owns, as qd check does
        assert synthetic_link['check-remote'] and all(remote_test.FLAG not in argv
                                                      for argv in synthetic_link['check-remote'])
        assert json.loads((seat.folder / remote_test.RECORD).read_text())['withheld'] == 'a temporary seat'


def test_the_command_line_is_refused_when_the_link_reaches_it_unpermitted(ship, tmux, monkeypatch):
    seat = seatmod.Seat(ship, replace(ship.seat('captain'), remote_control=True), tmux)
    monkeypatch.setattr(remote_test, 'decide', lambda ship, spec: (spec, None, None, False))
    with pytest.raises(ShipError, match='without an agreed test; nothing was started'):
        seat.up()
    assert not seat.is_up and tmux.sessions() == []


ORIGIN = """\
[ship]
name = "origin"
operator = "operator"
code = "checkout"

[pools.fake]
provider = "synthetic"

[sessions.office]
title = "Office"
human = true

[sessions.crew]
title = "Crew"

[seats.desk]
session = "office"
role = "desk"
harness = "fake"
pool = "fake"
up = false

[seats.captain]
session = "crew"
role = "captain"
harness = "fake"
pool = "fake"
up = false

[seats.worker]
session = "crew"
role = "worker"
harness = "fake"
pool = "fake"
remote_control = true
up = false

[seats.worker.settings]
step_seconds = "0.05"

[seats.other]
session = "crew"
role = "worker"
harness = "fake"
pool = "fake"
remote_control = true
up = false
"""


@pytest.fixture
def origin(tmp_path):
    from quarterdeck import check_capacity
    slots = tmp_path / 'private-test-slots'
    slots.mkdir(mode=0o700)
    for name in check_capacity.NAMES:
        (slots / name).touch(mode=0o600)
    folder = tmp_path / 'origin'
    folder.mkdir()
    (folder / 'ship.toml').write_text(ORIGIN)
    ship = shipmod.load(folder)
    ship.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    return ship, slots


NAME = 'synthetic-link'
BODY = f'remote-test name={NAME} program=fake seat=worker'


def approve(ship, sender='desk'):
    return post.Store(ship.runtime).new('order', sender, post.SHIP, BODY, subject='Synthetic agreed remote test').id


def claims(ship) -> list[dict]:
    return [json.loads(path.read_text()) for path in sorted((ship.runtime / remote_test.FOLDER).glob('*.json'))]


def invoke(ship, slots, tmp_path, monkeypatch, exercise, **options):
    from quarterdeck import check_capacity
    monkeypatch.setattr(check_capacity, 'folder', lambda origin: slots)
    if 'remote_test' in options:
        options.setdefault('remote_test_name', NAME)
    return daily_live.invoke(ship, 'fake', tmp_path / 'scratch', '/synthetic/qd', exercise=exercise, **options)


def test_an_agreed_test_links_its_one_seat_through_restarts_and_fresh_seats_then_closes(origin, tmp_path,
                                                                                         monkeypatch):
    ship, slots = origin
    approval = approve(ship)
    seen = {}

    def exercise(copied, tmux, qd, env):
        seat = seatmod.Seat(copied, copied.seat('worker'), tmux)
        seat.up()
        seen['first'] = linked(seat)
        talked(seat, tmux)
        seat.restart()
        seen['restart'] = linked(seat)
        fresh = seatmod.Seat(shipmod.load(copied.folder), copied.seat('worker'), tmux)  # a move: loaded anew
        fresh.restart()
        seen['fresh'] = linked(fresh)
        other = seatmod.Seat(copied, copied.seat('other'), tmux)
        other.up()
        seen['other'] = linked(other)
        seen['record'] = json.loads((seat.folder / remote_test.RECORD).read_text())
        fresh.down()
        other.down()

    run = invoke(ship, slots, tmp_path, monkeypatch, exercise, remote_test=approval)
    assert run.exit_code == 0, run.output
    assert seen == dict(first=True, restart=True, fresh=True, other=False,
                        record=dict(seen['record'], remote_control=True, approval=approval))
    [saved] = claims(ship)
    assert saved['state'] == 'closed' and saved['outcome'] == 'passed' and saved['teardown'] == 'clean'
    assert saved['name'] == NAME and [launch['seat'] for launch in saved['launches']] == ['worker'] * 3
    assert run.retained is None and not Path(run.place).exists()
    store = post.Store(ship.runtime)
    assert store.closing_report(store.get(approval)) is not None, 'the approval order is closed with the test'


def test_without_an_agreed_test_a_copied_declaration_runs_locally_without_the_link(origin, tmp_path, monkeypatch):
    ship, slots = origin
    seen = {}

    def exercise(copied, tmux, qd, env):
        seat = seatmod.Seat(copied, copied.seat('worker'), tmux)
        seat.up()
        seen['linked'] = linked(seat)
        seen['why'] = json.loads((seat.folder / remote_test.RECORD).read_text())['withheld']
        seat.down()

    run = invoke(ship, slots, tmp_path, monkeypatch, exercise)
    assert run.exit_code == 0, run.output
    assert seen == dict(linked=False, why='a disposable ship')
    assert claims(ship) == []


def test_a_second_invocation_of_a_spent_approval_never_links(origin, tmp_path, monkeypatch):
    ship, slots = origin
    approval = approve(ship)
    assert invoke(ship, slots, tmp_path, monkeypatch, lambda *args: None, remote_test=approval).exit_code == 0
    started = []
    run = invoke(ship, slots, tmp_path, monkeypatch, lambda *args: started.append(1), remote_test=approval)
    assert run.exit_code is None and 'used once' in run.output and started == []
    assert run.retained is None and not Path(run.place).exists(), 'the refused invocation still cleans up'
    [saved] = claims(ship)
    assert saved['outcome'] == 'passed'


def test_a_failed_exercise_or_setup_closes_the_claim_and_still_tears_down(origin, tmp_path, monkeypatch):
    ship, slots = origin
    failing = approve(ship)

    def broken(copied, tmux, qd, env):
        raise RuntimeError('synthetic failure')
    run = invoke(ship, slots, tmp_path, monkeypatch, broken, remote_test=failing)
    assert run.exit_code is None and run.retained is None
    setup = approve(ship, sender='captain')

    def no_server(*args, **kwargs):
        raise TmuxError('synthetic server failure')
    monkeypatch.setattr(daily_live, 'open_private', no_server)
    run = invoke(ship, slots, tmp_path, monkeypatch, broken, remote_test=setup)
    assert run.exit_code is None and 'synthetic server failure' in run.output and run.retained is None
    by_id = {saved['approval']: saved for saved in claims(ship)}
    assert by_id[failing]['outcome'] == by_id[setup]['outcome'] == 'failed'
    assert by_id[failing]['teardown'] == by_id[setup]['teardown'] == 'clean'


def test_a_close_that_cannot_be_recorded_never_skips_the_teardown(origin, tmp_path, monkeypatch):
    ship, slots = origin
    approval = approve(ship)

    def unrecordable(*args, **kwargs):
        raise OSError('synthetic disk failure')
    monkeypatch.setattr(remote_test, 'close', unrecordable)
    run = invoke(ship, slots, tmp_path, monkeypatch, lambda *args: None, remote_test=approval)
    assert 'not closed: OSError' in run.output and run.exit_code is None, 'never a silent success'
    assert run.retained is None and not Path(run.place).exists()


def test_a_teardown_that_cannot_be_recorded_makes_the_run_unsuccessful(origin, tmp_path, monkeypatch):
    ship, slots = origin
    approval = approve(ship)

    def unrecordable(*args, **kwargs):
        raise ShipError('synthetic record failure')
    monkeypatch.setattr(remote_test, 'torn_down', unrecordable)
    run = invoke(ship, slots, tmp_path, monkeypatch, lambda *args: None, remote_test=approval)
    assert 'teardown not recorded: ShipError' in run.output and run.exit_code is None
    assert run.retained is None and not Path(run.place).exists()


def test_an_id_without_its_name_or_a_wrong_name_claims_nothing(origin, tmp_path, monkeypatch):
    ship, slots = origin
    approval = approve(ship)
    with pytest.raises(ShipError, match='both'):
        daily_live.invoke(ship, 'fake', tmp_path / 'scratch', '/synthetic/qd', exercise=lambda *a: None,
                          remote_test=approval)
    run = invoke(ship, slots, tmp_path, monkeypatch, lambda *args: None, remote_test=approval,
                 remote_test_name='another-name')
    assert run.exit_code is None and 'not another-name' in run.output and claims(ship) == []
    assert run.retained is None and not Path(run.place).exists()


def test_the_desks_own_qd_post_makes_an_approval_a_claim_accepts(origin, monkeypatch, capsys):
    ship, _ = origin
    monkeypatch.setenv('QD_SHIP', str(ship.folder))
    monkeypatch.setenv('QD_SEAT', 'desk')
    assert cli.main(['post', 'order', '--to', 'ship', '--subject', 'Agreed remote-control test', BODY]) == 0, \
        capsys.readouterr().err
    store = post.Store(ship.runtime)
    post.file_drops(store, ship)
    [message] = [m for m in post.Store(ship.runtime).all() if m.body.strip() == BODY]
    assert message.sender == 'desk' and message.to == post.SHIP
    assert remote_test.approval(ship, message.id, NAME, 'fake') == 'worker'


def test_a_retained_throwaway_is_recorded_on_the_claim_though_the_exercise_passed(origin, tmp_path, monkeypatch):
    ship, slots = origin
    approval = approve(ship)
    release = daily_live._release

    def retained(tmux, owned, made=None):
        assert release(tmux, owned, made=made) is None  # the real teardown runs; only its answer is the stand-in's
        return 'synthetic retention'
    monkeypatch.setattr(daily_live, '_release', retained)
    run = invoke(ship, slots, tmp_path, monkeypatch, lambda *args: None, remote_test=approval)
    assert run.exit_code == 0 and run.retained == 'synthetic retention'
    [saved] = claims(ship)
    assert saved['outcome'] == 'passed' and saved['teardown'] == 'retained: synthetic retention'
