"""A refresh request that is not applied says what happened on its order, whichever request acted on it.

The case: two requests for one order. The ship's own requested start took it first and started the seat fresh, and
the systems seat's own qd refresh, filed earlier, was reached only after the 90 s window, and answered as a bare refusal ('never applied later; nothing was ended'). Here the act reads the order's one
use record and the refresh requests for it still queued (handoff_refresh.order_outcome) before such a refusal, and
inside the window beside an 'order already used' refusal, and says the order's outcome beside its own. The genuine
refusal stays exactly as it was where nothing else is on record or queued. The read-only lookup resolves the order
both ways, proves the handoff, rereads across a change, keeps to its bounds and reads a late answer bound to its own
request. Synthetic names, a synthetic clock and a small deterministic store, through the quick lane's own world
(tests/unit/test_refresh_quick_lane) and the act itself; nothing here starts a seat.
"""

from datetime import timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import handoff_refresh, post, request_answers, request_queue
from quarterdeck.ship import ShipError

from .test_refresh_quick_lane import BASE, SEAT, TAKEN, file_request, outcome, world  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

ORDER = 'ord-20320405-0607-synthetic-systems-a1b2cx'
SHORT = post.short_of(ORDER)
HANDOFF = 'ord-20320405-0608-synthetic-seat-d4e5fx'
OWN = '060700-refresh-41'
OTHER = '060701-refresh-42'
TAKEN_LINE = f'{SEAT} was started fresh on request {ORDER} by another request.'
LOOKUP = f'qd refresh {SEAT} {ORDER} --outcome'
NOT_APPLIED = 'This submission was not applied.'
SCOPED = handoff_refresh.SUBMISSION_REFUSED  # "This submission's own refusal by the service: "
ABSOLUTE = ('never applied later', 'nothing was ended', 'not started fresh')


def no_absolute(text):
    """Nothing in the whole of TEXT speaks for the order in absolute words: never applied later, nothing ended, or not
    started (fresh), anywhere in it."""
    found = [word for word in ABSOLUTE if word in text]
    assert not found, (found, text)


def refused(order=ORDER, why='the service did not take up this refresh within 180 s'):
    """The act's own refusal of an expired or passed-over request: it names its order."""
    return f'refused: {SEAT}: not started fresh on request {order}: {why}; it is never applied later; nothing was ended'


LATE = refused()
# Synthetic relative timing: a submission reached past its 180 s window, and within its asker's 215 s wait.
LATE_BY = 200.0
assert handoff_refresh.WAIT_SECONDS < LATE_BY < handoff_refresh.ASKER_SECONDS
SCOPED_LATE = f'{SCOPED}the service did not take up this refresh within 180 s.'  # the same refusal, this submission's
EARLIER = refused(why='an earlier request for it stood before this refresh, so the service did not take it')
PASSED = refused(why='the service passed this refresh over at a pause between duties')


class Store:
    """The store's own lookup rule, on fixed messages: an id or its short form, ambiguity refused, never guessed."""

    def __init__(self, *messages):
        self.refs = {}
        for message in messages:
            for name in {message.id, message.short}:
                self.refs.setdefault(name, []).append(message)

    def get(self, ref):
        found = self.refs.get(ref, ())
        if not found:
            raise ShipError(f'no message {ref!r}')
        if len(found) > 1:
            raise ShipError(f'{ref!r} names {len(found)} messages; use the full id')
        return found[0]


def message(id, kind, sender, to, re=None):
    return SimpleNamespace(id=id, short=post.short_of(id), kind=kind, sender=sender, to=to, re=re)


REQUEST = message(ORDER, 'order', 'synthetic-systems', SEAT)
OWN_HANDOFF = message(HANDOFF, 'order', SEAT, SEAT, re=ORDER)


@pytest.fixture
def lane(world):
    svc, clock = world
    svc.store = Store(REQUEST, OWN_HANDOFF)
    return svc, clock


def use(svc, phase, *, seat=SEAT, at=BASE, state='', order=ORDER, handoff=HANDOFF, **extra):
    """The order's one use record, as the act that took it saves it (handoff_refresh._save: named by ORDER, the id
    that act was given, full or short)."""
    handoff_refresh._save(svc.runtime, dict(version=1, seat=seat, order=order, handoff=handoff, phase=phase,
                                            at=at.isoformat(), launch=None, why='requested', actor=post.SHIP,
                                            issuer='synthetic-systems', report='rep-synthetic', notices=[],
                                            state=state, **extra))
    return handoff_refresh.folder(svc.runtime) / f'{order}.json'


