"""An accepted print stays while a fresh start may still need it (post_retirement._watch_candidates).

The native fallback of a person's seat's fresh start proves its request taken by the accepted print of the watch that
printed it (inbox_watch.accepted_prints). Retirement moves that print's attempt as ever, but keeps the whole printed
batch's evidence while the request is in use: named by the seat's delivery hold while it holds or a start has taken
it, or while a counted publication on that hold can still be retried (its reply still the seat's current one on the
same boot and launch, through a refused first try and an expired hold), or by a refresh use not yet settled
(handoff_refresh._open_use). Unreadable state keeps it; an absent hold and an absent use keep nothing, and pruning
resumes once both are over: the hold ended, its reply stale or its launch changed. Synthetic stores only
(test_post_retirement's)."""

from datetime import timedelta
import json
from types import SimpleNamespace

import pytest

from quarterdeck import delivery_hold, handoff_refresh, inbox_watch, post, post_retirement as retirement
from quarterdeck.ship import ShipError

from .test_post_retirement import report_watch, service, watch_batch

pytestmark = pytest.mark.usefixtures('retirement_clock')

LAUNCH = dict(pane='%1', pid=100, at='2026-12-14T00:00:00+00:00')


@pytest.fixture
def s(tmp_path, monkeypatch):
    svc = service(tmp_path / 'runtime')
    svc.seat = lambda name: name  # what _open_use is handed; it is stood in below wherever it is reached
    monkeypatch.setattr(delivery_hold, 'boot', lambda: 'synthetic-boot')
    monkeypatch.setattr(delivery_hold, 'launch', lambda runtime, seat: dict(LAUNCH))
    return svc


def hold(s, request, *, state='holding', minutes=10, launch=None, until=None, handoff='ord-synthetic-handoff',
         digest='0' * 64, turn=None):
    now = post.now()
    data = dict(version=delivery_hold.VERSION, seat='builder', request=request, handoff=handoff,
                digest=digest, boot='synthetic-boot', at=now.isoformat(),
                until=until or (now + timedelta(minutes=minutes)).isoformat(), state=state, owner='refresh',
                operator='operator', launch=dict(launch or LAUNCH), used=[handoff], requests=[request],
                **({} if turn is None else dict(turn=turn)))
    delivery_hold.save(s.runtime, 'builder', data)


def use(s, request, phase):
    data = dict(version=1, seat='builder', order=request, handoff='ord-synthetic-handoff', phase=phase,
                at=post.now().isoformat(), launch=dict(LAUNCH), state='', why='asked')
    handoff_refresh._save(s.runtime, data)


def printed(s, count=2, generation='a' * 32):
    messages, attempts, companions = watch_batch(s, count, generation=generation)
    for message in messages:
        report_watch(s, message)  # every member closed: each attempt is retirable at once
    return messages, attempts, companions


def kept(companions):
    return all(path.is_file() for path in companions)


def accepted(s, companions):
    indexed = {a.path.name: a for a in s.attempts.all()}
    batch, _ = inbox_watch.accepted_batch(s.runtime, companions[0].parent.name, indexed)
    return {a.path.name for a in batch}


def test_a_mixed_batch_stays_whole_across_retirement_while_its_refresh_is_unsettled(s, monkeypatch):
    (request, other), attempts, companions = printed(s)
    use(s, request.id, 'failed')
    monkeypatch.setattr(handoff_refresh, '_open_use', lambda data, seat: True)  # a failed use not proved over
    assert retirement.run(s) == dict(attempts=2, journals=0)
    assert not any(a.path.exists() for a in attempts), 'the attempts move as ever'
    assert kept(companions) and accepted(s, companions) == {a.path.name for a in attempts}, 'the whole batch stays'
    assert retirement.run(s) == dict(attempts=0, journals=0)
    assert kept(companions)

    use(s, request.id, 'done')  # settled
    assert retirement.run(s) == dict(attempts=0, journals=0, watch_evidence=2)
    assert not companions[0].parent.exists()


@pytest.mark.parametrize('settle', ['refused', 'proved over'])
def test_a_use_settled_or_proved_over_lets_its_evidence_go(s, monkeypatch, settle):
    (request, _), _, companions = printed(s)
    use(s, request.id, 'refused' if settle == 'refused' else 'starting')
    monkeypatch.setattr(handoff_refresh, '_open_use', lambda data, seat: False)
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)


