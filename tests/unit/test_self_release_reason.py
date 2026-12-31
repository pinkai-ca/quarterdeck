"""A refused counted fresh start of a seat's own names its first refusing check, and tells the seat once.

The desk's shape, synthetic: its own self release was filed, its client stopped waiting, and the service refused it
unspent; the outcome named no reason and no notice came. Each refusing check now names itself in fixed words in the
outcome (text, and the JSON that carries it) and in one report from the ship to the seat. The report is saved with the
outcome and posted under its saved id: a failed post is shown and posted later, never twice. Nothing of the refusal's
own text is kept or told. What is refused, its unspent rule, its retry and the old records are as they were. Refusal
lines are composed by the code that composes them where it can be called alone; generated requests and records only."""

from datetime import timedelta
import inspect
import json
from types import SimpleNamespace

import pytest

from quarterdeck import (approval_words, compaction, counted_reply, end_proof, handoff_refresh, output, post,
                         refresh_attempts, request_queue, service)
from quarterdeck.harness.types import State
from quarterdeck.ship import ShipError
from tests.unit.test_counted_client_fresh import (  # noqa: F401 (the runtime fixture)
    SEAT, act, claim, data, runtime, settle_as_service)

PROOF = dict(pane=4242, pane_start='100')
PRIVATE = 'synthetic private detail from a record'
ORDER = act()['counted_request']


@pytest.fixture
def own(monkeypatch):
    """The seat's own filing, with the pane proof its process would give."""
    monkeypatch.setattr(request_queue, 'own_proof', lambda seat, origin: PROOF)
    return dict(caller=SEAT)


def notices(runtime):
    return [m for m in post.Store(runtime).all() if (m.sender, m.to, m.kind) == (post.SHIP, SEAT, 'report')]


def filed(runtime, own, *, release=True):
    state, name = request_queue.file_counted(runtime, data(release=release), act(**own))
    assert state == 'filed'
    return name, claim(runtime, name)


# -- refusal lines as their own code composes them -------------------------------------------------------------------

def bound(wait):
    """The bounded own request's refusal past its deadline (Service.own_fresh_bound), with the wait it found."""
    past = post.now() - timedelta(seconds=1)
    return service.Service.own_fresh_bound(SimpleNamespace(request_wait=wait), SimpleNamespace(name=SEAT), past)


def act_line(monkeypatch, why, name=SEAT):
    """The counted act's first check refusing with WHY (handoff_refresh.first_check), its words composed by it."""
    monkeypatch.setattr(handoff_refresh, 'check', lambda *args, **kwargs: (None, why))
    handoff, line = handoff_refresh.first_check(None, None, name, ORDER, None)
    assert handoff is None
    return line


def served(line, wrappers=1):
    """The act's refusal as the service records it: Seat._fresh_with_counted_handoff raises end_proof.Held(line) and
    Service.requests answers the ShipError as f'refused: {error}' (both pinned word for word below). WRAPPERS other than
    1 compose the forms no path produces: the act's bare line, or a wrapper too many."""
    for _ in range(wrappers):
        line = f'refused: {end_proof.Held(line)}'
    return line


def final_line(monkeypatch, why, name=SEAT, *, inner=None, look=False, tail=False, wrappers=1):
    """The service's answer to a start refused at the stop's own last check, the launch intact: the check's reason
    WHY in end_proof's words (Seat._require_counted_handoff), inside the act's own refusal (handoff_refresh._claimed),
    under the service's one wrapper (served). INNER names another seat inside; TAIL adds the act's further words after
    'nothing was ended', as _claimed does."""
    words = end_proof.words(SimpleNamespace(name=inner or name), 'fresh', why, look=look)
    line = act_line(monkeypatch, f'{compaction.PREFLIGHT_REFUSED} ({words})', name)
    line += '; handoff synthetic-handoff was not used. Earlier steps may have taken effect.' if tail else ''
    return served(line, wrappers)


def approved_final(monkeypatch, why, name=SEAT, *, seat=None):
    """An approved act's start refused at the stop's own last check: the check's fixed reason WHY in the stop's words
    (approval_words.at_stop, as Seat._require_counted_handoff raises it), kept by the approved act's filter for SEAT
    (approval_words.failure, as handoff_refresh._claimed_act calls it), inside the act's refusal, under the service's
    one wrapper."""
    error = end_proof.Held(approval_words.at_stop(SimpleNamespace(name=name), why))
    detail = approval_words.failure(error, 'preflight', SimpleNamespace(name=seat or name))
    return served(act_line(monkeypatch, f'{compaction.PREFLIGHT_REFUSED} ({detail})', name))


NO_FORM = 'synthetic words of no fixed form'
# Every fixed reason the ship names, as the stop's last check would carry it (handoff_refresh.check, and the grouped
# reading changed at the stop), with its label: those matched whole, those a reader composes, those matched by head.
FINAL = [
    *refresh_attempts._exact().items(),
    *refresh_attempts._READER_CAUSES.items(),
    (f'its last turn is not proved complete: {handoff_refresh.UNPROVED_END}', 'end-unproved'),
    ('its last turn is not proved complete: a foreground tool is still open', 'foreground-open'),
    (f'its last turn is not proved complete: {PRIVATE}', 'turn-unproved'),
    (f'its tools are open or cannot all be read: {PRIVATE}', 'tools-unclassified'),
    (f'its handoff is stale: {PRIVATE}', 'handoff-stale'),
    (f'a delivery to it {PRIVATE}', 'delivery-unconfirmed'),
    (f'its last turn ended with {PRIVATE}', 'failure'),
    (f'it is held: {PRIVATE}', 'held'),
    (f'its provider refused the turn {PRIVATE}', 'provider-refused'),
    (f'a check could not be made ({PRIVATE})', 'check-failed'),
    (f'an earlier fresh start of {SEAT} failed or is unsettled', 'unsettled'),
    (f'handoff {PRIVATE} was already used', 'used'),
]