def queued(svc, name=OTHER, order=ORDER, seat=SEAT):
    return request_queue.enqueue(svc.runtime, 'refresh', dict(seat=seat, order=order, why='compactions'), name=name)


def expired_act(svc, clock, *, age=LATE_BY, ahead=None):
    """The act on this request (named OWN in the queue), reached AGE seconds after its filing; AHEAD, where given, is
    what a pause that passed it over recorded for it."""
    svc.request_metadata = {'created_at': (BASE + timedelta(seconds=clock.now - age)).isoformat()}
    svc.request_path = svc.runtime / 'requests' / f'{OWN}.json'
    if ahead is not None:
        svc.refresh_passed_over = {f'{OWN}.json': ahead}
    return handoff_refresh.act(svc, dict(seat=SEAT, order=ORDER, why='compactions'))


def lookup(svc, given=ORDER, **kwargs):
    return handoff_refresh.order_outcome(svc.runtime, SEAT, given, store=svc.store, **kwargs)


# --- the recorded case and the window -------------------------------------------------------------------------------

def test_the_recorded_two_requests_one_start_and_no_false_refusal(lane):
    """The other request took the order and started it; this one, filed earlier, is reached LATE_BY after its filing by
    the full request step, past its window. Its answer is the order's start, proved by its record, and this
    submission's own refusal; no act is reached for it, and the use record is left byte for byte."""
    svc, clock = lane
    record = use(svc, 'done')
    before = record.read_bytes()
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    clock.now += LATE_BY  # the other request's act held the service past this submission's window
    svc.requests()
    said = outcome(path)
    first, outcome_line, refusal = said.split('\n')
    assert first == TAKEN_LINE and outcome_line.startswith(NOT_APPLIED)
    assert HANDOFF in outcome_line and "by the ship on synthetic-systems's request" in outcome_line
    assert refusal == SCOPED_LATE, "this submission's own refusal reason, scoped to it"
    no_absolute(said)  # the whole answer: the order started
    assert TAKEN not in said
    assert handoff_refresh.kept_refusal(SEAT, said) == (f'refused: {SEAT}: the service did not take up this refresh '
                                                        'within 180 s'), 'its accounting reads the refusal back'
    from quarterdeck import refused_fresh
    assert refused_fresh.classify(None, handoff_refresh.kept_refusal(SEAT, said)) == refused_fresh.classify(None, LATE)
    assert [kind for kind, _ in svc.answered] == ['refresh'], 'one answer, and no act reached for it'
    assert record.read_bytes() == before and [u['phase'] for u in handoff_refresh.records(svc.runtime)] == ['done']


@pytest.mark.parametrize('age, recorded, expected', [
    (90.5, False, TAKEN),          # just past the old 90 s window: taken now, the act is reached
    (130.0, False, TAKEN),         # two passes at the service's measured pace (65 s each): taken
    (180.0, False, TAKEN),         # at the window's own edge: taken, the act is reached
    (180.0, True, TAKEN),          # taken: the act's own checks decide a used order (below, beside its refusal)
    (180.5, False, LATE),          # just past it, nothing else on record: the genuine refusal, never applied late
    (180.5, True, TAKEN_LINE),     # just past it, another request started it: said so
])
def test_take_up_at_and_just_past_the_window(lane, age, recorded, expected):
    svc, clock = lane
    if recorded:
        use(svc, 'done')
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    clock.now += age
    svc.requests()
    assert outcome(path).split('\n', 1)[0] == expected


# --- a refusal inside the window: 'order already used' --------------------------------------------------------------

ALREADY = f'refused: {SEAT}: not started fresh on request {ORDER}: order already used; nothing was ended'


