"""The turn a counted handoff's publication names: the row that received its request (delivery_hold.turn_identity,
claude_turn_end.receiving_turn).

The compaction history takes only a typed prompt as a turn, never a notice's callback. A request the inbox watch
delivered opens its turn with that callback, so a publication that named the compaction history's turn named an
earlier typed prompt; across a compaction boundary no end descends from that prompt, and the start held after the
end. The publication now names the callback, but only where the request's one accepted watch batch on this launch ties
it to that very callback, by the evidence the start's own native proof reads (the batch's print, the watch's retained
binding owning the callback's task, the reader's watch receipt naming the row), the reading dates the seat's last
input at it, and no root input follows it. Every check reads the identity by the same rule. A binding for another
watch call, an absorbed receipt, a different notice that opens a turn before the handoff, a later turn, a standalone
self handoff and every other program keep the reading's own turn. Generated records and stores only.
"""

from datetime import datetime
import json
from types import SimpleNamespace

import pytest

from quarterdeck import compaction, counted_reply, delivery_hold
from quarterdeck.harness import capabilities, claude_record, claude_turn_end, compactions
from tests.contract import test_claude_own_watch as forms
from tests.unit.test_claude_task_notice_consumption import NOTICE, SESSION, root, stamp, write_rows
from tests.unit.test_counted_turn_end import COST, assistant, end, last_prompt, user_prompt
from tests.unit.test_refresh_own_watch import refresh  # noqa: F401  (the fixture)

CALLBACK = 'synthetic-callback'  # the watch's callback row in the own-watch fixture's delivery


def rows_of(record):
    return [row for _, row in claude_record.parse(record).rows]


def identity_of(row):
    return getattr(row, 'identity', None) or compactions.identity(row)


def identity(record, uuid):
    return identity_of(next(row for row in rows_of(record) if row.get('uuid') == uuid))


def watched(refresh, **options):  # noqa: F811
    """The own-watch fixture's request delivered by its watch (watched_request), with the compaction reading stood in
    as the history gives it: its turn the typed prompt that armed the watch, its last input dated at the callback."""
    refresh('closed', watched_request=options.pop('form', True), **options)
    seat, record = refresh.seat, refresh.record
    rows = rows_of(record)
    typed = next(row for row in rows if row.get('promptId') == 'prompt-first' and row.get('type') == 'user')
    dated = next((row for row in rows if row.get('uuid') == CALLBACK), None)
    given = datetime.fromisoformat((dated or typed)['timestamp'])
    reading = SimpleNamespace(reason=None, conversation=forms.SESSION, turn=identity_of(typed),
                              state=SimpleNamespace(turn_open=False, last_input_at=given))
    handoff = seat.newest_handoff()
    return seat, record, reading, refresh.order, handoff


def test_the_accepted_batch_ties_the_request_to_its_watch_callback(refresh):  # noqa: F811
    seat, record, reading, order, handoff = watched(refresh)
    bound = delivery_hold.turn_identity(seat, record, reading, order, handoff.at)
    assert bound == identity(record, CALLBACK) != reading.turn
    # A post that answers no request, a standalone self handoff, keeps its former rule.
    assert delivery_hold.turn_identity(seat, record, reading) == reading.turn


def test_a_binding_for_another_watch_call_ties_nothing(refresh):  # noqa: F811
    seat, record, reading, order, handoff = watched(refresh, wrong_binding=True)
    assert delivery_hold.turn_identity(seat, record, reading, order, handoff.at) == reading.turn


def test_an_absorbed_receipt_keeps_its_typed_prompt(refresh):  # noqa: F811
    seat, record, reading, order, handoff = watched(refresh, form='absorbed')
    assert delivery_hold.turn_identity(seat, record, reading, order, handoff.at) == reading.turn


def other_notice(seconds, uuid, parent):
    """A root callback of another background task, in the form the watch's own callback takes."""
    text = forms.completed_notice().replace(forms.TASK, 'synthother').replace(forms.CALL, 'toolu_OtherTask')
    return forms.row('user', seconds, forms.NEW, uuid=uuid, parentUuid=parent, promptSource='system',
                     rowSource='recorded', turnOrigin='task_notification', promptId=f'prompt-{uuid}',
                     turnPromptId=f'prompt-{uuid}', queueSkipAttachments=True,
                     origin=dict(kind='task-notification', producer='session-task', runId=f'run-{uuid}'),
                     message=dict(role='user', content=text))


def before_the_handoff(rows):
    """A different notice that reaches the seat after the delivery and opens a turn of its own before the handoff."""
    place = next(index for index, row in enumerate(rows) if row.get('uuid') == 'handoff-call')
    rows.insert(place, other_notice(1, 'other-notice', rows[place]['parentUuid']))
    rows[place + 1]['parentUuid'] = 'other-notice'


def after_the_close(rows):
    """A different notice that opens a later turn after the handoff's turn closed."""
    rows.append(other_notice(30, 'later-notice', rows[-1].get('uuid')))


