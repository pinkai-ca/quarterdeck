"""Synthetic terminal and ACP rows. Exercise admission, retirement and carriage without a real program."""

from dataclasses import replace
from datetime import timedelta
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from quarterdeck import (idle, pending, pool_plan, post, program_holds, provenance, quota, record_owner, request_queue,
                         seat as seatmod, service, ship, trusted_files, watch)
from quarterdeck.door import Door
from quarterdeck.harness import grok_record, grok_screen
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.grok import GrokHarness
from quarterdeck.harness.synthetic_record import CodexShape
from quarterdeck.seat import Launched, Seat
from quarterdeck.tmux import Pane
from .test_cross_program_failover import handoff_on_last_turn, usage


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
ROWS = (
    '  ┃',
    '  ┃  You hit your weekly limit.',
    '  ┃',
    '  ┃',
    '  ┃  1 (○) Upgrade tier      Upgrade to a higher tier for more usage',
    '  ┃  2 (○) Buy more credits  Purchase credits to keep using Grok Build',
    '  ┃  3 (○) Try Again         Resubmit the last prompt once you have usage again',
    '  ┃',
    '  ┃  ↑/↓ navigate · y copy'.ljust(301) + 'Enter:submit',
    '  ┃',
    '',
    '  Tab:next answer  │  Esc:scrollback  │  Shift+x:dismiss',
    '',
)


def frame(rows=ROWS, above='invented transcript'):
    return '\n'.join([above, *[''] * 10, *(line.ljust(319) for line in rows)]) + '\n'


PANE = Pane('%1', 'crew', 'worker', 101, 319, 24, False, False, None)


def launch():
    return Launched('%1', 101, (post.now() - timedelta(minutes=3)).isoformat(),
                    'first', None, ['grok'], '1.0.77', 'grok', start='1')


def dialog(text, pane, current):
    match = grok_screen.weekly_dialog(grok_screen.read(text), pane, lambda: current)
    if match is None:
        return None
    limit, snapshot = match
    assert snapshot is current
    return limit


@pytest.mark.parametrize('index', range(len(ROWS)))
def test_each_row_has_to_be_in_position(index):
    rows = list(ROWS)
    rows[index] += 'x'
    assert dialog(frame(rows), PANE, launch()) is None


@pytest.mark.parametrize('text', [
    frame(ROWS[1:]), frame(ROWS[:-1]), frame(ROWS[:4] + ROWS[5:7] + ROWS[4:5] + ROWS[7:]),
    frame().replace('weekly limit.', 'weekly limit?'), frame().replace('Shift+x', 'Esc'),
    frame().replace('1 (○)', '1 (●)'), frame().replace(' Enter:submit', 'Enter:submit'),
    frame().replace('You hit your weekly limit.', 'Upgrade to a higher tier'),
    frame().replace('  ┃', '❯ ┃'), frame() + 'new activity\n', frame() + '\n',
    frame(('  ╰── Weekly limit left: 0% · Grok 4 (high) · always-approve ─╯',)),
    frame(('  │ ❯ You hit your weekly limit.', '  ╰── Grok 4 (high) · always-approve ─╯')),
])
def test_near_matches_scrollback_and_composer_text_do_not_prove_a_limit(text):
    assert dialog(text, PANE, launch()) is None


def test_geometry_and_live_version_belong_to_the_dialog():
    current = launch()
    for pane in (replace(PANE, width=320), replace(PANE, height=25), replace(PANE, in_mode=True),
                 replace(PANE, dead=True), replace(PANE, pid=102), replace(PANE, id='%2')):
        assert dialog(frame(), pane, current) is None
    for other in (None, replace(current, version=None), replace(current, version='1.0.78'),
                  replace(current, harness=None)):
        assert dialog(frame(), PANE, other) is None
    styled = frame().replace('weekly', '\x1b[1mweekly\x1b[0m')
    assert dialog(styled, PANE, current).quota == 'weekly limit reached'


def event(kind, **fields):
    return dict(sessionUpdate=kind, **fields)