@pytest.mark.parametrize('case, expected', [
    ('another started it before this act', 'taken'),
    ('another failed before this act', 'failed'),
    ('this act saved its own use and refused', 'kept'),
    ('a use begun after this act began', 'kept'),
    ('no use at all', 'kept'),
    ('another refused before this act', 'kept'),
    ('another request still queued', 'unknown'),
    ('another start under way', 'unknown'),
    ('another start unsettled', 'unknown'),
    ('its record unreadable', 'unknown'),
])
def test_a_refusal_inside_the_window_is_kept_whole_beside_the_order_s_outcome(lane, monkeypatch, case, expected):
    svc, clock = lane
    if case == 'another started it before this act':
        use(svc, 'done', at=BASE - timedelta(seconds=40))
    elif case == 'another failed before this act':
        use(svc, 'failed', at=BASE - timedelta(seconds=40))
    elif case == 'another refused before this act':
        use(svc, 'refused', at=BASE - timedelta(seconds=40), state='synthetic', unspent=True)
    elif case == 'another request still queued':
        queued(svc)
    elif case == 'another start under way':
        use(svc, 'starting', at=BASE - timedelta(seconds=40))
    elif case == 'another start unsettled':
        use(svc, 'starting', at=BASE - handoff_refresh.UNSETTLED_AFTER - timedelta(seconds=1))
    elif case == 'its record unreadable':
        handoff_refresh.folder(svc.runtime).mkdir(parents=True, exist_ok=True)
        (handoff_refresh.folder(svc.runtime) / f'{ORDER}.json').write_text('not a use record\n')

    def claimed(service, seat, store, desk, name, order_id, why, **asked):
        if case == 'this act saved its own use and refused':
            use(svc, 'refused', at=post.now(), state='synthetic')
        elif case == 'a use begun after this act began':
            use(svc, 'done', at=post.now() + timedelta(seconds=1))
        return ALREADY

    calls = []
    monkeypatch.setattr(handoff_refresh, '_claimed', claimed)
    monkeypatch.setattr(handoff_refresh, '_release_refused', lambda *a: calls.append('release'))
    seat = SimpleNamespace(ship=SimpleNamespace(seats={'desk': SimpleNamespace(role='desk', name='desk')}),
                           _lifecycle=lambda **_: __import__('contextlib').nullcontext())
    monkeypatch.setattr(svc, 'seat', lambda name: seat)
    svc.request_metadata = {'created_at': BASE.isoformat()}
    svc.request_path = svc.runtime / 'requests' / f'{OWN}.json'
    said = handoff_refresh.act(svc, dict(seat=SEAT, order=ORDER, why='compactions'))
    assert calls == ['release'], 'the refused act releases as before, whatever the answer says'
    if expected == 'kept':
        assert said == ALREADY
        return
    lines = said.split('\n')
    assert lines[-1] == f'{SCOPED}order already used.', 'the refusal reason, scoped to this submission'
    no_absolute(said)
    assert handoff_refresh.kept_refusal(SEAT, said) == f'refused: {SEAT}: order already used'
    from quarterdeck import refused_fresh
    assert refused_fresh.classify(None, handoff_refresh.kept_refusal(SEAT, said)) == refused_fresh.classify(None, ALREADY)
    if expected == 'taken':
        assert lines[0] == TAKEN_LINE and lines[1].startswith(NOT_APPLIED)
    else:
        assert lines[0].startswith(f'{expected}: {SEAT}: this submission was not applied; ')
        assert f'{LOOKUP} --request {OWN}' in lines[0], 'never an absolute refusal while another act may still land'


# --- an expired request beside each state of its order --------------------------------------------------------------

