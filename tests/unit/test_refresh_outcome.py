"""A refresh request that is not applied says what happened on its order, whichever request acted on it.

The case of 23 December: two requests for one order. The ship's own requested start took it first and started the seat
fresh, and the systems seat's own qd refresh, filed earlier, was reached only 104 s after its filing, past the 90 s
window, and answered as a bare refusal ('never applied later; nothing was ended'). Here the act reads the order's one
use record and the refresh requests for it still queued (handoff_refresh.order_outcome) before such a refusal, and
says the order's outcome beside its own. The genuine refusal stays exactly as it was where nothing else is on record
or queued. Synthetic names and a synthetic clock, through the quick lane's own world (tests/unit/test_refresh_quick_lane)
and the act itself; nothing here starts a seat.
"""

from datetime import timedelta

import pytest

from quarterdeck import handoff_refresh, post, request_queue

from .test_refresh_quick_lane import BASE, LATE, SEAT, TAKEN, file_request, outcome, world  # noqa: F401

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

ORDER = 'ord-synthetic'
HANDOFF = 'ord-synthetic-handoff'
OWN = 'synthetic-refresh'
TAKEN_LINE = f'{SEAT} was started fresh on request {ORDER} by another request.'
LOOKUP = f'qd refresh {SEAT} {ORDER} --outcome'


def use(svc, phase, *, seat=SEAT, at=BASE, state='', **extra):
    """The order's one use record, as the act that took it saves it (handoff_refresh._save)."""
    data = dict(version=1, seat=seat, order=ORDER, handoff=HANDOFF, phase=phase, at=at.isoformat(), launch=None,
                why='requested', actor=post.SHIP, issuer='synthetic-systems', report='rep-synthetic', notices=[],
                state=state, **extra)
    handoff_refresh._save(svc.runtime, data)
    return handoff_refresh.folder(svc.runtime) / f'{ORDER}.json'


def queued(svc, name='synthetic-other', order=ORDER, seat=SEAT):
    return request_queue.enqueue(svc.runtime, 'refresh', dict(seat=seat, order=order, why='compactions'), name=name)


def expired_act(svc, clock, *, age=104.0, ahead=None):
    """The act on this request (named OWN in the queue), reached AGE seconds after its filing; AHEAD, where given, is
    what a pause that passed it over recorded for it."""
    svc.request_metadata = {'created_at': (BASE + timedelta(seconds=clock.now - age)).isoformat()}
    svc.request_path = svc.runtime / 'requests' / f'{OWN}.json'
    if ahead is not None:
        svc.refresh_passed_over = {f'{OWN}.json': ahead}
    return handoff_refresh.act(svc, dict(seat=SEAT, order=ORDER, why='compactions'))


def test_the_recorded_two_requests_one_start_and_no_false_refusal(world):
    """The other request took the order and started it; this one, filed earlier, is reached 104 s after its filing by
    the full request step. Its answer is the order's start, proved by its record, and this request's own cause; no act
    is reached for it, and the use record is left byte for byte."""
    svc, clock = world
    record = use(svc, 'done')
    before = record.read_bytes()
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    clock.now += 104.0  # the other request's act held the service from 20:16:36 to 20:18:01
    svc.requests()
    said = outcome(path)
    first, rest = said.split('\n', 1)
    assert first == TAKEN_LINE
    assert rest.startswith('This request was not applied: the service did not take it up within 90 s. ')
    assert HANDOFF in rest and "by the ship on synthetic-systems's request" in rest
    assert 'never applied later' not in said and 'nothing was ended' not in said and TAKEN not in said
    assert [kind for kind, _ in svc.answered] == ['refresh'], 'one answer, and no act reached for it'
    assert record.read_bytes() == before and [u['phase'] for u in handoff_refresh.records(svc.runtime)] == ['done']


@pytest.mark.parametrize('age, recorded, expected', [
    (90.0, False, TAKEN),          # at the window's own edge: taken, the act is reached
    (90.0, True, TAKEN),           # taken: the act's own checks decide a used order, as before
    (90.5, False, LATE),           # just past it, nothing else on record: the genuine refusal, unchanged
    (90.5, True, TAKEN_LINE),      # just past it, another request started it: said so
])
def test_take_up_at_and_just_past_the_window(world, age, recorded, expected):
    svc, clock = world
    if recorded:
        use(svc, 'done')
    path = file_request(svc, clock, 'refresh', OWN, order=ORDER, why='compactions')
    clock.now += age
    svc.requests()
    assert outcome(path).split('\n', 1)[0] == expected


