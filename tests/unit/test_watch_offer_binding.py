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



def _calls(path, called):
    """Each call named CALLED in PATH: (the enclosing function's name, whether a `with` of post admission encloses it)."""
    import ast
    from pathlib import Path

    found = []

    def admitted(item):
        call = item.context_expr
        return (isinstance(call, ast.Call) and (getattr(call.func, 'attr', None) == 'admission'
                                                or getattr(call.func, 'id', None) == 'admission'))

    def visit(node, function, inside):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, (ast.With, ast.AsyncWith)) and any(admitted(item) for item in node.items):
            inside = True
        if isinstance(node, ast.Call) and (getattr(node.func, 'attr', None) or getattr(node.func, 'id', None)) == called:
            found.append((function, inside))
        for child in ast.iter_child_nodes(node):
            visit(child, function, inside)
    visit(ast.parse(Path(path).read_text()), None, False)
    return found


def test_both_production_binding_writers_publish_under_the_seats_post_admission():
    """Statically: the service's pass calls retain_binding inside post.admission, and the waiter reaches it only
    through retain_offered, the binder cli gives wait_batch, which calls it inside the same admission. So neither
    writer replaces what the other wrote between a malformed binding's re-read and its rename (inbox_watch._publish)."""
    from pathlib import Path

    root = Path(post.__file__).parent
    callers = {path.relative_to(root).as_posix(): found for path in root.rglob('*.py')
               if (found := _calls(path, 'retain_binding'))}
    assert callers == {'service.py': [('jailed_watches', True)], 'inbox_watch.py': [('retain_offered', False)]}
    offered = {path.relative_to(root).as_posix(): found for path in root.rglob('*.py')
               if (found := _calls(path, 'retain_offered'))}
    assert list(offered) == ['cli.py'] and len(offered['cli.py']) == 1, 'only as the binder cli gives the waiter'
    assert _calls(root / 'post.py', 'bind') == [('wait_batch', True)], 'the binder runs inside the admission'