@pytest.mark.parametrize('case, prefix, words', [
    ('done', TAKEN_LINE, NOT_APPLIED),
    ('done, under the short id', TAKEN_LINE, HANDOFF),
    ('failed', f'failed: {SEAT}: this submission was not applied', 'failed and is not tried again by itself'),
    ('starting', f'unknown: {SEAT}: this submission was not applied', 'is under way'),
    ('starting, old', f'unknown: {SEAT}: this submission was not applied', 'is not settled'),
    ('refused, alone', LATE, None),
    ('refused, stale, alone', LATE, None),
    ('refused, another queued', f'unknown: {SEAT}: this submission was not applied', f'waiting: {OTHER}'),
    ('unreadable', f'unknown: {SEAT}: this submission was not applied', 'cannot be read'),
    ('another seat', f'unknown: {SEAT}: this submission was not applied', 'names another seat, request or handoff'),
    ('a handoff not its own', f'unknown: {SEAT}: this submission was not applied',
     'names another seat, request or handoff'),
    ('two records that differ', f'unknown: {SEAT}: this submission was not applied', 'two records'),
    ('none, another queued', f'unknown: {SEAT}: this submission was not applied', 'no fresh start on request'),
    ('none, another queued under the short id', f'unknown: {SEAT}: this submission was not applied',
     f'waiting: {OTHER}'),
    ('none, another taken', f'unknown: {SEAT}: this submission was not applied', f'taken: {OTHER}'),
    ('none, a queue entry beyond its bound', f'unknown: {SEAT}: this submission was not applied', 'cannot be settled'),
    ("none, an entry named as no writer names a refresh", LATE, None),
    ('none, another act of the ship named by its hash', f'unknown: {SEAT}: this submission was not applied',
     'waiting: 060703-refresh-a1b2c3'),
    ('none, an entry no service could dispatch', LATE, None),
    ('none', LATE, None),
    ('none, another seat queued', LATE, None),
    ('none, another order queued', LATE, None),
])
def test_an_expired_request_says_its_order_s_outcome(lane, case, prefix, words):
    svc, clock = lane
    folder = handoff_refresh.folder(svc.runtime)
    requests = svc.runtime / 'requests'
    requests.mkdir(parents=True, exist_ok=True)
    if case == 'done':
        use(svc, 'done')
    elif case == 'done, under the short id':
        use(svc, 'done', order=SHORT)
    elif case == 'failed':
        use(svc, 'failed')
    elif case == 'starting':
        use(svc, 'starting', at=BASE - timedelta(seconds=30))
    elif case == 'starting, old':
        use(svc, 'starting', at=BASE - handoff_refresh.UNSETTLED_AFTER - timedelta(seconds=1))
    elif case.startswith('refused'):
        use(svc, 'refused', state='its handoff is stale' if 'stale' in case else 'synthetic refusal', unspent=True)
    elif case == 'unreadable':
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{ORDER}.json').write_text('not a use record\n')
    elif case == 'another seat':
        use(svc, 'done', seat='synthetic-other-seat')
    elif case == 'a handoff not its own':
        use(svc, 'done', handoff='ord-20320405-0609-synthetic-other-0a0b0x')
    elif case == 'two records that differ':
        use(svc, 'done')
        use(svc, 'failed', order=SHORT)
    if case in ('refused, another queued', 'none, another queued'):
        queued(svc)
    elif case == 'none, another queued under the short id':
        queued(svc, order=SHORT)
    elif case == 'none, another taken':
        path = queued(svc)
        request_queue.claim(path, path.read_text(), {})  # the service's own claim marker: taken, no answer yet
    elif case == 'none, a queue entry beyond its bound':
        (requests / '060702-refresh-43.json').write_text(' ' * (handoff_refresh.REQUEST_BYTES + 1))
    elif case == 'none, an entry named as no writer names a refresh':
        queued(svc, name='synthetic-oddly-named')
    elif case == 'none, another act of the ship named by its hash':
        queued(svc, name='060703-refresh-a1b2c3')  # auto_refresh._act_name's form
    elif case == 'none, an entry no service could dispatch':
        (requests / '060702-refresh-43.json').write_text('not a request\n')
    elif case == 'none, another seat queued':
        queued(svc, seat='synthetic-other-seat')
    elif case == 'none, another order queued':
        queued(svc, order='ord-20320405-0610-synthetic-systems-0d0e0x')
    said = expired_act(svc, clock)
    assert said.startswith(prefix), said
    if words is None:
        assert said == LATE, 'the genuine refusal: nothing else is on record or queued'
    else:
        assert words in said, said
    if words is not None:
        first, *_, last = said.split('\n')
        assert last == SCOPED_LATE, "this submission's own refusal reason, scoped to it"
        no_absolute(said)  # the whole answer, while the order started, failed or another act may still land
        if prefix.startswith(('unknown:', 'failed:')):
            assert f'{LOOKUP} --request {OWN}' in first
    assert 'synthetic-oddly-named' not in said, 'a queue name outside its form is never shown'


@pytest.mark.parametrize('ahead, cause', [
    ('earlier', f'{SCOPED}an earlier request for it stood before this refresh, so the service did not take it.'),
    ('unknown', f'{SCOPED}the service passed this refresh over at a pause between duties.')])
def test_a_passed_over_request_says_another_request_s_start(lane, ahead, cause):
    svc, clock = lane
    use(svc, 'done')
    said = expired_act(svc, clock, age=1.0, ahead=ahead)
    first, outcome_line, refusal = said.split('\n')
    assert first == TAKEN_LINE and outcome_line.startswith(NOT_APPLIED) and refusal == cause
    no_absolute(said)


