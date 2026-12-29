"""Two requests on one order start the seat once, and neither answer is a false refusal; the CLI says the order's
outcome with meaningful exits, and qd refresh SEAT ORDER --outcome reads it from the records alone, filing nothing.
The real act on the fake program, on a private tmux server, as tests/integration/test_handoff_refresh.py runs it."""
from __future__ import annotations

import pytest

from quarterdeck import cli, handoff_refresh
from quarterdeck import service as svcmod

from .test_handoff_refresh import Case, ship  # noqa: F401  (the fixture)

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def queue(case):
    folder = case.ship.runtime / 'requests'
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def test_two_requests_on_one_order_start_it_once_and_the_late_one_says_so(ship, tmux, monkeypatch, capsys):
    case = Case(ship, tmux, monkeypatch)
    first = case.act()
    assert first.splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id), first
    started = case.now().launched().pid
    assert started != case.pid
    second = case.act(late=True)  # the other request, reached past its window after the first one's act
    head, outcome, refusal = second.split('\n')
    assert head == handoff_refresh.taken_line('worker-1', case.order.id)
    assert outcome.startswith('This submission was not applied. ') and case.handoff.id in outcome
    assert refusal == (f'{handoff_refresh.SUBMISSION_REFUSED}the service did not take up this refresh within 180 s.')
    assert not [word for word in ('never applied later', 'nothing was ended', 'not started fresh') if word in second], (
        'the whole answer: the order started')
    assert handoff_refresh.kept_refusal('worker-1', second) == ('refused: worker-1: the service did not take up this '
                                                                'refresh within 180 s'), 'its refusal is accounted'
    # Retained under a request name, as the queue keeps an answer, the later lookup reads it whole and agrees.
    from quarterdeck import request_queue
    path = request_queue.enqueue(case.ship.runtime, 'refresh', dict(seat='worker-1', order=case.order.id,
                                                                    why='compactions'), name='120000-refresh-11')
    request_queue.settle(path, second)
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: (_ for _ in ()).throw(AssertionError('no service')))
    capsys.readouterr()
    code = cli.main(['refresh', 'worker-1', case.order.id, '--outcome', '--request', '120000-refresh-11'])
    text = capsys.readouterr().out
    assert code == 0 and 'started: ' in text and 'request 120000-refresh-11 was answered: not-applied' in text
    assert not [word for word in ('never applied later', 'nothing was ended', 'not started fresh')
                if word in text.replace('This reading filed and ended nothing.', '')], text
    assert case.now().launched().pid == started, 'one start: the late request ended nothing'
    assert [(use['order'], use['phase']) for use in case.uses()] == [(case.order.id, 'done')]


def test_the_outcome_lookup_reads_the_records_alone_and_files_nothing(ship, tmux, monkeypatch, capsys):
    case = Case(ship, tmux, monkeypatch)

    def no_service(*args, **kwargs):
        raise AssertionError('the lookup asks no service')
    monkeypatch.setattr(svcmod, 'alive', no_service)
    monkeypatch.setattr(svcmod, 'request', no_service)
    before = queue(case)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--outcome']) == 3
    out = capsys.readouterr().out
    assert out.startswith(f'worker-1: request {case.order.id}: none: ') and 'filed and ended nothing' in out
    # The request's own act, as the service runs it (the stand-ins above refuse only the CLI's own service calls).
    assert case.act().splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)
    before = queue(case)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--outcome']) == 0
    out = capsys.readouterr().out
    assert f'worker-1: request {case.order.id}: started: ' in out and case.handoff.id in out
    assert queue(case) == before, 'nothing filed or claimed'


def test_the_outcome_lookup_takes_no_other_option(ship, tmux, monkeypatch, capsys):
    case = Case(ship, tmux, monkeypatch)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--outcome', '--why', 'compactions']) != 0
    assert 'takes no other option' in capsys.readouterr().err


def test_the_time_out_reads_the_order_once_more(ship, tmux, monkeypatch, capsys):
    """The caller's own boundary: qd stops waiting, then reads the order's records once. Unknown names the lookup; a
    start completed by then is said, with exit 0, without promising which request made it."""
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: True)
    monkeypatch.setattr(svcmod, 'request', lambda *a, **k: 'pending: the service has not answered within 8s '
                                                           '(request 120000-refresh-9); it applies when it can')
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', 'compactions']) == 3
    out = capsys.readouterr().out
    assert out.startswith('qd stopped waiting for the service to decide about worker-1 (request 120000-refresh-9), '
                          'so the result is unknown.')
    assert f'qd refresh worker-1 {case.order.id} --outcome' in out and 'qd status' not in out
    assert case.act().splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)  # it completes
    monkeypatch.setattr(svcmod, 'request', lambda *a, **k: 'pending: the service has not answered within 8s '
                                                           '(request 120000-refresh-10); it applies when it can')
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', 'compactions']) == 0
    out = capsys.readouterr().out
    assert 'now show its outcome' in out and case.handoff.id in out and "own answer was not read" in out