def crashed_check(monkeypatch):
    def broken(*args, **kwargs):
        raise OSError(PRIVATE)
    monkeypatch.setattr(handoff_refresh, 'check', broken)
    return handoff_refresh.first_check(None, None, SEAT, ORDER, None)[1]


def held(why):
    """The relaunch's own refusal of a counted start it found held (Service.relaunch_request, Service._relaunch)."""
    return f'refused: {SEAT}: {why}; no deferred fresh start'


def tools_line(state, *, background_ok=False):
    """counted_reply.independent_hold's own words for a reading, as the counted act carries them."""
    seat = SimpleNamespace(harness=SimpleNamespace(counted_background=lambda *a, **k: background_ok),
                           launched=lambda: None)
    return counted_reply.independent_hold(seat, state)


CASES = [
    (lambda m: bound(('queued', PRIVATE)), 'queue-unreadable', None),
    (lambda m: bound(('filing', counted_reply.UNFILED)), 'not-at-rest', 'self-handoff-unfiled'),
    (lambda m: bound(('turn-open', 'its counted handoff turn has not ended')), 'not-at-rest', 'turn-open'),
    (lambda m: bound(('tools-pending', PRIVATE)), 'not-at-rest', None),
    (lambda m: bound(None), 'late', None),
    (lambda m: 'refused: the self release request cannot be proved', 'release-unproved', None),
    (lambda m: 'refused: the counted handoff filing cannot be proved', 'filing-unproved', None),
    (lambda m: f'refused: {SEAT}: its counted fresh start is busy; nothing was ended', 'busy', None),
    (lambda m: act_line(m, tools_line(State(turn_open=False, pending_tools=('Bash',)))), 'act-check',
     'background-unproved'),
    (lambda m: act_line(m, tools_line(State(turn_open=False, open_tool='Bash'))), 'act-check', 'foreground-open'),
    (lambda m: act_line(m, "the ship cannot prove that the remaining tools are this seat's own background work"),
     'act-check', 'background-unproved'),
    (lambda m: act_line(m, 'the ship cannot classify all tool activity, so it cannot rule out unfinished foreground '
                           'work'), 'act-check', 'tools-unclassified'),
    (lambda m: act_line(m, 'a foreground tool is still open'), 'act-check', 'foreground-open'),
    (lambda m: act_line(m, f'its tools are open or cannot all be read: {PRIVATE}'), 'act-check',
     'tools-unclassified'),
    (lambda m: act_line(m, 'the two readings disagree about which tools are active'), 'act-check',
     'readings-disagree'),
    (lambda m: act_line(m, 'its counted handoff does not match the joined record and posting turn'), 'act-check',
     'posting-mismatch'),
    (lambda m: act_line(m, 'its handoff may be stale because the ship cannot prove it was posted in the last closed '
                           'turn'), 'act-check', 'posting-turn-unproved'),
    (lambda m: act_line(m, 'its grouped restart reading changed'), 'act-check', 'grouped-restart'),
    (lambda m: act_line(m, 'grouped restart unread and its explicit recovery is unproved'), 'act-check',
     'grouped-restart'),
    (lambda m: act_line(m, handoff_refresh.TAIL_UNPROVED), 'act-check', 'tail-unproved'),
    (lambda m: act_line(m, f'its last turn is not proved complete: {handoff_refresh.UNPROVED_END}'), 'act-check',
     'end-unproved'),
    (lambda m: act_line(m, 'its last turn is not proved complete: a foreground tool is still open'), 'act-check',
     'foreground-open'),
    (lambda m: act_line(m, handoff_refresh.STALE_HANDOFF), 'act-check', 'handoff-stale'),
    (lambda m: act_line(m, f'an earlier fresh start of {SEAT} failed or is unsettled'), 'act-check', 'unsettled'),
    (lambda m: crashed_check(m), 'act-check', 'check-failed'),
    # The stop's last check: each fixed reason it carries, read inside the act's refusal, with and without its tail.
    *[(lambda m, why=why: final_line(m, why), 'act-check', label) for why, label in FINAL],
    *[(lambda m, why=why: final_line(m, why, tail=True), 'act-check', label) for why, label in FINAL[:3]],
    # In form with a reason of no fixed form: the stop's check, its cause unknown. The words that ask a person to look
    # are in form too: the wrapper and the seat identify the check, but the optional guidance leaves no exact cause.
    # The real path words its refusal with look=False.
    # An approved act's refusal there: the same one form, its fixed reason read by its approval label, each one.
    *[(lambda m, key=key: approved_final(m, approval_words.words(key)), 'act-check', f'approval-{key}')
      for key in approval_words.REASONS],
    (lambda m: final_line(m, NO_FORM), 'act-check', None),
    (lambda m: final_line(m, counted_reply.NOT_ENABLED, look=True), 'act-check', None),
    # Out of form, each read as before this form existed: another seat inside and an unrelated detail, under the
    # service's wrapper, fall to the outcome; the act's bare line reads as its own refusal (_ACT), its reason no fixed
    # one; a wrapper too many falls to the outcome.
    (lambda m: final_line(m, counted_reply.NOT_ENABLED, inner='other'), 'other', None),
    (lambda m: served(act_line(m, f'{compaction.PREFLIGHT_REFUSED} ({NO_FORM})')), 'other', None),
    (lambda m: final_line(m, counted_reply.NOT_ENABLED, wrappers=0), 'act-check', None),
    (lambda m: final_line(m, counted_reply.NOT_ENABLED, wrappers=2), 'other', None),
    (lambda m: held(approval_words.words('publication')), 'held', 'approval-publication'),
    (lambda m: held(counted_reply.MISMATCH), 'held', 'readiness-mismatch'),
    (lambda m: held(f'its counted handoff is stale: {PRIVATE}'), 'held', 'handoff-stale'),  # by the outcome word
    (lambda m: held(f'its launch changed: {PRIVATE}'), 'held', 'launch-changed'),  # by the outcome word
    (lambda m: held(PRIVATE), 'held', None),
    (lambda m: f'{SEAT}: relaunch request x superseded by y; never applied by this request', 'superseded', None),
    (lambda m: f'refused: {SEAT}: its counted handoff is stale', 'stale', None),
    (lambda m: f'refused: {SEAT} launch changed; request retired without applying', 'launch-changed', None),
    (lambda m: f'refused: {PRIVATE}', 'other', None),
]


