"""The ship asking a person's seat for its handoff by itself (auto_refresh): who is asked, the quiet gate, at most two
requests per compaction mark, the one act filed once at a natural break, and the journal's own fixed request alone
published from it. The quiet reading is stood in (auto_refresh.quiet reads only the kept fact); the post store, the
journal and the request queue are real. Names are synthetic."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import auto_refresh, compaction, handoff_refresh, post, request_queue

T0 = datetime(2032, 5, 6, 7, 8, tzinfo=timezone.utc)
NAME = 'office-larch'
QUIET = timedelta(minutes=20)


class Seat:
    def __init__(self, runtime, *, human=True, up=True, refresh=True, mark=2):
        self.ship = SimpleNamespace(runtime=runtime, seats={})
        self.name = NAME
        self.spec = SimpleNamespace(up=up, refresh=refresh, fresh_after_compactions=mark, role='media')
        self.session = SimpleNamespace(human=human)
        self.turn_open = False
        self.harness = SimpleNamespace(state=lambda record: SimpleNamespace(turn_open=self.turn_open))

    def record(self):
        return self.ship.runtime / 'record.jsonl'


@pytest.fixture
def world(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    seat = Seat(runtime)
    reading = SimpleNamespace(span=QUIET + timedelta(minutes=1), unknown=None, last=T0 - QUIET * 2, uses=[])
    monkeypatch.setattr(auto_refresh, 'quiet', lambda seat, now: (reading.span, reading.unknown, reading.last))
    monkeypatch.setattr(handoff_refresh, 'records', lambda runtime: list(reading.uses))
    monkeypatch.setattr(post, 'now', lambda: T0)
    data = dict(compaction.new(), count=2, generation='a' * 32, source_launch=dict(pid=1, at='launch-1'),
                source=dict(record='record.jsonl', harness='claude', conversation='conversation-1'), reason='')
    return SimpleNamespace(seat=seat, reading=reading, data=data, store=post.Store(runtime), runtime=runtime)


def step(world, minutes=0):
    return auto_refresh.step(world.seat, world.data, None, now=T0 + timedelta(minutes=minutes), store=world.store)


def requests(world):
    return world.data['auto']['requests']


def reply(world, body, request=None):
    request = request or requests(world)[-1]['id']
    return world.store.new('report', NAME, post.SHIP, body, re=request)


# Who is asked

@pytest.mark.parametrize('change, asked', [({}, True), (dict(human=False), False), (dict(up=False), False),
                                           (dict(refresh=False), False), (dict(mark=0), False), (dict(mark=None), False)])
def test_only_a_persons_seat_that_is_up_set_for_refresh_with_a_positive_mark_is_eligible(tmp_path, change, asked):
    assert auto_refresh.eligible(Seat(tmp_path, **change)) is asked


# The quiet gate

def test_quiet_unknown_asks_nothing_and_says_why(world):
    world.reading.span, world.reading.unknown = None, 'no person input recorded'
    assert step(world) is None and requests(world) == []
    assert world.data['reason'] == 'quiet time unknown: no person input recorded; not asked for a handoff'
    assert list(world.store.all()) == []


def test_under_twenty_minutes_of_quiet_asks_nothing(world):
    world.reading.span = QUIET - timedelta(seconds=1)
    assert step(world) is None and requests(world) == [] and world.data['auto']['state'] == 'waiting-quiet'


def test_after_twenty_minutes_it_asks_once_with_the_fixed_request_published_from_the_journal(world):
    assert step(world) == ('publish', None)
    [asked] = requests(world)
    message = world.store.get(asked['id'])
    assert (message.kind, message.sender, message.to, message.re) == ('order', post.SHIP, NAME, None)
    assert (message.subject, message.body) == (handoff_refresh.SUBJECT, handoff_refresh.request_text(True))
    assert compaction.refusal(NAME, world.data, message) is None
    assert step(world, 1) is None and len(requests(world)) == 1, 'it waits for the reply; never a second'
    assert 'waiting for its reply' in world.data['reason']


def test_the_journal_publishes_no_other_words_under_the_requests_id(world):
    step(world)
    message = world.store.get(requests(world)[-1]['id'])
    from dataclasses import replace
    assert compaction.refusal(NAME, world.data, replace(message, body='other words')) is not None
    assert compaction.refusal(NAME, world.data, replace(message, to='another-seat')) is not None


# The one act, at a natural break, while still quiet

def test_an_answered_request_files_its_act_once_at_a_natural_break(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    world.seat.turn_open = True
    assert step(world, 1) is None and 'natural break' in world.data['reason']
    world.seat.turn_open = False
    world.reading.span = QUIET - timedelta(minutes=1)
    assert step(world, 2) is None and 'twenty minutes of quiet' in world.data['reason']
    world.reading.span = QUIET
    order = requests(world)[-1]['id']
    assert step(world, 3) == ('file', order)
    assert requests(world)[-1]['filed'] is not None
    assert step(world, 4) is None, 'filed once, never again'


def test_the_act_is_filed_as_qd_refresh_files_it(world):
    auto_refresh.file(world.seat, 'ord-synthetic', 2)
    [path] = (world.runtime / 'requests').glob('*.json')
    assert request_queue.load(path) == dict(kind='refresh', seat=NAME, order='ord-synthetic', why='compactions',
                                            asker=post.SHIP, count=2)


# At most two per mark

def test_not_ready_counts_as_answered_and_a_second_request_follows_a_new_quiet_then_the_cap(world):
    step(world)
    reply(world, handoff_refresh.NOT_READY)
    assert step(world, 1) is None and len(requests(world)) == 1, 'a new quiet interval, begun after the answer'
    assert step(world, 22) == ('publish', None) and len(requests(world)) == 2
    reply(world, handoff_refresh.NOT_READY)
    assert step(world, 60)[0] == 'tell' and step(world, 61) is None and len(requests(world)) == 2
    assert world.data['auto']['state'] == 'capped'


@pytest.mark.parametrize('body', ['Not ready: protected work is still open', 'Not ready', 'Handoff: synthetic',
                                  'Handoff:', 'Done; nothing to hand off.', 'Public release: none open\nHandoff: ord-x',
                                  ' handoff: ord-synthetic-handoff'])
def test_a_report_that_names_no_handoff_is_not_ready_files_nothing_and_gets_the_one_retry(world, body):
    """Only a report whose first line is the Handoff line, as the act reads it, files the act; any other report, in
    whatever words, is 'not-ready': no act, then one more request after a new quiet, then the cap."""
    step(world)
    reply(world, body)
    assert step(world, 1) is None and requests(world)[0]['outcome'] == 'not-ready'
    assert requests(world)[0]['filed'] is None and not (world.runtime / 'requests').exists()
    assert step(world, 22) == ('publish', None) and len(requests(world)) == 2
    reply(world, body)
    assert step(world, 60)[0] == 'tell' and len(requests(world)) == 2 and world.data['auto']['state'] == 'capped'


def test_a_report_naming_its_handoff_files_the_act(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff\nanything after it is the act\'s own to check')
    order = requests(world)[-1]['id']
    assert step(world, 1) == ('file', order) and requests(world)[0]['outcome'] == 'answered'


def test_a_filed_act_says_its_handoff_is_posted_and_its_start_filed_then_under_way(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = requests(world)[-1]['id']
    assert step(world, 1) == ('file', order)
    assert step(world, 2) is None
    assert world.data['reason'] == f'its handoff is posted; its fresh start is filed (request {post.short_of(order)})'
    world.reading.uses = [dict(order=order, phase='starting')]
    assert step(world, 3) is None
    assert world.data['reason'] == (f'its handoff is posted; its fresh start is under way '
                                    f'(request {post.short_of(order)})')
    assert 'waiting for its reply' not in world.data['reason']


def test_a_stale_handoff_is_asked_again_only_after_a_new_twenty_quiet_minutes(world):
    step(world)
    first = requests(world)[-1]['id']
    handoff = world.store.new('order', NAME, NAME, 'synthetic handoff', re=first)
    report = reply(world, f'Handoff: {handoff.id}')
    world.reading.uses = [dict(order=first, phase='refused', state='stale: a later turn')]
    world.reading.last = T0 - timedelta(minutes=30)  # his last input came before it went stale
    assert step(world, 1) is None and len(requests(world)) == 1, 'the quiet interval must begin after it went stale'
    assert step(world, 22) == ('publish', None) and len(requests(world)) == 2
    second = world.store.get(requests(world)[-1]['id'])
    assert second.id != first and world.store.is_open(second)
    assert (second.subject, second.body) == (handoff_refresh.SUBJECT, handoff_refresh.request_text(True))
    assert world.store.is_open(handoff)
    assert [m for m in world.store.replies(world.store.get(first)) if m.kind == 'report'] == [report]


def answered_act(world, minutes, answer):
    """The act is filed under the receipt's own name; its checks answer it in its .done and save no use."""
    order = requests(world)[-1]['id']
    assert step(world, minutes) == ('file', order)
    name = auto_refresh.act_name(world.data, order)
    auto_refresh.file(world.seat, order, 2, name=name)
    path = world.runtime / 'requests' / f'{name}.json'
    assert request_queue.load(path)['order'] == order
    request_queue.answer(path, answer)
    request_queue.retire(path)
    return order


