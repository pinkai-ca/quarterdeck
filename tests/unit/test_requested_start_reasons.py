"""A requested start's pre-filing refusal names its first observation in the journal and the issuer's notice."""

from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, auto_refresh, break_alert, compaction, door, handoff_refresh, idle
from quarterdeck import pending, post, recovery, relaunch_intent, requested_start
from quarterdeck.harness.types import Screen, State


AT = datetime(2026, 1, 1, tzinfo=timezone.utc)
DETAIL = 'synthetic detail'
REST = Screen('', '', working=False)
READS = ('recovery', 'arm', 'recheck', 'delivery', 'lifecycle', 'refresh', 'handoff', 'caller', 'relaunch',
         'receipts', 'incoming', 'idle', 'final')


@pytest.mark.parametrize(('stage', 'value', 'word'), [
    ('arm', State(queue_error=DETAIL), 'task notification queue unresolved'),
    ('arm', State(queued=(DETAIL,)), 'input queued'),
    ('arm', None, 'composer unreadable'),
    ('arm', replace(REST, working=None), 'working state unknown'),
    ('arm', replace(REST, box=DETAIL), 'composer not empty'),
    ('arm', replace(REST, queued=1), 'screen shows queued input'),
    # Screen normalizes an unknown layout or startup without a positive work sign to working=None.
    # Arming checks that uncertainty first. A positive sign leaves the other observations reachable.
    ('arm', replace(REST, unknown=DETAIL), 'working state unknown'),
    ('arm', replace(REST, working=True, unknown=DETAIL), 'screen unknown'),
    ('arm', replace(REST, interruption=DETAIL), 'screen interrupted'),
    ('arm', replace(REST, starting=True), 'working state unknown'),
    ('arm', replace(REST, working=True, starting=True), 'program starting'),
    ('recovery', DETAIL, 'recovery held'),
    ('recheck', DETAIL, 'recovery held on recheck'),
    ('delivery', [DETAIL], 'delivery unsettled'),
    ('lifecycle', 'pending', 'lifecycle request pending'),
    ('lifecycle', 'unreadable', 'lifecycle request unreadable'),
    ('refresh', compaction.REFRESH_PENDING, 'refresh pending or unsettled'),
    ('refresh', compaction.REFRESH_UNREADABLE, 'refresh record unreadable'),
    ('refresh', compaction.LIFECYCLE_UNCERTAIN, 'request uncertain at refresh check'),
    ('refresh', DETAIL, 'refresh check held'),
    ('handoff', DETAIL, 'handoff lifecycle check held'),
    ('caller', DETAIL, 'caller request open or unreadable'),
    ('relaunch', True, 'relaunch pending'),
    ('receipts', None, 'post attempt unfinished'),
    ('receipts', 'pending', 'post receipt pending'),
    ('receipts', 'blind', 'post delivery blind'),
    ('receipts', 'queued', 'post delivery queued'),
    ('incoming', SimpleNamespace(id='other'), 'incoming work still waiting'),
    ('idle', 'record', 'idle record unavailable'),
    ('idle', 'identity', 'identity changed during idle check'),
    ('idle', 'error-unmeasured', 'idle check found an unmeasured error'),
    ('idle', 'turn-unknown', 'idle turn state unknown'),
    ('idle', 'turn-open', 'idle check found an open turn'),
    ('idle', 'queue-unknown', 'idle queue state unknown'),
    ('idle', 'queue-pending', 'idle check found queued input'),
    ('idle', 'queue-unrecorded', 'idle check found unrecorded queued input'),
    ('idle', 'input-unknown', 'idle input state unknown'),
    ('idle', 'tools-unknown', 'idle tool state unknown'),
    ('idle', 'tools-pending', 'idle check found pending tools'),
    ('idle', 'completion', 'idle check lacks a recorded completion'),
    ('idle', 'other', 'idle check inconclusive'),
    ('final', None, 'final screen unavailable'),
    ('final', replace(REST, working=True), 'final screen shows work'),
    ('final', replace(REST, working=None), 'final working state unknown'),
    ('final', replace(REST, unknown=DETAIL), 'final working state unknown'),
    ('final', replace(REST, starting=True), 'final working state unknown'),
    # The final check also stops on working=True. Only independent stub fields can exercise
    # these two later reporting branches while the real Screen normalizes both combinations.
    ('final', SimpleNamespace(**(vars(REST) | dict(unknown=DETAIL))), 'final screen unknown'),
    ('final', replace(REST, interruption=DETAIL), 'final screen interrupted'),
    ('final', SimpleNamespace(**(vars(REST) | dict(starting=True))), 'final screen shows startup'),
    ('final', replace(REST, box=DETAIL), 'final composer not proved empty'),
    ('final', replace(REST, queued=1), 'final screen shows queued input'),
])
def test_first_refusal_reaches_the_requester(tmp_path, monkeypatch, stage, value, word):
    seat = SimpleNamespace(name='worker', ship=SimpleNamespace(runtime=tmp_path), session=SimpleNamespace(human=False),
                           spec=SimpleNamespace(up=True, refresh=True, role='worker'))
    order = SimpleNamespace(kind='order', id='request', sender='systems', to=seat.name)
    handoff = SimpleNamespace(kind='order', id='handoff', sender=seat.name, to=seat.name, at=AT)
    report = SimpleNamespace(kind='report', id='report', sender=seat.name, to=post.SHIP, re=order.id, body=DETAIL)
    messages = {item.id: item for item in (order, handoff, report)}
    store = SimpleNamespace(replies=lambda request: [handoff, report], get=messages.__getitem__)
    state = value if isinstance(value, State) else State()
    reading = SimpleNamespace(state=state, complete=True)
    monkeypatch.setattr(post, 'admission', lambda *args: nullcontext())
    monkeypatch.setattr(requested_start, 'request', lambda *args: order)
    monkeypatch.setattr(auto_refresh, '_used', lambda *args: False)
    monkeypatch.setattr(compaction, 'current', lambda seat: (None, reading, None))
    monkeypatch.setattr(compaction, 'lapse_block', lambda *args: None)
    monkeypatch.setattr(requested_start, 'proof', lambda *args, **kwargs: (report, handoff, None))
    monkeypatch.setattr(requested_start, '_displacement', lambda *args, **kwargs: ('none', None))

    reads = []

    def observe(name, default=None):
        reads.append(name)
        return value if name == stage else default

    def screen():
        current = observe('final' if 'arm' in reads else 'arm', REST)
        return REST if isinstance(current, State) else current

    def idle_reading(seat, *, observe):
        reads.append('idle')
        held = idle.Hold(value, DETAIL) if stage == 'idle' else None
        observe('record', hold=held)
        return idle.Reading(state, held)

    monkeypatch.setattr(door, 'Door', lambda seat: SimpleNamespace(screen=screen))
    monkeypatch.setattr(recovery, 'held', lambda seat: observe('recheck' if 'recovery' in reads else 'recovery'))
    monkeypatch.setattr(pending, 'active', lambda seat: observe('delivery'))
    monkeypatch.setattr(compaction, 'lifecycle_reading', lambda *args, **kwargs: observe('lifecycle'))
    monkeypatch.setattr(compaction, 'refresh_hold', lambda seat: observe('refresh'))
    monkeypatch.setattr(handoff_refresh, 'lifecycle_hold', lambda seat: observe('handoff'))
    monkeypatch.setattr(handoff_refresh, 'open_caller_request', lambda *args: observe('caller'))
    monkeypatch.setattr(relaunch_intent, 'pending', lambda seat: observe('relaunch'))
    attempts = SimpleNamespace(latest=lambda name: {'first': 'delivered', 'next': observe('receipts', 'delivered')},
                               undelivered=lambda *args: [order, observe('incoming', order)])
    monkeypatch.setattr(post, 'Attempts', lambda runtime: attempts)
    monkeypatch.setattr(post, 'Store', lambda runtime: store)
    monkeypatch.setattr(idle, 'reading', idle_reading)

    assert requested_start.step(seat, store, now=AT) is None
    journal = requested_start.load(tmp_path, seat.name)
    assert journal['decided'] == dict(request=order.id, outcome='refused') and journal['filed'] is None
    assert journal['told']['word'] == word and word in break_alert.fixed()
    assert DETAIL not in requested_start.path(tmp_path, seat.name).read_text()

    notices = []

    def notice(service, name, human, key, body, **opts):
        notices.append((key, body, opts['channel'], opts['initial']))

    monkeypatch.setattr(alarms, 'notify', notice)
    break_alert.requested(SimpleNamespace(runtime=tmp_path, store=store), seat)
    [(key, body, channel, recipients)] = notices
    assert (key['word'], channel, recipients) == (word, 'requested', [order.sender])
    assert f'was refused ({word})' in body and DETAIL not in body
    assert requested_start.step(seat, store, now=AT) is None
    # The first arm reads both recovery and screen before deciding. No second pass repeats any observation.
    assert reads == list(READS[:max(2, READS.index(stage) + 1)])
