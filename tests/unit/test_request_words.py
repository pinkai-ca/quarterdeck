"""What a request's asker is told, and what happens to its answer file: stand-ins only, no real request or seat.

The client's words say only what it knows: an answer printed as the service wrote it, or that qd stopped
waiting and the result is unknown. An answer file is removed only after it was printed in full, and only the
very file that was read. qd status lists an answer file that remains by request id and age, never its text.
"""
import ast
from datetime import datetime
import errno
import hashlib
import os
from pathlib import Path
import re
import time
from types import SimpleNamespace

import pytest

from quarterdeck import cli, request_answers, request_queue, servicectl, tended_access, watch
from quarterdeck.service import Service

# A refresh request has a row of its own, in its own words (request_queue._refresh_row; test_refresh_words pins
# them): taken or not, no cancel, and refused if not taken within 8 s. These general time-out rules are not its words.
KINDS = [kind for kind in sorted(request_queue.SEAT_KINDS) if kind != 'refresh'] + ['resend', 'profile-status',
                                                                                    'fresh-ready', 'unknown-kind']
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


GENERAL = ('qd stopped waiting for request {name} after 8s, so its result is unknown. It may already be running, '
           'or may still be applied, held, refused or replaced. Check whether it took effect before asking again. '
           'qd status may help, but it does not show every result. '
           'After a service failure, it may never get a recorded answer.{tick} If its answer file remains, qd status '
           'may show the request id and age for up to an hour, without its answer.')
QUEUED = ' While it is queued, qd status shows it. Now: {row}.'


def hold_now(client, reason='synthetic hold'):
    path = only(client.runtime)
    with request_queue.coordination(client.runtime):
        request_queue.hold(path, request_queue.metadata(path), 'tools-unknown', reason)


def claim_now(client):
    path = only(client.runtime)
    request_queue.claim(path, path.read_text(), request_queue.metadata(path))


def retire_now(client):
    request_queue.retire(only(client.runtime), clear_claim=True)  # gone with no answer: an old service's loss


STATES = {'queued': None, 'held': hold_now, 'claimed': claim_now, 'gone without an answer': retire_now,
          'queued, service busy': 'busy'}


@pytest.mark.parametrize('state', sorted(STATES))
@pytest.mark.parametrize('kind', KINDS)
def test_every_time_out_message_in_full_for_every_kind_and_state(client, kind, state, monkeypatch):
    act = STATES[state]
    if act == 'busy':
        monkeypatch.setattr(servicectl, 'stale', lambda runtime: 47.9)
    elif act is not None:
        client.at(30, lambda: act(client))
    seen = {}
    client.at(79, lambda: seen.setdefault('before', folder_bytes(client.runtime)))
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    names = [path.stem for path in (client.runtime / 'requests').glob('*.json')]
    name = names[0] if names else re.search(r'request (\S+) after', words).group(1)
    if kind == 'select' and state == 'held':
        assert words.startswith(f'recorded: synthetic waits: synthetic hold (request {name}); ')
        return  # its early answer, in full in test_select_accepted_words_do_not_promise_the_move
    expected = GENERAL.format(name=name, tick=' The service last checked in 47s ago.' if act == 'busy' else '')
    if kind == 'press':
        expected += f" Do not repeat an uncertain press. Check qd watch --press {name}"
    if kind in request_queue.SEAT_KINDS and names:
        row = request_queue.describe(request_queue.view(only(client.runtime)), cancel=False)
        expected += QUEUED.format(row=row)
        assert 'qd restart' not in row and 'cancel' not in row
        assert ('outcome unknown, already claimed' in row) == (state == 'claimed')
        assert ('waiting: synthetic hold' in row) == (state == 'held')
        if state == 'held':
            expected += f'\ncancel: qd cancel {name}'
    if kind == 'select':
        expected += f"\nqd set synthetic --outcome {name} reads this request's outcome"
    assert words == expected
    plain(words)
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
    assert words.startswith('qd stopped waiting for request ')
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
                                    request_queue.LEGACY_RESTART_SETTLEMENT,
                                    request_queue.RESTART_SETTLEMENT])
