"""An exact-id cancellation exercises ordinary queue retirement without any live seats."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import threading

import pytest

from quarterdeck import cli, request_queue, tended_access
from quarterdeck.ship import ShipError

REQUEST = '120000-relaunch-2468'
OTHER = '120001-relaunch-2468'


def snapshot(runtime):
    return {str(path.relative_to(runtime)): (
        'link', os.readlink(path)) if path.is_symlink() else (
        'file', path.read_bytes(), path.stat().st_mode & 0o777) if path.is_file() else (
        'directory', path.stat().st_mode & 0o777)
        for path in runtime.rglob('*')}


@pytest.fixture
def yard(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text("""[ship]
name = "synthetic"
code = "checkout"
[pools.fake]
provider = "synthetic"
[sessions.crew]
title = "Synthetic Crew"
[sessions.office]
title = "Synthetic Office"
human = true
[seats.worker]
harness = "fake"
role = "worker"
session = "crew"
pool = "fake"
[seats.human]
harness = "fake"
role = "desk"
session = "office"
pool = "fake"
[seats.systems]
harness = "fake"
role = "systems"
session = "crew"
pool = "fake"
[seats.hand]
harness = "fake"
role = "hand"
session = "crew"
pool = "fake"
""")
    for name in ('QD_SHIP', 'QD_SEAT', 'QD_ACTOR', 'QD_DEFAULT_SHIP', 'QD_TMUX_SOCKET', 'TMUX', 'TMUX_PANE'):
        monkeypatch.delenv(name, raising=False)

    def never(*args, **kwargs):
        pytest.fail('cancellation reached a seat or program')
    monkeypatch.setattr(cli, 'seat_of', never)
    monkeypatch.setattr(cli.service, 'request', never)
    monkeypatch.setattr(cli.service, 'start', never)
    runtime = tmp_path / 'runtime'

    def run(*arguments):
        try:
            return cli.main(['--ship', str(tmp_path), *arguments])
        except SystemExit as exit:
            return exit.code

    def file(identifier=REQUEST, kind='relaunch', *, seat='worker', lock=True, **fields):
        fields = fields if seat is None else dict(seat=seat, **fields)
        if lock:
            with request_queue.coordination(runtime):
                return request_queue.enqueue(runtime, kind, fields, name=identifier)
        return request_queue.enqueue(runtime, kind, fields, name=identifier)

    return runtime, run, file


def test_every_shortened_or_broken_copy_changes_nothing(yard, capsys):
    runtime, run, file = yard
    file()
    before = snapshot(runtime)
    valid_pieces = ['cancel', REQUEST]
    for end in range(len(REQUEST)):
        arguments = valid_pieces[:1] if not end else ['cancel', REQUEST[:end]]
        assert run(*arguments) == 2
        assert snapshot(runtime) == before
    for bad in (REQUEST + '.', REQUEST + ';', REQUEST + '/', REQUEST + '\\', REQUEST + '\n',
                '../' + REQUEST, '*', '--cancel', 'all', 'worker'):
        assert run('cancel', bad) == 2
        assert snapshot(runtime) == before
    assert run('cancel', REQUEST, 'worker') == 2
    assert run('cancel', REQUEST, OTHER) == 2
    assert snapshot(runtime) == before
    assert 'it was not applied' not in capsys.readouterr().out


@pytest.mark.parametrize('caller', [None, 'worker', 'human', 'systems', 'hand'])
def test_operator_and_local_seats_use_the_saved_seat(yard, capsys, monkeypatch, caller):
    runtime, run, file = yard
    if caller:
        monkeypatch.setenv('QD_SEAT', caller)
    request = file(seat='human')
    other = file(OTHER, seat='worker')
    sibling = other.read_bytes()
    assert run('cancel', REQUEST) == 0
    assert capsys.readouterr().out.rstrip() == f'cancelled request {REQUEST} for human; it was not applied'
    assert not request.exists()
    assert request.with_suffix('.done').read_text() == f'human: relaunch request {REQUEST} cancelled; never applied by this request\n'
    assert other.read_bytes() == sibling


@pytest.mark.parametrize('kind', sorted(request_queue.SEAT_KINDS) +
                         ['resend', 'fresh-ready', 'profile-status', 'rebrief', 'unknown'])
def test_exact_and_legacy_saved_bytes_by_kind(yard, capsys, kind):
    runtime, run, file = yard
    path = file(kind=kind)
    if kind not in request_queue.SEAT_KINDS:
        before = snapshot(runtime)
        assert run('cancel', REQUEST) == 2
        assert capsys.readouterr().err.rstrip() == f'qd: Request {REQUEST} cannot be cancelled.'
        assert snapshot(runtime) == before
        return
    assert run('cancel', REQUEST) == 0
    new_answer = path.with_suffix('.done').read_bytes()
    path.with_suffix('.done').unlink()
    file(kind=kind)
    capsys.readouterr()
    assert run('restart', 'worker', '--cancel', REQUEST) == 0
    assert capsys.readouterr().out.rstrip() == f'worker: cancelled request(s) {REQUEST}; settled without applying'
    assert path.with_suffix('.done').read_bytes() == new_answer
    assert not path.exists() and not path.with_suffix('.claimed').exists()


@pytest.mark.parametrize('case', [
    'absent', 'claimed', 'unconfirmed', 'answered', 'answer only', 'terminal', 'no seat',
    'different seat', 'unreadable', 'metadata', 'link', 'hard link', 'no lock', 'linked lock',
])
def test_refusals_preserve_the_exact_saved_tree(yard, capsys, case):
    runtime, run, file = yard
    path = file(lock=case != 'no lock', seat=None if case == 'no seat' else
                'unknown' if case == 'different seat' else 'worker')
    if case == 'absent':
        path.unlink()
    elif case == 'claimed':
        request_queue.claim(path, path.read_text(), request_queue.metadata(path))
    elif case == 'unconfirmed':
        request_queue.save_metadata(path, {'control_confirmation': {}})
    elif case in {'answered', 'answer only'}:
        request_queue.answer(path, 'private synthetic answer')
        if case == 'answer only':
            path.unlink()
    elif case == 'terminal':
        request_queue.save_metadata(path, {'terminal': 'private synthetic answer'})
    elif case == 'unreadable':
        path.write_text('{private synthetic broken payload')
    elif case == 'metadata':
        bad = request_queue.state_path(path)
        bad.parent.mkdir()
        bad.write_text('private synthetic broken metadata')
    elif case in {'link', 'hard link'}:
        target = runtime / 'sibling'
        path.rename(target)
        if case == 'link':
            path.symlink_to(target)
        else:
            os.link(target, path)
    elif case == 'linked lock':
        lock = runtime / 'locks' / 'request.lock'
        lock.rename(runtime / 'sibling')
        lock.symlink_to(runtime / 'sibling')
    before = snapshot(runtime)
    assert run('cancel', REQUEST) == 2
    text = capsys.readouterr()
    assert not text.out and 'private' not in text.err and 'not applied' not in text.err
    if case == 'claimed':
        assert f'request {REQUEST} already claimed; outcome unknown; retained' in text.err
    if case == 'unconfirmed':
        assert 'its command may already be typed' in text.err
    assert snapshot(runtime) == before


def test_replaced_request_refused_after_admission_without_touching_replacement(yard, monkeypatch):
    runtime, _, file = yard
    path = file()
    original = request_queue._cancellation
    after = {}

    def before_second_read(candidate):
        if not after:
            result = original(candidate)
            path.write_text('{"kind":"relaunch","seat":"human"}\n')
            after.update(snapshot(runtime))
            return result
        return original(candidate)

    monkeypatch.setattr(request_queue, '_cancellation', before_second_read)
    with pytest.raises(ShipError, match='changed while waiting for cancellation'):
        request_queue.cancel(runtime, identifier=REQUEST, seat_allowed=lambda seat: True)
    assert snapshot(runtime) == after


def test_two_cancels_get_one_retirement(yard):
    runtime, _, file = yard
    path = file()
    together = threading.Barrier(2)

    def one():
        def allowed(seat):
            together.wait(5)
            return True
        try:
            return request_queue.cancel(runtime, identifier=REQUEST, seat_allowed=allowed)
        except ShipError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(one), pool.submit(one)]
        words = sorted(work.result(8) for work in results)
    assert words == [f'Request {REQUEST} already has an answer.', f'cancelled request {REQUEST} for worker; it was not applied']
    assert not path.exists() and path.with_suffix('.done').exists()


def test_service_claim_racing_after_cancels_first_read_wins(yard):
    runtime, _, file = yard
    path = file()
    seen = threading.Event()

    def allowed(seat):
        seen.set()
        return True

    with ThreadPoolExecutor(max_workers=1) as pool:
        with request_queue.coordination(runtime):
            result = pool.submit(request_queue.cancel, runtime, identifier=REQUEST, seat_allowed=allowed)
            assert seen.wait(5)
            request_queue.claim(path, path.read_text(), request_queue.metadata(path))
            before = snapshot(runtime)
        with pytest.raises(ShipError, match='already claimed; outcome unknown'):
            result.result(8)
        assert snapshot(runtime) == before
    request_queue.settle(path, 'synthetic applied', clear_claim=True)
    assert path.with_suffix('.done').read_text() == 'synthetic applied\n'


def test_service_defers_when_cancel_has_the_coordination_inode(yard, monkeypatch):
    runtime, _, file = yard
    path = file()
    waiting, finish = threading.Event(), threading.Event()
    terminal = request_queue.terminal

    def slowed(*args, **kwargs):
        waiting.set()
        assert finish.wait(5)
        return terminal(*args, **kwargs)

    monkeypatch.setattr(request_queue, 'terminal', slowed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        result = pool.submit(request_queue.cancel, runtime, identifier=REQUEST, seat_allowed=lambda seat: True)
        try:
            assert waiting.wait(5)
            with request_queue.coordination(runtime, wait=False) as owned:
                assert owned is False
        finally:
            finish.set()
        assert result.result(8) == f'cancelled request {REQUEST} for worker; it was not applied'
    with request_queue.coordination(runtime):
        assert not path.exists()
    assert path.with_suffix('.done').read_text().endswith('never applied by this request\n')


def test_tended_actor_is_denied_the_same_route_as_legacy(yard, monkeypatch):
    runtime, _, file = yard
    file()
    before = snapshot(runtime)
    monkeypatch.setattr(tended_access, '_actor', 'systems@tender')
    with pytest.raises(ShipError, match='actor cannot cancel'):
        cli.cmd_cancel(type('Args', (), {'request': REQUEST})())
    with pytest.raises(ShipError, match='may call only these'):
        tended_access._allowed(None, 'systems', None, seat='systems', ship='tender', target=Path('synthetic'))
    assert snapshot(runtime) == before


def test_hint_requires_unclaimed_unchanged_read_and_real_lock(yard):
    runtime, _, file = yard
    path = file(lock=False)
    assert request_queue.cancel_hint(request_queue.view(path)) is None
    with request_queue.coordination(runtime):
        pass
    row = request_queue.view(path)
    assert request_queue.cancel_hint(row) == f'qd cancel {REQUEST}'
    assert request_queue.describe(row).splitlines()[1] == f'  cancel: qd cancel {REQUEST}'
    request_queue.answer(path, 'synthetic already done')
    assert request_queue.cancel_hint(request_queue.view(path)) is None
    path.with_suffix('.done').unlink()
    request_queue.claim(path, path.read_text(), request_queue.metadata(path))
    assert request_queue.cancel_hint(request_queue.view(path)) is None