def emitted_json(text, capsys):
    """qd fresh --outcome --json: the reading as the CLI emits it."""
    output.emit(text, json_output=True)
    return json.loads(capsys.readouterr().out)['proof']


@pytest.mark.parametrize('compose,reason,cause', CASES, ids=[f'{c[1]}-{c[2]}-{i}' for i, c in enumerate(CASES)])
def test_each_refusing_check_names_itself_in_both_outcomes_and_the_one_notice(runtime, own, monkeypatch, capsys,
                                                                             compose, reason, cause):
    proof = compose(monkeypatch)
    name, path = filed(runtime, own)
    settle_as_service(runtime, path, proof)
    record = refresh_attempts.read(refresh_attempts.path(runtime, SEAT, name))
    assert record['phase'] == 'refused' and record['reason'] == reason and record.get('cause') == cause
    words = refresh_attempts.REASON_WORDS[reason] + (f': {refresh_attempts.CAUSE_WORDS[cause]}' if cause else '')
    text = refresh_attempts.render(runtime, SEAT, name)
    assert text.endswith(f'; reason: {words}') and emitted_json(text, capsys) == text
    listed = refresh_attempts.render(runtime, SEAT)
    assert listed.splitlines()[1].endswith(f'; reason: {words}')
    [notice] = notices(runtime)
    assert record['notice_published'] is True and post.Message.from_json(record['notice']).id == notice.id
    assert notice.body == refresh_attempts.notice(record) and f': {words}.' in notice.body
    assert notice.re is None, 'a report on no order: it closes nothing, the handoff included'
    for shown in (json.dumps(record), text, notice.body):
        assert PRIVATE not in shown and proof not in shown, 'no text of the refusal is kept or told'


@pytest.mark.parametrize('text,module', [
    *[(text, 'harness/claude.py') for text in refresh_attempts._READER_CAUSES],
    ('its counted handoff does not match the joined record and posting turn', 'handoff_refresh.py'),
    ('its handoff may be stale because the ship cannot prove it was posted in the last closed turn',
     'handoff_refresh.py'),
    ('its counted posting, record or permission changed since filing', 'handoff_refresh.py'),
    ('its grouped restart reading changed', 'handoff_refresh.py'),
    ('grouped restart unread and its explicit recovery is unproved', 'handoff_refresh.py'),
    ('its protected-work report predates the handoff', 'handoff_refresh.py'),
    ('its turn or a foreground tool has not proved its end', 'counted_reply.py'),
    ('its counted handoff turn has not ended', 'service.py'),
    ('its grouped restart reading changed at the stop', 'seat.py'),
    ("raise end_proof.Held(end_proof.words(self, 'fresh', why, look=False))", 'seat.py'),
    ('raise end_proof.Held(approval_words.at_stop(self, why))', 'seat.py'),
    ("approval_words.failure(error, 'preflight', seat) if approved else str(error)", 'handoff_refresh.py'),
    ("if proof.startswith('refused:'):\n            raise end_proof.Held(proof)", 'seat.py'),
    ('answer = f"refused: {error}"  # a refusal is an answer: its asker reads why', 'service.py'),
    (f"not_started(f'{compaction.PREFLIGHT_REFUSED} ({{detail}})', earlier=True)", 'handoff_refresh.py'),
])
def test_each_fixed_reason_matched_by_its_words_is_still_composed_word_for_word_where_it_is_made(text, module):
    """A reason matched by its words is kept in step with the code that composes it: a change there fails here."""
    from pathlib import Path
    source = (Path(inspect.getfile(refresh_attempts)).parent / module).read_text()
    assert repr(text)[1:-1] in source or text in source