def conversation():
    return [
        event('user_message_chunk', content=dict(type='text', text='synthetic question')),
        event('tool_call', toolCallId='one', title='work', status='in_progress'),
        event('auto_compact_started', context_window=2048, percentage=80, tokens_used=1639, reason='synthetic'),
        event('compaction_checkpoint', checkpoint_file='never-open', checkpoint_id='sample', created_at='synthetic',
              prompt_index_at_compaction=0, schema_version=1),
        event('auto_compact_completed', elapsed_ms=37, tokens_after=1024, tokens_before=1639, summary_preview=None),
        event('tool_call_update', toolCallId='one', status='completed'),
        event('turn_completed', prompt_id='p'),
    ]


def write(record, events, *, append=False, start=None):
    start = start or int(post.now().timestamp()) - 90
    with record.open('a' if append else 'w') as stream:
        for i, update in enumerate(events):
            if isinstance(update, str):
                stream.write(update + '\n')
            else:
                stream.write(json.dumps(dict(method='session/update', timestamp=start+i,
                                             params=dict(sessionId=record.parent.name, update=update))) + '\n')


def test_incremental_reader_keeps_the_tool_and_the_ordinary_reading(tmp_path):
    record = tmp_path / 'updates.jsonl'
    updates = conversation()
    at = int(post.now().timestamp()) - 90
    for i, update in enumerate(updates):
        write(record, [update], append=True, start=at+i)
        state, turns = grok_record.LimitReader.read(record)
        if 1 <= i <= 4:
            assert [tool.name for tool in state.active_tools] == ['work']
        if i in (2, 3):
            assert state.pending_tools is None
        if i == 4:
            assert state.pending_tools == ('work',)
        if i < 6:
            assert idle.check(state) is not None
    assert idle.check(state) is None and len(turns) == 1
    ordinary, billed = grok_record.Reader.read(record)
    assert ordinary.pending_tools is None and billed == turns
    assert turns[0].tools[0].seconds == 4
    write(record, [event('user_message_chunk', content=dict(type='text', text='later'))],
          append=True, start=at+7)
    assert grok_record.LimitReader.read(record)[0].turn_open


def test_six_compactions_on_live_tools_give_the_same_full_and_incremental_proof(tmp_path):
    incremental, full = tmp_path / 'updates.jsonl', tmp_path / 'whole.jsonl'
    sample = conversation()
    rows = []
    for turn, count in enumerate((1, 200, 200, 100, 100, 100, 68)):
        rows.append(sample[0])
        for n in range(count):
            key = f'call-{turn}-{n}'
            rows.append(dict(sample[1], toolCallId=key))
            if (turn == 1 and n < 5) or (turn == 2 and n == 0):
                rows.extend(sample[2:5])
            rows.append(dict(sample[5], toolCallId=key))
        rows.append(dict(sample[6], prompt_id=f'turn-{turn}'))
    start = int(post.now().timestamp()) - len(rows) - 1
    write(full, rows, start=start)
    for i in range(0, len(rows), 101):
        write(incremental, rows[i:i+101], start=start+i, append=True)
        state, turns = grok_record.LimitReader.read(incremental)
    whole, completed = grok_record.LimitReader.read(full)
    assert turns == completed and len(turns) == 7
    assert sum(len(t.tools) for t in turns) == 769
    assert all(c.failed is False for t in turns for c in t.tools)
    assert idle.check(whole) is None and idle.check(state) is None
    assert grok_record.Reader.read(incremental)[0].pending_tools is None


@pytest.mark.parametrize('index,field,value', [
    (2, 'percentage', True), (2, 'reason', 5), (2, 'extra', 'unexpected'),
    (3, 'schema_version', '1'), (3, 'checkpoint_id', None), (3, 'created_at', 123),
    (4, 'summary_preview', 'preview'), (4, 'tokens_after', False), (4, 'tokens_before', 1.5),
    (5, 'toolCallId', 'different'), (5, 'title', 'other'), (5, 'status', 'cancelled'),
])
def test_an_inexact_update_never_settles_work(tmp_path, index, field, value):
    rows = conversation()
    rows[index][field] = value
    record = tmp_path / 'updates.jsonl'
    write(record, rows)
    assert idle.check(grok_record.LimitReader.read(record)[0])