@pytest.mark.parametrize('state', ['holding', 'taken'])
def test_a_live_or_taken_hold_alone_keeps_its_requests_batch(s, state):
    (request, _), _, companions = printed(s)
    hold(s, request.id, state=state)
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)
    data = delivery_hold.load(s.runtime, 'builder')
    data['state'] = 'cancelled'
    delivery_hold.save(s.runtime, 'builder', data)
    assert retirement.run(s) == dict(attempts=0, journals=0, watch_evidence=2)


def current_reply(monkeypatch, answer=True):
    """Stand in the stop's own verdict for evidence (handoff_refresh.retry_standing) and note what it was asked."""
    asked = []

    def retry_standing(seat, handoff):
        asked.append((seat, handoff))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(handoff_refresh, 'retry_standing', retry_standing)
    return asked


def test_an_expired_hold_whose_reply_is_stale_keeps_nothing(s, monkeypatch):
    (request, _), _, companions = printed(s)
    hold(s, request.id)
    later = post.now() + timedelta(minutes=11)
    monkeypatch.setattr(post, 'now', lambda: later)
    asked = current_reply(monkeypatch, False)
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)
    assert asked == [('builder', 'ord-synthetic-handoff')]


# -- a counted publication that can still be retried keeps its request's print ------------------------------------

@pytest.mark.parametrize('lapse', ['refused', 'overdue'])
def test_a_refused_or_lapsed_publication_keeps_its_print_while_its_reply_is_current(s, monkeypatch, lapse):
    """The refusal of a first try ends its hold expired (delivery_hold.release_refused_refresh) and settles its use;
    a hold past its deadline not yet settled reads the same. While the handoff is still the seat's current reply on
    the same launch a second try may need the print, so the whole batch stays; once the reply is stale it goes."""
    (request, _), attempts, companions = printed(s)
    if lapse == 'refused':
        hold(s, request.id, state='expired')
        use(s, request.id, 'refused')
    else:
        hold(s, request.id)
        later = post.now() + timedelta(minutes=11)
        monkeypatch.setattr(post, 'now', lambda: later)
    asked = current_reply(monkeypatch)
    assert retirement.run(s) == dict(attempts=2, journals=0), 'the attempts move as ever'
    assert kept(companions) and accepted(s, companions) == {a.path.name for a in attempts}, 'the whole batch stays'
    assert retirement.run(s) == dict(attempts=0, journals=0) and kept(companions)
    assert set(asked) == {('builder', 'ord-synthetic-handoff')}

    current_reply(monkeypatch, False)  # a later turn: the reply is stale
    assert retirement.run(s) == dict(attempts=0, journals=0, watch_evidence=2)
    assert not companions[0].parent.exists()


@pytest.mark.parametrize('change', ['another boot', 'another launch'])
def test_a_retryable_publication_lets_its_print_go_once_its_launch_or_boot_changes(s, monkeypatch, change):
    (request, _), _, companions = printed(s)
    hold(s, request.id, state='expired')
    asked = current_reply(monkeypatch)
    if change == 'another boot':
        monkeypatch.setattr(delivery_hold, 'boot', lambda: 'synthetic-other-boot')
    else:
        monkeypatch.setattr(delivery_hold, 'launch', lambda runtime, seat: dict(LAUNCH, pid=101))
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)
    assert asked == [], 'a proved change settles it before the reply is read'


@pytest.mark.parametrize('answer', [None, RuntimeError('synthetic unreadable record')], ids=['uncertain', 'raises'])
def test_a_reply_that_cannot_be_judged_keeps_the_print(s, monkeypatch, answer):
    (request, _), _, companions = printed(s)
    hold(s, request.id, state='expired')
    current_reply(monkeypatch, answer)
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)


def test_a_compaction_resume_proof_keeps_nothing_here(s, monkeypatch):
    """Its request reaches the later launch by that launch's index receipt, never by a print of it."""
    (request, _), _, companions = printed(s)
    hold(s, request.id, state='expired')
    monkeypatch.setattr(delivery_hold, 'publication', lambda data, handoff: dict(
        data, kind=delivery_hold.RESUME_KIND, launch=dict(LAUNCH, pid=101), prior_launch=dict(LAUNCH)))
    asked = current_reply(monkeypatch)
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)
    assert asked == []


def test_the_publications_own_launch_is_judged(s, monkeypatch):
    """A publication whose own launch is the seat's current one stands, whatever launch the hold itself names."""
    (request, _), _, companions = printed(s)
    hold(s, request.id, state='expired', launch=dict(LAUNCH, pid=99))
    monkeypatch.setattr(delivery_hold, 'publication', lambda data, handoff: dict(data, launch=dict(LAUNCH)))
    asked = current_reply(monkeypatch)
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)
    assert asked == [('builder', 'ord-synthetic-handoff')]


