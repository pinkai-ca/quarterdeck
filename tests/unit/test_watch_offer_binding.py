"""The ordinary inbox waiter gives its own live generation to its binder once, under its admission, just before it
opens attempts (post.wait_batch's bind): nothing else of the offer changes, and a binder that fails changes nothing.
The binder itself (inbox_watch.retain_offered) is tested with a synthetic Claude record in
tests/contract/test_claude_watch_binding_at_offer.py."""

from __future__ import annotations

import pytest

from quarterdeck import inbox_watch, post
from quarterdeck.post import Store


def test_the_binder_runs_once_on_the_waiters_own_generation_before_any_attempt_opens(tmp_path):
    message = Store(tmp_path).new('order', 'captain', 'desk', 'Synthetic work')
    calls = []

    def bind(registration):
        assert registration['generation'] == inbox_watch.generation(tmp_path, 'desk'), 'its own, current'
        assert post.Attempts(tmp_path).latest('desk') == {}, 'no attempt is open yet'
        calls.append(registration['generation'])

    messages, opened = post.wait_batch(tmp_path, 'desk', interval=0.01, stop_after=1, bind=bind)
    assert [m.id for m in messages] == [message.id] and len(opened) == 1 and len(calls) == 1


def test_a_failing_binder_changes_nothing_of_the_delivery(tmp_path):
    message = Store(tmp_path).new('order', 'captain', 'desk', 'Synthetic work')

    def bind(registration):
        raise RuntimeError('synthetic binder failure')

    messages, opened = post.wait_batch(tmp_path, 'desk', interval=0.01, stop_after=1, bind=bind)
    assert [m.id for m in messages] == [message.id] and len(opened) == 1


def test_no_binder_is_asked_while_nothing_waits(tmp_path):
    calls = []
    assert post.wait_batch(tmp_path, 'desk', interval=0.01, stop_after=0.05, bind=calls.append) is None
    assert calls == []


def test_without_a_binder_the_wait_is_as_before(tmp_path):
    message = Store(tmp_path).new('order', 'captain', 'desk', 'Synthetic work')
    messages, opened = post.wait_batch(tmp_path, 'desk', interval=0.01, stop_after=1)
    assert [m.id for m in messages] == [message.id] and len(opened) == 1


@pytest.mark.parametrize('declared', [True, False])
def test_only_a_declared_seats_inbox_wait_is_given_a_binder(monkeypatch, declared):
    from quarterdeck import cli
    seen = {}

    def wait(runtime, seat, **kwargs):
        seen.update(kwargs)
        return None

    monkeypatch.setattr(post, 'wait_batch', wait)
    from types import SimpleNamespace
    ship = SimpleNamespace(runtime='runtime', seats={'desk': object()} if declared else {}, operator='operator')
    monkeypatch.setattr(cli, 'load_ship', lambda args: ship)
    monkeypatch.setattr(cli, '_inbox_target', lambda ship, name: ('desk', True, None))
    monkeypatch.setattr(cli.shipmod, 'fence', lambda ship: None)
    monkeypatch.setattr(post, 'operator_ready', lambda *a: None)
    args = SimpleNamespace(seat=None, wait=True, all=False)
    if declared:
        monkeypatch.setattr(ship, 'seat', lambda name: SimpleNamespace(role='desk'), raising=False)
    assert cli.cmd_inbox(args) is None
    assert ('bind' in seen) is declared
