"""What a request's asker is told, and what happens to its answer file: stand-ins only, no real request or seat.

The client's words say only what it knows: an answer printed as the service wrote it, or that qd stopped
waiting and the result is unknown. An answer file is removed only after it was printed in full, and only the
very file that was read. qd status lists an answer file that remains by request id and age, never its text.
"""
import errno
import hashlib
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace

import pytest

from quarterdeck import cli, request_answers, request_queue, servicectl, watch
from quarterdeck.service import Service

KINDS = sorted(request_queue.SEAT_KINDS) + ['resend', 'profile-status', 'fresh-ready', 'unknown-kind']
PROMISES = ('applies when it can', 'will apply', 'will be applied', 'ask again', 'not applied:', 'is refused')
SECRET = 'synthetic private words 7f3a'


def data_for(kind):
    return {'message': 'synthetic-id'} if kind == 'resend' else (
        {'caller': 'synthetic'} if kind == 'profile-status' else {'seat': 'synthetic', 'origin': 'launch'})


@pytest.fixture
def client(tmp_path, monkeypatch):
    """A service that is alive; each client sleep is one step of the stand-in service, on a fake clock."""
    clock = SimpleNamespace(now=0.0, steps=[], calls=0)

    def sleep(seconds):
        clock.calls += 1
        for step in [step for step in clock.steps if step[0] == clock.calls]:
            step[1]()
        clock.now += seconds

    monkeypatch.setattr(servicectl, 'alive', lambda runtime: True)
    monkeypatch.setattr(servicectl, 'stale', lambda runtime: None)
    monkeypatch.setattr(servicectl, 'time', SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    monkeypatch.setattr(servicectl, '_printed', [])
    clock.runtime = tmp_path
    clock.at = lambda call, act: clock.steps.append((call, act))
    return clock


def only(runtime, suffix='.json'):
    paths = list((runtime / 'requests').glob('*' + suffix))
    assert len(paths) == 1, paths
    return paths[0]


def folder_bytes(runtime):
    folder = runtime / 'requests'
    return {path.name: path.read_bytes() for path in sorted(folder.rglob('*')) if path.is_file()}


def plain(words):
    for promise in PROMISES:
        assert promise not in words, (promise, words)


@pytest.mark.parametrize('kind', KINDS)
def test_a_time_out_says_only_what_is_known_for_every_kind(client, kind):
    seen = {}
    client.at(5, lambda: seen.setdefault('before', folder_bytes(client.runtime)))
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    name = only(client.runtime).stem
    assert words.startswith(f'not answered yet: qd stopped waiting for request {name} after 8s, and its result '
                            'is unknown; it may already be running, and may still be applied, held, refused or '
                            'replaced by a later request; after a service failure it may never get a recorded '
                            'answer; check whether it took effect before asking for the same act again; ')
    plain(words)
    if kind in request_queue.SEAT_KINDS:
        assert 'qd status lists it only while it is queued' in words
        assert f'now: synthetic: request {name} {kind} since ' in words
        assert f'cancel: qd restart synthetic --cancel {name}' in words  # a seat kind's id cancellation
    else:
        assert 'qd status does not list this kind of request' in words and 'now:' not in words
        assert '--cancel' not in words, 'no command that is not proved for this kind'
    assert folder_bytes(client.runtime) == seen['before'], 'waiting and speaking change nothing in the queue'


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('side', ['before', 'after'])
def test_a_claim_on_either_side_of_the_time_out_never_reads_as_a_decision(client, kind, side):
    """A slow relaunch, or any act still running: claimed during the wait or only after qd stopped waiting."""
    def claim():
        path = only(client.runtime)
        request_queue.claim(path, path.read_text(), request_queue.metadata(path))
    if side == 'before':
        client.at(40, claim)
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    plain(words)
    assert words.startswith('not answered yet: ')
    if kind in request_queue.SEAT_KINDS and side == 'before':
        assert 'outcome unknown, already claimed' in words and '--cancel' not in words
    if side == 'after':
        claim()
    path = only(client.runtime)
    request_queue.settle(path, 'synthetic late result', clear_claim=True)  # the service decides later
    assert only(client.runtime, '.done').read_text() == 'synthetic late result\n', 'the late answer is kept'


@pytest.mark.parametrize('kind', KINDS)
@pytest.mark.parametrize('result', ['applied: synthetic act done', 'refused: synthetic refusal',
                                    "failed: RuntimeError('synthetic'); the request is kept",
                                    request_queue.RESTART_SETTLEMENT])
def test_a_result_during_the_wait_prints_as_written_and_is_removed_only_once_printed(client, kind, result):
    """A dead pane relaunched at once, a refusal, a failure, a restart settlement: printed as today."""
    client.at(3, lambda: request_queue.settle(only(client.runtime), result))
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    assert words == result
    answer = only(client.runtime, '.done')
    assert answer.read_text() == result + '\n', 'nothing is removed before it has been printed'
    servicectl.answers_printed()
    assert not answer.exists()
    servicectl.answers_printed()  # a second call removes nothing more and never fails


def test_a_hold_that_changes_during_the_wait_shows_its_last_reason(client):
    def hold(reason):
        def act():
            path = only(client.runtime)
            with request_queue.coordination(client.runtime):
                request_queue.hold(path, request_queue.metadata(path), 'tools-unknown', reason)
        return act
    client.at(10, hold('synthetic first reason'))
    client.at(60, hold('synthetic second reason'))
    words = servicectl.request(client.runtime, 'relaunch', seat='synthetic', resume=True, origin='launch')
    assert 'waiting: synthetic second reason' in words and 'first reason' not in words
    plain(words)


def test_select_accepted_words_do_not_promise_the_move(client):
    def hold():
        path = only(client.runtime)
        with request_queue.coordination(client.runtime):
            request_queue.hold(path, request_queue.metadata(path), 'tools-unknown', 'synthetic hold')
    client.at(2, hold)
    words = servicectl.request(client.runtime, 'select', seat='synthetic', pool='primary', origin='launch')
    name = only(client.runtime).stem
    assert words == (f'accepted, not applied yet: synthetic waits: synthetic hold (request {name}); its result '
                     'is unknown: it may still move, stay held, be refused or be replaced by a later request; '
                     'while it waits, qd status and qd watch synthetic show its reason; '
                     f'cancel: qd restart synthetic --cancel {name}')
    assert 'cancelled request(s)' in request_queue.cancel(client.runtime, 'synthetic', name)


@pytest.mark.parametrize('kind', sorted(request_queue.SEAT_KINDS))
def test_cancel_after_a_time_out_keeps_its_own_words_and_leaves_no_promise(client, kind):
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    name = only(client.runtime).stem
    assert request_queue.cancel(client.runtime, 'synthetic', name) == (
        f'synthetic: cancelled request(s) {name}; settled without applying')
    assert not list((client.runtime / 'requests').glob('*.json'))
    answer = only(client.runtime, '.done')
    assert 'never applied by this request' in answer.read_text()  # its own durable outcome, unchanged
    plain(words)


@pytest.mark.parametrize('kind', KINDS)
def test_a_client_stopped_mid_wait_leaves_the_request_and_its_later_answer(client, kind):
    def interrupt():
        raise KeyboardInterrupt
    client.at(4, interrupt)
    with pytest.raises(KeyboardInterrupt):
        servicectl.request(client.runtime, kind, **data_for(kind))
    path = only(client.runtime)
    request_queue.settle(path, 'synthetic late result')
    assert servicectl._printed == []
    servicectl.answers_printed()
    assert only(client.runtime, '.done').exists(), 'an answer nobody printed is never removed'


def dead_claim(path):
    request_queue.claim(path, path.read_text(), request_queue.metadata(path))
    meta = request_queue.metadata(path)
    meta['claim_owner'] = dict(pid=2 ** 22 + 11, start='1', digest=hashlib.sha256(path.read_bytes()).hexdigest())
    request_queue.save_metadata(path, meta)


@pytest.mark.parametrize('kind', sorted(request_queue.SEAT_KINDS))
def test_a_service_restart_after_qd_stopped_waiting_is_listed_as_uncertain(client, kind, monkeypatch):
    servicectl.request(client.runtime, kind, **data_for(kind))
    path = only(client.runtime)
    dead_claim(path)
    stand_in = SimpleNamespace(runtime=client.runtime, claim_service_start=None, log=lambda *a, **k: None,
                               log_claim_settlement=lambda *a, **k: None,
                               complete_request_notice=lambda *a, **k: None)
    Service.settle_stale_claims(stand_in)
    answer = only(client.runtime, '.done')
    assert answer.read_text() == request_queue.RESTART_SETTLEMENT + '\n', 'the stored sentence is unchanged'
    listing = request_answers.remaining(client.runtime, now=time.time() + 60)
    assert listing['rows'] == [dict(id=path.stem, age=listing['rows'][0]['age'],
                                    outcome='uncertain after a service restart', problem=None)]
    assert answer.read_text() == request_queue.RESTART_SETTLEMENT + '\n', 'listing never changes a file'


@pytest.mark.parametrize('kind', ['resend', 'profile-status', 'fresh-ready'])
def test_a_claimed_non_seat_request_after_a_service_restart_has_no_answer_and_no_promise(client, kind):
    """Dependency D2: the service never answers it; the words never said that it would apply."""
    client.at(1, lambda: dead_claim(only(client.runtime)))
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    plain(words)
    assert 'it may never get a recorded answer' in words
    stand_in = SimpleNamespace(runtime=client.runtime, claim_service_start=None, log=lambda *a, **k: None,
                               log_claim_settlement=lambda *a, **k: None,
                               complete_request_notice=lambda *a, **k: None)
    Service.settle_stale_claims(stand_in)
    assert not list((client.runtime / 'requests').glob('*.done'))


def unreadable_setups():
    def permission(answer):
        answer.write_text('synthetic\n'); answer.chmod(0)

    def link(answer):
        (answer.parent / 'target').write_text('synthetic\n'); answer.symlink_to(answer.parent / 'target')

    def fifo(answer):
        os.mkfifo(answer)

    def folder(answer):
        answer.mkdir()

    def large(answer):
        answer.write_bytes(b'x' * (request_answers.LIMIT + 1) + b'\n')

    def binary(answer):
        answer.write_bytes(b'\xff\xfesynthetic\n')

    def nul(answer):
        answer.write_bytes(b'synthetic\x00answer\n')

    def partial(answer):
        answer.write_text('synthetic half')

    def empty(answer):
        answer.write_text('')
    return dict(permission=(permission, 'permission denied'), link=(link, 'a link'),
                fifo=(fifo, 'not a regular file'), folder=(folder, 'not a regular file'),
                large=(large, 'too large'), binary=(binary, 'not text'), nul=(nul, 'not text'),
                partial=(partial, 'incomplete'), empty=(empty, 'incomplete'))


@pytest.mark.parametrize('case', sorted(unreadable_setups()))
def test_an_unreadable_answer_says_the_result_is_unknown_and_is_kept_unchanged(client, case):
    setup, problem = unreadable_setups()[case]
    client.at(2, lambda: setup(only(client.runtime).with_suffix('.done')))
    words = servicectl.request(client.runtime, 'relaunch', seat='synthetic', resume=True, origin='launch')
    name = only(client.runtime).stem
    answer = only(client.runtime).with_suffix('.done')
    assert words == (f'result unknown: an answer for request {name} exists but could not be read ({problem}); '
                     'it is kept unchanged')
    assert str(client.runtime) not in words and 'synthetic\n' not in words
    before = os.lstat(answer)
    servicectl.answers_printed()
    after = os.lstat(answer)
    assert (before.st_ino, before.st_mtime_ns, before.st_mode) == (after.st_ino, after.st_mtime_ns, after.st_mode)
    if case == 'permission':
        answer.chmod(0o600)


def test_a_read_that_fails_during_the_read_is_unreadable_not_partial(client, monkeypatch):
    client.at(2, lambda: request_queue.settle(only(client.runtime), 'synthetic whole answer'))
    real = os.read

    def failing(fd, size):
        if Path(os.readlink(f'/proc/self/fd/{fd}')).suffix == '.done':
            raise OSError(errno.EIO, 'synthetic')
        return real(fd, size)
    monkeypatch.setattr(request_answers.os, 'read', failing)
    words = servicectl.request(client.runtime, 'stop', seat='synthetic')
    assert words.startswith('result unknown: an answer for request ') and '(io error)' in words
    servicectl.answers_printed()
    assert only(client.runtime, '.done').read_text() == 'synthetic whole answer\n'


def test_an_answer_that_changes_while_read_is_not_a_result(client, monkeypatch):
    client.at(2, lambda: request_queue.settle(only(client.runtime), 'synthetic whole answer'))
    real, seen = os.fstat, []

    def moving(fd):
        info = real(fd)
        seen.append(1)
        if len(seen) % 2 == 0:  # the second look at the same open file sees another size
            return os.stat_result((*info[:6], info.st_size + 1, *info[7:]))
        return info
    monkeypatch.setattr(request_answers.os, 'fstat', moving)
    words = servicectl.request(client.runtime, 'stop', seat='synthetic')
    assert words.endswith('could not be read (changed while it was read); it is kept unchanged')


def test_an_answer_replaced_after_it_was_read_is_never_removed(client):
    client.at(2, lambda: request_queue.settle(only(client.runtime), 'synthetic first answer'))
    words = servicectl.request(client.runtime, 'stop', seat='synthetic')
    assert words == 'synthetic first answer'
    answer = only(client.runtime, '.done')
    request_queue.answer(answer.with_suffix('.json'), 'synthetic other answer under the same name')
    servicectl.answers_printed()
    assert answer.read_text() == 'synthetic other answer under the same name\n'


def old_formats():
    return {'one line': 'applied: synthetic', 'several lines': 'synthetic one\nsynthetic two',
            'failed': "failed: RuntimeError('synthetic'); the request is kept in requests/failed/x.json and the "
                      'service log has the trace',
            'terminal': 'synthetic: relaunch request x cancelled; never applied by this request',
            'settled': request_queue.RESTART_SETTLEMENT,
            'rebrief json': '{"token": "t", "status": "complete", "proof": "synthetic"}'}


@pytest.mark.parametrize('case', sorted(old_formats()))
def test_every_old_answer_form_reads_as_the_old_client_read_it(tmp_path, case):
    path = tmp_path / 'requests' / 'synthetic.json'
    path.parent.mkdir()
    request_queue.answer(path, old_formats()[case])  # the writer older and newer services share
    answer = path.with_suffix('.done')
    assert request_answers.read(answer).text == answer.read_text().strip()


def run_main(monkeypatch, client, write=None):
    def run(args):
        client.at(2, lambda: request_queue.settle(only(client.runtime), 'synthetic printed answer'))
        return servicectl.request(client.runtime, 'stop', seat='synthetic')
    monkeypatch.setattr(cli, 'cmd_stop', run)
    if write is not None:
        monkeypatch.setattr(cli.output.sys.stdout, 'write', write)
    return cli.main(['stop', 'synthetic'])


def test_the_cli_removes_an_answer_only_after_printing_it(client, monkeypatch, capsys):
    assert run_main(monkeypatch, client) == 0
    assert capsys.readouterr().out == 'synthetic printed answer\n'
    assert not list((client.runtime / 'requests').glob('*.done'))


def test_a_broken_output_keeps_its_meaning_and_the_answer(client, monkeypatch):
    def broken(document):
        raise BrokenPipeError(errno.EPIPE, 'synthetic')
    monkeypatch.setattr(cli.output.closed_pipe, 'silence', lambda stream: None)  # the test's own stdout stays
    assert run_main(monkeypatch, client, broken) == 0  # the act's outcome stands, as before
    assert only(client.runtime, '.done').read_text() == 'synthetic printed answer\n'


def test_an_incomplete_output_keeps_the_answer(client, monkeypatch):
    with pytest.raises(OSError, match='incomplete reading output'):
        run_main(monkeypatch, client, lambda document: 1)
    assert only(client.runtime, '.done').read_text() == 'synthetic printed answer\n'


def aged(runtime, stem, text, age):
    answer = runtime / 'requests' / f'{stem}.done'
    answer.parent.mkdir(exist_ok=True)
    answer.write_text(text)
    moment = time.time() - age
    os.utime(answer, (moment, moment), follow_symlinks=False)
    return answer


def test_status_lists_remaining_answers_newest_first_without_their_text(tmp_path):
    for index in range(14):
        aged(tmp_path, f'1000{index:02d}-stop-1', f'{SECRET} {index}\n', 100 + index * 60)
    aged(tmp_path, 'fresh-stop-1', SECRET + '\n', 1)  # its client may still be waiting
    aged(tmp_path, 'settled-relaunch-1', request_queue.RESTART_SETTLEMENT + '\n', 50)
    (tmp_path / 'requests' / 'queued-stop-1.json').write_text('{}')
    listing = request_answers.remaining(tmp_path)
    lines = request_answers.render(listing)
    assert listing['count'] == 15 and len(listing['rows']) == 10
    assert lines[0] == '  an answer file remains: request settled-relaunch-1 · 50s old · uncertain after a service restart'
    assert lines[1] == '  an answer file remains: request 100000-stop-1 · 1m old · recorded answer'
    assert lines[-1] == '  5 more answer files remain'
    assert not any(SECRET in line or 'fresh' in line or 'queued' in line or 'not read' in line.split('·')[0]
                   for line in lines)
    assert all(re.fullmatch(r'  (an answer file remains: request [\w.-]+ · \d+[smhd] old · [a-z ]+|'
                            r'\d+ more answer files remain)', line) for line in lines)


def test_status_shows_an_unsafe_or_unreadable_answer_as_a_problem_without_reading_it(tmp_path, monkeypatch):
    target = aged(tmp_path, 'target', SECRET + '\n', 300)
    link = tmp_path / 'requests' / 'linked-stop-1.done'
    link.symlink_to(target)
    os.utime(link, (time.time() - 200,) * 2, follow_symlinks=False)
    locked = aged(tmp_path, 'locked-stop-1', SECRET + '\n', 100)
    locked.chmod(0)
    os.mkfifo(tmp_path / 'requests' / 'pipe-stop-1.done')
    os.utime(tmp_path / 'requests' / 'pipe-stop-1.done', (time.time() - 400,) * 2)
    aged(tmp_path, 'bad\x1bname', SECRET + '\n', 500)
    opened = []
    real = os.open
    monkeypatch.setattr(request_answers.os, 'open', lambda path, *a, **k: (opened.append(Path(path).name),
                                                                           real(path, *a, **k))[1])
    try:
        lines = request_answers.render(request_answers.remaining(tmp_path))
    finally:
        locked.chmod(0o600)
    assert lines == ['  answer file problem: request locked-stop-1 · 1m old · permission denied; not read',
                     '  answer file problem: request linked-stop-1 · 3m old · a link; not read',
                     '  an answer file remains: request target · 5m old · recorded answer',
                     '  answer file problem: request pipe-stop-1 · 6m old · not a regular file; not read',
                     '  an answer file remains: request with an unprintable name · 8m old · recorded answer']
    assert 'linked-stop-1.done' not in opened and 'pipe-stop-1.done' not in opened


def test_a_large_request_folder_is_read_within_its_bound(tmp_path):
    folder = tmp_path / 'requests'
    folder.mkdir()
    old = time.time() - 3600
    for index in range(request_answers.SCAN * 3):
        path = folder / f'{index:06d}-stop-1.{"done" if index % 2 else "json"}'
        path.write_text('synthetic\n')
        os.utime(path, (old, old))
    started = time.perf_counter()
    listing = request_answers.remaining(tmp_path)
    took = time.perf_counter() - started
    print(f'\n[bound] {request_answers.SCAN * 3} entries: listing read in {took * 1000:.1f} ms')
    assert listing['count'] is None and not listing['complete'] and len(listing['rows']) == 10
    assert request_answers.render(listing)[-1] == (
        f'  more answer files may remain: only {request_answers.SCAN} entries of the request folder were read')
    assert took < 2.0


def test_the_listing_reaches_only_qd_status_in_its_own_client():
    """Out of the status line, every service pass and every decision: one reader, in cli.cmd_status."""
    source = Path(request_answers.__file__).parent
    users = sorted(path.name for path in source.rglob('*.py')
                   if path.name != 'request_answers.py' and 'request_answers' in path.read_text())
    assert users == ['cli.py', 'servicectl.py', 'watch.py']
    text = (source / 'cli.py').read_text()
    assert text.count('request_answers.remaining(') == 1 and text.count('_remaining_answers(ship)') == 2  # its definition and the status table
    assert 'remaining(' not in (source / 'servicectl.py').read_text().split('def request(')[0].split(
        '_printed: list')[1].replace('_printed', '')
    assert "from .request_answers import render as remaining_answers" in (source / 'watch.py').read_text()
    assert watch.render_table.__code__.co_names.count('remaining_answers') <= 1
    service_text = (source / 'service.py').read_text() + (source / 'presentation.py').read_text() + (
        source / 'headlines.py').read_text()
    assert 'request_answers' not in service_text and 'remaining_answers' not in service_text


def test_two_requests_in_one_second_never_share_a_name_while_an_answer_waits_to_be_printed(client):
    """qd set with several keys: each control has its own answer, even before the first is printed."""
    client.at(2, lambda: request_queue.settle(only(client.runtime), 'synthetic first control'))
    client.at(4, lambda: request_queue.settle(only(client.runtime), 'synthetic second control'))
    first = servicectl.request(client.runtime, 'control', seat='synthetic', name='model', value='a')
    second = servicectl.request(client.runtime, 'control', seat='synthetic', name='effort', value='b')
    assert (first, second) == ('synthetic first control', 'synthetic second control')
    names = sorted(path.name for path in (client.runtime / 'requests').glob('*.done'))
    assert len(names) == 2 and names[0].removesuffix('.done') + '-2.done' == names[1] or \
        names[1].removesuffix('.done') + '-2.done' == names[0]
    servicectl.answers_printed()
    assert not list((client.runtime / 'requests').glob('*.done'))