# -- the real check, through reads that are uncertain for a while, then current, then stale --------------------

def real_check(s, monkeypatch):
    """A refused first try's expired hold on a real handoff, judged by handoff_refresh.retry_standing and the real
    same_posting. The seat's record is a real file pinned by its join; only the program's reading of it is stood in,
    as the synthetic state it gives. The publishing lookup (Seat.record) is counted, and must never be made."""
    (request, _), _, companions = printed(s)
    handoff = s.store.new('order', 'builder', 'builder', 'Synthetic handoff.', re=request.id)
    record = s.runtime / 'seats' / 'builder' / 'synthetic-record.jsonl'
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text('{}\n')
    info = record.stat()
    posted = handoff.at - timedelta(seconds=1)
    hold(s, request.id, state='expired', handoff=handoff.id, digest=delivery_hold.digest(handoff),
         turn=dict(record=str(record), file=[info.st_dev, info.st_ino], turn='synthetic-turn',
                   input_at=posted.isoformat(), conversation='synthetic-conversation', start='synthetic-start'))
    state = dict(launch=True, store=True, pinned=record, record=record, reading=None, publishing=[])
    launched = SimpleNamespace(pane=LAUNCH['pane'], pid=LAUNCH['pid'], at=LAUNCH['at'])
    seat = SimpleNamespace(name='builder', ship=SimpleNamespace(runtime=s.runtime),
                           launched=lambda: launched if state['launch'] else None,
                           lookup_record=lambda: state['pinned'],
                           record=lambda: state['publishing'].append('record') or record,
                           harness=SimpleNamespace(read=lambda path: (state['reading'], ())))
    s.seat = lambda name: seat
    get = post.Store.get

    def reading(store, identifier):
        if identifier == handoff.id and not state['store']:
            raise ShipError('synthetic transient read failure')
        return get(store, identifier)

    monkeypatch.setattr(post.Store, 'get', reading)
    return seat, handoff, companions, state, posted


def reads(turn_open, given, *, later=None, failure=None):
    """A synthetic state as the program's reader gives it: its open turn, its last input, and a later timed turn."""
    turns = () if later is None else (SimpleNamespace(timed=True, started=later, ended=None),)
    return SimpleNamespace(turn_open=turn_open, last_input_at=given, completed_turns=turns, failure=failure)


UNCERTAIN = ['handoff unreadable', 'launch missing', 'no pinned join', 'open state unread', 'no input time',
             'posting turn still open', 'earlier input time']
STALE = ['a later turn still open', 'a later turn closed', 'a later timed turn', 'the reply closed', 'a failure']


@pytest.mark.parametrize('stale', STALE)
@pytest.mark.parametrize('uncertain', UNCERTAIN)
def test_the_real_check_keeps_the_print_while_uncertain_or_current_and_lets_it_go_once_stale(s, monkeypatch,
                                                                                               uncertain, stale):
    seat, handoff, companions, state, posted = real_check(s, monkeypatch)
    state['reading'] = reads(False, posted)
    if uncertain == 'handoff unreadable':
        state['store'] = False
    elif uncertain == 'launch missing':
        state['launch'] = False
    elif uncertain == 'no pinned join':
        state['pinned'] = None
    else:
        state['reading'] = {'open state unread': reads(None, posted), 'no input time': reads(False, None),
                            'posting turn still open': reads(True, posted),
                            'earlier input time': reads(False, posted - timedelta(seconds=5))}[uncertain]
    assert handoff_refresh.retry_standing(seat, handoff.id) is None
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions), 'an uncertain read keeps it'

    state.update(launch=True, store=True, pinned=state['record'], reading=reads(False, posted))  # recovered
    assert handoff_refresh.retry_standing(seat, handoff.id) is True  # the posting turn closed last: current
    assert retirement.run(s) == dict(attempts=0, journals=0) and kept(companions)

    later = posted + timedelta(seconds=30)
    if stale == 'the reply closed':
        s.store.new('report', 'builder', 'builder', 'Done', re=handoff.id)
    else:
        state['reading'] = {'a later turn still open': reads(True, later), 'a later turn closed': reads(False, later),
                            'a later timed turn': reads(False, posted, later=later),
                            'a failure': reads(False, posted, failure='synthetic failure')}[stale]
    assert handoff_refresh.retry_standing(seat, handoff.id) is False
    assert retirement.run(s) == dict(attempts=0, journals=0, watch_evidence=2)
    assert state['publishing'] == [], 'the keeper never makes the publishing lookup'


