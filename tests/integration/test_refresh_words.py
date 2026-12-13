"""Every user line of qd refresh as the desk approved it, whole, on each route that shows it, in each form and state,
and nowhere else. The real act on the fake program, on a private tmux server; no service process is started."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from quarterdeck import cli, handoff_refresh, post, request_queue, seat as seatmod, trusted_files
from quarterdeck import service as svcmod
from quarterdeck.harness.base import State, Turn
from quarterdeck.ship import ShipError

from .test_handoff_refresh import Case, case_seat, ship  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

GIVEN = 'reason given: two or more compactions'
USED_UP = 'Earlier steps of this act may already have taken effect.'

STALE_GUIDANCE = (
    " If that happens, leave the handoff open. Do not post another handoff or report on this request. "
    "Wait for a new request, then close the old handoff as directed above.")
CREW_TEXT = (
    "You are to be started fresh, on a new conversation, once you have answered this and every check has passed. Do "
    "the three steps below in this same turn, as its last work, and start nothing else. First close any older handoff "
    "of yours with a report to ship, never to yourself: a message to yourself starts a new turn. If protected work of "
    "yours is open and you can neither finish it nor hand it on in this turn, post no handoff: report on this order "
    "with --to ship in the one line 'Not ready: protected work open', and end your turn. 1. Post your handoff as an "
    "open order to yourself, replying to this order: what you have in hand and the next steps. Put nothing private in "
    "it: no private message, page comment, draft, account detail or secret. 2. Then report on this order with --to "
    "ship with exactly these lines, choosing one value in each:\n"
    "Handoff: <the id of the order you just posted>\n"
    "Protected work: none open | finished\n"
    "Handed on: none (or one line 'Handed on: ORDER to SEAT' for each order another seat acknowledged)\n"
    "3. End your turn. A later turn makes this handoff stale." + STALE_GUIDANCE)
PERSON_TEXT = (
    "You are to be started fresh, on a new conversation, once you have answered this and every check has passed. Do "
    "the three steps below in this same turn, as its last work, and start nothing else. First close any older handoff "
    "of yours with a report to ship, never to yourself: a message to yourself starts a new turn. If any of the four "
    "kinds of work below is open and you cannot finish it in this turn, post no handoff: report on this order with "
    "--to ship in the one line 'Not ready: protected work open', and end your turn. 1. Post your handoff as an open "
    "order to yourself, replying to this order: what you have in hand and the next steps. Put nothing private in it: "
    "no private message, page comment, draft, account detail or secret. 2. Then report on this order with --to ship "
    "with exactly these lines, choosing one value in each:\n"
    "Handoff: <the id of the order you just posted>\n"
    "Public release: none open | finished\n"
    "Message sent in the operator's name: none open | finished\n"
    "Change on one of the operator's accounts: none open | finished\n"
    "File handed to a door: none open | finished\n"
    "3. End your turn as always, with your inbox watch armed: it does not print this handoff. A later turn makes this "
    "handoff stale." + STALE_GUIDANCE)


def desk_notices(case):
    return [m.body for m in post.Store(case.ship.runtime).all() if m.to == 'desk' and m.sender == post.SHIP]


@pytest.mark.parametrize('person', [False, True])
def test_the_request_text_is_exact_and_within_260_words(person):
    text = handoff_refresh.request_text(person)
    assert text == (PERSON_TEXT if person else CREW_TEXT)
    assert len(text.split()) <= 260


@pytest.mark.parametrize('name, expected', [('worker-1', CREW_TEXT), ('desk', PERSON_TEXT)])
def test_the_cli_prints_the_exact_request(ship, capsys, name, expected):
    assert cli.main(['refresh', name, '--request-text']) == 0
    assert capsys.readouterr().out == f'subject: Prepare your handoff for a fresh start\n{expected}\n'


@pytest.mark.parametrize('name, expected', [('worker-1', CREW_TEXT), ('desk', PERSON_TEXT)])
def test_a_request_already_posted_with_the_previous_words_still_counts(ship, tmux, monkeypatch, name, expected):
    previous = expected.removesuffix(STALE_GUIDANCE)
    with monkeypatch.context() as before:
        before.setattr(handoff_refresh, 'request_text', lambda person: previous)
        case = Case(ship, tmux, monkeypatch, name)
    assert case.order.body == previous
    assert case.act().splitlines()[0] == handoff_refresh.started_line(name, case.order.id)


def test_the_request_text_is_refused_without_the_setting(ship, tmux, capsys):
    with pytest.raises(ShipError) as refused:
        cli.cmd_refresh(cli.argparse.Namespace(ship=str(ship.folder), seat='captain', order=None, why=None,
                                               request_text=True))
    assert str(refused.value) == ('captain: its declaration does not set refresh = true, so it takes no refresh '
                                  'request; nothing was filed or ended')


def test_the_cli_names_what_it_needs(ship, tmux, monkeypatch):
    with pytest.raises(ShipError) as refused:
        cli.cmd_refresh(cli.argparse.Namespace(ship=str(ship.folder), seat='worker-1', order=None, why=None,
                                               request_text=False))
    assert str(refused.value) == ("worker-1: qd refresh needs the request's id and the reason: qd refresh worker-1 "
                                  "ORDER --why compactions|plan-spent|asked; nothing was filed or ended")


def test_a_request_without_a_reason_is_refused_in_its_words(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    said = handoff_refresh.act(case.service, {'seat': 'worker-1', 'order': case.order.id})
    assert said == (f'refused: worker-1: not started fresh on request {case.order.id}: no reason was given with it '
                    '(compactions, plan-spent or asked); nothing was ended')


def renew(case):
    """A new request, handoff and report, in the stand-in record's last turn: what a new request needs."""
    order = case.store.new('order', 'operator', 'worker-1', handoff_refresh.request_text(False),
                           subject=handoff_refresh.SUBJECT)
    handoff = case.store.new('order', 'worker-1', 'worker-1', 'synthetic handoff: next steps', re=order.id)
    report = case.store.new('report', 'worker-1', post.SHIP,
                            f'Handoff: {handoff.id}\nProtected work: none open\nHanded on: none', re=order.id)
    turn = Turn(index=2, started=order.at, ended=report.at + timedelta(milliseconds=50), input='synthetic', reply='',
                model=None, tokens=None, timed=True)
    case.state = State(**{**case.state.__dict__, 'completed_turns': (turn,), 'last_input_at': order.at})
    case.order, case.handoff = order, handoff
    case.service.request_metadata = {'created_at': post.now().isoformat()}