@pytest.mark.parametrize('answer, code', [
    ('taken', 0),
    ('unknown: worker-1: this request was not applied (synthetic); synthetic', 3),
    ('failed: worker-1: this request was not applied (synthetic); synthetic', 4),
    ('refused: worker-1: the service did not take up this refresh within 180 s; it is never applied later; nothing was '
     'ended', 2),
])
def test_each_answer_keeps_a_meaningful_exit(ship, tmux, monkeypatch, capsys, answer, code):
    case = Case(ship, tmux, monkeypatch)
    if answer == 'taken':
        answer = handoff_refresh.taken_line('worker-1', case.order.id) + '\nThis request was not applied: synthetic.'
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: True)
    monkeypatch.setattr(svcmod, 'request', lambda *a, **k: answer)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', 'compactions']) == code
    out = capsys.readouterr().out.strip()
    if code == 3:  # a result not known: the answer as given, then the read-only lookup
        assert out == (f'{answer}\nqd refresh worker-1 {case.order.id} --outcome reads its outcome from the records '
                       'alone and files nothing.')
    else:
        assert out == answer


@pytest.mark.parametrize('answer', ['result unknown: an answer for request 120000-refresh-9 exists but could not be '
                                    'read (synthetic); it is kept unchanged',
                                    'outcome unknown: the service that claimed this request ended and no recorded '
                                    'answer was found.'])
def test_an_unreadable_answer_or_a_restart_settlement_names_the_lookup(ship, tmux, monkeypatch, capsys, answer):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(svcmod, 'alive', lambda runtime: True)
    monkeypatch.setattr(svcmod, 'request', lambda *a, **k: answer)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--why', 'compactions']) == 3
    assert f'qd refresh worker-1 {case.order.id} --outcome' in capsys.readouterr().out


def test_a_late_refusal_after_the_time_out_is_read_back_by_its_request(ship, tmux, monkeypatch, capsys):
    """The caller stopped waiting; its request was then refused before any use was saved, so its answer file is the
    only record. The lookup named at the time out reads exactly that answer, with exit 2."""
    from quarterdeck import request_queue
    case = Case(ship, tmux, monkeypatch)
    path = request_queue.enqueue(case.ship.runtime, 'refresh', dict(seat='worker-1', order=case.order.id,
                                                                    why='compactions'), name='120000-refresh-9')
    late = (f'refused: worker-1: not started fresh on request {case.order.id}: the service did not take up this '
            'refresh within 180 s; it is never applied later; nothing was ended')
    request_queue.settle(path, late)
    assert cli.main(['refresh', 'worker-1', case.order.id, '--outcome', '--request', '120000-refresh-9']) == 2
    out = capsys.readouterr().out
    assert late in out and 'request 120000-refresh-9 was answered: refused' in out and case.uses() == []


def test_a_reconciled_answer_keeps_the_refusal_accounting_of_a_person_s_seat(ship, tmux, monkeypatch):
    """note_refused_fresh records the refusal that a reconciled answer keeps as its last line, exactly as it records
    that refusal alone; an answer with no refusal in it records nothing."""
    from quarterdeck import refused_fresh
    case = Case(ship, tmux, monkeypatch, name='desk')
    recorded = []
    monkeypatch.setattr(refused_fresh, 'record', lambda seat, route, reason, **kw: recorded.append((route, reason)))
    refusal = (f'refused: desk: not started fresh on request {case.order.id}: the service did not take up this refresh '
               'within 180 s; it is never applied later; nothing was ended')
    data = dict(kind='refresh', seat='desk', order=case.order.id, why='asked')
    svcmod.Service.note_refused_fresh(case.service, data, {}, refusal)
    reconciled = (f'unknown: desk: {handoff_refresh.NOT_APPLIED}; synthetic outcome\n'
                  f'{handoff_refresh.SUBMISSION_REFUSED}the service did not take up this refresh within 180 s.')
    svcmod.Service.note_refused_fresh(case.service, data, {}, reconciled)
    svcmod.Service.note_refused_fresh(case.service, data, {}, handoff_refresh.started_line('desk', case.order.id))
    assert len(recorded) == 2 and recorded[0] == recorded[1]