@pytest.mark.parametrize('change', [
    lambda r: r[1:], lambda r: r[:-1], lambda r: r[:1] + r[2:], lambda r: r[:5] + r[6:],
    lambda r: r[:2] + r[3:], lambda r: r[:3] + r[4:], lambda r: r[:4] + r[5:],
    lambda r: r[:3] + [event('plan')] + r[3:], lambda r: r[:4] + [''] + r[4:],
    lambda r: r[:3] + ['{'] + r[3:], lambda r: r[:1] + [event('unknown')] + r[1:],
    lambda r: r + [event('unknown')], lambda r: r + [event('tool_call_update', toolCallId='one', status='failed')],
    lambda r: r[:2] + [event('tool_call', title='extra', toolCallId='two')] + r[2:],
    lambda r: r[:1] + r, lambda r: [event('retry_state')], lambda r: r + [''],
    lambda r: r + [event('agent_message_chunk')], lambda r: r + [r[1]],
    lambda r: r[:1] + [r[5]] + r[1:],
])
def test_unproved_conversations_stay_held(tmp_path, change):
    record = tmp_path / 'updates.jsonl'
    write(record, change(conversation()))
    assert idle.check(grok_record.LimitReader.read(record)[0])


@pytest.fixture
def route(tmp_path, monkeypatch):
    (tmp_path / 'ship.toml').write_text('''[ship]
name="synthetic"
[pools.first]
provider="xai"
[pools.second]
provider="openai"
[pools.third]
provider="openai"
[sessions.crew]
[seats.worker]
session="crew"
harness="grok"
model="synthetic-source"
pool=["first", {pool="second",harness="codex",model="synthetic-target"}, {pool="third",harness="codex",model="other"}]
''')
    vessel = ship.load(tmp_path)
    live = SimpleNamespace(pane=PANE, screen=frame(), launches=[], retired=[])
    def retire(ident, *, expected_pid):
        live.retired.append((ident, expected_pid))
        live.pane = None

    def forbidden(*args, **kwargs):
        pytest.fail('no keys, paste, program probe or provider read')

    tmux = SimpleNamespace(pane=lambda ident: live.pane if live.pane and live.pane.id == ident else None,
                           capture=lambda *args, **kwargs: live.screen, kill_window=retire,
                           keys=forbidden, paste=forbidden)
    seat = Seat(vessel, vessel.seat('worker'), tmux)
    seat.trusted.mkdir(parents=True, exist_ok=True)
    start = launch()
    replace(start, provider_route=provenance.provider_route(seat.pool)).write(seat.trusted / 'launch.json')
    identity = UUID(int=(int((post.now().timestamp()-100)*1000) << 80) | (7 << 76) | (2 << 62) | 1)
    record = seat.home / 'sessions' / 'sample' / str(identity) / 'updates.jsonl'
    record.parent.mkdir(parents=True)
    write(record, conversation())
    (seat.trusted / trusted_files.RECORD).write_text(str(record))
    record_owner.register(seat.trusted, record, 'grok')
    assert seat.record() == record

    def open_window(argv, env, path, attempt=None):
        live.launches.append(argv)
        new = CodexShape(seat.home, tmp_path, 'synthetic-target', seat.spec.model)
        new.begin('new input', seat.spec.model, 'high')
        new.end('new answer')
        live.pane = replace(PANE, id='%2', pid=102)
        live.screen = ''
        return live.pane

    monkeypatch.setattr(seat, '_open_window', open_window)
    monkeypatch.setattr(seat, '_survives', lambda *a: None)
    monkeypatch.setattr(seatmod.shutil, 'which', lambda *a, **kw: '/usr/bin/sh')
    monkeypatch.setattr(seatmod, 'process_start', lambda pid: str(pid))
    monkeypatch.setattr(seatmod, 'process_alive', lambda pid, start: False)
    monkeypatch.setattr(service, 'seats', lambda *a: [seat])
    monkeypatch.setattr(service.machine, 'processes', lambda: {})
    monkeypatch.setattr(CodexHarness, 'version', lambda self: 'synthetic')
    monkeypatch.setattr(CodexHarness, 'screen', lambda *a: grok_screen.Screen('', '', working=False))
    monkeypatch.setattr(GrokHarness, 'version', forbidden)
    for adapter in (GrokHarness, CodexHarness):
        monkeypatch.setattr(adapter, 'usage', forbidden)
    monkeypatch.setattr(GrokHarness, 'usage_in_home', forbidden)
    monkeypatch.setattr(quota, 'refresh', lambda *a: None)
    monkeypatch.setattr(quota, 'refresh_declared', lambda *a: None)
    svc = service.Service(vessel, tmux)
    usage(svc, 'second', 0.1)
    usage(svc, 'third', 0.1)
    live.svc, live.seat, live.record = svc, seat, record
    yield live
    svc.ledger.close()