@pytest.mark.parametrize('name', [SEAT, 'a seat with spaces', 'a: seat'])
@pytest.mark.parametrize('tail', [False, True])
def test_the_stop_last_check_is_read_for_its_cause_whatever_the_seat_is_named(monkeypatch, name, tail):
    """One form for one fact: the seat's name is bound once, outer and inner, so a name with spaces or a colon reads the
    same; a name that differs inside is not credited with the reason."""
    for why, label in ((counted_reply.NOT_ENABLED, 'not-enabled'), ('its grouped restart reading changed at the stop',
                                                                    'grouped-restart')):
        line = final_line(monkeypatch, why, name, tail=tail)
        assert line.startswith(f'refused: refused: {name}: not started fresh on request {ORDER}: ')
        assert refresh_attempts._final_form().fullmatch(line).group('seat', 'why') == (name, why)
        assert refresh_attempts.refusal_reason(line, 'refused') == ('act-check', label)
        other = final_line(monkeypatch, why, name, inner=f'{name} other', tail=tail)
        assert refresh_attempts._final_form().fullmatch(other) is None


@pytest.mark.parametrize('variant', ['bare', 'two wrappers', 'three wrappers', 'text before the wrapper',
                                     'text between the wrappers', 'text after the end', 'another wrapper word'])
def test_only_the_services_one_wrapper_around_the_acts_own_line_is_the_final_form(monkeypatch, variant):
    """Exactly one service wrapper, never a search or a repeated strip: every other shape is not this form, and reads
    as it did before the form existed (the act's bare line by _ACT; the rest by the outcome)."""
    why = counted_reply.NOT_ENABLED
    act = final_line(monkeypatch, why, wrappers=0)
    line = {'bare': act, 'two wrappers': served(act, 2), 'three wrappers': served(act, 3),
            'text before the wrapper': f'note: {served(act)}', 'text between the wrappers': f'refused: x {act}',
            'text after the end': served(act).replace('; nothing was ended', '; nothing was ended!'),
            'another wrapper word': f'failed: {act}'}[variant]
    assert refresh_attempts._final_form().fullmatch(line) is None
    _, outcome = refresh_attempts.classify(line, seat=SEAT, counted_request=ORDER, was_started=False)
    expected = (('act-check', refresh_attempts._cause(refresh_attempts._ACT.match(line).group(1))
                 or refresh_attempts._OUTCOME_CAUSE.get(outcome)) if variant == 'bare'
                else (refresh_attempts._BY_OUTCOME.get(outcome, refresh_attempts.OTHER), None))
    assert refresh_attempts.refusal_reason(line, outcome) == expected
    assert expected[1] != 'not-enabled', 'no shape but the one form is credited with the reason'


def test_an_approved_acts_refusal_at_the_stop_names_its_approval_cause(monkeypatch):
    """The approved act's fixed reason at the stop's last check is worded as every other act's there (one form, never
    a second for one fact): the final form takes it and names its approval label; the reason itself is the approved
    act's words, unchanged inside the stop's."""
    why = approval_words.words('publication')
    line = approved_final(monkeypatch, why)
    assert refresh_attempts._final_form().fullmatch(line).group('seat', 'why') == (SEAT, why.rstrip('.'))
    assert why in line, "the approved act's own words, whole"
    _, outcome = refresh_attempts.classify(line, seat=SEAT, counted_request=ORDER, was_started=False)
    assert refresh_attempts.refusal_reason(line, outcome) == ('act-check', 'approval-publication')


def test_the_stops_form_is_never_read_as_superseded_or_cancelled_by_the_words_of_its_reason(monkeypatch):
    """The approved 'options' reason names a cancellation: inside the stop's own form it is the act's refusal, read as
    such, not as a request another one cancelled; a request that was cancelled or superseded still reads so."""
    line = approved_final(monkeypatch, approval_words.words('options'))
    assert 'cancellation' in line
    _, outcome = refresh_attempts.classify(line, seat=SEAT, counted_request=ORDER, was_started=False)
    assert outcome == 'refused'
    assert refresh_attempts.refusal_reason(line, outcome) == ('act-check', 'approval-options')
    for decided, word in ((f'refused: {SEAT}: relaunch request x was cancelled; never applied', 'refused-cancelled'),
                          (f'{SEAT}: relaunch request x superseded by y; never applied by this request',
                           'refused-superseded')):
        assert refresh_attempts.classify(decided, seat=SEAT, counted_request=ORDER, was_started=False)[1] == word


@pytest.mark.parametrize('name', ['a seat with spaces', 'a: seat'])
def test_an_approved_acts_refusal_at_the_stop_reads_whatever_the_seat_is_named(monkeypatch, name):
    line = approved_final(monkeypatch, approval_words.words('turn'), name)
    assert refresh_attempts.refusal_reason(line, 'refused') == ('act-check', 'approval-turn')