def test_a_result_during_the_wait_prints_as_written_and_is_removed_only_once_printed(client, kind, result):
    """A dead pane relaunched at once, a refusal, a failure, a restart settlement: printed as today."""
    client.at(3, lambda: request_queue.settle(only(client.runtime), result))
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    assert words == result
    answer = only(client.runtime, '.done')
    assert answer.read_text() == result + '\n', 'nothing is removed before it has been printed'
    servicectl.answers_printed('some other output\n')
    assert answer.exists(), 'an answer its output did not show is kept'
    client.at(10, lambda: request_queue.settle(only(client.runtime), result))
    assert servicectl.request(client.runtime, kind, **data_for(kind)) == result
    servicectl.answers_printed(f'  {result} (default ship: synthetic)\n')
    assert answer.exists() and len(list((client.runtime / 'requests').glob('*.done'))) == 1
    servicectl.answers_printed('')  # a second call removes nothing more and never fails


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
    assert words == (f'recorded: synthetic waits: synthetic hold (request {name}); its result is unknown: it may '
                     'still move, stay held, be refused or be replaced by a later request; while it waits, qd status '
                     f'and qd watch synthetic show its recorded reason; qd set synthetic --outcome {name} reads '
                     'its outcome; check whether it took effect before asking '
                     f'again\ncancel: qd cancel {name}')
    assert 'cancelled request(s)' in request_queue.cancel(client.runtime, 'synthetic', name)


@pytest.mark.parametrize('kind', sorted(request_queue.SEAT_KINDS))
def test_cancel_after_a_time_out_keeps_its_own_words_and_leaves_no_promise(client, kind):
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    name = only(client.runtime).stem
    if kind in request_queue.UNCANCELLABLE:  # a refresh: no command cancels it, and its own words say it is refused
        with pytest.raises(cli.ShipError, match=f'Request {name} is of a kind that cannot be cancelled; nothing was '
                                            'cancelled.'):
            request_queue.cancel(client.runtime, 'synthetic', name)
        assert only(client.runtime).stem == name, 'the request is left as it was'
        return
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
    servicectl.answers_printed('synthetic late result\n')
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
    expected = 'unknown: interrupted by a service stop' if kind == 'select' else request_queue.RESTART_SETTLEMENT
    assert answer.read_text() == expected + '\n'
    listing = request_answers.remaining(client.runtime, now_ns=time.time_ns() + 60 * 10 ** 9)
    assert listing['rows'] == [dict(id=path.stem, age=listing['rows'][0]['age'],
                                    outcome='uncertain after a service restart', problem=None)]
    assert answer.read_text() == expected + '\n', 'listing never changes a file'


@pytest.mark.parametrize('kind', ['resend', 'profile-status', 'fresh-ready'])
def test_a_claimed_non_seat_request_gets_an_uncertain_answer_after_restart(client, kind):
    client.at(1, lambda: dead_claim(only(client.runtime)))
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    plain(words)
    assert 'it may never get a recorded answer' in words
    stand_in = SimpleNamespace(runtime=client.runtime, claim_service_start=None, log=lambda *a, **k: None,
                               log_claim_settlement=lambda *a, **k: None,
                               complete_request_notice=lambda *a, **k: None)
    Service.settle_stale_claims(stand_in)
    assert only(client.runtime, '.done').read_text() == request_queue.RESTART_SETTLEMENT + '\n'


def test_a_client_keeps_a_printed_answer_while_the_service_still_needs_it(client):
    def publish():
        path = only(client.runtime)
        dead_claim(path)
        request_queue.answer(path, 'synthetic complete answer')

    client.at(2, publish)
    result = servicectl.request(client.runtime, 'fresh-ready', seat='synthetic')
    assert result == 'synthetic complete answer'
    answer = only(client.runtime, '.done')
    servicectl.answers_printed(result + '\n')
    assert answer.read_text() == result + '\n'
    service = Service.__new__(Service)
    service.runtime, service.log = client.runtime, lambda *a, **k: None
    assert service.settle_stale_claims()
    assert not list((client.runtime / 'requests').glob('*.claimed'))
    assert answer.read_text() == result + '\n'


@pytest.mark.parametrize('command', [cli.cmd_release_move, cli.cmd_release_review])
def test_release_cli_reports_a_restart_settlement_as_uncertain(tmp_path, monkeypatch, command):
    monkeypatch.setattr(cli, 'load_ship', lambda args: SimpleNamespace(runtime=tmp_path, seat=lambda name: None))
    monkeypatch.setattr(tended_access, 'caller', lambda: None)
    monkeypatch.setattr('quarterdeck.post_sender.seat_session', lambda ship, **_: None)
    monkeypatch.setattr(cli.service, 'request', lambda *a, **kw: request_queue.RESTART_SETTLEMENT)
    args = SimpleNamespace(seat='synthetic', side='stable', proof='synthetic', canary=False, after=None,
                           review_verb='release-unfreeze', program='synthetic', reason='synthetic')
    assert command(args) == request_queue.RESTART_SETTLEMENT
    assert args.exit_code == 3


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
                     'it is kept unchanged; check whether the request took effect before asking again')
    assert str(client.runtime) not in words and 'synthetic\n' not in words
    before = os.lstat(answer)
    servicectl.answers_printed(words + '\n')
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
    servicectl.answers_printed(words + '\n' + 'synthetic whole answer\n')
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
    assert words.endswith('could not be read (changed while it was read); it is kept unchanged; check whether the '
                          'request took effect before asking again')


