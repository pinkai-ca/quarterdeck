"""The split start, as it happened: qd down, then qd up --fresh, on a real seat (a drydock copy, its fake program and a
private tmux server). The seat's compaction journal holds a request asked of the conversation that ends; the seat has
an older marked self-order open and a newer unmarked reply to that request, published under its delivery hold. The
down retires the launch by proof and removes its file; qd up disarms the reservation before its launch. The start
carries the reply, or holds before its launch, and never the older marker."""
from __future__ import annotations

from dataclasses import replace

import pytest

from quarterdeck import cli, compaction, delivery_hold, post, seat as seatmod, ship as shipmod

from .test_refresh_handoff_held import opening, up

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
NAME = 'worker-1'


@pytest.fixture
def ship(drydock, tmux, monkeypatch):
    monkeypatch.setenv('QD_TMUX_SOCKET', tmux.socket)
    monkeypatch.setenv('QD_SHIP', str(drydock))
    monkeypatch.delenv('QD_SEAT', raising=False)
    return shipmod.load(drydock)


def command(ship, capsys, *argv):
    code = cli.main(['--ship', str(ship.folder), *argv])
    out = capsys.readouterr()
    return code, out.out + out.err


def asked(ship, seat, *, reply=True, published=True):
    """An older marked self-order, the conversation's compaction request, and (when asked) its reply and publication."""
    store = post.Store(ship.runtime)
    older = replace(store.prepare('order', NAME, NAME, 'Older synthetic marked handoff'), speed='fresh')
    store.write(older)
    request = store.new('order', post.SHIP, NAME, compaction.THRESHOLD_BODY)
    data = compaction.new()
    data.update(request=request.to_json(), protocol_requests=[request.id], source_launch=compaction.launch_key(seat),
                count=2)
    compaction.save(ship.runtime, NAME, data)
    answer = None
    if reply:
        answer = store.new('order', NAME, NAME, 'Current synthetic compaction reply', re=request.id)
        assert compaction.load(ship.runtime, NAME)['reserved'] == answer.id
        if published:
            # The hold its drop-time proof arms (tests/unit/test_delivery_hold.py proves that proof), with the posting
            # turn it records: the joined record, the turn and the launch's start.
            turn = dict(record=str(seat.record()), conversation=None, turn='synthetic-turn', input_at=None,
                        file=[0, 0], start=seat.launched().start)
            with post.admission(ship.runtime, NAME):
                assert delivery_hold.arm(ship.runtime, store, answer, request, owner='compaction',
                                         operator=str(ship.operator).lower(), now=post.now(), turn=turn) is not None
    return older, request, answer


def split_start(ship, capsys):
    code, said = command(ship, capsys, 'down', NAME)
    assert code == 0, said
    return command(ship, capsys, 'up', '--fresh', NAME)


def test_the_split_start_carries_the_newer_unmarked_reply_and_never_the_older_marker(ship, tmux, capsys):
    seat = up(ship, tmux, NAME)
    older, _, answer = asked(ship, seat)
    code, said = split_start(ship, capsys)
    assert code == 0, said
    text = opening(seatmod.Seat(ship, ship.seat(NAME), tmux))
    assert text.count(answer.body) == 1 and older.body not in text
    assert older.id in text, 'the older marker stays open, by its index line alone'


def test_the_split_start_with_no_reply_types_no_handoff_and_says_so(ship, tmux, capsys):
    seat = up(ship, tmux, NAME)
    older, request, _ = asked(ship, seat, reply=False)
    code, said = split_start(ship, capsys)
    assert code == 0, said
    text = opening(seatmod.Seat(ship, ship.seat(NAME), tmux))
    assert older.body not in text
    assert f'qd > no handoff carried: no reply to its compaction request {request.short} to carry' in text


def test_the_split_start_holds_before_launch_on_an_unpublished_reply(ship, tmux, capsys):
    seat = up(ship, tmux, NAME)
    _, _, answer = asked(ship, seat, published=False)
    code, said = split_start(ship, capsys)
    assert code != 0 and f'its reply {answer.short}' in said and 'not proved by its publication' in said, said
    assert seatmod.Seat(ship, ship.seat(NAME), tmux).launched() is None, 'nothing was launched'
