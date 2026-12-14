"""Post refresh keeps its calling convention and the last resolved seats."""

import os
from types import SimpleNamespace

import pytest

from quarterdeck import post, presentation, service, servicectl, watch
from quarterdeck.ledger import Ledger
from tests.unit.test_retired_source_status import ALERT, SEAT, declaration, gone
from tests.unit.test_unread_seat_declaration import PartialShip

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def test_readable_declaration_uses_original_post_keywords_without_fallback(tmp_path, monkeypatch):
    svc = service.Service(declaration(tmp_path), SimpleNamespace())
    kept = object()
    doors = frozenset({SEAT})
    calls = []

    def refresh(retained, *, store, attempts, door_seats):
        assert retained is kept and store is svc.store and attempts is svc.attempts
        assert door_seats is doors
        calls.append(retained)
        return watch.Facts('ok', 0, 0, 0)

    def unexpected_full(*args, **kwargs):
        pytest.fail('a successful post refresh must not fall back to a full read')

    try:
        monkeypatch.setattr(watch, 'refresh_post', refresh)
        monkeypatch.setattr(presentation, 'publish', unexpected_full)
        monkeypatch.setattr(presentation, 'process_start', lambda pid: '1')
        monkeypatch.setattr(servicectl, 'read_heartbeat', lambda runtime: (os.getpid(), 0))
        monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
        svc.status_kept = kept
        svc.status_request = ('post', doors)
        assert svc.publish_status() is True
        assert calls == [kept] and svc.status_done == 'post' and svc.status_kept is kept
    finally:
        svc.ledger.close()


def test_unread_current_declines_opaque_collection_before_refresh(tmp_path, monkeypatch):
    unread = PartialShip(declaration(tmp_path), AttributeError('seats'))
    kept = object()

    def unexpected_refresh(*args, **kwargs):
        pytest.fail('an opaque collection cannot supply resolved seats with an unread declaration')

    monkeypatch.setattr(watch, 'refresh_post', unexpected_refresh)
    prepared, returned = presentation.prepare(unread, SimpleNamespace(), [], None, None, kept,
                                               frozenset(), False, False, os.getpid())
    assert prepared is None and returned is kept


def test_unread_current_keeps_resolved_seats_and_original_post_state(tmp_path, monkeypatch):
    prior = declaration(tmp_path, declared=True)
    with Ledger(prior.runtime / 'ledger.sqlite') as book:
        gone(book, tmp_path / 'gone')
    monkeypatch.setattr(watch, 'service_state', lambda *args, **kwargs: 'ok')
    tmux = SimpleNamespace()
    store, attempts = post.Store(prior.runtime), post.Attempts(prior.runtime)
    _, kept = watch.collect(prior, tmux, store=store, attempts=attempts)
    assert [seat.name for seat in kept.readable] == [SEAT]
    first_step = kept.steps[SEAT][0]
    pending = kept.contexts[SEAT]['pending']
    pending_work = kept.pending_work

    empty = declaration(tmp_path)
    assert not empty.seats
    unread = PartialShip(empty, None)
    prepared, refreshed = presentation.prepare(unread, tmux, [], store, attempts, kept,
                                                frozenset(), False, False, os.getpid())
    assert prepared['data']['alerts'].count(ALERT) == 1 and not prepared['whole']
    assert refreshed.ship is kept.ship is prior
    assert refreshed.selected is kept.selected and refreshed.readable is kept.readable
    assert refreshed.steps[SEAT][0] is not first_step
    assert kept.steps[SEAT][0] is first_step and kept.contexts[SEAT]['pending'] is pending
    assert kept.pending_work is pending_work
    recovered, _ = presentation.prepare(empty, tmux, [], store, attempts, refreshed,
                                         frozenset(), False, False, os.getpid())
    assert ALERT not in recovered['data']['alerts']


def test_readable_current_cannot_replace_unread_retained_ownership(tmp_path, monkeypatch):
    empty = declaration(tmp_path)
    with Ledger(empty.runtime / 'ledger.sqlite') as book:
        gone(book, tmp_path / 'gone')
    monkeypatch.setattr(watch, 'service_state', lambda *args, **kwargs: 'ok')
    tmux = SimpleNamespace()
    store, attempts = post.Store(empty.runtime), post.Attempts(empty.runtime)
    _, kept = watch.collect(PartialShip(empty, None), tmux, store=store, attempts=attempts)
    prepared, refreshed = presentation.prepare(empty, tmux, [], store, attempts, kept,
                                                frozenset(), False, False, os.getpid())
    assert refreshed is kept and prepared['data']['alerts'].count(ALERT) == 1