# --- the lookup -----------------------------------------------------------------------------------------------------

def test_unknown_then_the_lookup_after_completion_files_nothing(lane):
    svc, clock = lane
    record = use(svc, 'starting', at=BASE - timedelta(seconds=20))
    said = expired_act(svc, clock)
    assert said.startswith(f'unknown: {SEAT}: ') and LOOKUP in said
    before = sorted(path.name for path in (svc.runtime / 'requests').glob('*')) if (svc.runtime / 'requests').exists() else []
    assert (lookup(svc).state, lookup(svc).exit) == ('under-way', 3)
    use(svc, 'done', at=BASE - timedelta(seconds=20))  # the other request's start completes
    found = lookup(svc)
    assert (found.state, found.exit, found.order) == ('started', 0, ORDER) and HANDOFF in found.words
    after = sorted(path.name for path in (svc.runtime / 'requests').glob('*')) if (svc.runtime / 'requests').exists() else []
    assert after == before and record.exists(), 'the lookup filed, claimed and changed nothing'


@pytest.mark.parametrize('given, state', [
    ('../outside', 'unreadable'), ('ord synthetic', 'unreadable'), ('', 'unreadable'),
    ('ord-20320405-0700-synthetic-nobody-99999x', 'none'),
])
def test_the_lookup_reads_plain_identifiers_the_store_knows_and_prints_none_else(lane, given, state):
    svc, _ = lane
    found = lookup(svc, given)
    assert (found.state, found.exit, found.order) == (state, 3, None)
    assert handoff_refresh.lookup_command(SEAT, found, OWN) is None, 'no unproved id is printed as an argument'


def test_the_lookup_declines_an_ambiguous_short_id_and_an_order_to_another_seat(lane):
    svc, _ = lane
    twin = message('ord-20320405-0611-synthetic-systems-a1b2cx', 'order', 'synthetic-systems', SEAT)
    svc.store = Store(REQUEST, OWN_HANDOFF, twin)
    assert lookup(svc, SHORT).state == 'ambiguous'
    svc.store = Store(message(ORDER, 'order', 'synthetic-systems', 'synthetic-other-seat'))
    assert lookup(svc).state == 'mismatched'


def test_the_lookup_resolves_short_and_full_both_ways(lane):
    svc, _ = lane
    use(svc, 'done', order=SHORT)
    for given in (ORDER, SHORT):
        found = lookup(svc, given)
        assert (found.state, found.order) == ('started', ORDER)


def test_a_use_written_while_the_queue_is_read_is_read_again(lane, monkeypatch):
    """Another request acts, and its request is retired, between the two reads of the use: read again once, the
    start. A use that changes on both readings is unsettled, never guessed."""
    svc, _ = lane
    queued(svc)
    real, reads = handoff_refresh._queued_for, []

    def acting(*args, **kwargs):
        found = real(*args, **kwargs)
        reads.append(found)
        if len(reads) == 1:
            use(svc, 'done')
            request_queue.settle(svc.runtime / 'requests' / f'{OTHER}.json', TAKEN_LINE)  # retired between the reads
        return found
    monkeypatch.setattr(handoff_refresh, '_queued_for', acting)
    found = lookup(svc)
    assert (found.state, len(reads)) == ('started', 2)

    phases = iter(['failed', 'done', 'failed', 'done'])
    monkeypatch.setattr(handoff_refresh, '_queued_for', lambda *a, **k: (use(svc, next(phases)), ([], [], 0))[1])
    assert lookup(svc).state == 'unsettled'


def test_the_queue_walk_stops_at_its_bound(lane, monkeypatch):
    svc, _ = lane
    monkeypatch.setattr(handoff_refresh, 'QUEUE_BOUND', 3)
    for index in range(5):
        queued(svc, name=f'06071{index}-refresh-5{index}', order='ord-20320405-0610-synthetic-systems-0d0e0x')
    found = lookup(svc)
    assert found.state == 'unreadable' and 'cannot be settled' in found.words


def test_the_lookup_states_and_exits(lane):
    svc, _ = lane
    assert lookup(svc).state == 'none'
    for phase, state, code in (('done', 'started', 0), ('failed', 'failed', 4), ('refused', 'refused', 2)):
        use(svc, phase)
        found = lookup(svc)
        assert (found.state, found.exit) == (state, code)
    queued(svc)
    assert lookup(svc).state == 'waiting', 'a refusal with another queued'
    assert lookup(svc, exclude={OTHER}).state == 'refused'