def test_an_answer_replaced_after_it_was_read_is_never_removed(client):
    client.at(2, lambda: request_queue.settle(only(client.runtime), 'synthetic first answer'))
    words = servicectl.request(client.runtime, 'stop', seat='synthetic')
    assert words == 'synthetic first answer'
    answer = only(client.runtime, '.done')
    request_queue.answer(answer.with_suffix('.json'), 'synthetic other answer under the same name')
    servicectl.answers_printed('synthetic first answer\nsynthetic other answer under the same name\n')
    assert answer.read_text() == 'synthetic other answer under the same name\n'


def old_formats():
    return {'one line': 'applied: synthetic', 'several lines': 'synthetic one\nsynthetic two',
            'failed': "failed: RuntimeError('synthetic'); the request is kept in requests/failed/x.json and the "
                      'service log has the trace',
            'terminal': 'synthetic: relaunch request x cancelled; never applied by this request',
            'legacy settled': request_queue.LEGACY_RESTART_SETTLEMENT,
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


def run_command(monkeypatch, body, *argv):
    monkeypatch.setattr(cli, 'cmd_stop', body)
    return cli.main([*argv, 'stop', 'synthetic'])


def answered(client, text, step):
    client.at(step, lambda: request_queue.settle(only(client.runtime), text))
    return servicectl.request(client.runtime, 'stop', seat='synthetic')


def dones(client):
    return sorted(path.read_text() for path in (client.runtime / 'requests').glob('*.done'))


def test_several_answers_in_one_output_are_each_removed(client, monkeypatch, capsys):
    assert run_command(monkeypatch, lambda args: '\n'.join(
        '  ' + answered(client, text, step) for text, step in (('synthetic model set', 2), ('synthetic effort set', 10)))) == 0
    assert capsys.readouterr().out == '  synthetic model set\n  synthetic effort set\n'
    assert dones(client) == []


def test_a_json_output_removes_the_answer_it_carries(client, monkeypatch, capsys):
    text = 'synthetic "quoted" answer\nsecond line · é'
    assert run_command(monkeypatch, lambda args: answered(client, text, 2), '--json') == 0
    assert '"proof": "synthetic \\"quoted\\" answer\\nsecond line · é"' in capsys.readouterr().out
    assert dones(client) == []


def test_an_error_after_the_first_answer_keeps_it(client, monkeypatch, capsys):
    def body(args):
        answered(client, 'synthetic first control', 2)
        raise cli.ShipError('synthetic second control refused before any output')
    assert run_command(monkeypatch, body) == 2
    assert dones(client) == ['synthetic first control\n']


def test_a_command_that_reads_an_answer_but_prints_other_words_keeps_it(client, monkeypatch, capsys):
    assert run_command(monkeypatch, lambda args: (answered(client, 'synthetic inner answer', 2), 'done')[1]) == 0
    assert capsys.readouterr().out == 'done\n'
    assert dones(client) == ['synthetic inner answer\n']


WAIT_NS = int((servicectl.ANSWER_SECONDS + request_answers.MARGIN) * 10 ** 9)
HOUR_NS = request_answers.HOUR * 10 ** 9
NOW_NS = 1_800_000_000 * 10 ** 9


def aged(runtime, stem, age_ns, text='synthetic\n', now_ns=NOW_NS):
    answer = runtime / 'requests' / f'{stem}.done'
    answer.parent.mkdir(exist_ok=True)
    answer.write_text(text)
    os.utime(answer, ns=(now_ns - age_ns, now_ns - age_ns), follow_symlinks=False)
    return answer


def shown(runtime, now_ns=NOW_NS):
    return request_answers.render(request_answers.remaining(runtime, now_ns=now_ns))


def test_the_hour_window_at_each_edge_by_the_files_own_time(tmp_path):
    ages = {'a-just-before-the-wait': WAIT_NS - 1, 'b-at-the-wait': WAIT_NS, 'c-just-after-the-wait': WAIT_NS + 1,
            'd-just-before-the-hour': HOUR_NS - 1, 'e-at-the-hour': HOUR_NS, 'f-just-after-the-hour': HOUR_NS + 1,
            'g-in-the-future': -1, 'h-a-day-old': 86400 * 10 ** 9}
    for stem, age in ages.items():
        aged(tmp_path, stem, age)
    assert shown(tmp_path) == [
        '  an answer file remains: request c-just-after-the-wait · 13s old · it holds a recorded answer, not shown here',
        '  an answer file remains: request d-just-before-the-hour · 59m old · it holds a recorded answer, not shown here',
        '  an answer file remains: request e-at-the-hour · 1h old · it holds a recorded answer, not shown here']
    assert [request_answers.recent(age) for age in (WAIT_NS, WAIT_NS + 1, HOUR_NS, HOUR_NS + 1, 0, -1)] == [
        False, True, True, False, False, False]


@pytest.mark.parametrize('jump', ['back an hour', 'back a second', 'forward a day'])
def test_a_clock_jump_never_shows_an_uncertain_time_as_recent(tmp_path, jump):
    aged(tmp_path, 'recent-stop-1', 60 * 10 ** 9)
    now = {'back an hour': NOW_NS - HOUR_NS, 'back a second': NOW_NS - 61 * 10 ** 9,
           'forward a day': NOW_NS + 86400 * 10 ** 9}[jump]
    assert shown(tmp_path, now) == []


def test_old_files_alone_are_never_mentioned(tmp_path):
    for index in range(6000):
        aged(tmp_path, f'old-{index:05d}', HOUR_NS + 10 ** 9 * (index + 1))
    assert shown(tmp_path) == []


@pytest.mark.parametrize('proof', [request_queue.LEGACY_RESTART_SETTLEMENT, request_queue.RESTART_SETTLEMENT])
def test_status_classifies_both_restart_answers_by_exact_text(tmp_path, proof):
    exact = aged(tmp_path, 'exact', 30 * 10 ** 9, proof + '\n')
    aged(tmp_path, 'near', 40 * 10 ** 9, 'x' + proof[1:] + '\n')
    assert shown(tmp_path) == [
        '  an answer file remains: request exact · 30s old · uncertain after a service restart',
        '  an answer file remains: request near · 40s old · it holds a recorded answer, not shown here',
    ]
    assert exact.read_text() == proof + '\n'


def test_the_newest_recent_files_are_found_among_6000_old_entries_in_any_order(tmp_path):
    folder = tmp_path / 'requests'
    folder.mkdir()
    for index in range(6):
        aged(tmp_path, f'early-{index}', (100 + index) * 10 ** 9, SECRET + '\n')
    for index in range(6000):
        old = aged(tmp_path, f'old-{index:05d}', HOUR_NS + 10 ** 9 * (index + 1), SECRET + '\n')
        if index % 3 == 0:
            (folder / f'old-{index:05d}.json').write_text('{}')
    late = aged(tmp_path, 'late-settled', 20 * 10 ** 9, request_queue.RESTART_SETTLEMENT + '\n')
    for index in range(6):
        aged(tmp_path, f'late-{index}', (30 + index) * 10 ** 9, SECRET + '\n')
    link = folder / 'late-link.done'
    link.symlink_to(old)
    os.utime(link, ns=(NOW_NS - 25 * 10 ** 9,) * 2, follow_symlinks=False)
    os.mkfifo(folder / 'old-pipe.done')
    os.utime(folder / 'old-pipe.done', ns=(NOW_NS - 2 * HOUR_NS,) * 2)
    started = time.perf_counter()
    lines = shown(tmp_path)
    first = time.perf_counter() - started
    started = time.perf_counter()
    assert shown(tmp_path) == lines
    again = time.perf_counter() - started
    print(f'\n[listing] 6000 old answers, 2000 queued requests, 14 recent: {first * 1000:.1f} ms first, '
          f'{again * 1000:.1f} ms again')
    assert lines == ['  an answer file remains: request late-settled · 20s old · uncertain after a service restart',
                     '  answer file problem: request late-link · 25s old · a link; not read',
                     *(f'  an answer file remains: request late-{index} · {30 + index}s old · it holds a recorded answer, not shown here'
                       for index in range(6)),
                     '  an answer file remains: request early-0 · 1m old · it holds a recorded answer, not shown here',
                     '  an answer file remains: request early-1 · 1m old · it holds a recorded answer, not shown here',
                     '  more answer files from the last hour may remain']
    assert not any(SECRET in line or 'old-' in line for line in lines)
    assert late.read_text() == request_queue.RESTART_SETTLEMENT + '\n'


def test_unsafe_unreadable_and_unprintable_recent_entries(tmp_path, monkeypatch):
    folder = tmp_path / 'requests'
    locked = aged(tmp_path, 'locked-stop-1', 100 * 10 ** 9, SECRET + '\n')
    locked.chmod(0)
    os.mkfifo(folder / 'pipe-stop-1.done')
    os.utime(folder / 'pipe-stop-1.done', ns=(NOW_NS - 400 * 10 ** 9,) * 2)
    (folder / 'dir-stop-1.done').mkdir()
    os.utime(folder / 'dir-stop-1.done', ns=(NOW_NS - 450 * 10 ** 9,) * 2)
    aged(tmp_path, 'bad\x1bname', 500 * 10 ** 9, SECRET + '\n')
    opened, real = [], os.open
    monkeypatch.setattr(request_answers.os, 'open', lambda path, *a, **k: (opened.append(Path(path).name),
                                                                           real(path, *a, **k))[1])
    try:
        lines = shown(tmp_path)
    finally:
        locked.chmod(0o600)
    assert lines == ['  answer file problem: request locked-stop-1 · 1m old · permission denied; not read',
                     '  answer file problem: request pipe-stop-1 · 6m old · not a regular file; not read',
                     '  answer file problem: request dir-stop-1 · 7m old · not a regular file; not read',
                     '  an answer file remains: request with an unprintable name · 8m old · it holds a recorded answer, not shown here']
    assert 'pipe-stop-1.done' not in opened and 'dir-stop-1.done' not in opened


def test_an_entry_that_vanishes_or_changes_after_the_scan_is_not_shown_wrongly(tmp_path, monkeypatch):
    gone = aged(tmp_path, 'gone-stop-1', 60 * 10 ** 9)
    changed = aged(tmp_path, 'changed-stop-1', 70 * 10 ** 9)
    aged(tmp_path, 'kept-stop-1', 80 * 10 ** 9)
    real = request_answers._outcome

    def between(path, listed):
        if path == gone:
            gone.unlink(missing_ok=True)
        if path == changed and changed.read_text() == 'synthetic\n':
            request_queue.answer(changed.with_suffix('.json'), request_queue.RESTART_SETTLEMENT)
        return real(path, listed)
    monkeypatch.setattr(request_answers, '_outcome', between)
    assert shown(tmp_path) == ['  an answer file remains: request kept-stop-1 · 1m old · it holds a recorded answer, not shown here']


def test_a_stat_that_fails_is_never_shown_as_recent(tmp_path, monkeypatch):
    aged(tmp_path, 'a-stop-1', 60 * 10 ** 9)
    real = os.scandir

    class Entry:
        def __init__(self, entry):
            self.entry, self.name = entry, entry.name

        def stat(self, follow_symlinks=True):
            raise FileNotFoundError(errno.ENOENT, 'synthetic')

    class Listing:
        def __init__(self, path):
            self.inner = real(path)

        def __enter__(self):
            return (Entry(entry) for entry in self.inner)

        def __exit__(self, *exc):
            self.inner.close()
    monkeypatch.setattr(request_answers.os, 'scandir', Listing)
    assert shown(tmp_path) == []


def test_an_unreadable_request_folder_is_one_problem_line(tmp_path):
    aged(tmp_path, 'a-stop-1', 60 * 10 ** 9)
    (tmp_path / 'requests').chmod(0)
    try:
        assert shown(tmp_path) == [
            '  recent answer files unknown: the request folder could not be read (permission denied)']
    finally:
        (tmp_path / 'requests').chmod(0o700)
    assert shown(tmp_path / 'absent') == []


@pytest.mark.parametrize('limit', ['entries', 'time'])
def test_a_folder_too_large_to_read_says_only_that_recent_files_may_be_incomplete(tmp_path, monkeypatch, limit):
    for index in range(600):
        aged(tmp_path, f'old-{index:04d}', 2 * HOUR_NS)
    if limit == 'entries':
        monkeypatch.setattr(request_answers, 'SCAN', 300)
    else:
        monkeypatch.setattr(request_answers, 'SCAN_SECONDS', -1)
    assert shown(tmp_path) == [
        '  recent answer files may be incomplete: the request folder was too large to read in full']


def test_the_listing_reaches_only_qd_status_in_its_own_client():
    """Out of the status line, every service pass and every decision: one reader, in cli.cmd_status."""
    source = Path(request_answers.__file__).parent
    users = sorted(path.name for path in source.rglob('*.py')
                   if path.name != 'request_answers.py' and 'request_answers' in path.read_text())
    assert users == ['cli.py', 'press_outcome.py', 'selection_outcome.py', 'servicectl.py', 'watch.py']
    text = (source / 'cli.py').read_text()
    assert text.count('request_answers.remaining(') == 1 and text.count('_remaining_answers(ship)') == 2  # its definition and the status table
    assert 'remaining(' not in (source / 'servicectl.py').read_text().split('def request(')[0].split(
        '_printed: list')[1].replace('_printed', '')
    assert "from .request_answers import render as remaining_answers" in (source / 'watch.py').read_text()
    assert watch.render_table.__code__.co_names.count('remaining_answers') <= 1
    service_text = (source / 'service.py').read_text() + (source / 'presentation.py').read_text() + (
        source / 'headlines.py').read_text()
    assert 'request_answers' not in service_text and 'remaining_answers' not in service_text


@pytest.mark.parametrize('module, count', [('press_outcome.py', 4), ('selection_outcome.py', 1)])
def test_outcome_uses_only_the_single_file_answer_reader(module, count):
    """One unaliased relative import and direct reads. Listing, rendering and removal stay with their owners."""
    text = Path(request_answers.__file__).with_name(module).read_text()
    tree = ast.parse(text)
    imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert not any(name.name == '*' for node in imports for name in node.names)
    owners = [node for node in imports if isinstance(node, ast.ImportFrom)
              and node.level == 1 and node.module is None
              and any(name.name == 'request_answers' and name.asname is None for name in node.names)]
    assert len(owners) == 1

    reads = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute) and node.func.attr == 'read'
             and isinstance(node.func.value, ast.Name) and node.func.value.id == 'request_answers']
    assert len(reads) == count
    assert all(len(call.args) == 1 and not isinstance(call.args[0], ast.Starred) and not call.keywords
               for call in reads)
    # No other spelling of the import, module alias, API reference or literal lookup.
    assert text.count('request_answers') == len(owners) + len(reads)


