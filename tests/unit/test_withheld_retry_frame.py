"""A withheld delivery is tried again once its screen has changed since the frame the withholding was decided on, never
since a later capture. Frames are served from fixtures and changed only by the test's own hooks: no sleeps, no clocks."""

from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import service, ship as shipmod, watch
from quarterdeck.door import Delivery, Door
from quarterdeck.harness.base import Join
from quarterdeck.seat import Launched, Seat
from tests.conftest import FIXTURES


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture(params=['startup-logo', 'startup-default'])
def world(request, drydock, monkeypatch):
    folder = FIXTURES / 'codex' / '0.166.0'
    starting, ready = (folder / f'{request.param}.txt').read_text(), (folder / 'startup-ready.txt').read_text()
    shown = [ready]
    ship = shipmod.load(drydock)
    spec = replace(ship.seat('worker-1'), harness='codex')
    ship.seats[spec.name] = spec
    pane = SimpleNamespace(id='%1', pid=123, dead=False, width=320, in_mode=False)

    def forbidden(*args, **kwargs):
        pytest.fail('nothing is typed into a frame the door refused')

    tmux = SimpleNamespace(capture=lambda *args, **kwargs: shown[0], pane=lambda _: pane, keys=forbidden,
                           paste=forbidden)
    seat = Seat(ship, spec, tmux)
    monkeypatch.setattr(seat, 'pane', lambda: pane)
    monkeypatch.setattr(seat, 'join', lambda: Join(None, 'no record yet'))
    monkeypatch.setattr(seat, 'record', lambda: None)
    launched = Launched('%1', 123, datetime.now(timezone.utc).isoformat(), spec.pools[0], None, ['codex'],
                        '0.166.0', 'codex')
    monkeypatch.setattr(seat, 'launched', lambda: launched)
    monkeypatch.setattr(watch, 'seats', lambda *_: [seat])
    monkeypatch.setattr(service, 'seats', lambda *_: [seat])
    svc = service.Service(ship, tmux)
    try:
        yield SimpleNamespace(seat=seat, shown=shown, svc=svc, starting=starting, ready=ready)
    finally:
        svc.ledger.close()


def scripted(monkeypatch, w, first):
    """The door's first delivery runs as scripted by ``first``; every later one is counted and accepted (the
    program side of a delivery is not this test's subject)."""
    real, calls = Door._deliver, []

    def deliver(self, text, *args, **kwargs):
        calls.append(text)
        if len(calls) == 1:
            return first(self, real, text, *args, **kwargs)
        return Delivery('delivered', 'synthetic acceptance')
    monkeypatch.setattr(Door, '_deliver', deliver)
    return calls


def as_read(w, frame):
    """A frame's text as the door reads it, the representation _due compares (Door.screen().text)."""
    before, w.shown[0] = w.shown[0], frame
    try:
        return Door(w.seat).screen().text
    finally:
        w.shown[0] = before


def results(w, order):
    return [attempt.result for attempt in w.svc.attempts.for_message(order.id)]


def test_a_redraw_between_the_refusal_and_any_later_capture_never_suppresses_the_retry(world, monkeypatch):
    w = world

    def drawing_then_drawn(self, real, *args, **kwargs):
        w.shown[0] = w.starting  # the frame this delivery reads: the box is not drawn
        refused = real(self, *args, **kwargs)
        assert refused.result == 'withheld' and 'starting' in refused.detail
        w.shown[0] = w.ready  # the redraw finishes after the refusal, before the service reads the pane again
        return refused
    calls = scripted(monkeypatch, w, drawing_then_drawn)
    order = w.svc.store.new('order', 'operator', w.seat.name, 'Do the work')
    w.svc.deliveries()
    assert len(calls) == 1 and results(w, order) == ['withheld']
    remembered = w.svc.withheld.get((order.id, w.seat.name))
    w.svc.deliveries()
    # The lost retry itself, read through nothing this change adds: the ready frame is on the screen, the next tick
    # passes, and the withheld delivery must be tried again.
    assert len(calls) == 2, f'a withheld delivery was not tried again on the next tick (remembered: {remembered!r:.60})'
    assert results(w, order) == ['withheld', 'delivered'], 'retried once, on the next tick'
    assert remembered == as_read(w, w.starting), 'it waited on the frame the refusal saw, not a later capture'
    for _ in range(3):
        w.svc.deliveries()
    assert len(calls) == 2, 'no duplicate once delivered'