def request(r, *, departure='limit'):
    data = dict(seat=r.seat.name, pool='second', departure=departure, origin=request_queue.launch_binding(r.seat))
    return request_queue.enqueue(r.svc.runtime, 'select', data)


def unmoved(r):
    assert r.seat.pool.name == 'first' and r.pane == PANE
    assert not r.launches and not r.retired
    assert not hasattr(r.seat, '_pool_recheck')


def moved(r, target='second'):
    assert r.seat.pool.name == target and r.seat.launched().pool == target
    assert r.seat.launched().harness == 'codex' and r.seat.launched().resume is None
    assert len(r.launches) == 1 and r.retired == [('%1', 101)]
    assert not hasattr(r.seat, '_pool_recheck')


def test_nonweekly_frames_do_not_read_the_launch(route, monkeypatch):
    door = Door(route.seat)
    read_launch = Mock(wraps=route.seat.launched)
    monkeypatch.setattr(route.seat, 'launched', read_launch)
    for pane, text in ((replace(PANE, width=112), 'ordinary'),
                       (PANE, frame().replace('Shift+x:dismiss', 'Shift+x:dismis?')),
                       (PANE, frame(ROWS[:-1])), (PANE, '\x1b[8m' + frame())):
        assert door.read_frame(pane, text).quota is None
    read_launch.assert_not_called()


@pytest.mark.parametrize('changed_pool', [False, True])
def test_weekly_frame_decodes_once_and_uses_one_launch_for_pool_selection(route, monkeypatch, changed_pool):
    door = Door(route.seat)
    selection = route.seat.trusted / trusted_files.POOL
    assert route.seat.spec.pool_choices and not selection.exists()
    if changed_pool:
        selection.write_text('second')
    read_launch = Mock(wraps=route.seat.launched)
    decode = Mock(wraps=grok_screen.characters)
    monkeypatch.setattr(route.seat, 'launched', read_launch)
    monkeypatch.setattr(grok_screen, 'characters', decode)
    text = frame().replace('weekly', '\x1b[1mweekly\x1b[0m')
    screen = door.read_frame(PANE, text)
    decode.assert_called_once_with(text)
    read_launch.assert_called_once_with()
    assert screen.quota == (None if changed_pool else 'weekly limit reached')


def test_door_and_status_are_live_only_and_do_not_treat_it_as_a_choice(route):
    r = route
    door = Door(r.seat)
    screen = door.screen()
    assert screen.box is None and screen.working is None and not idle.at_rest(screen)
    reading, human = door.human_obstruction()
    assert not reading.open and human is None
    assert reading.reason == 'first weekly limit reached · reset unknown'
    assert reading.clears == 'quota reset or another pool'
    assert door.deliver('synthetic delivery').result == 'withheld'
    assert r.seat.harness.quota_wall(screen.quota, post.now()).resets_at is None
    quota.observe_screen(r.svc.ledger, r.seat, screen, r.seat.launched())
    assert not r.svc.ledger.quota.events()
    held, unknown, moves = watch.limit_state(r.svc.ship, [r.seat])
    assert not held and not unknown
    assert 'weekly limit reached' in moves[0] and 'next eligible pool second' in moves[0]
    r.screen = frame().replace('Shift+x:dismiss', 'Esc:dismiss')
    assert watch.limit_state(r.svc.ship, [r.seat]) == ([], [], [])
    r.svc.failover()
    unmoved(r)


def test_automatic_move_carries_open_work_once_without_an_answer_key(route, monkeypatch):
    from quarterdeck import process_tree
    r = route
    monkeypatch.setattr(process_tree, 'observe', lambda: None)
    order = r.svc.store.new('order', 'sender', 'worker', 'synthetic open work')
    before = r.record.read_bytes()
    r.svc.failover()
    unmoved(r)
    handoff = handoff_on_last_turn(r.seat)
    r.svc.failover()
    r.svc.failover()
    moved(r)
    assert r.record.read_bytes() == before
    assert pool_plan.read(r.seat).departure == dict(home='grok', away='codex', reason='limit')
    assert handoff.id in r.launches[0][-1]
    assert order.id in r.launches[0][-1]
    assert [a.result for a in r.svc.attempts.for_message(order.id)] == ['launch']
    assert watch.limit_state(r.svc.ship, [r.seat]) == ([], [], [])


