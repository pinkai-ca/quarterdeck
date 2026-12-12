"""A down seat whose declared program or pool changed launches on the new one, with its home and selection."""

import pytest

from quarterdeck.seat import Seat

from .test_saved_pool_selection import migrated  # noqa: F401 (fixture)
from .test_undeclared_launch_pool import withdrawn  # noqa: F401 (fixture)


@pytest.mark.parametrize('withdrawn', ['plain'], indirect=True)
def test_a_down_seat_redeclared_on_another_program_launches_fresh_on_it(withdrawn):
    r = withdrawn
    r.worker.down()
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    proof = seat.up(resume=False)
    launch = seat.launched()
    assert (launch.pool, launch.harness, launch.resume) == ('second', 'claude', None), proof
    assert (seat.trusted / 'pool').read_text().strip() == 'second'
    successor = Seat(r.ship, r.ship.seat('worker'), r.tmux)  # read again: no disagreement between launch and choice
    assert (successor.pool.name, successor.harness.name) == ('second', 'claude')


@pytest.mark.parametrize('withdrawn', ['plain'], indirect=True)
def test_a_seat_whose_pane_died_on_the_old_program_retires_that_launch_and_moves(withdrawn):
    """As after a reboot: the old program's launch is still on record, its pane gone."""
    r = withdrawn
    old = r.worker.launched()
    r.live.pop(old.pane)
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    seat.up(resume=False)
    launch = seat.launched()
    assert launch != old and (launch.pool, launch.harness, launch.resume) == ('second', 'claude', None)
    assert (seat.trusted / 'pool').read_text().strip() == 'second'
    from quarterdeck import credential
    [worker] = [row for row in credential.participants(r.ship, [seat], include_usage=False)]
    assert worker.pool == 'second'  # the watch relinks this home to the new pool, never the old one
    successor = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    assert (successor.pool.name, successor.harness.name) == ('second', 'claude')


@pytest.mark.parametrize('withdrawn', ['plain'], indirect=True)
def test_an_explicit_pool_on_a_redeclared_down_seat_still_launches_there(withdrawn):
    r = withdrawn
    r.worker.down()
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    assert 'launched on second' in seat.up(resume=False, pool='second')
    assert (seat.launched().pool, seat.launched().harness) == ('second', 'claude')
    assert (seat.trusted / 'pool').read_text().strip() == 'second'


@pytest.mark.parametrize('withdrawn', ['plain'], indirect=True)
def test_a_down_seat_moved_to_another_pool_of_the_same_program_moves_its_selection(withdrawn):
    r = withdrawn
    r.worker.down()
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    seat.up(resume=False)
    seat.down()
    r.ship.file.write_text(r.ship.file.read_text().replace('pool = "second"', 'pool = "third"'))
    from quarterdeck import ship as shipmod
    r.ship = shipmod.load(r.ship.folder)
    assert r.ship.seat('worker').pools == ('third',)
    moved = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    proof = moved.up(resume=False)
    launch = moved.launched()
    assert (launch.pool, launch.harness) == ('third', 'claude'), proof
    assert (moved.trusted / 'pool').read_text().strip() == 'third'


@pytest.mark.parametrize('withdrawn', ['plain'], indirect=True)
def test_a_seat_already_on_its_declared_pool_launches_as_before(withdrawn):
    r = withdrawn
    r.worker.down()
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    seat.up(resume=False)
    seat.down()
    again = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    assert not again._redeclared_while_down()
    proof = again.up(resume=False)
    assert 'launched on' not in proof  # the ordinary path: nothing chosen, nothing moved
    assert (again.launched().pool, again.launched().harness) == ('second', 'claude')


def _watch_order(monkeypatch):
    """Record, in order, the old launch's retirement and the home's construction, with the pool it is built for."""
    from quarterdeck.harness.claude import ClaudeHarness
    order = []
    retire, build = Seat._relaunch_down, ClaudeHarness.build_home

    def relaunch_down(self, *args, **kwargs):
        order.append(('retire', self.launched().pool if self.launched() else None))
        return retire(self, *args, **kwargs)

    def build_home(self, home, spec, pool, ship_home):
        order.append(('home', pool.name))
        return build(self, home, spec, pool, ship_home)

    monkeypatch.setattr(Seat, '_relaunch_down', relaunch_down)
    monkeypatch.setattr(ClaudeHarness, 'build_home', build_home)
    return order


@pytest.mark.parametrize('withdrawn', ['plain'], indirect=True)
@pytest.mark.parametrize('selection', ['absent', 'already the new pool'])
def test_an_old_launch_is_retired_before_the_new_home_whatever_the_saved_selection(withdrawn, monkeypatch, selection):
    from quarterdeck import record_owner
    r = withdrawn
    old = r.worker.launched()
    r.live.pop(old.pane)  # the old program's pane died with its launch still on record
    if selection == 'absent':
        (r.worker.trusted / 'pool').unlink()
    else:
        (r.worker.trusted / 'pool').write_text('second\n')
    order = _watch_order(monkeypatch)
    seat = Seat(r.ship, r.ship.seat('worker'), r.tmux, launching=True)
    assert seat._redeclared_while_down()
    seat.up(resume=False)
    assert order[0] == ('retire', 'first') and ('home', 'second') in order
    assert order.index(('retire', 'first')) < order.index(('home', 'second'))
    launch = seat.launched()
    assert launch != old and (launch.pool, launch.harness, launch.resume) == ('second', 'claude', None)
    assert r.source.path in {item.path for item in record_owner.records(seat)}  # the old record is retained
    again = Seat(r.ship, r.ship.seat('worker'), r.tmux)
    assert ((again.trusted / 'pool').read_text().strip(), again.pool.name, again.harness.name) == (
        'second', 'second', 'claude')


def test_a_redeclared_down_seat_on_a_pool_its_program_cannot_use_keeps_its_launch(tmp_path, monkeypatch):
    """The chosen path refuses the new pool before the old launch is retired, as the ordinary path does."""
    from types import SimpleNamespace
    from quarterdeck import post
    from quarterdeck.seat import Launched
    from quarterdeck.ship import Pool, SeatSpec, Session, Ship, ShipError
    spec = SeatSpec("worker", "crew", "worker", "codex", ("bad",))
    ship = Ship(tmp_path, "synthetic", "operator", tmp_path,
                {"bad": Pool("bad", "anthropic"), "old": Pool("old", "openai")},
                {"crew": Session("crew", "crew")}, {"worker": spec})
    seat = Seat(ship, spec, SimpleNamespace(pane=lambda name: None))  # its pane is gone: the seat is down
    launch = Launched("%1", 101, post.now().isoformat(), "old", None, ["codex"], "synthetic", "codex")
    seat.folder.mkdir(parents=True)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    launch.write(seat.trusted / "launch.json")
    assert seat._redeclared_while_down()
    monkeypatch.setattr(seat, "_down", lambda: pytest.fail("refusal retired the existing launch"))
    monkeypatch.setattr(Seat, "_relaunch_down", lambda *a, **k: pytest.fail("refusal retired the existing launch"))
    with pytest.raises(ShipError, match="native harness claude"):
        seat.up(resume=False)
    assert seat.launched() == launch