def test_a_stale_refusal_known_only_from_the_acts_answer_asks_again_after_a_new_quiet(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    answered_act(world, 1, f'refused: {NAME}: not started fresh on request x: its handoff is stale: its handoff and '
                           'report are not both in its last turn, after that turn\'s input, with no turn or input after '
                           'them; nothing was ended')
    world.reading.last = T0 - timedelta(minutes=30)  # his last input came before it went stale
    assert step(world, 2) is None and requests(world)[0]['outcome'] == 'stale' and len(requests(world)) == 1
    assert 'twenty minutes of quiet' in world.data['reason'], 'never "waiting for its reply" once the act answered'
    assert step(world, 23) == ('publish', None) and len(requests(world)) == 2
    reply(world, 'Handoff: ord-synthetic-handoff')
    answered_act(world, 24, f'refused: {NAME}: not started fresh on request y: its handoff is stale or unproved: z')
    assert step(world, 60)[0] == 'tell' and step(world, 61) is None
    assert len(requests(world)) == 2 and world.data['auto']['state'] == 'capped'


@pytest.mark.parametrize('answer, words', [
    (f'refused: {NAME}: the service cannot prove what happened', 'refused'),
    (f'failed: {NAME}: synthetic', 'failed'), (f'unknown: {NAME}: synthetic', 'unknown')])
def test_any_other_answer_of_the_act_is_final(world, answer, words):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    answered_act(world, 1, answer)
    first = step(world, 30)
    if words == 'failed':
        assert first is None, 'a failed start told the desk itself (failed_line)'
    else:
        assert first[0] == 'tell', 'no act told the desk: it is told once'
    assert step(world, 60) is None and len(requests(world)) == 1
    assert words in world.data['reason'] and 'waiting for its reply' not in world.data['reason']


def test_without_an_answer_yet_the_filed_act_still_waits(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = requests(world)[-1]['id']
    assert step(world, 1) == ('file', order)
    auto_refresh.file(world.seat, order, 2, name=auto_refresh.act_name(world.data, order))
    assert step(world, 2) is None and requests(world)[0]['outcome'] == 'answered' and len(requests(world)) == 1


def test_the_use_record_decides_over_the_acts_answer(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = answered_act(world, 1, f'refused: {NAME}: its handoff is stale: synthetic')
    world.reading.uses = [dict(order=order, phase='done')]
    assert step(world, 30) is None and requests(world)[0]['outcome'] == 'done'
    assert world.data['reason'] == 'started fresh on its handoff'


def test_a_restarted_service_reads_the_same_requests_answer(world):
    import json
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = requests(world)[-1]['id']
    assert step(world, 1) == ('file', order)
    name = auto_refresh.act_name(world.data, order)
    world.data = json.loads(json.dumps(world.data))  # the journal as a restarted service loads it
    auto_refresh.file(world.seat, order, 2, name=name)
    path = world.runtime / 'requests' / f'{name}.json'
    request_queue.answer(path, f'refused: {NAME}: its handoff is stale: synthetic')
    request_queue.retire(path)
    world.data = json.loads(json.dumps(world.data))
    world.reading.last = T0 - timedelta(minutes=30)
    assert step(world, 2) is None and requests(world)[0]['outcome'] == 'stale'
    assert step(world, 23) == ('publish', None) and len(requests(world)) == 2


def test_an_act_lost_before_it_was_filed_is_unknown_and_never_filed_again(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = requests(world)[-1]['id']
    assert step(world, 1) == ('file', order)  # the service stops here: the receipt is saved, the act never filed
    assert step(world, 2) is None and requests(world)[0]['outcome'] == 'answered', 'within its bound it waits'
    assert step(world, 5)[0] == 'tell' and requests(world)[0]['outcome'] == 'unknown'
    assert 'unknown' in world.data['reason'] and step(world, 60) is None and len(requests(world)) == 1
    assert not (world.runtime / 'requests').exists() or not list((world.runtime / 'requests').iterdir())


@pytest.mark.parametrize('phase, state, words', [('refused', 'a protected review is open', 'refused'),
                                                 ('failed', 'synthetic', 'failed'), ('unknown', None, 'unknown')])
def test_a_refusal_a_failure_or_an_unknown_outcome_is_never_tried_again(world, phase, state, words):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    world.reading.uses = [dict(order=requests(world)[-1]['id'], phase=phase, state=state)]
    assert step(world, 30) is None and step(world, 60) is None and len(requests(world)) == 1
    assert words in world.data['reason']


def test_a_started_refresh_settles_the_mark(world):
    step(world)
    world.reading.uses = [dict(order=requests(world)[-1]['id'], phase='done')]
    assert step(world, 30) is None and len(requests(world)) == 1
    assert world.data['reason'] == 'started fresh on its handoff'


# The receipt's binding

def test_a_new_mark_launch_or_conversation_starts_a_new_receipt(world):
    step(world)
    assert len(requests(world)) == 1
    world.data['generation'] = 'b' * 32
    assert step(world, 1) == ('publish', None) and len(requests(world)) == 1, 'a new mark: asked afresh'
    world.data['source']['conversation'] = 'conversation-2'
    auto_refresh.receipt(world.data)
    assert requests(world) == []


def test_an_open_manual_protocol_holds_it(world):
    world.data['request'] = 'ord-manual'
    assert step(world) is None and world.data['auto']['state'] == 'held' and requests(world) == []


# 'received its handoff' only once the successor's own record shows it

def test_received_is_said_once_only_when_the_successors_record_holds_the_handoff(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    store = post.Store(runtime)
    record = tmp_path / 'successor.jsonl'
    use = dict(version=1, seat=NAME, order='ord-synthetic', handoff='ord-synthetic-handoff', phase='done',
               at=T0.isoformat(), launch=None, why='compactions', notices=['before', 'after'])
    saved, told = [], []
    monkeypatch.setattr(handoff_refresh, 'records', lambda runtime: [use])
    monkeypatch.setattr(handoff_refresh, '_save', lambda runtime, data: saved.append(dict(data)))
    monkeypatch.setattr(handoff_refresh, '_tell', lambda store, desk, text: told.append((desk, text)))
    monkeypatch.setattr(post, 'now', lambda: T0 + timedelta(minutes=1))  # confirmed a minute after its start
    launched = SimpleNamespace(at=(T0 + timedelta(seconds=5)).isoformat())
    seat = SimpleNamespace(name=NAME, ship=SimpleNamespace(runtime=runtime, seats=dict(
        desk=SimpleNamespace(role='desk'), office_larch=SimpleNamespace(role='media'))),
        launched=lambda: launched, record=lambda: record)
    record.write_text('{"synthetic": "an opening without the handoff"}\n')
    auto_refresh.confirm(seat)
    assert saved == [] and told == [], 'not yet confirmed'
    record.write_text('{"synthetic": "the opening carries ord-synthetic-handoff"}\n')
    auto_refresh.confirm(seat)
    line = handoff_refresh.started_received(NAME, T0)
    assert line == f'{NAME} started fresh (its fresh start began at {handoff_refresh.shown(T0)}) and received its handoff.', 'timely: no label'
    assert saved[-1]['confirmed'] is True and saved[-1]['notices'][-1] == line
    assert told == [('desk', f'{line} (request ord-synthetic)')]
    use['confirmed'] = True
    auto_refresh.confirm(seat)
    assert len(told) == 1, 'once'
    use['confirmed'] = False
    launched.at = (T0 - timedelta(seconds=5)).isoformat()  # a launch older than the start is never its successor
    auto_refresh.confirm(seat)
    assert len(told) == 1


# Where the ship stops asking: the desk's words, told once, and kept on the status line

def stale_twice(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    answered_act(world, 1, f'refused: {NAME}: its handoff is stale: synthetic; nothing was ended')
    world.reading.last = T0 - timedelta(minutes=30)
    step(world, 2)
    assert step(world, 23) == ('publish', None)
    reply(world, 'Handoff: ord-synthetic-handoff')
    return answered_act(world, 24, f'refused: {NAME}: its handoff is stale: synthetic; nothing was ended')


def test_the_cap_says_both_went_stale_and_tells_the_desk_once(world):
    stale_twice(world)
    told = step(world, 60)
    assert world.data['reason'] == auto_refresh.CAP_STALE == (
        'asked for its handoff twice in this conversation, and both went stale; not asked again until a restart or a '
        'fresh start')
    assert told == ('tell', f'{NAME} stayed on its current conversation: {auto_refresh.CAP_STALE}. '
                            'Nothing is tried again by itself.')
    for minutes in (61, 120, 600):
        assert step(world, minutes) is None, 'told once'
        assert world.data['reason'] == auto_refresh.CAP_STALE, 'the status line keeps it for as long as it lasts'


def test_the_cap_after_a_not_ready_answer_says_twice_in_this_conversation(world):
    step(world)
    reply(world, handoff_refresh.NOT_READY)
    step(world, 1)
    assert step(world, 22) == ('publish', None)
    reply(world, handoff_refresh.NOT_READY)
    assert step(world, 60) == ('tell', f'{NAME} stayed on its current conversation: {auto_refresh.CAP}. '
                                       'Nothing is tried again by itself.')
    assert world.data['reason'] == auto_refresh.CAP == (
        'asked for its handoff twice in this conversation; not asked again until a restart or a fresh start')


def test_a_refusal_no_act_told_the_desk_of_is_told_once_with_its_own_reason(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = requests(world)[-1]['id']
    answered_act(world, 1, f'refused: {NAME}: not started fresh on request {order}: its screen cannot be read, or '
                           'shows a turn; nothing was ended')
    assert step(world, 2) == ('tell', f'{NAME} stayed on its current conversation: its screen cannot be read, or '
                                      'shows a turn. The ship can ask for a new handoff at a quiet natural break if '
                                      'its refusal re-ask limit allows it.')
    assert step(world, 3) is None


def test_a_refusal_whose_act_told_the_desk_is_not_told_again(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    world.reading.uses = [dict(order=requests(world)[-1]['id'], phase='refused', state='a protected review is open')]
    assert step(world, 30) is None and 'refused' in world.data['reason']


def test_a_lost_act_is_told_once_as_unknown(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    step(world, 1)  # filed in the receipt; the service stops before the request file is written
    assert step(world, 5) == ('tell', f'{NAME} stayed on its current conversation: the outcome of its fresh start is '
                                      'unknown; check its state before it is started again. Nothing is tried again '
                                      'by itself.')


def test_the_notice_goes_to_the_one_desk(world):
    world.seat.ship.seats.update(desk=SimpleNamespace(role='desk'), other=SimpleNamespace(role='media'))
    auto_refresh.tell(world.seat, 'synthetic line')
    [told] = [m for m in world.store.all() if m.to == 'desk']
    assert (told.kind, told.sender, told.body) == ('report', post.SHIP, 'synthetic line')


# The act's answer, once its outcome is kept

def answer_listed(world):
    from quarterdeck import request_answers
    return [line for line in request_answers.render(request_answers.remaining(world.runtime)) if 'answer file' in line]


def test_a_refusal_known_only_from_the_answer_keeps_it_until_the_receipt_holds_the_outcome(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = answered_act(world, 1, f'refused: {NAME}: its handoff is stale: synthetic')
    done = world.runtime / 'requests' / f'{auto_refresh.act_name(world.data, order)}.done'
    auto_refresh.retire_answers(world.seat, world.data)
    assert done.exists(), 'its outcome is only in the answer yet'
    assert step(world, 2) is None and requests(world)[0]['outcome'] == 'stale'
    auto_refresh.retire_answers(world.seat, world.data)  # after the journal is saved
    assert not done.exists() and answer_listed(world) == []
    world.reading.last = T0 - timedelta(minutes=30)
    assert step(world, 3) is None and requests(world)[0]['outcome'] == 'stale', 'the receipt keeps it, not the answer'


def test_a_start_s_answer_goes_once_its_use_record_holds_the_outcome(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = answered_act(world, 1, f'{NAME} started fresh on request x.')
    done = world.runtime / 'requests' / f'{auto_refresh.act_name(world.data, order)}.done'
    auto_refresh.retire_answers(world.seat, world.data)
    assert done.exists(), 'no use record and no outcome in the receipt'
    world.reading.uses = [dict(order=order, phase='starting')]
    auto_refresh.retire_answers(world.seat, world.data)
    assert done.exists(), 'a start under way is not an outcome'
    world.reading.uses = [dict(order=order, phase='done')]
    auto_refresh.retire_answers(world.seat, world.data)
    assert not done.exists()


def test_an_answer_beside_its_open_request_is_kept(world):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = requests(world)[-1]['id']
    assert step(world, 1) == ('file', order)
    name = auto_refresh.act_name(world.data, order)
    auto_refresh.file(world.seat, order, 2, name=name)
    path = world.runtime / 'requests' / f'{name}.json'
    request_queue.answer(path, f'{NAME} started fresh on request x.')
    world.reading.uses = [dict(order=order, phase='done')]
    auto_refresh.retire_answers(world.seat, world.data)
    assert path.with_suffix('.done').exists(), 'its request is still open'
    request_queue.retire(path)
    auto_refresh.retire_answers(world.seat, world.data)
    assert not path.with_suffix('.done').exists()


# The second stale refusal its act told the desk of

def test_a_second_stale_refusal_its_act_told_the_desk_of_caps_without_a_second_notice(world):
    step(world)
    first = requests(world)[-1]['id']
    reply(world, 'Handoff: ord-synthetic-handoff')
    world.reading.uses = [dict(order=first, phase='refused', state='its handoff is stale: synthetic')]
    world.reading.last = T0 - timedelta(minutes=30)
    assert step(world, 1) is None and requests(world)[0]['outcome'] == 'stale', 'the first: asked again after quiet'
    assert step(world, 22) == ('publish', None)
    second = requests(world)[-1]['id']
    reply(world, 'Handoff: ord-synthetic-handoff')
    world.reading.uses.append(dict(order=second, phase='refused', state='its handoff is stale: synthetic'))
    assert step(world, 40) is None, 'the act said the allowance is spent (stayed_line): the desk is not told again'
    assert world.data['reason'] == auto_refresh.CAP_STALE and world.data['auto']['state'] == 'capped'
    assert step(world, 60) is None and len(requests(world)) == 2 and world.data['reason'] == auto_refresh.CAP_STALE


# A successful start's answer after its successor replaces the journal

def successor(world, monkeypatch):
    """compaction.observe on a proved fresh successor: a new launch and conversation replace the journal."""
    launched = SimpleNamespace(pane='%2', pid=2, at='launch-2', resume=None, records_before=(), when=T0)
    monkeypatch.setattr(compaction, 'key_for', lambda launched: dict(pid=launched.pid, at=launched.at))
    world.seat.launched = lambda: launched
    world.seat.spec.harness = 'claude'
    reading = SimpleNamespace(conversation='conversation-2', origin=T0 + timedelta(seconds=1), count=0, extent=0,
                              digest=None)
    compaction.observe(world.seat, world.data, world.runtime / 'successor.jsonl', reading, launched)
    assert world.data['reason'] == 'proved fresh successor' and 'auto' not in world.data, 'the journal was replaced'
    compaction.save(world.runtime, NAME, world.data)
    world.data = compaction.load(world.runtime, NAME)  # as the next tick loads it


@pytest.mark.parametrize('settled', ['before', 'after'])
def test_a_successful_starts_answer_is_retired_after_its_successor_replaces_the_journal(world, monkeypatch, settled):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = answered_act(world, 1, f'{NAME} started fresh on request x.')
    done = world.runtime / 'requests' / f'{auto_refresh.act_name(world.data, order)}.done'
    foreign = world.runtime / 'requests' / '070809-refresh-other.done'  # another act's answer: never this one's
    foreign.write_text('refused: other-seat: synthetic\n')
    world.reading.uses = [dict(order=order, phase='done' if settled == 'before' else 'starting')]
    successor(world, monkeypatch)
    auto_refresh.retire_answers(world.seat, world.data)
    if settled == 'after':  # the successor was proved before the act saved its outcome
        assert done.exists(), 'a start under way is not an outcome'
        world.reading.uses = [dict(order=order, phase='done')]
        auto_refresh.retire_answers(world.seat, world.data)
    assert not done.exists() and foreign.exists(), 'its own answer alone'
    assert not any(done.stem in line for line in answer_listed(world))


def test_an_answer_whose_outcome_only_it_keeps_survives_the_successor(world, monkeypatch):
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = answered_act(world, 1, f'refused: {NAME}: its handoff is stale: synthetic')
    done = world.runtime / 'requests' / f'{auto_refresh.act_name(world.data, order)}.done'
    successor(world, monkeypatch)
    auto_refresh.retire_answers(world.seat, world.data)
    assert done.exists(), 'no use record keeps its outcome: the answer is the only place it is kept'


def test_the_refusal_reask_rate_survives_a_restart_and_fresh_successor(world, monkeypatch):
    monkeypatch.setattr(auto_refresh, '_reask_hold', lambda *args: None)  # the natural break is tested through tick
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    refused = f'refused: {NAME}: a synthetic check refused it; nothing was ended'
    first = answered_act(world, 1, refused)
    assert step(world, 2)[0] == 'tell'
    second = requests(world)[-1]['id']
    assert first != second and len(requests(world)) == 2
    charged = world.data[auto_refresh.REFUSAL_REASK_AT]
    world.data = compaction.load(world.runtime, NAME)
    assert step(world, 3) is None and len(requests(world)) == 2

    successor(world, monkeypatch)
    assert world.data[auto_refresh.REFUSAL_REASK_AT] == charged
    world.data['count'] = 2
    assert step(world, 4) == ('publish', None), 'the rate is for re-asks after a refusal only'
    reply(world, 'Handoff: ord-synthetic-other-handoff')
    asked = answered_act(world, 5, refused)
    assert step(world, 6)[0] == 'tell'
    assert len(requests(world)) == 1 and world.data['auto']['state'] == 'refusal-capped'
    assert 'refusal re-ask limit reached' in world.data['reason']
    compaction.save(world.runtime, NAME, world.data)
    world.data = compaction.load(world.runtime, NAME)
    auto_refresh.retire_answers(world.seat, world.data)

    assert step(world, 24 * 60 + 1) is None and len(requests(world)) == 1
    assert step(world, 24 * 60 + 2) == ('publish', None)
    assert len(requests(world)) == 2 and requests(world)[-1]['id'] != asked
    assert step(world, 24 * 60 + 3) is None and len(requests(world)) == 2


@pytest.mark.parametrize('remaining', [None, 'refused', 'failed', 'starting', 'unknown'])
def test_an_old_refusal_receipt_with_a_retired_answer_can_reask_on_its_original_launch(world, monkeypatch, remaining):
    monkeypatch.setattr(auto_refresh, '_reask_hold', lambda *args: None)
    launch = dict(pane='%1', pid=1, at=T0.isoformat(), harness='claude')
    world.data['source_launch'] = launch
    step(world)
    reply(world, 'Handoff: ord-synthetic-handoff')
    order = answered_act(world, 1, f'refused: {NAME}: synthetic; nothing was ended')
    requests(world)[0].update(outcome='refused', settled_at=(T0 + timedelta(minutes=2)).isoformat())
    if remaining is not None:
        world.reading.uses = [dict(order=order, seat=NAME, phase=remaining, launch=launch)]
    compaction.save(world.runtime, NAME, world.data)
    auto_refresh.retire_answers(world.seat, world.data)
    assert not list((world.runtime / 'requests').glob('*.done'))
    world.data = compaction.load(world.runtime, NAME)
    assert 'refused_before_stop' not in requests(world)[0]

    step(world, 3)
    proved = remaining in (None, 'refused')
    assert len(requests(world)) == (2 if proved else 1)
    assert (auto_refresh.REFUSAL_REASK_AT in world.data) is proved