def test_next_eligible_or_hold_without_room(route):
    r = route
    handoff_on_last_turn(r.seat)
    usage(r.svc, 'second', 1)
    usage(r.svc, 'third', 1)
    r.svc.failover()
    unmoved(r)
    held, _, moves = watch.limit_state(r.svc.ship, [r.seat])
    assert held == ['worker'] and 'no eligible destination' in moves[0]
    usage(r.svc, 'third', 0.1)
    r.svc.failover()
    moved(r, 'third')


def test_waiting_selection_keeps_its_place_until_native_completion(route):
    r = route
    write(r.record, conversation()[:-1])
    choice = request(r)
    r.svc.requests()
    assert request_queue.metadata(choice)['select_wait']
    assert 'turn' in request_queue.pending(r.svc.runtime)[0]['reason']
    write(r.record, conversation()[-1:], append=True, start=int(post.now().timestamp())-5)
    r.svc.failover()
    unmoved(r)
    assert choice.exists()
    r.svc.requests()
    r.svc.failover()
    moved(r)
    assert not choice.exists() and not request_queue.pending(r.svc.runtime)
    plan = pool_plan.read(r.seat)
    assert plan.saved == 'second'
    assert plan.departure == dict(home='grok', away='codex', reason='limit')


@pytest.mark.parametrize('departure', ['limit', 'safeguard'])
def test_selection_arrives_during_automatic_admission(route, monkeypatch, departure):
    r = route
    handoff = handoff_on_last_turn(r.seat)
    original = r.seat._admit_transition
    queued = []

    def concurrent():
        assert post.admission_owner(r.svc.runtime, 'worker') is None
        queued.append(request(r, departure=departure))
        return original()

    monkeypatch.setattr(r.seat, '_admit_transition', concurrent)
    r.svc.failover()
    unmoved(r)
    [choice] = queued
    assert request_queue.load(choice)['pool'] == 'second' and not choice.with_suffix('.done').exists()
    assert pool_plan.read(r.seat) == pool_plan.Plan()
    monkeypatch.setattr(r.seat, '_admit_transition', original)
    r.svc.requests()
    moved(r)
    assert not choice.exists() and not request_queue.pending(r.svc.runtime)
    assert choice.with_suffix('.done').read_text().startswith('worker moved to second from first at its limit')
    expected = dict(home='grok', away='codex', reason=departure)
    assert pool_plan.read(r.seat) == pool_plan.Plan('second', departure=expected)
    assert handoff.id in r.launches[0][-1]
    r.svc.failover()
    moved(r)


@pytest.mark.parametrize('when', ['before', 'final'])
def test_selection_waits_if_the_held_reply_is_no_longer_current(route, monkeypatch, when):
    from quarterdeck import delivery_hold
    r = route
    handoff = handoff_on_last_turn(r.seat)
    choice = request(r)
    original = r.seat._final_down_binding
    bindings = []

    def changed(launch):
        bindings.append(launch)
        assert r.seat.bound_handoff == handoff.id
        monkeypatch.setattr(r.seat, 'newest_handoff', lambda *args, **kwargs: None)
        original(launch)

    monkeypatch.setattr(r.seat, '_final_down_binding', changed)
    if when == 'before':
        monkeypatch.setattr(r.seat, 'newest_handoff', lambda *args, **kwargs: None)
    r.svc.requests()
    assert len(bindings) == (1 if when == 'final' else 0)
    unmoved(r)
    assert choice.exists() and request_queue.metadata(choice)['select_wait']
    assert not choice.with_suffix('.done').exists() and pool_plan.read(r.seat) == pool_plan.Plan()
    held = delivery_hold.active(r.svc.runtime, r.svc.store, r.seat.name, now=post.now())
    assert delivery_hold.published_reply(held) == handoff.id