@pytest.mark.parametrize('reading', ['open state unread', 'posting turn still open', 'no input time'])
def test_the_stop_reads_the_same_states_as_it_always_did(s, monkeypatch, reading):
    seat, handoff, _, state, posted = real_check(s, monkeypatch)
    state['reading'] = {'open state unread': reads(None, posted), 'posting turn still open': reads(True, posted),
                        'no input time': reads(False, None)}[reading]
    assert handoff_refresh.still_current(seat, handoff.id) is False  # not current, as before
    assert state['publishing'] == ['record'], 'the stop keeps its own lookup'


def test_the_real_check_lets_another_launch_go(s, monkeypatch):
    seat, handoff, companions, state, posted = real_check(s, monkeypatch)
    state['reading'] = reads(False, posted)
    seat.launched = lambda: SimpleNamespace(pane=LAUNCH['pane'], pid=101, at=LAUNCH['at'])
    assert handoff_refresh.retry_standing(seat, handoff.id) is False  # proved: another launch than the publication's
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)


@pytest.mark.parametrize('state', ['cancelled', 'done', 'failed'])
def test_a_hold_that_publishes_nothing_retryable_keeps_nothing(s, monkeypatch, state):
    (request, _), _, companions = printed(s)
    hold(s, request.id, state=state)
    asked = current_reply(monkeypatch)
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)
    assert asked == []


def test_a_retryable_publication_for_another_request_keeps_nothing(s, monkeypatch):
    printed(s)
    hold(s, 'ord-20991231-2359-lead-5a17c3e', state='expired')
    asked = current_reply(monkeypatch)
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)
    assert asked == []


def test_a_hold_for_another_request_keeps_nothing(s):
    printed(s)
    hold(s, 'ord-20991231-2359-lead-5a17c3e')
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)


@pytest.mark.parametrize('which', ['hold', 'use', 'use out of form', 'use of another seat'])
def test_unreadable_or_inconsistent_state_defers_the_pruning(s, which):
    (request, _), _, companions = printed(s)
    if which == 'hold':
        delivery_hold.path(s.runtime, 'builder').parent.mkdir(parents=True, exist_ok=True)
        delivery_hold.path(s.runtime, 'builder').write_text('{')
    else:
        target = handoff_refresh.folder(s.runtime) / f'{request.id}.json'
        target.parent.mkdir(parents=True, exist_ok=True)
        body = {'use': '{', 'use out of form': json.dumps(dict(order=request.id, phase='done')),
                'use of another seat': json.dumps(dict(version=1, seat='other', order=request.id, handoff='h',
                                                       phase='done', at=post.now().isoformat(), why='asked'))}[which]
        target.write_text(body)
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)


def test_an_open_looking_use_that_no_seat_can_prove_over_is_kept(s, monkeypatch):
    (request, _), _, companions = printed(s)
    use(s, request.id, 'starting')
    monkeypatch.setattr(handoff_refresh, '_open_use', lambda data, seat: (_ for _ in ()).throw(RuntimeError()))
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)


def test_an_unrelated_batch_is_pruned_beside_a_kept_one(s):
    (request, _), _, companions = printed(s)
    _, _, others = printed(s, generation='b' * 32)
    hold(s, request.id)
    assert retirement.run(s) == dict(attempts=4, journals=0, watch_evidence=2)
    assert kept(companions) and not others[0].parent.exists()


def test_with_no_hold_and_no_use_pruning_is_as_before(s):
    _, _, companions = printed(s)
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)
    assert not companions[0].parent.exists()


# -- a hold whose current identity cannot be read keeps its receipt; only a proved end lets it go ------------------

@pytest.mark.parametrize('reading', ['boot unreadable', 'launch missing', 'launch without its pid',
                                     'launch without its pane', 'launch of another form'])
def test_an_unreadable_boot_or_launch_before_the_deadline_keeps_the_batch(s, monkeypatch, reading):
    (request, _), _, companions = printed(s)
    hold(s, request.id)
    if reading == 'boot unreadable':
        monkeypatch.setattr(delivery_hold, 'boot', lambda: None)
    else:
        found = {'launch missing': None, 'launch without its pid': dict(LAUNCH, pid=None),
                 'launch without its pane': dict(LAUNCH, pane=None),
                 'launch of another form': dict(pane='%1', pid='100', at=LAUNCH['at'])}[reading]
        monkeypatch.setattr(delivery_hold, 'launch', lambda runtime, seat: found)
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions), 'its receipt stays'