def test_the_approved_filter_keeps_the_stop_form_only_for_its_own_seat_and_a_fixed_reason(monkeypatch):
    """approval_words.failure keeps the stop's words only around a fixed reason, and only for the seat it is given:
    another seat's, a reason of no fixed form, or no seat at all reads its default, as before; that default is not
    the final form, so it reads by the outcome, as it did."""
    seat = SimpleNamespace(name=SEAT)
    why = approval_words.words('publication')
    stop = approval_words.at_stop(seat, why)
    assert approval_words.failure(end_proof.Held(stop), 'preflight', seat) == stop
    for error, given in ((end_proof.Held(stop), None),
                         (end_proof.Held(stop), SimpleNamespace(name='other')),
                         (end_proof.Held(approval_words.at_stop(seat, 'its grouped restart reading changed at the '
                                                                'stop')), seat),
                         (end_proof.Held(approval_words.at_stop(seat, PRIVATE)), seat)):
        assert approval_words.failure(error, 'preflight', given) == approval_words.words('preflight')
    problem = ShipError(PRIVATE)
    problem.__cause__ = end_proof.Held(stop)  # a later preflight wrapping it keeps it, as it keeps a bare reason
    assert approval_words.failure(problem, 'preflight', seat) == stop
    line = approved_final(monkeypatch, why, seat='other')
    assert approval_words.words('preflight') in line and refresh_attempts._final_form().fullmatch(line) is None
    _, outcome = refresh_attempts.classify(line, seat=SEAT, counted_request=ORDER, was_started=False)
    assert refresh_attempts.refusal_reason(line, outcome) == (
        refresh_attempts._BY_OUTCOME.get(outcome, refresh_attempts.OTHER), None)


def test_the_desks_shape_a_client_that_stopped_waiting_then_a_refusal_unspent(runtime, own):
    name, path = filed(runtime, own)  # the client stopped waiting here: it wrote nothing
    assert notices(runtime) == []
    settle_as_service(runtime, path, bound(('filing', counted_reply.UNFILED)))
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert (entry['phase'], entry['outcome'], entry['unspent']) == ('refused', 'refused', True)
    assert refresh_attempts.render(runtime, SEAT, name).endswith(
        ': refused, unspent; reason: it did not come to rest within the bound of its own request: the exact self '
        'handoff had not been filed')
    [notice] = notices(runtime)
    assert notice.body.startswith(f'{SEAT}: your own fresh start request was refused before anything was ended '
                                  f'(attempt {name}, ')
    assert ' It is unspent. ' in notice.body and notice.body.endswith(f'qd fresh {SEAT} --outcome {name} reads it.')


def test_a_repeated_answer_tells_nothing_more_and_a_new_attempt_is_told_once(runtime, own):
    name, path = filed(runtime, own)
    refresh_attempts.settle(runtime, path, service.QUEUE_REFUSAL)
    refresh_attempts.settle(runtime, path, service.QUEUE_REFUSAL)  # the same request answered again, its claim held
    settle_as_service(runtime, path, service.QUEUE_REFUSAL)  # and its answer, which retires it
    assert refresh_attempts.unposted(runtime, SEAT) == ([], True)
    assert len(notices(runtime)) == 1
    again, second = filed(runtime, own)  # unspent: the seat may ask again, as before
    assert again != name
    settle_as_service(runtime, second, 'refused: the self release request cannot be proved')
    reasons = {entry['attempt']: entry['reason'] for entry in refresh_attempts.lookup(runtime, SEAT)}
    assert reasons == {name: 'queue-unreadable', again: 'release-unproved'}
    assert len(notices(runtime)) == 2, 'one notice for each attempt'


def test_a_start_that_goes_through_sends_no_refusal_and_keeps_no_reason(runtime, own):
    name, path = filed(runtime, own)
    refresh_attempts.started(runtime, path)
    settle_as_service(runtime, path, handoff_refresh.started_line(SEAT, ORDER) + '\nproof lines')
    record = refresh_attempts.read(refresh_attempts.path(runtime, SEAT, name))
    assert record['phase'] == 'done' and not record.keys() & {'reason', 'cause', 'notice', 'notice_published'}
    assert 'reason' not in refresh_attempts.render(runtime, SEAT, name) and notices(runtime) == []


def test_another_callers_refused_request_keeps_its_reason_but_tells_the_seat_nothing(runtime):
    name, path = filed(runtime, dict(caller=None), release=False)
    settle_as_service(runtime, path, held(counted_reply.MISMATCH))
    record = refresh_attempts.read(refresh_attempts.path(runtime, SEAT, name))
    assert record['reason'] == 'held' and 'notice' not in record and notices(runtime) == []


# -- the notice is saved with the outcome, shown while owed, and posted under its saved id --------------------------

def refusing(monkeypatch, name='new'):
    """Make Store.NAME fail until the returned call restores it."""
    original = getattr(post.Store, name)

    def refuse(self, *args, **kwargs):
        raise OSError(f'synthetic {name} failure')
    monkeypatch.setattr(post.Store, name, refuse)
    return lambda: monkeypatch.setattr(post.Store, name, original)


def record_of(runtime, name):
    return refresh_attempts.read(refresh_attempts.path(runtime, SEAT, name))


def service_stub(runtime):
    logged = []
    svc = SimpleNamespace(runtime=runtime, ship=SimpleNamespace(seats={SEAT: None}),
                          log=lambda event, **fields: logged.append((event, fields)))
    return svc, logged