@pytest.mark.parametrize('known', [False, True], ids=['outside the record form', 'a phase added to the form later'])
def test_a_use_in_a_phase_the_reader_does_not_know_is_never_taken_up_started_or_refused(lane, monkeypatch, known):
    """A use record in a phase other than starting, done, failed or refused (a deferred state, say): whether the record
    form rejects it or a later form admits it, the lookup gives no take-up, start or refusal, exit 3, and an expired
    request beside it answers unknown with the lookup, never taken_line or a bare refusal."""
    svc, clock = lane
    if known:
        monkeypatch.setattr(handoff_refresh, 'PHASES', (*handoff_refresh.PHASES, 'deferred'))
    use(svc, 'deferred')
    found = lookup(svc)
    assert (found.state, found.exit) == ('unreadable', 3), found
    assert not any(word in found.words for word in ('started fresh', 'under way', 'refused', 'failed')), found.words
    answer = expired_act(svc, clock)
    assert answer.startswith('unknown:'), answer
    assert handoff_refresh.taken_line(SEAT, ORDER) not in answer and LOOKUP in answer
    no_absolute(answer)


# --- the asking request's own answer --------------------------------------------------------------------------------

def reply(svc, request=OWN):
    return handoff_refresh.request_reply(svc.runtime, SEAT, lookup(svc), request, read_answer=request_answers.read)


def test_a_late_pre_use_refusal_is_read_back_by_its_own_request_never_from_absence(lane):
    """After the caller stopped waiting, its request was refused before any use was saved: no use file, and its
    answer file is the only record. The lookup reads exactly that answer by the request's queue name."""
    svc, clock = lane
    assert reply(svc).state == 'absent' and 'proves nothing' in reply(svc).words
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    assert reply(svc).state == 'waiting'
    request_queue.claim(path, path.read_text(), {})
    taken = reply(svc)
    assert taken.state == 'taken' and 'taken up is not applied' in taken.words and taken.text is None
    request_queue.settle(path, LATE, clear_claim=True)
    late = reply(svc)
    assert (late.state, late.text) == ('refused', LATE)
    assert lookup(svc).state == 'none', 'the order itself has no use on record'


@pytest.mark.parametrize('answer, state, shown', [
    (f'{SEAT} started fresh on request {ORDER}.\nsynthetic proof', 'applied', True),
    (TAKEN_LINE + '\nThis request was not applied: synthetic.', 'not-applied', True),
    (f'failed: {SEAT}: the fresh start of {SEAT} on request {ORDER} failed', 'failed', True),
    (f'unknown: {SEAT}: the fresh start of {SEAT} on request {ORDER} is under way', 'unknown', True),
    (request_queue.RESTART_SETTLEMENT, 'settled', True),
    # an answer from before refusals named their order: whatever its first line, its result is unknown
    (f'refused: {SEAT}: the service did not take up this refresh within 180 s; it is never applied later; nothing was '
     'ended', 'unbound', False),
    (f'failed: {SEAT}: synthetic', 'unbound', False),
    (refused('ord-20320405-0610-synthetic-systems-0d0e0x'), 'mismatched', False),
    (f'refused: {SEAT}: not started fresh on request {ORDER}: synthetic; request '
     'ord-20320405-0610-synthetic-systems-0d0e0x too; nothing was ended', 'mismatched', False),
    ('refused: synthetic-other-seat: synthetic; nothing was ended', 'unbound', False),
    (f'refused: {SEAT}: not started fresh on request ord-20320405-0700-synthetic-nobody-99999x: synthetic', 'mismatched',
     False),
    ('synthetic words of another kind', 'unbound', False),
])
def test_a_retained_answer_is_shown_only_where_it_binds_itself(lane, answer, state, shown):
    svc, clock = lane
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    request_queue.settle(path, answer)
    found = reply(svc)
    assert found.state == state and (found.text == answer if shown else found.text is None)


def test_a_queued_request_for_another_order_or_a_name_outside_the_form_is_declined(lane):
    svc, clock = lane
    file_request(svc, clock, 'refresh', OWN, order='ord-20320405-0610-synthetic-systems-0d0e0x', why='compactions')
    assert reply(svc).state == 'mismatched'
    assert reply(svc, '../outside').state == 'unreadable'
    assert reply(svc, 'synthetic-refresh').state == 'unreadable'