@pytest.mark.parametrize('change', ['another boot', 'another launch'])
def test_a_proved_new_boot_or_launch_lets_the_batch_go(s, monkeypatch, change):
    (request, _), _, companions = printed(s)
    hold(s, request.id)
    if change == 'another boot':
        monkeypatch.setattr(delivery_hold, 'boot', lambda: 'synthetic-other-boot')
    else:
        monkeypatch.setattr(delivery_hold, 'launch', lambda runtime, seat: dict(LAUNCH, pid=101))
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)


def test_a_taken_hold_keeps_its_batch_through_the_takeovers_extension_and_not_after(s, monkeypatch):
    (request, _), _, companions = printed(s)
    hold(s, request.id, state='taken')
    start = post.now()
    monkeypatch.setattr(post, 'now', lambda: start + delivery_hold.HOLD + timedelta(minutes=5))
    monkeypatch.setattr(delivery_hold, 'boot', lambda: None)  # and its identity unreadable meanwhile
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)
    monkeypatch.setattr(post, 'now', lambda: start + 2 * delivery_hold.HOLD + timedelta(seconds=1))
    assert retirement.run(s) == dict(attempts=0, journals=0, watch_evidence=2)


@pytest.mark.parametrize('field', ['seat', 'message'])
def test_an_attempt_with_a_field_out_of_form_is_kept_and_never_keys_the_cache(s, field):
    """An evidence row and its archived attempt that agree on a seat or message that is no string: the candidate check
    neither raises on the cache key nor prunes it."""
    generation = 'c' * 32
    folder = inbox_watch._evidence_folder(s.runtime, generation)
    folder.mkdir(parents=True)
    archive = s.runtime / 'post' / 'retired' / 'attempts'
    name = 'ord-20991231-2359-lead-5a17c3e-1.json'
    fields = dict(message='ord-20991231-2359-lead-5a17c3e', seat='builder', at=post.now().isoformat())
    fields[field] = ['out of form']
    attempt = post.Attempt(**fields, result='watch', path=archive / name)
    evidence = inbox_watch._evidence(attempt, generation)
    (folder / name).write_text(json.dumps(evidence) + '\n')

    class Progress:
        moved_attempts = set()
        service = s

        def __call__(self):
            return None

    assert retirement._watch_candidates(folder, {name: attempt}, archive, Progress()) == []


BAD = {'a timestamp that is no time': dict(LAUNCH, at='not a time'), 'a naive timestamp': dict(LAUNCH, at='2026-12-14T00:00:00'),
       'an empty timestamp': dict(LAUNCH, at=''), 'a pane of no form': dict(LAUNCH, pane='pane-1'),
       'a negative pid': dict(LAUNCH, pid=-1), 'a zero pid': dict(LAUNCH, pid=0), 'a pid that is a bool': dict(LAUNCH, pid=True)}


@pytest.mark.parametrize('bad', sorted(BAD))
def test_a_current_launch_out_of_form_proves_no_change_and_keeps_the_batch(s, monkeypatch, bad):
    (request, _), _, companions = printed(s)
    hold(s, request.id)
    monkeypatch.setattr(delivery_hold, 'launch', lambda runtime, seat: dict(BAD[bad]))
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)


@pytest.mark.parametrize('bad', sorted(BAD))
def test_a_saved_launch_out_of_form_proves_no_change_and_keeps_the_batch(s, monkeypatch, bad):
    (request, _), _, companions = printed(s)
    hold(s, request.id, launch=BAD[bad])
    monkeypatch.setattr(delivery_hold, 'launch', lambda runtime, seat: dict(LAUNCH, pid=101))  # proper, and other
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)


def test_the_same_launch_instant_written_in_another_zone_is_no_change(s, monkeypatch):
    (request, _), _, companions = printed(s)
    hold(s, request.id)
    monkeypatch.setattr(delivery_hold, 'launch', lambda runtime, seat: dict(LAUNCH, at='2026-12-14T07:00:00+07:00'))
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)


def test_a_taken_deadline_that_cannot_be_extended_defers(s):
    (request, _), _, companions = printed(s)
    hold(s, request.id, state='taken', until='9999-12-31T23:59:59+00:00')
    assert retirement.run(s) == dict(attempts=2, journals=0) and kept(companions)


def test_a_known_new_boot_ends_it_whatever_the_launch_reads(s, monkeypatch):
    (request, _), _, companions = printed(s)
    hold(s, request.id)
    monkeypatch.setattr(delivery_hold, 'boot', lambda: 'synthetic-other-boot')
    monkeypatch.setattr(delivery_hold, 'launch', lambda runtime, seat: None)
    assert retirement.run(s) == dict(attempts=2, journals=0, watch_evidence=2)