def test_a_failed_post_is_saved_shown_and_posted_by_the_next_look_once(runtime, own, monkeypatch):
    name, path = filed(runtime, own)
    restore = refusing(monkeypatch)
    assert refresh_attempts.settle(runtime, path, service.QUEUE_REFUSAL) == (SEAT, name), 'owed, for the service'
    record = record_of(runtime, name)
    assert (record['reason'], record['unspent'], record['notice_published']) == ('queue-unreadable', True, False)
    assert refresh_attempts.render(runtime, SEAT, name).endswith('; its notice to the seat is not yet posted')
    with pytest.raises(OSError):
        refresh_attempts.deliver_owed(runtime, SEAT, name)
    restore()
    assert refresh_attempts.deliver_owed(runtime, SEAT, name) is True
    [notice] = notices(runtime)
    saved = record['notice']
    assert notice.id == post.Message.from_json(saved).id, 'the saved report, under its saved id'
    assert (post.Store(runtime).dir / f'{notice.id}.json').read_text() == saved, 'its exact saved bytes'
    assert record_of(runtime, name)['notice_published'] is True
    assert 'not yet posted' not in refresh_attempts.render(runtime, SEAT, name)
    assert refresh_attempts.settle(runtime, path, service.QUEUE_REFUSAL) is None
    assert refresh_attempts.unposted(runtime, SEAT) == ([], True) and len(notices(runtime)) == 1


def test_a_later_answer_of_the_same_request_posts_an_owed_notice_and_keeps_its_outcome(runtime, own, monkeypatch):
    name, path = filed(runtime, own)
    restore = refusing(monkeypatch)
    refresh_attempts.settle(runtime, path, service.QUEUE_REFUSAL)
    restore()
    assert refresh_attempts.settle(runtime, path, 'refused: the self release request cannot be proved') is None
    record = record_of(runtime, name)
    assert record['reason'] == 'queue-unreadable', 'the outcome is never rewritten'
    assert record['notice_published'] is True and len(notices(runtime)) == 1


def test_a_failed_preparation_keeps_the_outcome_and_prepares_the_notice_later_once(runtime, own, monkeypatch):
    name, path = filed(runtime, own)
    restore = refusing(monkeypatch, 'prepare')
    settle_as_service(runtime, path, bound(('filing', counted_reply.UNFILED)))
    assert path.with_suffix('.done').exists(), 'answered as before'
    record = record_of(runtime, name)
    assert (record['phase'], record['reason'], record['cause'], record['unspent']) == (
        'refused', 'not-at-rest', 'self-handoff-unfiled', True)
    assert (record['notice'], record['notice_published']) == (None, False)
    assert refresh_attempts.render(runtime, SEAT, name).endswith('; its notice to the seat is not yet posted')
    with pytest.raises(ShipError, match='cannot be prepared yet'):
        refresh_attempts.deliver_owed(runtime, SEAT, name)
    restore()
    refresh_attempts.deliver_owed(runtime, SEAT, name)
    record = record_of(runtime, name)
    [notice] = notices(runtime)
    assert record['notice_published'] is True and post.Message.from_json(record['notice']).id == notice.id
    refresh_attempts.deliver_owed(runtime, SEAT, name)
    assert len(notices(runtime)) == 1


def test_a_post_made_before_its_mark_was_saved_is_only_marked_never_posted_twice(runtime, own, monkeypatch):
    name, path = filed(runtime, own)
    original = refresh_attempts._write

    def cut(runtime_, record):
        if record.get('notice_published') is True:
            raise OSError('synthetic cut after the post, before its mark')
        original(runtime_, record)
    monkeypatch.setattr(refresh_attempts, '_write', cut)
    settle_as_service(runtime, path, service.QUEUE_REFUSAL)
    monkeypatch.setattr(refresh_attempts, '_write', original)
    assert len(notices(runtime)) == 1 and record_of(runtime, name)['notice_published'] is False
    refresh_attempts.deliver_owed(runtime, SEAT, name)
    assert len(notices(runtime)) == 1, 'the store holds it under its id, in its saved bytes: marked, never posted again'
    assert record_of(runtime, name)['notice_published'] is True


def malformed(record, case):
    saved = record['notice']
    data = json.loads(saved)
    if case == 'not-json':
        return '{not json'
    if case == 'list':
        return '[]'
    if case == 'missing-body':
        return json.dumps({k: v for k, v in data.items() if k != 'body'}, indent=2) + '\n'
    if case == 'extra-field':
        return json.dumps(dict(data, extra=1), indent=2) + '\n'
    if case == 'null-at':
        return json.dumps(dict(data, at=None), indent=2, ensure_ascii=False) + '\n'
    if case == 'not-canonical':
        return json.dumps(data, ensure_ascii=False)
    changes = {'other-words': dict(body=data['body'].replace('refused', 'accepted')),
               'other-seat': dict(to='captain'), 'an-order': dict(kind='order'), 'a-reply': dict(re='ord-x'),
               'a-subject': dict(subject='synthetic'), 'other-id': dict(id='not-an-id'),
               'naive-time': dict(at='2030-01-01T00:00:00')}[case]
    return json.dumps(dict(data, **changes), indent=2, ensure_ascii=False) + '\n'


MALFORMED = ['not-json', 'list', 'missing-body', 'extra-field', 'null-at', 'not-canonical', 'other-words',
             'other-seat', 'an-order', 'a-reply', 'a-subject', 'other-id', 'naive-time']