def test_a_not_ready_report_closes_the_request_and_is_always_refused(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    order = case.store.new('order', 'operator', 'worker-1', handoff_refresh.request_text(False),
                           subject=handoff_refresh.SUBJECT)
    case.store.new('report', 'worker-1', post.SHIP, handoff_refresh.NOT_READY, re=order.id)
    for _ in range(2):  # and again: always refused
        case.service.request_metadata = {'created_at': post.now().isoformat()}
        said = handoff_refresh.act(case.service, {'seat': 'worker-1', 'order': order.id, 'why': 'compactions'})
        assert said == (f'refused: worker-1: not started fresh on request {order.id}: its report says that protected '
                        'work is open, so it posted no handoff; a new request is needed; nothing was ended')
    assert not case.store.is_open(order), 'its report closed it'
    assert [use for use in case.uses() if use['order'] == order.id] == [] and case.now().launched().pid == case.pid


SAVED = ['the second check', 'the notice', 'a busy post', 'a busy post, other words', 'refused before the stop',
         'a compaction made ready']


def refuse_after_save(case, monkeypatch, how):
    from quarterdeck.seat import BUSY_WORDS, TransitionBusy
    if how == 'the second check':
        real = handoff_refresh.check
        monkeypatch.setattr(handoff_refresh, 'check', lambda *a, own=None, **k: (None, 'synthetic hold') if own
                            else real(*a, **k))
    elif how == 'the notice':
        real_new = case.store.new

        def failing(kind, sender, to, body, **fields):
            if sender == post.SHIP and to == 'desk' and 'starts fresh now' in body:
                raise OSError('synthetic: the post cannot be written')
            return real_new(kind, sender, to, body, **fields)
        monkeypatch.setattr(case.store, 'new', failing)
    elif how == 'a busy post':
        monkeypatch.setattr(handoff_refresh, '_disarm_unless_held', lambda seat: (_ for _ in ()).throw(
            TransitionBusy(BUSY_WORDS.format(seat=seat.name))))
    elif how == 'a busy post, other words':
        monkeypatch.setattr(handoff_refresh, '_disarm_unless_held', lambda seat: (_ for _ in ()).throw(
            TransitionBusy('synthetic busy detail')))
    elif how == 'refused before the stop':
        monkeypatch.setattr(seatmod.Seat, '_observe_selection', lambda *a, **k: (_ for _ in ()).throw(
            ShipError('synthetic refusal')))
    else:
        monkeypatch.setattr(handoff_refresh, '_disarm_unless_held', lambda seat: 'a compaction fresh start of it is '
                            'ready')


EXPECTED = {
    'the second check': ('synthetic hold', False),
    'a busy post': ('its post was busy for the whole wait', True),
    'a busy post, other words': ('its post was busy for the whole wait (synthetic busy detail)', True),
    'refused before the stop': ('its start was refused before the stop (synthetic refusal)', True),
    'a compaction made ready': ('it is held: a compaction fresh start of it is ready', False),
}


@pytest.mark.parametrize('how', SAVED)
def test_each_refusal_after_the_use_is_saved_says_the_request_cannot_be_used_again(ship, tmux, monkeypatch, how):
    case = Case(ship, tmux, monkeypatch)
    first = case.order.id
    refuse_after_save(case, monkeypatch, how)
    said = case.act()
    if how == 'the notice':
        assert said == (f'refused: worker-1: the notice before its fresh start could not be posted (synthetic: the post '
                        f'cannot be written); nothing was ended; request {first} cannot be used again')
    else:
        why, earlier = EXPECTED[how]
        tail = f'. {USED_UP}' if earlier else ''
        assert said == (f'refused: worker-1: not started fresh on request {first}: {why}; nothing was ended; request '
                        f'{first} cannot be used again{tail}')
        assert desk_notices(case)[-1] == (f'worker-1 stayed on its current conversation: {why}. Nothing is tried '
                                          f'again by itself. Request {first} ({GIVEN}) cannot be used again.'
                                          + (f' {USED_UP}' if earlier else ''))
        assert said.count('nothing was ended') == 1
    assert case.uses()[0]['phase'] == 'refused' and case.now().launched().pid == case.pid
    # The same request again: its first check refuses it as used, before anything arranged above is reached.
    case.service.request_metadata = {'created_at': post.now().isoformat()}
    again = handoff_refresh.act(case.service, {'seat': 'worker-1', 'order': first, 'why': 'compactions'})
    assert again.startswith('refused: ') and f'request {first} was already used' in again and 'cannot be used' not in again


def test_a_refusal_that_cannot_be_recorded_says_so(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    refuse_after_save(case, monkeypatch, 'the second check')
    real = handoff_refresh._save
    monkeypatch.setattr(handoff_refresh, '_save', lambda runtime, data: (_ for _ in ()).throw(OSError('synthetic'))
                        if data['phase'] == 'refused' else real(runtime, data))
    said = case.act()
    assert said == (f'refused: worker-1: not started fresh on request {case.order.id}: synthetic hold; nothing was '
                    f'ended; request {case.order.id} cannot be used again. Its refusal could not be recorded '
                    '(synthetic), so its record still reads as starting.')


def test_a_new_request_after_a_saved_refusal_can_start_it(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    real = handoff_refresh.check  # the act's own check, before the refusal is arranged
    refuse_after_save(case, monkeypatch, 'the second check')
    assert case.act().startswith('refused: ')
    monkeypatch.setattr(handoff_refresh, 'check', real)
    renew(case)
    assert case.act().splitlines()[0] == handoff_refresh.started_line('worker-1', case.order.id)


def test_a_refusal_before_the_use_is_saved_never_says_it_cannot_be_used_again(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    case.state = State(**{**case.state.__dict__, 'turn_open': True})
    said = case.act()
    assert said.startswith('refused: ') and 'cannot be used again' not in said and USED_UP not in said
    assert case.uses() == []


def test_a_use_that_cannot_be_saved_names_its_record(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(handoff_refresh, '_save', lambda runtime, data: (_ for _ in ()).throw(OSError('synthetic')))
    assert case.act() == (f'refused: worker-1: not started fresh on request {case.order.id}: the record of this fresh '
                          'start could not be saved (synthetic); nothing was ended')


def test_the_notices_of_a_start_say_what_may_be_lost_and_where_the_old_conversation_stays(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(seatmod.Seat, '_fresh', lambda self: '')  # a start that gives no proof line
    case.act()
    before, after = desk_notices(case)[-2:]
    at = started_at(case)
    assert before == (f'worker-1 starts fresh now, at {at}, on request {case.order.id}, on its handoff '
                      f'{case.handoff.id}. Input waiting in its window, a draft in its box and its unfinished '
                      'background work may be lost. The old conversation stays in its record.')
    assert after == (f'worker-1 started fresh (its fresh start began at {at}); its handoff is not yet confirmed in its new conversation. '
                     f'(request {case.order.id}, {GIVEN}) the start gave no proof line')


def started_at(case):
    """The start every notice of the case's refresh reports, as the notices show it: its use record's own time."""
    [use] = case.uses()
    return handoff_refresh.shown(datetime.fromisoformat(use['at']))


def failed_after_the_stop(case, monkeypatch, *, pinned):
    if pinned:  # a seat whose conversation is pinned: no new window can have opened before the pin goes
        (case.now().trusted / trusted_files.RECORD).write_text('synthetic-record.jsonl\n')
    monkeypatch.setattr(seatmod.Seat, '_up', lambda self, *a, **k: (_ for _ in ()).throw(ShipError('synthetic')))
    return case.act()


DOWN = ('It is down. Do not start it until its state has been checked: a plain qd up or qd restart may bring back its '
        'old conversation.')
UNKNOWN = 'Its state cannot be read. Do not start it until its state has been checked.'


@pytest.mark.parametrize('pinned', [True, False])
def test_the_down_state_is_said_only_where_the_records_prove_it(ship, tmux, monkeypatch, pinned):
    case = Case(ship, tmux, monkeypatch)
    said = failed_after_the_stop(case, monkeypatch, pinned=pinned)
    state = f'{DOWN} Its handoff is still open.' if pinned else UNKNOWN
    assert said == (f'failed: worker-1: its fresh start on request {case.order.id} failed after it began: synthetic. '
                    f'{state}')
    assert desk_notices(case)[-1] == (f"worker-1's fresh start, begun at {started_at(case)}, failed: synthetic. "
                                      f'{state} It is not tried again by itself. (request {case.order.id}, {GIVEN})')
    lines = handoff_refresh.status(ship, case_seat(ship, tmux))
    assert f'worker-1 fresh start on request {case.order.id} ({GIVEN}) failed: {state}' in lines


def test_an_unknown_result_says_its_state(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    real = handoff_refresh._save
    monkeypatch.setattr(handoff_refresh, '_save', lambda runtime, data: (_ for _ in ()).throw(OSError('synthetic save'))
                        if data['phase'] == 'failed' else real(runtime, data))
    said = failed_after_the_stop(case, monkeypatch, pinned=True)
    assert said == (f'unknown: worker-1: its fresh start on request {case.order.id} failed after it began (synthetic), '
                    f'and that could not be saved, so its result is unknown. {DOWN} Its handoff is still open.')


def test_a_start_cut_short_with_no_intent_shows_the_one_not_known_line(ship, tmux, monkeypatch):
    """A seat that is down, with a use cut short and no intent: a later launch up would prove the use over."""
    from quarterdeck import relaunch_intent
    at = (post.now() - timedelta(minutes=5))
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='worker-1', order='ord-a',
                                             handoff='ord-b', phase='starting', at=at.isoformat(), launch=None))
    lines = [line for line in handoff_refresh.status(ship, case_seat(ship, tmux)) if 'worker-1' in line]
    assert lines == [relaunch_intent.CUT_SHORT.format(seat='worker-1')], 'one line for the start, and no unsettled one'


def test_a_record_that_cannot_be_shown_names_its_file_only_where_it_is(ship, tmux, monkeypatch):
    case = Case(ship, tmux, monkeypatch)
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='worker-1', order='ord-a',
                                             handoff='ord-b', phase='starting', at=post.now().isoformat(),
                                             launch=None))
    def fault(runtime, name):
        raise RuntimeError('synthetic: a fault in qd while the line is shown')
    monkeypatch.setattr(handoff_refresh, '_intent_state', fault)
    lines = handoff_refresh.status(ship, case_seat(ship, tmux))
    assert ('a fresh start record ord-a could not be shown (a fault in qd); read runtime/post/refresh/ord-a.json before '
            'any refresh') in lines
    assert (handoff_refresh.folder(ship.runtime) / 'ord-a.json').is_file()


def rows(ship, claimed):
    path = request_queue.enqueue(ship.runtime, 'refresh', {'seat': 'worker-1', 'order': 'ord-x', 'why': 'compactions'},
                                 name='120000-refresh-1')
    [row] = [row for row in request_queue.pending(ship.runtime) if row['kind'] == 'refresh']
    return {**row, 'claimed': claimed}, path


@pytest.mark.parametrize('claimed, words', [
    (False, "not taken yet; it is taken at the service's next pause between duties and within 90 s, or refused and "
            'never applied later'),
    (True, 'taken by the service; no result yet'),
    (None, 'whether the service has taken it is not known')])
def test_a_refresh_request_row_says_its_true_state_and_no_command(ship, claimed, words):
    row, _ = rows(ship, claimed)
    expected = f'worker-1: request 120000-refresh-1 refresh since {row["since"] or "unknown"}; {words}'
    assert request_queue.describe(row) == expected and request_queue.headline(row) == expected
    assert 'qd ' not in expected


def test_a_real_claim_reads_as_taken(ship):
    _, path = rows(ship, None)
    path.with_suffix('.claimed').write_text(path.read_text())  # as request_queue.claim leaves it: both files
    [row] = [row for row in request_queue.pending(ship.runtime) if row['kind'] == 'refresh']
    assert row['claimed'] is True and request_queue.describe(row).endswith('taken by the service; no result yet')


def request_lock(ship):
    """The ship's request lock, as a running ship has it: a request is offered its exact-id cancel only then."""
    from quarterdeck import ship_locks
    lock = ship_locks.path(ship.runtime, 'request.lock')
    ship_locks.prepare(lock)
    lock.touch(mode=0o600)


def test_other_kinds_rows_are_unchanged(ship):
    request_lock(ship)
    request_queue.enqueue(ship.runtime, 'stop', {'seat': 'worker-1'}, name='120000-stop-1')
    [row] = [row for row in request_queue.pending(ship.runtime) if row['kind'] == 'stop']
    assert request_queue.describe(row).endswith('\n  cancel: qd cancel 120000-stop-1')  # main's own exact-id cancel


@pytest.mark.parametrize('count, words', [(1, '1 compaction'), (2, '2 compactions'), (5, '5 compactions')])
def test_the_ships_own_start_says_its_real_count(ship, tmux, monkeypatch, count, words):
    """Asked by the ship after COUNT compactions: 'after 1 compaction', 'after N compactions', and the reason the
    same count, never a fixed one. A request's own reason keeps the words it was given (GIVEN, above)."""
    case = Case(ship, tmux, monkeypatch)
    monkeypatch.setattr(seatmod.Seat, '_fresh', lambda self: '')  # a start that gives no proof line
    case.service.request_metadata = {'created_at': post.now().isoformat()}  # filed now, as the service reads it
    said = handoff_refresh.act(case.service, {'seat': 'worker-1', 'order': case.order.id, 'why': 'compactions',
                                              'asker': post.SHIP, 'count': count})
    assert said.startswith('worker-1 started fresh'), said
    before, after = desk_notices(case)[-2:]
    assert before.startswith(f'worker-1 starts fresh now, at {started_at(case)}, after {words}, on its handoff '
                             f'{case.handoff.id}. ')
    assert f'(request {case.order.id}, reason given: {words})' in after
    assert 'two or more' not in before + after and case.uses()[0]['count'] == count


def starting(ship, monkeypatch, **fields):
    monkeypatch.setattr(handoff_refresh, '_open_use', lambda use, seat: True)
    monkeypatch.setattr(handoff_refresh, '_intent_state', lambda runtime, name: 'under way')
    use = dict(version=1, why='compactions', seat='worker-1', order='ord-a', handoff='ord-b', phase='starting',
               at=post.now().isoformat(), launch=None, **fields)
    handoff_refresh._save(ship.runtime, use)


def test_the_ships_own_start_under_way_shows_its_before_line_as_its_one_line(ship, tmux, monkeypatch):
    before = handoff_refresh.before_line('worker-1', 'ord-b', at=post.now(), count=1)
    starting(ship, monkeypatch, count=1, notices=[before])
    lines = [line for line in handoff_refresh.status(ship, case_seat(ship, tmux)) if 'worker-1' in line]
    assert lines == [before], 'the desk\'s own words, and one line for the start'


def test_a_requested_start_under_way_keeps_its_own_line(ship, tmux, monkeypatch):
    starting(ship, monkeypatch, notices=[handoff_refresh.before_line('worker-1', 'ord-b', at=post.now(),
                                                                     order_id='ord-a')])
    lines = [line for line in handoff_refresh.status(ship, case_seat(ship, tmux)) if 'worker-1' in line]
    assert lines == [f'worker-1 starting fresh on handoff ord-b ({GIVEN}); may lose {handoff_refresh.LOSSES}']


def test_status_never_raises_on_a_ship_whose_seats_cannot_be_read(ship, tmux, monkeypatch):
    """watch.collect calls it with whatever ship it holds; a stand-in with no seats shows the records, never raises."""
    from types import SimpleNamespace
    at = (post.now() - timedelta(minutes=5))
    handoff_refresh._save(ship.runtime, dict(version=1, why='compactions', seat='worker-1', order='ord-a',
                                             handoff='ord-b', phase='starting', at=at.isoformat(), launch=None))
    bare = SimpleNamespace(runtime=ship.runtime)
    lines = handoff_refresh.status(bare, lambda name: (_ for _ in ()).throw(AttributeError('no seat')))
    assert isinstance(lines, list) and all(isinstance(line, str) for line in lines)
    assert handoff_refresh.status(SimpleNamespace(runtime=ship.runtime / 'absent'), lambda name: None) == []


def test_the_operators_ask_is_a_reason_given_and_an_unknown_reason_is_refused(ship, tmux, monkeypatch, capsys):
    assert handoff_refresh.REASONS['asked'] == 'reason given: its operator asked for it'
    words = 'reason given: its operator asked for it'
    assert handoff_refresh.given('asked') == handoff_refresh.given('asked', 3) == words
    args = cli.build_parser().parse_args(['refresh', 'worker-1', 'ord-synthetic', '--why', 'asked'])
    assert args.why == 'asked'
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(['refresh', 'worker-1', 'ord-synthetic', '--why', 'tired'])
    assert "invalid choice: 'tired'" in capsys.readouterr().err
    case = Case(ship, tmux, monkeypatch)
    said = handoff_refresh.act(case.service, {'seat': 'worker-1', 'order': case.order.id, 'why': 'tired'})
    assert said == (f'refused: worker-1: not started fresh on request {case.order.id}: no reason was given with it '
                    '(compactions, plan-spent or asked); nothing was ended')