@pytest.mark.parametrize('edit', [before_the_handoff, after_the_close], ids=['before the handoff', 'a later turn'])
def test_a_different_notice_that_opens_a_turn_ties_nothing(refresh, edit):  # noqa: F811
    seat, record, reading, order, handoff = watched(refresh, edit=edit)
    assert delivery_hold.turn_identity(seat, record, reading, order, handoff.at) == reading.turn
    assert reading.turn != identity(record, CALLBACK)


def test_a_reading_that_dates_the_input_elsewhere_ties_nothing(refresh):  # noqa: F811
    seat, record, reading, order, handoff = watched(refresh)
    reading.state.last_input_at = datetime.fromisoformat(forms.stamp(-4))  # the typed prompt's own time
    assert delivery_hold.turn_identity(seat, record, reading, order, handoff.at) == reading.turn


def test_the_publication_and_every_check_name_the_same_callback(refresh, monkeypatch):  # noqa: F811
    seat, record, reading, order, handoff = watched(refresh)
    monkeypatch.setattr(refresh.launch, 'start', 'synthetic-start', raising=False)
    monkeypatch.setattr(seat.harness, 'compactions', lambda _: reading)
    checked = compaction._posting_turn(seat, record, reading, order, handoff.at)
    assert checked['turn'] == identity(record, CALLBACK)
    published = dict(turn=checked, request=order.id)
    assert counted_reply.same_turn(seat, record, published, order, handoff)
    # The check of a publication that answers a request without its request at hand reads the former rule: it holds.
    assert not counted_reply.same_turn(seat, record, published)
    # A standalone self handoff's publication names no request and keeps the reading's own turn on both sides.
    own = dict(turn=compaction._posting_turn(seat, record, reading), request=None)
    assert own['turn']['turn'] == reading.turn and counted_reply.same_turn(seat, record, own, order, handoff)


def test_the_open_turn_at_publication_names_what_the_checks_name(refresh, monkeypatch):  # noqa: F811
    seat, record, reading, order, handoff = watched(refresh)
    monkeypatch.setattr(refresh.launch, 'start', 'synthetic-start', raising=False)
    opened = SimpleNamespace(reason=None, conversation=reading.conversation, turn=reading.turn,
                             state=SimpleNamespace(turn_open=True, last_input_at=reading.state.last_input_at))
    monkeypatch.setattr(seat.harness, 'compactions', lambda _: opened)
    seat.join = lambda: SimpleNamespace(record=record)
    posted = delivery_hold.open_turn(seat, order, handoff.at)
    assert posted == json.loads(json.dumps(compaction._posting_turn(seat, record, opened, order, handoff.at)))
    assert posted['turn'] == identity(record, CALLBACK)
    assert delivery_hold.open_turn(seat)['turn'] == reading.turn


def test_only_claude_has_the_receiving_reader(tmp_path):
    assert capabilities.receiving_turn_reader('claude') is claude_turn_end.receiving_turn
    assert capabilities.receiving_turn_reader('codex') is None
    seat = SimpleNamespace(harness=SimpleNamespace(name='codex'))
    reading = SimpleNamespace(turn='synthetic-turn')
    assert delivery_hold.turn_identity(seat, tmp_path / 'record.jsonl', reading, object(), object()) == 'synthetic-turn'


# -- the turn end the bound callback proves ----------------------------------------------------------------------

def callback(second, uuid, parent):
    """A root notice callback of the form the compaction history skips as no typed turn."""
    return root('user', second, uuid, parent, promptId=f'{uuid}-prompt', isMeta=False,
                origin=dict(kind='task-notification', producer='session-task', runId='synthetic-run'),
                message=dict(role='user', content=NOTICE))


def boundary(second, uuid, logical):
    """A compaction boundary: no parent, so nothing after it descends from an earlier prompt."""
    return root('system', second, uuid, None, subtype='compact_boundary', logicalParentUuid=logical,
                compactMetadata=dict(trigger='auto', preTokens=1000, postTokens=100))


def test_the_callbacks_turn_end_proves_where_the_earlier_prompts_holds(tmp_path):
    record = tmp_path / f'{SESSION}.jsonl'
    write_rows(record, [user_prompt(10, 'earlier', None), assistant(11, 'earlier-answer', 'earlier'),
                        end(12, 'earlier-end', 'earlier-answer'), boundary(20, 'boundary', 'earlier-end'),
                        callback(30, 'watch-callback', 'boundary'), assistant(31, 'answer', 'watch-callback'),
                        end(40, 'callback-end', 'answer'), last_prompt('callback-end'), dict(COST)])
    info = record.stat()

    def publication(uuid):
        return dict(record=str(record), file=[info.st_dev, info.st_ino], turn=identity(record, uuid),
                    input_at=stamp(30))

    found, why = claude_turn_end.counted_turn_end(record, publication('watch-callback'))
    assert why is None and found.started == datetime.fromisoformat(stamp(30))
    assert claude_turn_end.counted_turn_end(record, publication('earlier')) == (None, claude_turn_end.AFTER_END)