@pytest.mark.parametrize('case, prefix, words', [
    ('done', TAKEN_LINE, 'This request was not applied: the service did not take it up within 90 s.'),
    ('failed', f'failed: {SEAT}: this request was not applied', 'failed and is not tried again by itself'),
    ('starting', f'unknown: {SEAT}: this request was not applied', 'is under way'),
    ('starting, old', f'unknown: {SEAT}: this request was not applied', 'is not settled'),
    ('refused, alone', LATE, None),
    ('refused, stale, alone', LATE, None),
    ('refused, another queued', f'unknown: {SEAT}: this request was not applied', 'waiting: synthetic-other'),
    ('unreadable', f'unknown: {SEAT}: this request was not applied', 'cannot be read'),
    ('another seat', f'unknown: {SEAT}: this request was not applied', 'names another seat or request'),
    ('none, another queued', f'unknown: {SEAT}: this request was not applied', 'no fresh start on request'),
    ('none, another taken', f'unknown: {SEAT}: this request was not applied', 'taken: synthetic-other'),
    ('none, an unreadable queue entry', f'unknown: {SEAT}: this request was not applied', 'cannot be read'),
    ('none', LATE, None),
    ('none, another seat queued', LATE, None),
    ('none, another order queued', LATE, None),
])
def test_an_expired_request_says_its_order_s_outcome(world, case, prefix, words):
    svc, clock = world
    if case == 'done':
        use(svc, 'done')
    elif case == 'failed':
        use(svc, 'failed')
    elif case == 'starting':
        use(svc, 'starting', at=BASE - timedelta(seconds=30))
    elif case == 'starting, old':
        use(svc, 'starting', at=BASE - handoff_refresh.UNSETTLED_AFTER - timedelta(seconds=1))
    elif case.startswith('refused'):
        use(svc, 'refused', state='its handoff is stale' if 'stale' in case else 'synthetic refusal', unspent=True)
    elif case == 'unreadable':
        handoff_refresh.folder(svc.runtime).mkdir(parents=True, exist_ok=True)
        (handoff_refresh.folder(svc.runtime) / f'{ORDER}.json').write_text('not a use record\n')
    elif case == 'another seat':
        use(svc, 'done', seat='synthetic-other-seat')
    if 'another queued' in case:
        queued(svc)
    elif case == 'none, another taken':
        path = queued(svc)
        request_queue.claim(path, path.read_text(), {})  # the service's own claim marker: taken, no answer yet
    elif case == 'none, an unreadable queue entry':
        (svc.runtime / 'requests').mkdir(parents=True, exist_ok=True)
        (svc.runtime / 'requests' / 'synthetic-unreadable.json').write_text('not a request\n')
    elif case == 'none, another seat queued':
        queued(svc, seat='synthetic-other-seat')
    elif case == 'none, another order queued':
        queued(svc, order='ord-synthetic-other')
    said = expired_act(svc, clock)
    assert said.startswith(prefix), said
    if words is None:
        assert said == LATE, 'the genuine refusal: nothing else is on record or queued'
    else:
        assert words in said, said
    if prefix.startswith(('unknown:', 'failed:')):
        assert LOOKUP in said and 'nothing was ended' not in said and 'never applied later' not in said


@pytest.mark.parametrize('ahead, cause', [('earlier', 'an earlier request for it stood before it'),
                                          ('unknown', 'the service passed it over at a pause between duties')])
def test_a_passed_over_request_says_another_request_s_start(world, ahead, cause):
    svc, clock = world
    use(svc, 'done')
    said = expired_act(svc, clock, age=1.0, ahead=ahead)
    first, rest = said.split('\n', 1)
    assert first == TAKEN_LINE and rest.startswith(f'This request was not applied: {cause}. ')


def test_unknown_then_the_lookup_after_completion_files_nothing(world):
    svc, clock = world
    record = use(svc, 'starting', at=BASE - timedelta(seconds=20))
    said = expired_act(svc, clock)
    assert said.startswith(f'unknown: {SEAT}: ') and LOOKUP in said
    queue = sorted(path.name for path in (svc.runtime / 'requests').glob('*')) if (svc.runtime / 'requests').exists() else []
    found = handoff_refresh.order_outcome(svc.runtime, SEAT, ORDER)
    assert (found.state, found.exit) == ('under-way', 3)
    use(svc, 'done', at=BASE - timedelta(seconds=20))  # the other request's start completes
    found = handoff_refresh.order_outcome(svc.runtime, SEAT, ORDER)
    assert (found.state, found.exit) == ('started', 0) and HANDOFF in found.words
    after = sorted(path.name for path in (svc.runtime / 'requests').glob('*')) if (svc.runtime / 'requests').exists() else []
    assert after == queue and record.exists(), 'the lookup filed, claimed and changed nothing'


@pytest.mark.parametrize('given', ['../outside', 'ord synthetic', '', '.hidden'])
def test_the_lookup_reads_plain_identifiers_only(world, given):
    svc, _ = world
    found = handoff_refresh.order_outcome(svc.runtime, SEAT, given)
    assert (found.state, found.exit) == ('unreadable', 3)


def test_the_lookup_states_and_exits(world):
    svc, _ = world
    assert handoff_refresh.order_outcome(svc.runtime, SEAT, ORDER).state == 'none'
    for phase, state, code in (('done', 'started', 0), ('failed', 'failed', 4), ('refused', 'refused', 2)):
        use(svc, phase)
        found = handoff_refresh.order_outcome(svc.runtime, SEAT, ORDER)
        assert (found.state, found.exit) == (state, code)
    queued(svc)
    assert handoff_refresh.order_outcome(svc.runtime, SEAT, ORDER).state == 'waiting', 'a refusal with another queued'
    assert handoff_refresh.order_outcome(svc.runtime, SEAT, ORDER, exclude={'synthetic-other'}).state == 'refused'
