"""A busy post in a service pass's own reads: each skips that seat and keeps its work, recording no fault.

Stand-ins only: the post admission is made busy at its call; nothing else of the ship runs."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from quarterdeck import post, ship_locks, structure_outcome


@contextmanager
def busy_admission(*args, **kwargs):
    raise ship_locks.Busy('synthetic: post admission: lock synthetic.lock still held after 1s; skipped, tried again '
                          'later')
    yield  # pragma: no cover


def test_a_structure_outcome_keeps_its_candidate_and_records_no_wait(monkeypatch):
    waits = []
    monkeypatch.setattr(post, 'admission', busy_admission)
    monkeypatch.setattr(structure_outcome, '_wait', lambda *args: waits.append(args))
    tracker = structure_outcome.Passes()
    order = SimpleNamespace(id='ord-synthetic')
    tracker.candidates['ord-synthetic'] = 'a first pass'
    lifecycle = contextmanager(lambda **kwargs: (yield))
    seat = SimpleNamespace(_lifecycle=lifecycle)
    service = SimpleNamespace(structure_passes=tracker, seat=lambda name: seat, runtime='synthetic-runtime')
    with structure_outcome.observe(service, 'worker-1', order) as found:
        assert found is None
    assert tracker.candidates == {'ord-synthetic': 'a first pass'} and waits == []


def test_a_busy_selection_alarm_does_not_stop_the_reading_of_seats(monkeypatch, tmp_path):
    from quarterdeck import alarms, service as servicemod

    def busy(*args, **kwargs):
        raise ship_locks.Busy('synthetic: post admission busy')
    seat = SimpleNamespace(name='worker-1', session=SimpleNamespace(human=False))
    journal = tmp_path / 'selection.json'
    journal.write_text('{}')
    monkeypatch.setattr(servicemod, 'seats', lambda *args: [seat])
    monkeypatch.setattr(alarms, 'path', lambda *args: journal)
    monkeypatch.setattr(alarms, 'notify', busy)
    svc = servicemod.Service.__new__(servicemod.Service)
    svc.ship, svc.tmux, svc.runtime = SimpleNamespace(), None, tmp_path
    assert servicemod.Service.resolved_seats(svc) == [seat], 'every step still reads its seats this pass'