def test_two_requests_in_one_second_never_share_a_name_while_an_answer_waits_to_be_printed(client, monkeypatch):
    """qd set with several keys: each control has its own answer, even before the first is printed."""
    monkeypatch.setattr(servicectl, 'datetime', SimpleNamespace(now=lambda: datetime(2025, 1, 1, 12, 34, 56)))
    client.at(2, lambda: request_queue.settle(only(client.runtime), 'synthetic first control'))
    client.at(4, lambda: request_queue.settle(only(client.runtime), 'synthetic second control'))
    first = servicectl.request(client.runtime, 'control', seat='synthetic', name='model', value='a')
    second = servicectl.request(client.runtime, 'control', seat='synthetic', name='effort', value='b')
    assert (first, second) == ('synthetic first control', 'synthetic second control')
    base = f'123456-control-{os.getpid()}'
    assert {path.name for path in (client.runtime / 'requests').glob('*.done')} == {f'{base}.done', f'{base}-2.done'}
    servicectl.answers_printed(f'  {first}\n  {second}\n')
    assert not list((client.runtime / 'requests').glob('*.done'))


@pytest.mark.parametrize('reason', ['', '   ', 'synthetic\x1b[31m hold', 'synthetic\nhold'])
def test_a_select_reason_that_cannot_be_read_safely_gives_the_general_message(client, reason):
    client.at(2, lambda: hold_now(client, reason))
    words = servicectl.request(client.runtime, 'select', seat='synthetic', pool='primary', origin='launch')
    assert words.startswith('qd stopped waiting for request ') and 'recorded:' not in words
    assert '\x1b' not in words


@pytest.mark.parametrize('kind', KINDS)
def test_no_message_of_this_change_prints_a_command_that_could_act(client, kind):
    for step, act in ((5, lambda: hold_now(client)), (6, lambda: claim_now(client))):
        client.at(step, act)
    words = servicectl.request(client.runtime, kind, **data_for(kind))
    assert 'qd restart' not in words and '--cancel' not in words and 'qd fresh' not in words
    assert 'heck whether it took effect before asking again' in words  # the select answer's own case