@pytest.mark.parametrize('case', MALFORMED)
def test_a_saved_notice_out_of_form_is_never_posted_and_holds_no_other_notice(runtime, own, monkeypatch, case):
    first, first_path = filed(runtime, own)
    restore = refusing(monkeypatch)
    settle_as_service(runtime, first_path, service.QUEUE_REFUSAL)
    second, second_path = filed(runtime, own)
    settle_as_service(runtime, second_path, 'refused: the self release request cannot be proved')
    restore()
    file = refresh_attempts.path(runtime, SEAT, first)
    record = refresh_attempts.read(file)
    file.write_text(json.dumps(dict(record, notice=malformed(record, case)), sort_keys=True) + '\n')
    with pytest.raises(ShipError, match='out of form'):
        refresh_attempts.deliver_owed(runtime, SEAT, first)
    svc, logged = service_stub(runtime)
    service.Service.refusal_notices(svc)
    assert [fields['attempt'] for _, fields in logged] == [first]
    assert [post.Message.from_json(record_of(runtime, second)['notice']).id] == [m.id for m in notices(runtime)], (
        'the good notice is posted; the malformed one posts nothing')
    assert svc.refusal_pending == {(SEAT, first)}


def test_another_post_under_the_saved_id_is_never_overwritten(runtime, own, monkeypatch):
    name, path = filed(runtime, own)
    restore = refusing(monkeypatch)
    settle_as_service(runtime, path, service.QUEUE_REFUSAL)
    restore()
    message = post.Message.from_json(record_of(runtime, name)['notice'])
    target = post.Store(runtime).dir / f'{message.id}.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(message.to_json().replace('refused', 'something else'))
    with pytest.raises(ShipError, match='another post holds'):
        refresh_attempts.deliver_owed(runtime, SEAT, name)
    assert record_of(runtime, name)['notice_published'] is False


def test_the_service_recovers_at_its_first_pass_then_reads_only_what_its_settlement_left_owed(runtime, own,
                                                                                           monkeypatch):
    name, path = filed(runtime, own)
    restore = refusing(monkeypatch)
    settle_as_service(runtime, path, service.QUEUE_REFUSAL)  # an earlier service left it owed
    svc, logged = service_stub(runtime)
    service.Service.refusal_notices(svc)  # its first pass: the one recovery look
    assert svc.refusal_pending == {(SEAT, name)} and logged[0][1]['attempt'] == name
    restore()
    looked = []
    monkeypatch.setattr(refresh_attempts, 'unposted', lambda *a: looked.append(a) or ([], True))
    service.Service.refusal_notices(svc)
    assert looked == [], 'no folder is listed after the first pass'
    assert svc.refusal_pending == set() and len(notices(runtime)) == 1
    again, second = filed(runtime, own)
    restore = refusing(monkeypatch)
    assert service.Service.settle_attempt(svc, second, 'refused: the self release request cannot be proved') is False
    assert svc.refusal_pending == {(SEAT, again)}, "the service's own settlement left it owed"
    restore()
    service.Service.refusal_notices(svc)
    assert svc.refusal_pending == set() and len(notices(runtime)) == 2 and looked == []


def test_a_failed_first_listing_is_listed_again_and_then_recovered(runtime, own, monkeypatch):
    name, path = filed(runtime, own)
    restore = refusing(monkeypatch)
    settle_as_service(runtime, path, service.QUEUE_REFUSAL)  # an earlier service left it owed
    restore()
    svc, logged = service_stub(runtime)
    real = service.os.listdir
    failing = {'left': 1}

    def listdir(where):
        if failing['left'] and str(where).endswith('refresh-attempts'):
            failing['left'] -= 1
            raise PermissionError('synthetic transient listing failure')
        return real(where)
    monkeypatch.setattr(service.os, 'listdir', listdir)
    service.Service.refusal_notices(svc)
    assert logged == [('error', dict(step='refresh-attempt-notice', error='PermissionError'))]
    assert getattr(svc, 'refusal_unlooked', None) is None and notices(runtime) == [], 'nothing marked recovered'
    service.Service.refusal_notices(svc)
    assert svc.refusal_unlooked == set() and svc.refusal_pending == set() and len(notices(runtime)) == 1


def test_an_unreadable_sibling_holds_no_owed_notice_and_only_its_seat_is_looked_at_again(runtime, own, monkeypatch):
    name, path = filed(runtime, own)
    restore = refusing(monkeypatch)
    settle_as_service(runtime, path, service.QUEUE_REFUSAL)
    restore()
    sibling = refresh_attempts.folder(runtime, SEAT) / 'broken-relaunch.json'
    sibling.write_text('{not a record')
    other = 'other-seat'
    refresh_attempts.folder(runtime, other).mkdir(parents=True)
    svc, logged = service_stub(runtime)
    svc.ship.seats[other] = None
    looked = []
    real = refresh_attempts.unposted
    monkeypatch.setattr(refresh_attempts, 'unposted',
                        lambda runtime_, seat: looked.append(seat) or real(runtime_, seat))
    service.Service.refusal_notices(svc)
    assert len(notices(runtime)) == 1, 'the valid owed notice is posted beside the unreadable sibling'
    assert sorted(looked) == [other, SEAT] and svc.refusal_unlooked == {SEAT}
    assert ('error', dict(step='refresh-attempt-notice', seat=SEAT, error='unreadable-record')) in logged
    looked.clear()
    service.Service.refusal_notices(svc)
    assert looked == [SEAT], 'only the incomplete seat is looked at again'
    sibling.unlink()
    service.Service.refusal_notices(svc)
    assert svc.refusal_unlooked == set() and len(notices(runtime)) == 1
    looked.clear()
    service.Service.refusal_notices(svc)
    assert looked == [], 'every seat read in full: the idle pass reads nothing'