@pytest.mark.parametrize('change', ['replaced', 'gone', 'gone after proof'])
def test_selection_keeps_its_initial_publication_through_final_admission(route, monkeypatch, change):
    from quarterdeck import delivery_hold, subscription_break
    r = route
    handoff = handoff_on_last_turn(r.seat)
    choice = request(r)
    launch = r.seat.launched()
    original = r.seat._final_down_binding
    active = delivery_hold.active
    current = subscription_break.current
    seen = []

    def changed(old):
        assert old == launch and r.seat.bound_handoff == handoff.id
        assert post.admission_owner(r.svc.runtime, 'worker') is not None
        held = active(r.svc.runtime, r.svc.store, 'worker', now=post.now())
        assert delivery_hold.published_reply(held) == handoff.id
        seen.append(old)
        # Vary the reading at the last check without changing or releasing the actual hold.
        with monkeypatch.context() as patch:
            if change == 'replaced':
                other = r.svc.store.prepare('order', 'worker', 'worker', 'replacement', re=handoff.re)
                publication = dict(held, handoff=other.id, digest=delivery_hold.digest(other))
                patch.setattr(delivery_hold, 'active', lambda *a, **k: dict(held, publication=publication))
            elif change == 'gone':
                patch.setattr(delivery_hold, 'active', lambda *a, **k: None)
            else:
                def last_proof(*args, **kwargs):
                    assert current(*args, **kwargs) == handoff.id
                    patch.setattr(delivery_hold, 'active', lambda *a, **k: None)
                    return handoff.id
                patch.setattr(subscription_break, 'current', last_proof)
            original(old)

    monkeypatch.setattr(r.seat, '_final_down_binding', changed)
    r.svc.requests()
    assert seen == [launch] and r.seat.launched() == launch
    unmoved(r)
    assert choice.exists() and not choice.with_suffix('.done').exists()
    assert request_queue.metadata(choice)['select_wait']
    [waiting] = request_queue.pending(r.svc.runtime)
    assert waiting['id'] == choice.stem and 'handoff changed during the move' in waiting['reason']
    assert pool_plan.read(r.seat) == pool_plan.Plan()
    assert delivery_hold.published_reply(active(r.svc.runtime, r.svc.store, 'worker', now=post.now())) == handoff.id


@pytest.mark.parametrize('requested', [False, True])
@pytest.mark.parametrize('change', ['input', 'dialog', 'destination', 'identity', 'pending'])
def test_final_evidence_change_preserves_old_window(route, monkeypatch, change, requested):
    r = route
    if requested:
        choice = request(r)
    else:
        handoff_on_last_turn(r.seat)
    original = r.seat._final_down_binding
    seen = []

    def changed(launched):
        assert post.admission_owner(r.svc.runtime, 'worker') is not None
        seen.append(launched)
        if change == 'input':
            write(r.record, conversation()[:1], append=True)
        elif change == 'dialog':
            r.screen = frame().replace('weekly limit', 'other limit')
        elif change == 'destination':
            usage(r.svc, 'second', 1)
        elif change == 'identity':
            replace(launched, version='other').write(r.seat.trusted / 'launch.json')
        else:
            monkeypatch.setattr(pending, 'active', lambda seat: [object()])
        original(launched)

    monkeypatch.setattr(r.seat, '_final_down_binding', changed)
    if requested:
        r.svc.requests()
        assert choice.exists() and request_queue.metadata(choice)['select_wait']
    else:
        r.svc.failover()
    assert len(seen) == 1
    unmoved(r)


@pytest.mark.parametrize('bad', ['missing', 'unknown', 'old', 'incomplete', 'tool', 'queued', 'open', 'retry'])
def test_no_covered_composer_allowance_without_settlement(route, bad):
    r = route
    rows = conversation()
    if bad == 'missing':
        r.record.rename(r.record.with_suffix('.absent'))
        (r.seat.trusted / trusted_files.RECORD).write_text('')
    elif bad == 'unknown':
        write(r.record, rows + [event('future_event')])
    elif bad == 'old':
        write(r.record, rows, start=int(post.now().timestamp())-1000)
    elif bad == 'incomplete':
        r.record.write_bytes(r.record.read_bytes().rstrip(b'\n'))
    elif bad == 'tool':
        write(r.record, rows[:5] + rows[6:])
    elif bad == 'queued':
        r.screen = frame(above='   ▾ Queued 1')
    elif bad == 'open':
        write(r.record, rows[:-1])
    else:
        write(r.record, [event('retry_state')])
    r.svc.failover()
    unmoved(r)
    assert r.svc.select_request(r.seat, 'second', {'departure': 'limit'}) is None
    unmoved(r)