@pytest.mark.parametrize('store', ['empty', 'to another seat'])
def test_an_order_no_request_can_act_on_keeps_the_genuine_refusal(lane, store):
    svc, clock = lane
    queued(svc)  # even beside a request for it: the act refuses an order the store does not prove to this seat
    svc.store = Store() if store == 'empty' else Store(message(ORDER, 'order', 'synthetic-systems', 'synthetic-other'))
    assert expired_act(svc, clock) == LATE


def test_an_answer_to_a_request_filed_by_the_short_id_binds_itself_too(lane):
    svc, clock = lane
    path = file_request(svc, clock, 'refresh', OWN, order=SHORT, why='compactions')
    request_queue.settle(path, f'{SEAT} was started fresh on request {SHORT} by another request.\nsynthetic')
    assert reply(svc).state == 'not-applied'


# --- two orders for one seat; an ambiguous short id; the walk's bounds -----------------------------------------------

ORDER_B = 'ord-20320405-0610-synthetic-systems-0d0e0x'
REQUEST_B = message(ORDER_B, 'order', 'synthetic-systems', SEAT)


def reading(svc, order=ORDER, request=OWN):
    """What qd refresh SEAT ORDER --outcome --request REQUEST prints and exits (cli.cmd_refresh uses exactly
    handoff_refresh.lookup_reading on these two readings): (reply state, lines, exit)."""
    found = handoff_refresh.order_outcome(svc.runtime, SEAT, order, store=svc.store)
    answer = handoff_refresh.request_reply(svc.runtime, SEAT, found, request, read_answer=request_answers.read)
    lines, exit = handoff_refresh.lookup_reading(SEAT, found, answer)
    return answer.state, '\n'.join(lines), exit


def code(svc, order, request=OWN):
    state, _, exit = reading(svc, order, request)
    return state, exit


@pytest.mark.parametrize('evidence, on_a, on_b', [
    ('the real late answer, naming order A', ('refused', 2), ('mismatched', 3)),
    ('an old answer naming no order', ('unbound', 3), ('unbound', 3)),
    ('no record at all', ('absent', 3), ('absent', 3)),
    ('an answer naming both orders', ('mismatched', 3), ('mismatched', 3)),
])
def test_a_late_answer_for_one_order_never_answers_another_order_of_the_same_seat(lane, evidence, on_a, on_b):
    svc, clock = lane
    svc.store = Store(REQUEST, OWN_HANDOFF, REQUEST_B)
    if evidence != 'no record at all':
        path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
        clock.now += LATE_BY
        if evidence == 'the real late answer, naming order A':
            svc._requests([path])  # the act's own refusal of it, past the window, as the service answers it
            assert outcome(path) == LATE
        else:
            request_queue.settle(path, {
                'an old answer naming no order': (f'refused: {SEAT}: the service did not take up this refresh within '
                                                  '90 s; it is never applied later; nothing was ended'),
                'an answer naming both orders': f'refused: {SEAT}: not started fresh on request {ORDER}: request '
                                                f'{ORDER_B} too; nothing was ended'}[evidence])
    assert code(svc, ORDER) == on_a
    assert code(svc, ORDER_B) == on_b


def test_a_full_id_lookup_never_takes_an_ambiguous_short_id_for_its_order(lane):
    svc, clock = lane
    twin = message('ord-20320405-0611-synthetic-systems-a1b2cx', 'order', 'synthetic-systems', SEAT)
    svc.store = Store(REQUEST, OWN_HANDOFF, twin)  # SHORT now names both orders
    found = lookup(svc)
    assert (found.forms, found.doubtful) == ((ORDER,), SHORT)
    use(svc, 'done', order=SHORT)
    assert lookup(svc).state == 'ambiguous', 'a record under the doubtful short id is not this order\'s'
    (handoff_refresh.folder(svc.runtime) / f'{SHORT}.json').unlink()
    queued(svc, order=SHORT)
    assert lookup(svc).state == 'unreadable', 'a request under the doubtful short id leaves it unknown, never none'
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    request_queue.settle(path, refused(SHORT))
    assert reply(svc).state == 'ambiguous' and reply(svc).text is None