def test_an_ordinary_withholding_waits_for_its_frame_to_change_then_retries_once(world, monkeypatch):
    w = world

    def drawing(self, real, *args, **kwargs):
        w.shown[0] = w.starting
        return real(self, *args, **kwargs)  # the frame stays as the refusal saw it
    calls = scripted(monkeypatch, w, drawing)
    order = w.svc.store.new('order', 'operator', w.seat.name, 'Do the work')
    w.svc.deliveries()
    assert results(w, order) == ['withheld']
    for _ in range(3):
        w.svc.deliveries()
    assert len(calls) == 1 and results(w, order) == ['withheld'], 'an unchanged frame is not tried again'
    w.shown[0] = w.ready
    w.svc.deliveries()
    assert len(calls) == 2 and results(w, order) == ['withheld', 'delivered']
    for _ in range(3):
        w.svc.deliveries()
    assert len(calls) == 2


def test_a_withholding_that_read_no_frame_keeps_the_frame_seen_after_it(world, monkeypatch):
    w = world

    def frameless(self, real, *args, **kwargs):
        return Delivery('withheld', 'synthetic hold decided before any frame was read')
    calls = scripted(monkeypatch, w, frameless)
    order = w.svc.store.new('order', 'operator', w.seat.name, 'Do the work')
    w.svc.deliveries()
    assert w.svc.withheld[(order.id, w.seat.name)] == as_read(w, w.ready), 'as before this change'
    for _ in range(2):
        w.svc.deliveries()
    assert len(calls) == 1, 'no retry on every tick for a hold that never read the screen'
    assert results(w, order) == ['withheld']


def test_the_door_reports_only_its_own_deliverys_last_frame(world):
    w = world
    door = Door(w.seat)
    assert door.refused_frame() == (False, None)
    door.screen()
    w.shown[0] = w.starting
    assert door.deliver('Do the work').result == 'withheld'
    read, frame = door.refused_frame()
    assert read and frame.text == as_read(w, w.starting)
    w.shown[0] = w.ready
    assert door.refused_frame()[1].text == frame.text, 'a frame that changed since is not read back as the refusal'


def test_an_unread_refusing_frame_is_remembered_as_none_and_a_real_blank_one_as_blank(world, monkeypatch):
    w = world
    capture = w.seat.tmux.capture
    unreadable = [True]

    def failing_once(self, real, *args, **kwargs):
        def failing(*a, **k):
            if unreadable[0]:
                raise OSError('synthetic capture failure')
            return capture(*a, **k)
        monkeypatch.setattr(w.seat.tmux, 'capture', failing)
        try:
            return real(self, *args, **kwargs)
        finally:
            unreadable[0] = False
    calls = scripted(monkeypatch, w, failing_once)
    order = w.svc.store.new('order', 'operator', w.seat.name, 'Do the work')
    w.svc.deliveries()
    assert results(w, order) == ['withheld']
    assert w.svc.withheld[(order.id, w.seat.name)] == service.UNREAD_FRAME, 'no frame, never an empty screen'
    w.svc.deliveries()
    assert len(calls) == 2 and results(w, order) == ['withheld', 'delivered'], 'once a frame is read, tried once'


def test_a_refusal_on_a_blank_frame_waits_for_the_frame_to_change(world, monkeypatch):
    w = world

    def blank(self, real, *args, **kwargs):
        w.shown[0] = ''
        refused = real(self, *args, **kwargs)
        assert refused.result == 'withheld' and 'blank screen' in refused.detail
        return refused
    calls = scripted(monkeypatch, w, blank)
    order = w.svc.store.new('order', 'operator', w.seat.name, 'Do the work')
    w.svc.deliveries()
    assert w.svc.withheld[(order.id, w.seat.name)] == as_read(w, '')
    w.svc.deliveries()
    assert len(calls) == 1, 'the same blank frame is no change'
    w.shown[0] = w.ready
    w.svc.deliveries()
    assert len(calls) == 2 and results(w, order) == ['withheld', 'delivered']


def test_a_hold_that_clears_without_a_screen_change_is_still_tried_on_the_next_tick(world, monkeypatch):
    w = world

    def held(self, real, *args, **kwargs):
        self.screen()
        return Delivery('withheld', 'held: synthetic turn hold')
    calls = scripted(monkeypatch, w, held)
    order = w.svc.store.new('order', 'operator', w.seat.name, 'Do the work')
    w.svc.deliveries()
    assert (order.id, w.seat.name) not in w.svc.withheld, 'a hold keeps no frame, as before'
    w.svc.deliveries()
    assert len(calls) == 2 and results(w, order) == ['withheld', 'delivered']