@pytest.mark.parametrize('result', ['blind', 'pending', 'queued', 'uncertain', 'unknown'])
def test_acknowledgement_cannot_settle_an_attempt(route, result):
    r = route
    order = r.svc.store.new('order', 'sender', 'worker', 'synthetic task')
    attempt = r.svc.attempts.open(order, 'worker', '%1', 101, r.seat.launched().at)
    r.svc.attempts.close(attempt, result, 'synthetic')
    r.svc.store.new('ack', 'worker', 'sender', 'claimed', re=order.id)
    r.svc.failover()
    unmoved(r)
    assert [a.result for a in r.svc.attempts.for_message(order.id)] == [result]


def test_record_receipt_and_journal_settle_before_move(route):
    r = route
    order = r.svc.store.new('order', 'sender', 'worker', 'synthetic receipt')
    attempt = r.svc.attempts.open(order, 'worker', '%1', 101, r.seat.launched().at)
    payload = post.typed([order])
    proof = pending.Proof.begin(r.seat, attempt, payload)
    since = post.now() - timedelta(seconds=60)
    proof.save(phase='submitted', shown=payload, since=since.isoformat())
    r.svc.attempts.close(attempt, 'pending', 'synthetic')
    rows = conversation()
    rows[0]['content']['text'] = payload
    write(r.record, rows, start=int(since.timestamp())+5)
    handoff_on_last_turn(r.seat)
    r.svc.failover()
    unmoved(r)
    assert proof.confirmed(r.seat) == 'delivered'
    r.svc.reconcile()
    assert r.svc.attempts.latest('worker')[order.id] == 'delivered'
    r.svc.failover()
    moved(r)
    assert len([a for a in r.svc.attempts.for_message(order.id) if a.result == 'delivered']) == 1
    assert payload not in r.launches[0][-1]


def test_program_hold_keeps_both_routes_waiting(route):
    r = route
    program_holds.act(r.svc, dict(caller_kind='terminal', seat='worker', action='set',
                                  reason='synthetic hold', until=(post.now() + timedelta(hours=1)).isoformat()))
    r.svc.failover()
    unmoved(r)
    choice = request(r)
    r.svc.requests()
    assert choice.exists() and request_queue.metadata(choice)['select_wait']
    unmoved(r)
    program_holds.act(r.svc, dict(caller_kind='terminal', seat='worker', action='lift'))
    r.svc.requests()
    moved(r)


def test_later_request_cannot_lose_to_a_previously_observed_dialog(route, monkeypatch):
    r = route
    handoff_on_last_turn(r.seat)
    original = r.seat._final_down_binding
    from quarterdeck import compaction
    check = compaction.lifecycle_pending

    def conflict(launched):
        # Publication cannot take owned admission. Exercise the last conflict reading itself.
        with monkeypatch.context() as patch:
            patch.setattr(compaction, 'lifecycle_pending', lambda *args, **kwargs: True)
            original(launched)

    monkeypatch.setattr(r.seat, '_final_down_binding', conflict)
    r.svc.failover()
    unmoved(r)
    assert compaction.lifecycle_pending is check
    assert 'request' in watch.limit_state(r.svc.ship, [r.seat])[2][0]


def test_current_choice_without_room_waits_instead_of_moving_to_another_pool(route):
    r = route
    usage(r.svc, 'second', 1)
    choice = request(r)
    r.svc.requests()
    assert choice.exists() and request_queue.metadata(choice)['select_wait']
    r.svc.failover()
    unmoved(r)
    usage(r.svc, 'second', 0.1)
    r.svc.requests()
    r.svc.failover()
    moved(r)


def test_complete_turn_without_compaction_and_input_waiting_at_the_door(route):
    r = route
    rows = conversation()
    write(r.record, [rows[0], rows[-1]])
    request_queue.enqueue(r.svc.runtime, 'type', dict(seat='worker', text='synthetic pending input'))
    r.svc.failover()
    unmoved(r)
    assert 'request' in watch.limit_state(r.svc.ship, [r.seat])[2][0]