def test_retained_answers_cost_a_name_each_and_the_walk_has_a_bound(lane, monkeypatch):
    svc, _ = lane
    requests = svc.runtime / 'requests'
    requests.mkdir(parents=True, exist_ok=True)
    retained = 2100  # synthetic: more retained answers than an old cap of 2048 on every entry would have allowed
    for index in range(retained):
        (requests / f'{index:06d}-refresh-{index}.done').write_text('synthetic answer\n')
    opened = []
    real = handoff_refresh._read_request
    monkeypatch.setattr(handoff_refresh, '_read_request', lambda path: opened.append(path) or real(path))
    assert lookup(svc).state == 'none' and opened == [], 'retained answers are never opened, and never make it unknown'
    monkeypatch.setattr(handoff_refresh, 'SCAN_BOUND', retained - 100)
    found = lookup(svc)
    assert found.state == 'unreadable' and 'cannot be settled' in found.words, 'past the walk\'s bound: unknown'


# --- the whole output: two requests, still waiting, the later lookup; contradictory evidence --------------------------

def test_the_whole_answer_and_the_later_lookup_never_speak_for_the_order_absolutely(lane):
    """The two requests of the case, in three moments, each read whole: (1) the other request still queued when this one
    is refused past its window: unknown, the lookup named; (2) the lookup while it waits; (3) the lookup after the other
    request started it. The submission's refusal is said as its own throughout, the genuine refusal is accounted, and
    no line says the order was never applied, ended nothing or was not started."""
    svc, clock = lane
    other = queued(svc)
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    clock.now += LATE_BY
    # This submission alone, by the full step's own dispatch, past its window: the other request is never dispatched
    # here, whatever the two files' times, and stays queued until it is settled below.
    svc._requests([path])
    assert [kind for kind, _ in svc.answered] == ['refresh'] and not path.exists() and other.exists()
    said = outcome(path)
    assert said.startswith(f'unknown: {SEAT}: this submission was not applied; ') and said.endswith(SCOPED_LATE)
    assert f'{LOOKUP} --request {OWN}' in said and f'waiting: {OTHER}' in said
    no_absolute(said)
    state, text, exit = reading(svc)
    assert (state, exit) == ('unknown', 3) and SCOPED_LATE in text and f'waiting: {OTHER}' in text
    assert other.exists(), 'still queued: the lookup read it and changed nothing'
    no_absolute(text.replace('This reading filed and ended nothing.', ''))
    use(svc, 'done')  # the other request takes it and starts the seat fresh
    request_queue.settle(other, TAKEN_LINE)  # its own answer, settled explicitly
    assert not other.exists()
    state, text, exit = reading(svc)
    assert exit == 0 and text.startswith(f'{SEAT}: request {ORDER}: started: ') and SCOPED_LATE in text
    no_absolute(text)


def test_a_genuine_refusal_standing_alone_is_shown_whole_by_the_lookup(lane):
    svc, clock = lane
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    clock.now += LATE_BY
    svc._requests([path])  # this submission alone
    assert outcome(path) == LATE, 'nothing else on record or queued: the refusal stands alone, whole'
    state, text, exit = reading(svc)
    assert (state, exit) == ('refused', 2) and LATE in text


@pytest.mark.parametrize('answer, phase, expected', [
    (f'{SEAT} started fresh on request {ORDER}.', None, ('applied', 3)),          # says started; no record
    (TAKEN_LINE + '\nThis submission was not applied.', None, ('not-applied', 3)),  # says another started; no record
    (f'failed: {SEAT}: the fresh start of {SEAT} on request {ORDER} failed', 'done', ('failed', 3)),
    (f'{SEAT} started fresh on request {ORDER}.', 'failed', ('applied', 3)),
    (f'{SEAT} started fresh on request {ORDER}.', 'done', ('applied', 0)),           # agrees: shown whole
    (LATE, 'done', ('refused', 0)),                     # a submission refused while the order started: no contradiction
])
def test_contradictory_retained_evidence_stays_unknown(lane, answer, phase, expected):
    svc, clock = lane
    if phase is not None:
        use(svc, phase)
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    request_queue.settle(path, answer)
    state, text, exit = reading(svc)
    assert (state, exit) == expected
    if exit == 3:
        assert 'disagree' in text and answer not in text, 'never shown as if it were the result'
    if state == 'refused':
        assert LATE not in text and SCOPED_LATE in text, 'the order started: the refusal is scoped, not shown whole'
        no_absolute(text.replace('This reading filed and ended nothing.', ''))
