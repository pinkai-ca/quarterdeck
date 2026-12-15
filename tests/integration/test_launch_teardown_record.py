"""qd's own teardown record of an ended launch, written by a real down and restart of a fake program on a private tmux
server, for a crew seat and a person's seat alike: one small file naming exactly the launch that ended, written over at
the next teardown, and proved against the seat's own launch journal, which holds that launch once. A record that cannot
be written leaves the down and restart as they were."""

from __future__ import annotations

from datetime import datetime

import pytest

from quarterdeck import credential, durable, end_proof, launch_teardown, seat as seatmod, ship as shipmod, trusted_files

from .waiting import start_with_conversation, wait_for


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture
def seat_of(drydock, tmux, monkeypatch):
    monkeypatch.setattr(credential, 'reseed', lambda _ship, seats, **bounds: [])
    ship = shipmod.load(drydock)
    made = []

    def make(name):
        seat = seatmod.Seat(ship, ship.seat(name), tmux)
        made.append(seat)
        return seat
    yield make
    for seat in made:
        if seat.is_up:
            seat.down()


def ended(seat, launched):
    return launch_teardown.proved(seat.trusted, datetime.fromisoformat(launched.at))


@pytest.mark.parametrize('name', ['captain', 'desk'], ids=['crew', 'person'])
def test_a_down_records_the_launch_it_ended(seat_of, name):
    seat = seat_of(name)
    assert seat.session.human is (name == 'desk')
    start_with_conversation(seat)  # its record joined, so its launch is in the seat's journal
    launched = seat.launched()
    assert not ended(seat, launched)
    assert seat.down().endswith('closed · process ended')
    assert ended(seat, launched) and seat.launched() is None
    assert not seatmod.process_alive(launched.pid, launched.start)


@pytest.mark.parametrize('name', ['captain', 'desk'], ids=['crew', 'person'])
def test_each_restart_records_the_launch_just_before_it(seat_of, name):
    seat = seat_of(name)
    start_with_conversation(seat)
    launches = [seat.launched()]
    for _ in range(2):
        with end_proof.automatic():  # the route an automatic move takes
            seat.restart()
        launches.append(seat.launched())
        assert launches[-1] != launches[-2]
        assert ended(seat, launches[-2]), 'the launch the restart ended'
        assert not ended(seat, launches[-1]), 'the running launch has no record'
    assert not ended(seat, launches[0]), 'written over: only the latest ended launch'


def test_a_record_that_cannot_be_written_changes_no_down(seat_of, monkeypatch):
    seat = seat_of('captain')
    seat.up(resume=False)
    launched = seat.launched()
    wait_for(lambda: seat.harness.synthetic_ready(seat.home))
    replace = durable.replace_file

    def refused(path, text, **options):
        if path.name == trusted_files.ENDED_LAUNCH:
            raise OSError('synthetic refusal')
        return replace(path, text, **options)

    monkeypatch.setattr(durable, 'replace_file', refused)
    assert seat.down().endswith('closed · process ended')
    assert seat.launched() is None and not ended(seat, launched)
    seat.up(resume=False)
    assert seat.is_up, 'the next up is as ever'