def test_a_record_read_back_for_delivery_must_still_name_its_seat(runtime, own, monkeypatch):
    name, path = filed(runtime, own)
    restore = refusing(monkeypatch)
    settle_as_service(runtime, path, service.QUEUE_REFUSAL)
    restore()
    file = refresh_attempts.path(runtime, SEAT, name)
    moved = dict(refresh_attempts.read(file), seat='captain')
    file.write_text(json.dumps(moved, sort_keys=True) + '\n')
    with pytest.raises(ShipError, match='names another seat'):
        refresh_attempts.deliver_owed(runtime, SEAT, name)
    assert refresh_attempts.unposted(runtime, SEAT) == ([], False) and notices(runtime) == []


def test_a_record_owing_its_notice_is_kept_past_the_bound_until_it_is_posted(runtime, own, monkeypatch):
    owed, owed_path = filed(runtime, own)
    restore = refusing(monkeypatch)
    settle_as_service(runtime, owed_path, service.QUEUE_REFUSAL)
    restore()
    for index in range(refresh_attempts.BOUND):
        record = dict(refresh_attempts.binding(dict(attempt=f'old-relaunch-{index}', **act(), created_at='x'), SEAT,
                                               {}), version=1, phase='refused', outcome='refused', unspent=True,
                      updated_at=f'0000-{index:04d}')  # every one older than the owed record
        refresh_attempts._write(runtime, record)
    refresh_attempts.prune(runtime, SEAT)
    kept = {entry['attempt'] for entry in refresh_attempts.records(runtime, SEAT)}
    assert owed in kept and len(kept) == refresh_attempts.BOUND + 1 - 1, 'the oldest prunable went, the owed stayed'
    refresh_attempts.deliver_owed(runtime, SEAT, owed)
    refresh_attempts.prune(runtime, SEAT)
    assert len(refresh_attempts.records(runtime, SEAT)) == refresh_attempts.BOUND, 'posted, it is prunable again'


def test_the_longest_notice_fits_the_record_bound_and_one_that_cannot_stays_owed_unprepared(runtime):
    longest = 'a' * 127
    record = dict(refresh_attempts.binding(dict(attempt=longest, **act(caller='c' * 127,
                                                                    counted_record=['/' + 'r' * 300, 1, 2]),
                                                created_at=post.now().isoformat()), SEAT, {}),
                  version=1, phase='refused', outcome='refused-launch-changed', unspent=True,
                  updated_at=post.now().isoformat(), reason='held', cause='approval-threshold-not-reserved',
                  notice=None, notice_published=False)
    record['own'] = True
    prepared = refresh_attempts._prepared(runtime, record)
    assert prepared is not None and refresh_attempts._notice_message(prepared).body == refresh_attempts.notice(record)
    refresh_attempts._write(runtime, prepared)
    text = refresh_attempts.path(runtime, SEAT, longest).read_bytes()
    assert len(text) <= refresh_attempts.RECORD_BYTES
    crowded = dict(record, joined_record=['/' + 'r' * 2600, 1, 2])
    assert refresh_attempts._prepared(runtime, crowded) is None, 'it would not fit: it stays owed, unprepared'
    refresh_attempts._write(runtime, crowded)
    with pytest.raises(ShipError, match='cannot be prepared yet'):
        refresh_attempts.deliver_owed(runtime, SEAT, longest)


# -- old records, and fields out of form ----------------------------------------------------------------------------

def old(**extra):
    return dict(refresh_attempts.binding(dict(attempt='old-relaunch-1', **act(), created_at='x'), SEAT, {}),
                version=1, phase='refused', outcome='refused', unspent=True, updated_at='x', **extra)


def test_a_record_written_before_reasons_still_reads_and_shows_none(runtime):
    refresh_attempts._write(runtime, old())
    [entry] = refresh_attempts.lookup(runtime, SEAT)
    assert 'reason' not in entry and refresh_attempts.unposted(runtime, SEAT) == ([], True)
    assert refresh_attempts.render(runtime, SEAT, 'old-relaunch-1').endswith(': refused, unspent')


@pytest.mark.parametrize('extra', [
    dict(reason='made-up'), dict(cause='turn-open'), dict(reason='held', cause='made-up'),
    dict(reason='held', cause=None), dict(reason='held', notice='{}'),
    dict(reason='held', notice='{}', notice_published='no'), dict(notice='{}', notice_published=False),
], ids=['unknown-reason', 'cause-alone', 'unknown-cause', 'null-cause', 'notice-alone', 'notice-flag-type',
        'notice-without-reason'])
def test_fields_out_of_form_are_unreadable(extra):
    assert not refresh_attempts._valid(old(**extra))
    assert not refresh_attempts._valid(old(own=False, reason='held', notice='{}', notice_published=False)), (
        'a notice only on the seat own request')
    done = dict(old(), phase='done', outcome='done', reason='held')
    assert not refresh_attempts._valid(done), 'a reason only on a refused record'
