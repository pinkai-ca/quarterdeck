"""Generated plain and framed screens, native turns and process trees. No live process or pane reads."""

from copy import copy
from dataclasses import replace
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import box_text_frames, compaction, handoff_refresh, idle, post, provenance
from quarterdeck.door import Door
from quarterdeck.harness import codex, codex_census as census, codex_screen_forms as forms
from quarterdeck.harness.types import ActiveTool, Screen
from tests.compaction_shapes import AT
from .test_crew_ready_at_break import answered, asked, crew, filed, posted, threshold  # noqa: F401


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
SIZES = [(318, 71), (319, 77)]
HZ = os.sysconf('SC_CLK_TCK')


def frame(size, count=0):
    width, height = size
    p = height - 4
    rows = [' '] * height
    rows[p] = '› ' + codex.PLACEHOLDER
    rows[-1] = codex.UNFRAMED_FOOTER.ljust(width - 25) + '⚠ 1 warning · v2 in view'
    if count is None:  # before input
        rows[p-3] = '  ' + 'x' * 17
        rows[-2] = '  GPT-6.3 Astra high · ~/'.ljust(86, 'x')
        start = p-1
    else:
        rows[16:19] = ['▸ Worked for 21s • 1:27 PM', ' ', '• Synthetic done']
        rows[p-11] = ' ' * 19
        rows[p-3] = forms.BACKGROUND_180_COUNTS.get(count, '')
        rows[-2] = '  GPT-6.3 Astra high · ~/generated · '.ljust(109, 'x')
        start = p-9
    for i in range(start, height-1):
        rows[i] = rows[i].ljust(width)
    return '\n'.join(rows) + '\n'


def process(root, pid, ppid, tick, image=None):
    folder = root / str(pid)
    task = folder / 'task' / str(pid)
    task.mkdir(parents=True, exist_ok=True)
    (folder / 'stat').write_text(f'{pid} (generated) S {ppid} ' + '0 ' * 17 + str(tick))
    (task / 'children').write_text('')
    if image:
        (folder / 'exe').symlink_to(image)


def thread(root, pid, tid, children=''):
    path = root / str(pid) / 'task' / str(tid)
    path.mkdir(exist_ok=True)
    (path / 'children').write_text(children)


def scene(w, size, tmp_path, monkeypatch):
    bundle = tmp_path / 'package'
    program, host = bundle / 'bin/codex', bundle / 'bin/codex-code-mode-host'
    program.parent.mkdir(parents=True)
    program.touch()
    host.touch()
    root = tmp_path / 'processes'
    process(root, 123, 10, 1, program)
    thread(root, 123, 124)
    monkeypatch.setattr(census, '_PROC', root)
    offset = int(AT.timestamp()) * 10**9
    monkeypatch.setattr(census, '_clock', lambda: (90 * 10**9, offset - 100, offset + 100))
    seat = w.seat
    monkeypatch.setattr(seat.harness, 'program_pin', SimpleNamespace(bundle=bundle, path=program), raising=False)
    monkeypatch.setattr(seat.harness, 'screen', codex.CodexHarness().screen)
    monkeypatch.setattr(Door, 'past_start_bound', lambda self: True)
    launch = replace(seat.launched(), argv=[str(program)], version='0.180.0')
    launch.write(seat.trusted / 'launch.json')
    native = w.source[0]
    native.rows[0]['payload']['cli_version'] = '0.180.0'
    native.flush()
    provenance.remember_launch(seat.trusted, native.path, seat.launched())
    (seat.home / 'conversations.owned').write_text(str(native.path) + '\n')
    pane = w.svc.tmux.pane(launch.pane)
    pane.session = seat.session.title
    pane.width, pane.height = size
    pane.in_mode = False
    live = SimpleNamespace(root=root, host=host, program=program, pane=pane, text=frame(size), native=native)
    monkeypatch.setattr(w.svc.tmux, 'capture', lambda *args, **kwargs: live.text)
    return live


def helper(live):
    process(live.root, 125, 123, 5 * HZ, live.host)
    thread(live.root, 123, 124, '125 ')
    thread(live.root, 125, 126)


def complete(native, w=None, request=None):
    """Opaque wrappers return. A linked task completion closes the turn even with two live sessions."""
    native.add('response_item', payload=dict(type='additional_tools', role='developer', id='generated',
               tools=[dict(type='namespace', name='functions', tools=[dict(type='function', name=name)
                      for name in ('exec', 'wait', 'send_message_to_user_async', 'list_agent_models')])]))
    native.add('response_item', payload=dict(type='message', role='developer',
                                           content=[dict(type='input_text', text='Synthetic guidance')]))
    native.add('world_state', payload={})
    native.add('turn_context', payload=dict(model='generated', effort='high'))
    native.add('event_msg', payload=dict(type='thread_settings_applied'))
    for index in range(6):
        call = f'generated-{index}'
        native.add('response_item', payload=dict(type='custom_tool_call', name='exec', call_id=call,
                                                status='completed', input='synthetic'))
        if index == 5 and request:
            hand = posted(w, 'order', w.seat.name, 'Synthetic handoff', re=request.id)
            posted(w, 'report', post.SHIP, f'Handoff: {hand.id}\nProtected work: none open', re=request.id)
            compaction.tick(w.seat)
            assert not w.calls
        native.add('response_item', payload=dict(type='custom_tool_call_output', call_id=call,
                                                output=[dict(type='input_text', text='Synthetic result')]))
    native.add('event_msg', payload=dict(type='item_completed', thread_id=native.conversation, turn_id=native.turn_id,
               started_at_ms=20, completed_at_ms=30, content_token_count=2,
               item=dict(type='AgentMessage', id='generated-final', phase='final_answer',
                         content=[dict(type='Text', text='Synthetic done')])))
    native.finish()
    return hand if request else None


def exited(native, number):
    """Each command completion arrives after task_complete. It cannot close another call."""
    native.add('event_msg', ordinal=native.serial, payload=dict(
        type='item_completed', thread_id=native.conversation, turn_id=native.turn_id,
        started_at_ms=10, completed_at_ms=100 + number,
        item=dict(type='CommandExecution', id=f'generated-item-{number}', process_id=str(number),
                  command=['sleep', str(number)], cwd='/generated', parsed_cmd=[], source='generated',
                  status='completed', aggregated_output='', exit_code=0, duration=dict(secs=number, nanos=0))))


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('size', SIZES)
def test_clearance_waits_for_two_then_one_then_refreshes_once_at_zero(crew, size, tmp_path, monkeypatch):
    w = crew
    live = scene(w, size, tmp_path, monkeypatch)
    live.text = frame(size, None)
    assert not census.empty(Screen(live.text, None), *size)
    assert idle.reading(w.seat).hold.dimension == 'turn-open'
    request = threshold(w)
    helper(live)
    hand = complete(live.native, w, request)
    state = w.seat.harness.state(live.native.path)
    assert state.pending_tools is None and not state.active_tools and state.completed_turns[-1].successful
    for count in (2, 1):
        live.text = frame(size, count)
        assert idle.reading(w.seat).hold.dimension == 'tools-unknown'  # even with just a leaf
    for count in (2, 1):
        process(live.root, 130 + count, 123, 8 * HZ)
    for count in (2, 1):
        thread(live.root, 123, 123, '131 132 ' if count == 2 else '131 ')
        live.text = frame(size, count)
        assert idle.reading(w.seat).hold.dimension == 'tools-unknown'
        w.svc.compactions()
        assert not w.calls
        live.text = frame(size)
        assert idle.reading(w.seat).hold is not None, 'a blank row with live children cannot prove rest'
        (live.root / str(130 + count)).rename(tmp_path / f'exited-{count}')
        exited(live.native, count)
    thread(live.root, 123, 123)
    final = w.seat.harness.state(live.native.path)
    assert final.pending_tools is None and final.completed_turns == state.completed_turns
    proved = idle.reading(w.seat)
    assert proved.hold is None and proved.witness == idle.RECORD_AND_SCREEN
    w.svc.compactions()
    assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
    compaction.tick(w.seat)
    assert w.calls == ['down', 'fresh'] and w.store.is_open(hand)


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('size', SIZES)
@pytest.mark.parametrize('extra', [False, True])
def test_requested_automatic_refresh_rechecks_the_leaf_before_start(crew, size, extra, tmp_path, monkeypatch):
    w = crew
    live = scene(w, size, tmp_path, monkeypatch)
    helper(live)
    complete(live.native)
    exited(live.native, 2)
    exited(live.native, 1)
    # A later request has its own posting turn. Leave the existing strict
    # after-turn hold intact for a request followed by any new record rows.
    request = asked(w)
    live.native.begin()
    hand, _ = answered(w, request)
    live.native.finish()
    w.svc.requested_starts()
    assert [entry['why'] for entry in filed(w)] == ['requested']
    if extra:
        process(live.root, 127, 125, 12 * HZ)
        thread(live.root, 125, 126, '127 ')
    w.svc.requests()
    if extra:
        assert not w.calls
    else:
        assert w.calls == ['down', 'fresh'] and hand in w.carried[-1]
        [use] = handoff_refresh.records(w.runtime)
        assert use['why'] == 'requested' and use['phase'] == 'done'


@pytest.mark.parametrize('size', SIZES)
@pytest.mark.parametrize('bad', ['count', 'word', 'clock', 'second-clock', 'rule', 'elapsed', 'hint', 'queue',
                                 'draft', 'padding', 'status', 'effort', 'warning', 'width', 'fresh', 'work'])
def test_only_the_measured_ended_plain_form(size, bad):
    width, height = size
    text = frame(size)
    assert census.empty(Screen(text, None), *size)
    rows = text.splitlines()
    at, value = {
        'count': (9, '  1 background'), 'word': (3, 'terminal'), 'clock': (16, ''), 'second-clock': (5, rows[16]),
        'rule': (-5, '─' * width), 'elapsed': (10, '• Working (1s)'), 'hint': (8, 'tab to queue message'),
        'queue': (4, '↳ generated'), 'draft': (-4, '› generated'), 'padding': (-3, ' '),
        'status': (-2, rows[-2][:70].ljust(width)), 'effort': (-2, rows[-2].replace('high', 'fast')),
        'warning': (-1, rows[-1][:-1]), 'width': (-9, 'x\u0301'), 'fresh': (-7, '  ' + 'x' * 17),
        'work': (2, 'esc to interrupt'),
    }[bad]
    rows[at] = value
    assert not census.empty(Screen('\n'.join(rows), None), width, height)


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('bad', ['missing', 'extra', 'hidden', 'descendant', 'unreadable', 'duplicate',
                                 'early', 'ambiguous', 'future', 'zombie', 'parent', 'program', 'host', 'start', 'wrong-release', 'human', 'hand',
                                 'unowned', 'mode', 'queue', 'active', 'pending', 'failure', 'completion', 'open'])
def test_absent_conflicting_or_busy_evidence_holds(crew, tmp_path, monkeypatch, bad):
    seat = crew.seat
    live = scene(crew, SIZES[1], tmp_path, monkeypatch)
    complete(live.native)
    root = live.root
    if bad != 'missing':
        helper(live)
    if bad == 'extra':
        thread(root, 123, 124, '125 127 ')
    elif bad == 'hidden':
        process(root, 127, 123, 9 * HZ)
    elif bad == 'descendant':
        thread(root, 125, 126, '127 ')
    elif bad == 'unreadable':
        (root / '125/task/126/children').unlink()
    elif bad == 'duplicate':
        thread(root, 123, 123, '125 ')
    elif bad in ('early', 'ambiguous', 'future'):
        process(root, 125, 123, dict(early=1, ambiguous=3, future=90)[bad] * HZ)
    elif bad == 'zombie':
        path = root / '125/stat'
        path.write_text(path.read_text().replace(' S ', ' Z '))
    elif bad == 'parent':
        process(root, 125, 42, 5 * HZ)
    elif bad in ('program', 'host'):
        exe = root / ('123' if bad == 'program' else '125') / 'exe'
        exe.unlink()
        exe.symlink_to(live.host if bad == 'program' else live.program)
    elif bad in ('start', 'wrong-release'):
        fields = dict(start='3') if bad == 'start' else dict(version='0.178.0')
        replace(seat.launched(), **fields).write(seat.trusted / 'launch.json')
        provenance.remember_launch(seat.trusted, live.native.path, seat.launched())
    elif bad == 'human':
        monkeypatch.setitem(seat.ship.sessions, 'crew', replace(seat.session, human=True))
    elif bad == 'hand':
        seat.spec = replace(seat.spec, role='hand')
    elif bad == 'unowned':
        (seat.home / 'conversations.owned').unlink()
    elif bad == 'mode':
        live.pane.in_mode = True
    elif bad in ('queue', 'active', 'pending', 'failure', 'completion', 'open'):
        state = seat.harness.state(live.native.path)
        fields = dict(queue=dict(queued=('generated',)), active=dict(active_tools=(ActiveTool('exec', AT),)),
                      pending=dict(pending_tools=('exec',)), failure=dict(ended_at_limit=True),
                      completion=dict(completed_turns=(replace(state.completed_turns[-1], successful=None),)),
                      open=dict(turn_open=True))
        monkeypatch.setattr(seat.harness, 'state', lambda record: replace(state, **fields[bad]))
    assert idle.reading(seat).hold is not None
    if bad in ('human', 'hand', 'wrong-release'):
        assert not latest(crew).exists()


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('change', ['host', 'threads', 'image', 'record', 'launch', 'pane', 'paint', 'clock'])
def test_no_reuse_or_change_across_capture(crew, tmp_path, monkeypatch, change):
    seat = crew.seat
    live = scene(crew, SIZES[0], tmp_path, monkeypatch)
    helper(live)
    complete(live.native)
    frames = []
    idle.reading(seat, observe=lambda event, **fields: frames.append(fields['screen']) if event == 'screen' else None)
    [screen] = frames
    assert idle.at_rest(screen)
    state = seat.harness.state(live.native.path)
    assert idle.second(seat, state, idle.check(state), screen=screen)[1] is not None
    reads = []

    def capture(*args, **kwargs):
        reads.append(True)
        if len(reads) == 2:
            if change == 'host':
                process(live.root, 125, 123, 6 * HZ)
            elif change == 'threads':
                thread(live.root, 125, 127)
            elif change == 'image':
                live.host.rename(tmp_path / 'old')
                live.host.touch()
            elif change == 'record':
                live.native.begin()
            elif change == 'launch':
                replace(seat.launched(), start='2').write(seat.trusted / 'launch.json')
            elif change == 'pane':
                live.pane = SimpleNamespace(**dict(vars(live.pane), width=99))
                monkeypatch.setattr(crew.svc.tmux, 'pane', lambda _: live.pane)
            elif change == 'paint':
                return frame(SIZES[0], 1)
            else:
                monkeypatch.setattr(census, '_clock', lambda: (90 * 10**9, 1, 2))
        return live.text

    monkeypatch.setattr(crew.svc.tmux, 'capture', capture)
    assert idle.reading(seat).hold is not None and len(reads) == 2
    if change == 'paint':
        assert json.loads(latest(crew).read_text())['frame']['text'] == live.text


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('size', SIZES)
def test_delivery_and_status_never_request_the_idle_census(crew, size, tmp_path, monkeypatch):
    from quarterdeck import watch
    seat = crew.seat
    live = scene(crew, size, tmp_path, monkeypatch)
    helper(live)
    complete(live.native)
    state = seat.harness.state(live.native.path)
    samples, captures = [], []
    sample = census._sample

    def counted(*args):
        samples.append(True)
        return sample(*args)

    def capture(*args, **kwargs):
        captures.append(True)
        return live.text

    monkeypatch.setattr(census, '_sample', counted)
    monkeypatch.setattr(crew.svc.tmux, 'capture', capture)
    door = Door(seat)
    ordinary = door.screen()
    assert ordinary.box is None and ordinary.working is None
    watch.tool_reading(seat, state, screen=ordinary)
    assert not samples and len(captures) == 1
    watch.tool_reading(seat, state)
    assert not samples and len(captures) == 2
    assert idle.reading(seat).hold is None
    assert len(samples) == 2 and len(captures) == 4
    assert door.screen() == ordinary and len(captures) == 5 and len(samples) == 2
    assert refusals(crew) == []
    assert not latest(crew).exists()


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('error', [FileNotFoundError, ProcessLookupError, PermissionError])
@pytest.mark.parametrize('member', [False, True])
def test_missing_stat_during_parent_scan_only_spares_unrelated_exits(crew, member, error, tmp_path, monkeypatch):
    live = scene(crew, SIZES[1], tmp_path, monkeypatch)
    helper(live)
    complete(live.native)
    process(live.root, 201, 10, 9 * HZ)
    identity = census._identity
    target = 125 if member else 201
    calls = []

    def disappear(pid):
        if pid == target:
            calls.append(pid)
            # The host has already been bound by the time the parent scan starts.
            if len(calls) == (2 if member else 1):
                if error is not PermissionError:
                    (live.root / str(pid)).rename(tmp_path / 'gone')
                    if member:
                        thread(live.root, 123, 124)
                raise error
        return identity(pid)

    monkeypatch.setattr(census, '_identity', disappear)
    proved = idle.reading(crew.seat)
    assert len(calls) == (2 if member else 1)
    assert (proved.hold is None) == (not member and error is not PermissionError)


def latest(w):
    return w.runtime / 'evidence' / 'census-frames' / w.seat.name / 'latest.json'


def refusals(w):
    path = w.runtime / 'log' / 'service.jsonl'
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    entries = []
    for row in rows:
        if row.get('event') == 'census-refused':
            assert set(row) == {'event', 'at', 'seat', 'reason'}
            assert row['seat'] == w.seat.name
            entries.append(row['reason'])
    return entries


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('case,word', [
    ('count', 'frame'), ('no-screen', 'frame'), ('size', 'size'), ('startup', 'launch'),
    ('pin', 'pin'), ('unfinished', 'record'), ('no-input', 'input'), ('stat', 'sample-pid'),
    ('task', 'children'), ('early', 'host-birth'), ('image', 'host-image'), ('extra', 'edges'),
    ('capture-error', 'recapture'), ('clock', 'bracket'), ('no-witness', 'witness'),
    ('other-state', 'witness'),
])
def test_one_fixed_refusal_in_service_log_and_saved_readiness(crew, tmp_path, monkeypatch, case, word):
    live = scene(crew, SIZES[1], tmp_path, monkeypatch)
    helper(live)
    request = threshold(crew)
    complete(live.native, crew, request)
    seat = crew.seat
    captures = []

    def capture(*args, **kwargs):
        captures.append(True)
        if case == 'no-screen' or (case == 'capture-error' and len(captures) == 2):
            raise OSError('private error with a command and path')
        return live.text

    monkeypatch.setattr(crew.svc.tmux, 'capture', capture)
    if case == 'count':
        live.text = frame(SIZES[1], 1)
    elif case == 'size':
        live.pane.width -= 1
    elif case == 'startup':
        monkeypatch.setattr(Door, 'past_start_bound', lambda self: False)
    elif case == 'pin':
        monkeypatch.setattr(seat.harness.program_pin, 'bundle', tmp_path)
    elif case in ('unfinished', 'no-input', 'other-state'):
        state = seat.harness.state(live.native.path)
        last = state.completed_turns[-1]
        if case == 'other-state':
            changed = replace(state, model='another model')
        else:
            turn = replace(last, successful=None) if case == 'unfinished' else replace(last, input='')
            changed = replace(state, completed_turns=(turn,))
        monkeypatch.setattr(seat.harness, 'state', lambda record: changed)
    elif case == 'stat':
        (live.root / '123/stat').unlink()
    elif case == 'task':
        (live.root / '125/task/126/children').unlink()
    elif case == 'early':
        process(live.root, 125, 123, 3 * HZ)
    elif case == 'image':
        live.host.unlink()
    elif case == 'extra':
        process(live.root, 128, 125, 8 * HZ)
    elif case == 'clock':
        when, low, high = census._clock()
        monkeypatch.setattr(census, '_clock', lambda: (when, low, high) if len(captures) == 1 else
                            (when, high + 1, high + 2))
    elif case == 'no-witness':
        monkeypatch.setattr(Door, 'closed_witness', lambda self: None)
    crew.svc.compactions()
    assert not crew.calls and refusals(crew) == [word]
    assert compaction.load(crew.runtime, seat.name)['census'] == dict(seat=seat.name, reason=word)
    assert len(captures) == (2 if case in ('capture-error', 'clock', 'other-state') else 1)
    evidence = json.loads(latest(crew).read_text())
    assert evidence['reason'] == word and evidence['at']
    assert evidence['frame'] == (None if case == 'no-screen' else
                                 dict(width=live.pane.width, height=live.pane.height, text=live.text))


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('size', SIZES)
def test_repeated_word_replaces_only_the_private_frame_with_layout_intact(crew, size, tmp_path, monkeypatch):
    live = scene(crew, size, tmp_path, monkeypatch)
    complete(live.native)
    path = latest(crew)
    live.text = frame(size, 1)
    assert idle.reading(crew.seat).hold.dimension == 'tools-unknown'
    with path.open() as previous:
        first = live.text
        left, right = 'sk-' + 'a' * 12, 'b' * 15
        folded = f'  {left}   \n    {right}  !\n  token: ' + '界' * 12 + '  !'
        live.text = frame(size, 2).replace('• Synthetic done', folded)
        assert idle.reading(crew.seat).hold.dimension == 'tools-unknown'
        assert json.load(previous)['frame']['text'] == first  # replaced, never rewritten in place
    saved = json.loads(path.read_text())
    masked = f'  {"*" * len(left)}   \n    {"*" * len(right)}  !\n  ****** ' + '*' * 24 + '  !'
    assert saved['frame'] == dict(width=size[0], height=size[1], text=live.text.replace(folded, masked))
    assert saved['reason'] == 'frame' and refusals(crew) == ['frame']
    assert list(path.parent.iterdir()) == [path]
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_size <= box_text_frames.MAX_BYTES


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('missing', ['raise', 'none', 'id', 'pid', 'session', 'dead', 'mode', 'text',
                                     'witness', 'oversize', 'encoded', 'mask'])
def test_unusable_reading_replaces_earlier_frame_on_same_door(crew, tmp_path, monkeypatch, missing):
    from quarterdeck import acts
    live = scene(crew, SIZES[0], tmp_path, monkeypatch)
    complete(live.native)
    seat = crew.seat
    state = seat.harness.state(live.native.path)
    door = Door(seat)
    live.text = frame(SIZES[0], 1)

    def attempt():
        _, hold, _ = idle.second(seat, state, idle.check(state), census=True, _refresh_door=door)
        assert hold.dimension == 'tools-unknown'
        return json.loads(latest(crew).read_text())

    assert attempt()['frame']['text'] == live.text

    def unavailable(*args, **kwargs):
        raise OSError('synthetic private failure')

    if missing == 'raise':
        monkeypatch.setattr(door, 'screen', unavailable)  # stale fields even before the normal reset
    elif missing == 'none':
        monkeypatch.setattr(crew.svc.tmux, 'capture', unavailable)
    elif missing == 'mask':
        monkeypatch.setattr(acts, 'masked_box', unavailable)
    elif missing in ('oversize', 'encoded'):
        # Bound both the raw capture and its serialized form.
        n = len(live.text.encode())
        monkeypatch.setattr(box_text_frames, 'MAX_BYTES', n - 1 if missing == 'oversize' else n + 1)
    else:
        def mismatch(actual, screen, witness):
            if missing == 'text':
                actual.captured_text = 'different reading'
            elif missing == 'witness':
                actual.capture_witness = (('another launch',),)
            else:
                setattr(actual.captured_pane, missing if missing != 'mode' else 'in_mode',
                        dict(id='%2', pid=456, session='other', dead=True, mode=True)[missing])
            return 'frame'

        monkeypatch.setattr(census, 'read', mismatch)
    saved = attempt()
    assert saved['frame'] is None and saved['reason'] == 'frame' and saved['at']
    assert refusals(crew) == ['frame']


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('excluded', ['unknown-owner', 'unknown-role', 'undeclared', 'temporary', 'other-program'])
def test_no_private_census_file_without_declared_crew_ownership(crew, tmp_path, monkeypatch, excluded):
    live = scene(crew, SIZES[0], tmp_path, monkeypatch)
    seat = crew.seat
    launch = seat.launched()
    door = Door(seat)
    door.captured_pane, door.captured_text = live.pane, live.text
    if excluded == 'unknown-owner':
        monkeypatch.setitem(seat.ship.sessions, 'crew', replace(seat.session, human=None))
    elif excluded == 'undeclared':
        monkeypatch.delitem(seat.ship.seats, seat.name)
    elif excluded == 'other-program':
        launch = replace(launch, harness='other')
    else:
        seat.spec = replace(seat.spec, role='') if excluded == 'unknown-role' else replace(seat.spec, temporary=True)
        monkeypatch.setitem(seat.ship.seats, seat.name, seat.spec)
    idle._census_refused(seat, launch, 'frame', None, door=door, screen=Screen(live.text, None))
    assert not latest(crew).parent.exists() and refusals(crew) == ['frame']


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_failed_evidence_publication_leaves_log_observer_and_verdict_alone(crew, tmp_path, monkeypatch):
    from quarterdeck import durable
    live = scene(crew, SIZES[1], tmp_path, monkeypatch)
    complete(live.native)
    replace_file = durable.replace_file
    writes, observed = [], []

    def fail(path, *args, **kwargs):
        if path == latest(crew):
            writes.append(path)
            raise OSError('synthetic private failure')
        return replace_file(path, *args, **kwargs)

    def observe(event, **fields):
        if event == 'census-refused':
            observed.append(fields)

    monkeypatch.setattr(durable, 'replace_file', fail)
    failed = idle.reading(crew.seat, observe=observe)
    assert not latest(crew).exists() and writes == [latest(crew)]
    assert observed == [dict(seat=crew.seat.name, reason='children')]
    monkeypatch.setattr(durable, 'replace_file', replace_file)
    assert idle.reading(crew.seat).hold == failed.hold and failed.hold.dimension == 'tools-unknown'
    assert refusals(crew) == ['children'] and json.loads(latest(crew).read_text())['frame']['text'] == live.text
    assert 'synthetic private failure' not in (crew.runtime / 'log/service.jsonl').read_text()


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('attempt', [2, 3])
def test_gate_uses_its_own_refused_reading_after_successful_arm(crew, tmp_path, monkeypatch, attempt):
    live = scene(crew, SIZES[1], tmp_path, monkeypatch)
    helper(live)
    request = threshold(crew)
    complete(live.native, crew, request)
    reads = []
    read = census.read

    def checked(*args):
        reads.append(True)
        if len(reads) == attempt:  # shared idle proof, then the gate's independent screen
            live.host.unlink()
        return read(*args)

    monkeypatch.setattr(census, 'read', checked)
    crew.svc.compactions()
    assert len(reads) == attempt and not crew.calls
    assert refusals(crew) == ['host-image']
    assert compaction.load(crew.runtime, crew.seat.name)['census'] == dict(seat=crew.seat.name, reason='host-image')


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_same_door_forgets_refusal_and_only_the_owner_changes_readiness(crew, tmp_path, monkeypatch):
    live = scene(crew, SIZES[1], tmp_path, monkeypatch)
    complete(live.native)
    seat = crew.seat
    state = seat.harness.state(live.native.path)
    door = Door(seat)
    data = compaction.new()
    compaction._readiness_screen(door, state, data)
    assert data['census'] == dict(seat=seat.name, reason='children') and door.census_reason == 'children'
    door.screen()
    assert door.census_reason is None and refusals(crew) == ['children']
    assert idle.reading(seat).hold.dimension == 'tools-unknown'
    assert refusals(crew) == ['children']
    assert compaction.load(crew.runtime, seat.name) is None
    helper(live)
    assert idle.at_rest(compaction._readiness_screen(door, state, data))
    assert door.crew_rest and door.census_reason is None and 'census' not in data
    monkeypatch.setattr(census, 'read', lambda *args: 'children')
    compaction._readiness_screen(door, state, data)
    assert data['census'] == dict(seat=seat.name, reason='children')
    assert refusals(crew) == ['children']  # neither the ordinary screen nor success resets the log


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_changed_reason_logs_once_but_each_attempt_reaches_the_observer(crew, tmp_path, monkeypatch):
    live = scene(crew, SIZES[1], tmp_path, monkeypatch)
    complete(live.native)
    seat = crew.seat
    state = seat.harness.state(live.native.path)
    observed = []

    def observe(event, **fields):
        if event == 'census-refused':
            observed.append(fields)

    # Each pass has a fresh Seat and Door. The frame failure and the returned
    # refusal must use the same launch, without another launch observation.
    launch = seat.launched()
    attempts = iter(['children', 'children', 'frame', 'frame', 'children', 'children'])
    launches = iter([launch] * 5 + [replace(launch, start='2')])
    monkeypatch.setattr(seat, 'launched', lambda: next(launches))

    def screen(door, *, census):
        door.census_reason = next(attempts)
        if door.census_reason == 'frame':
            raise OSError('unavailable frame')
        return None

    monkeypatch.setattr(Door, 'screen', screen)
    for _ in range(6):
        _, hold, _ = idle.second(copy(seat), state, idle.check(state), census=True, observe=observe)
        assert hold.dimension == 'tools-unknown'
    assert refusals(crew) == ['children', 'frame', 'children', 'children']
    assert observed == [dict(seat=seat.name, reason=word) for word in
                        ('children', 'children', 'frame', 'frame', 'children', 'children')]


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_refusal_marker_is_bounded_private_to_the_ship_and_seat_and_survives_restart(crew, tmp_path):
    seat = crew.seat
    launch = seat.launched()
    idle._census_refused(seat, launch, 'private text', None)
    idle._census_refused(seat, launch, 'witness', None)
    assert refusals(crew) == ['witness']
    marker = seat.trusted / 'census-refused.sha256'
    saved = marker.read_bytes()
    assert len(saved) == 64

    other = SimpleNamespace(name=seat.name, ship=SimpleNamespace(runtime=tmp_path / 'another'))
    idle._census_refused(other, launch, 'witness', None)
    assert refusals(SimpleNamespace(runtime=other.ship.runtime, seat=other)) == ['witness']
    peer = SimpleNamespace(name='systems', ship=seat.ship)
    idle._census_refused(peer, launch, 'witness', None)
    idle._census_refused(seat, launch, 'witness', None)
    rows = (crew.runtime / 'log/service.jsonl').read_text().splitlines()
    assert [r['seat'] for r in map(json.loads, rows) if r['event'] == 'census-refused'] == [seat.name, peer.name]

    # Only the saved marker is available to a new service. No prior log or in-memory identity.
    restored = SimpleNamespace(name=seat.name, ship=SimpleNamespace(runtime=tmp_path / 'restored'))
    folder = restored.ship.runtime / 'trusted' / seat.name
    folder.mkdir(parents=True)
    (folder / marker.name).write_bytes(saved)
    idle._census_refused(restored, replace(launch), 'witness', None)
    assert not (restored.ship.runtime / 'log/service.jsonl').exists()
    idle._census_refused(restored, replace(launch, pid=456), 'witness', None)
    assert refusals(SimpleNamespace(runtime=restored.ship.runtime, seat=restored)) == ['witness']


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_fallback_does_not_repeat_or_leak_a_census_diagnostic(crew, tmp_path, monkeypatch):
    live = scene(crew, SIZES[1], tmp_path, monkeypatch)
    complete(live.native)
    monkeypatch.setattr(census, 'read', lambda *args: 'private text')
    # Give the ordinary background reader an idle frame independently of the refused proof.
    monkeypatch.setattr(Door, '_crew_composer', lambda self, screen, witness: replace(screen, box='', working=False))
    events = []
    result = idle.reading(crew.seat, observe=lambda event, **fields: events.append(event))
    assert result.hold.dimension == 'tools-unknown' and 'plain-rest' in events
    assert events.count('census-refused') == 1 and refusals(crew) == ['witness']


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_waiting_rearm_replaces_its_reason_even_if_the_log_is_unavailable(crew, tmp_path, monkeypatch):
    from quarterdeck import servicectl
    live = scene(crew, SIZES[1], tmp_path, monkeypatch)
    request = threshold(crew)
    complete(live.native, crew, request)
    crew.svc.compactions()
    assert compaction.load(crew.runtime, crew.seat.name)['census']['reason'] == 'children'
    helper(live)
    live.host.unlink()

    def unavailable(*args, **kwargs):
        raise OSError('private log failure')

    with monkeypatch.context() as patch:
        patch.setattr(servicectl, 'append_log', unavailable)
        crew.svc.compactions()
    assert not crew.calls and compaction.load(crew.runtime, crew.seat.name)['census']['reason'] == 'host-image'
    assert refusals(crew) == ['children']
    crew.svc.compactions()
    assert not crew.calls and refusals(crew) == ['children', 'host-image']
    live.host.touch()
    crew.svc.compactions()
    assert crew.calls == ['down', 'fresh'] and refusals(crew) == ['children', 'host-image']
    assert 'census' not in compaction.load(crew.runtime, crew.seat.name)


# The framed rest at 318 by 71, rebuilt as structure only from two seats' kept census frames: each token is one row,
# its kind and its content width in cells, filled with generated text ('u' a submitted input, 'c' a two-space
# continuation, 'b' a reply bullet, 'k' a completion clock of that length, '_' a full blank, 's' that many spaces).
FRAMED = (318, 71)
FRAMED_CLOCKS = {29: '▸ Worked for 3m 15s • 2:34 PM', 28: '▸ Worked for 2m 6s • 3:45 PM',
                 26: '▸ Worked for 14s • 4:56 PM'}
FRAMED_SEATS = {
    'two-bullets': ('u230 _ c81 _ _ u53 c314 c313 c314 c74 _ _ k29 _ b95 _ c128 _ c144 _ _ u53 c295 _ _ k29 _ b139 _ _ '
                    'u53 c315 c156 _ _ k28 _ b124 _ c117 _ _ u58 c140 c44 _ _ k26 _ b76 _ _ u111 c313 c309 c316 c42 '
                    'c44 _ _ k29 _ b25 _ b154 s315', 69),
    'one-bullet': ('c313 c314 c125 _ _ k29 _ b25 _ b172 _ c175 _ _ u55 c94 _ c185 c187 c295 c315 c8 c317 c233 c310 '
                   'c310 c50 c287 c87 _ _ k29 _ b130 _ c154 _ _ u52 c314 c314 c76 _ _ k29 _ b293 _ c192 _ _ u76 c316 '
                   'c316 c242 c48 c38 c99 c224 c44 _ _ k29 _ b73 s317', 67),
}


def framed(tokens, status=69, box=None, status_text=None):
    width, height = FRAMED
    rows = []
    for token in tokens.split():
        kind, cells = token[0], int(token[1:] or 0)
        if kind == 's':
            rows.append(' ' * cells)
            continue
        text = {'_': '', 'k': FRAMED_CLOCKS.get(cells, ''), 'u': '› ', 'c': '  ', 'b': '• '}[kind]
        rows.append((text + 'x' * (cells - 2) if kind in 'ucb' else text).ljust(width))
    rows += ['─' * width, ('› ' + (box or codex.PLACEHOLDER)).ljust(width), '─' * width,
             (status_text or '  GPT-6.3 Astra high · ~/generated · '.ljust(status, 'x')).ljust(width),
             codex.UNFRAMED_FOOTER.ljust(width - 25) + '⚠ 1 warning · v2 in view']
    assert len(rows) == height
    return '\n'.join(rows) + '\n'


def with_reply(tail):
    """The two-bullet seat's screen with its last reply (the rows after its last clock, before the spacer) as TAIL."""
    tokens = FRAMED_SEATS['two-bullets'][0].split()
    last = len(tokens) - 1 - tokens[::-1].index('k29')
    body = ['k29', *tail.split(), 's315']
    head = tokens[:last][max(0, last - (66 - len(body))):]
    return framed(' '.join(['_'] * (66 - len(body) - len(head)) + head + body))


def read_framed(text):
    return codex.CodexHarness().screen_at_width(text, FRAMED[0])


@pytest.mark.parametrize('seat', sorted(FRAMED_SEATS))
def test_the_measured_framed_rest_on_both_seats_is_the_framed_ended_form(seat):
    tokens, status = FRAMED_SEATS[seat]
    screen = read_framed(framed(tokens, status))
    assert type(screen) is codex.FramedScreen and screen.frame_width == FRAMED[0] and screen.box == ''
    assert census.empty_framed(screen, *FRAMED)
    assert not census.empty(screen, *FRAMED)  # the plain form stays exactly as it was


@pytest.mark.parametrize('tail', [
    '_ b40',
    '_ b25 _ b154',
    '_ b73',
    '_ b90 c120 c60 _ b30 _ c200 c317 _ b12',
    ' '.join(['_ b60 c80'] * 12),
])
def test_a_last_reply_of_any_length_after_the_clock_is_the_framed_rest(tail):
    assert census.empty_framed(read_framed(with_reply(tail)), *FRAMED)


@pytest.mark.parametrize('bad', [
    'working-tail', 'elapsed', 'no-clock', 'clock-in-tail', 'clock-displaced', 'continuation-first',
    'stray', 'sign', 'count', 'queue-hint', 'queue-item', 'draft', 'rule-displaced', 'rule-short', 'status-short',
    'status-pattern', 'status-effort', 'width', 'spacer-wide', 'footer', 'incomplete', 'geometry', 'display', 'model',
    'frame-width', 'plain-type', 'working-flag',
])
def test_every_other_framed_screen_holds(bad):
    width, height = FRAMED
    tokens, status = FRAMED_SEATS['two-bullets']
    rows = framed(tokens, status).splitlines()
    clocks = [at for at, row in enumerate(rows) if row.startswith('▸ Worked for')]
    assert clocks[-1] == 60 and rows[62].startswith('• ') and rows[64].startswith('• ')
    changed = {
        'working-tail': (64, '• Working (12s • esc to interrupt)'),
        'elapsed': (64, '• Ran generated (3s)'), 'clock-in-tail': (64, FRAMED_CLOCKS[29]),
        'clock-displaced': (65, FRAMED_CLOCKS[29]), 'continuation-first': (62, '  ' + 'x' * 23),
        'stray': (63, '↑ generated'), 'sign': (63, '⚠ generated'), 'count': (64, forms.BACKGROUND_180_COUNTS[1]),
        'queue-hint': (63, 'tab to queue message'), 'queue-item': (63, '↳ generated'),
        'rule-displaced': (65, '─' * width), 'rule-short': (66, '─' * (width - 1)), 'width': (64, '• x́'),
        'spacer-wide': (65, ' ' * (width + 1)), 'footer': (-1, rows[-1][:-1]),
    }
    text = None
    if bad in changed:
        at, value = changed[bad]
        rows[at] = value if bad in ('spacer-wide', 'footer') else value.ljust(width)
    elif bad == 'no-clock':
        for at in clocks:
            rows[at] = ' ' * width
    elif bad == 'draft':
        text = framed(tokens, status, box='generated')
    elif bad == 'status-short':
        text = framed(tokens, status_text='  GPT-6.3 Astra high · ~/generated ·')  # no label: short of the pattern
    elif bad == 'status-pattern':
        text = framed(tokens, status_text='  GPT-6.3 Astra high ~/generated · ' + 'x' * 32)  # a separator missing
    elif bad == 'status-effort':
        rows[-2] = rows[-2].replace(' high ', ' fast ')
    elif bad == 'incomplete':
        rows = rows[:-1]
    text = text or '\n'.join(rows) + '\n'
    screen = read_framed(text)
    size = FRAMED
    if bad == 'geometry':
        size = (319, 77)
    elif bad == 'display':
        screen = replace(screen, shows={**screen.shows, 'service_tier': 'fast'})
    elif bad == 'model':
        screen = replace(screen, shown_model='GPT-6.2 Sol')
    elif bad == 'frame-width':
        screen = replace(screen, frame_width=width - 1)
    elif bad == 'plain-type':
        screen = Screen(text, '')
    elif bad == 'working-flag':
        screen = replace(screen, working=True)
    assert not census.empty_framed(screen, *size)


def test_a_longer_folder_in_the_status_is_still_the_framed_rest():
    tokens, _ = FRAMED_SEATS['two-bullets']
    status = '  GPT-6.3 Astra high · ~/' + 'f' * 150 + ' · ' + 'x' * 40
    assert census.empty_framed(read_framed(framed(tokens, status_text=status)), *FRAMED)


def test_the_status_minimum_is_the_pattern_s_own_shortest_match():
    shortest = census.FRAMED_STATUS_SHORTEST
    assert census._STATUS.fullmatch(shortest)
    assert not any(census._STATUS.fullmatch(shortest[:end]) for end in range(len(shortest)))


@pytest.mark.parametrize('size', SIZES)
def test_the_plain_forms_are_never_the_framed_rest(size):
    screen = Screen(frame(size), None)
    assert census.empty(screen, *size) and not census.empty_framed(screen, *size)


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
@pytest.mark.parametrize('seat', sorted(FRAMED_SEATS))
def test_the_framed_rest_proves_only_with_the_record_and_the_process_census(crew, seat, tmp_path, monkeypatch):
    """The framed screen admits the census; the ended record and the pinned process tree still decide. A reply row
    where a count could stand says nothing of tools: a live child of the program holds as on the plain form."""
    live = scene(crew, FRAMED, tmp_path, monkeypatch)
    live.text = framed(*FRAMED_SEATS[seat])
    helper(live)
    complete(live.native)
    proved = idle.reading(crew.seat)
    assert proved.hold is None and proved.witness == idle.RECORD_AND_SCREEN
    process(live.root, 131, 123, 8 * HZ)
    thread(live.root, 123, 123, '131 ')
    assert idle.reading(crew.seat).hold is not None


# A framed rest with four turns in view, rebuilt as structure only: completion clocks at rows 9, 29, 40 and 62, the
# last reply after 62 (a blank row, a bullet, a padded blank), and on row 36 a continuation row of the reply two turns
# back. Only those positions are measured; every other row is generated filler. Rows above the last clock are finished
# turns: a count or terminal word there is history. From the last clock down it holds, and live signs hold anywhere.
FRAMED_TURNS = ('c300 c150 _ _ u60 c200 c90 _ _ k29 _ b120 _ c140 _ _ u53 c310 c312 c300 c311 c309 c250 c120 c40 c30 '
                'c20 _ _ k29 _ b140 _ c300 c310 c250 c180 _ u40 _ k28 _ b90 _ c200 _ _ u53 c314 c313 c314 c250 c200 '
                'c150 c100 c80 c60 c40 c20 c10 _ _ k29 _ b95 s315')
TERMINAL_PROSE = '  ' + 'x' * 80 + ' terminal ' + 'x' * 88
COUNT_PROSE = '  ' + 'x' * 80 + ' 2 background ' + 'x' * 84


def framed_turns(**rows):
    """The four-turn framed rest with the rows given (row number to its text) in place, padded to the width."""
    width, _ = FRAMED
    lines = framed(FRAMED_TURNS).splitlines()
    assert [at for at, line in enumerate(lines) if line.startswith('▸ Worked for')] == [9, 29, 40, 62]
    assert lines[36].startswith('  x') and lines[64].startswith('• ') and lines[66] == '─' * width
    for at, text in rows.items():
        lines[int(at.removeprefix('r'))] = text.ljust(width)
    return '\n'.join(lines) + '\n'


def test_the_four_turn_framed_rest_is_the_framed_ended_form():
    assert census.empty_framed(read_framed(framed_turns()), *FRAMED)


@pytest.mark.parametrize('rows', [
    {'r36': TERMINAL_PROSE},
    {'r36': TERMINAL_PROSE.replace('terminal', 'Terminals')},
    {'r36': COUNT_PROSE},
    {'r44': TERMINAL_PROSE, 'r13': COUNT_PROSE, 'r17': TERMINAL_PROSE},
    {'r11': '• ' + 'x' * 40 + ' terminal'},
], ids=['terminal-word', 'terminal-plural', 'count', 'several-turns', 'earlier-bullet'])
def test_a_count_or_terminal_word_in_an_earlier_turn_is_history(rows):
    screen = read_framed(framed_turns(**rows))
    assert type(screen) is codex.FramedScreen and screen.working is False and screen.unknown is None
    assert census.empty_framed(screen, *FRAMED)


@pytest.mark.parametrize('rows', [
    {'r64': '• ' + 'x' * 40 + ' terminal ' + 'x' * 40},
    {'r64': '• ' + 'x' * 40 + ' 1 background ' + 'x' * 40},
    {'r63': forms.BACKGROUND_180_COUNTS[1]},
    {'r65': forms.BACKGROUND_180_COUNTS[2]},
    {'r36': TERMINAL_PROSE, 'r64': '• ' + 'x' * 40 + ' terminals'},
], ids=['terminal-in-reply', 'count-in-reply', 'count-row-after-clock', 'count-row-above-rule', 'earlier-and-last'])
def test_a_count_or_terminal_word_from_the_last_clock_down_holds(rows):
    assert not census.empty_framed(read_framed(framed_turns(**rows)), *FRAMED)


def test_an_earlier_count_row_in_its_measured_form_still_holds_by_the_screen_reading():
    """The screen's own reading places a standalone count row only at its measured position: that hold is not the
    census's, and stays."""
    screen = read_framed(framed_turns(r36=forms.BACKGROUND_180_COUNTS[1]))
    assert screen.working is None and not census.empty_framed(screen, *FRAMED)


@pytest.mark.parametrize('at', ['r36', 'r20', 'r9', 'r64'])
@pytest.mark.parametrize('sign', [
    'tab to queue message', 'Queued follow-up inputs', 'Messages to be submitted at end of turn', '↳ generated',
    '  GPT-6.3 Astra high · ~/generated · label', codex.UNFRAMED_FOOTER, '─' * FRAMED[0],
], ids=['queue-hint', 'preview', 'preview-submitted', 'queue-item', 'second-status', 'second-footer', 'rule'])
def test_a_whole_screen_sign_anywhere_on_the_framed_screen_holds(at, sign):
    assert not census.empty_framed(read_framed(framed_turns(**{at: sign})), *FRAMED)


@pytest.mark.parametrize('sign', ['• Working (12s • esc to interrupt)', 'esc to interrupt'],
                         ids=['live-heading', 'interrupt'])
def test_a_live_form_or_marker_above_the_last_clock_is_quoted_history_and_after_it_holds(sign):
    """The live heading is transient and never enters the transcript: above a completion clock its form, or a bare
    marker, is quoted text (framed_history); from the clock down it holds."""
    for at in ('r36', 'r20', 'r9'):
        above = read_framed(framed_turns(**{at: sign}))
        assert above.working is None and census.framed_history(above, *FRAMED)
        assert census.empty_framed(above, *FRAMED)
    assert not census.empty_framed(read_framed(framed_turns(r64=sign)), *FRAMED)


@pytest.mark.parametrize('at', ['r36', 'r20'])
def test_an_elapsed_time_in_a_finished_turn_is_history_and_after_the_clock_holds(at):
    """An elapsed time the screen reader does not read as activity is history above the last clock; from the
    clock down it holds as a live sign."""
    above = read_framed(framed_turns(**{at: '• Ran generated (3s)'}))
    assert above.working is False and census.empty_framed(above, *FRAMED)
    below = read_framed(framed_turns(r64='• Ran generated (3s)'))
    assert not census.empty_framed(below, *FRAMED)


def framed_status(folder, label='label'):
    return '  GPT-6.3 Astra high · ~/' + folder + ' · ' + label


def test_a_valid_status_row_holding_a_terminal_word_or_count_is_read_by_the_status_form_alone():
    """Below the upper rule the status row is checked by its measured pattern and width, not for words: a folder
    named for a terminal, or a label holding a count without a terminal word, is still the framed rest."""
    for status in (framed_status('terminal'), framed_status('generated', '2 background')):
        assert census._STATUS.fullmatch(status)
        assert census.empty_framed(read_framed(framed(FRAMED_TURNS, status_text=status)), *FRAMED)


def test_the_plain_scan_still_reads_every_row_for_counts_and_terminal_words():
    """The default range is every row: the plain form and every other caller are unchanged, a status row included."""
    rows = [''] * 71
    rows[67] = '› ' + codex.PLACEHOLDER
    rows[3] = TERMINAL_PROSE
    assert forms._crew_activity(rows, 67, (), empty=True) is None
    assert forms._crew_activity(rows, 67, (), empty=True, words=range(4, 67)) is False
    rows[3] = COUNT_PROSE
    assert forms._crew_activity(rows, 67, (), empty=True) is None
    rows[3] = ''
    rows[69] = '  ' + 'x' * 20 + ' terminal'
    assert forms._crew_activity(rows, 67, (), empty=True) is None
    assert forms._crew_activity(rows, 67, (), empty=True, words=range(4, 67)) is False
    plain = frame((318, 71)).splitlines()
    plain[-2] = framed_status('generated', 'x' * 60).ljust(318)
    assert census.empty(Screen('\n'.join(plain) + '\n', None), 318, 71)
    plain[-2] = framed_status('terminal', 'x' * 60).ljust(318)
    assert not census.empty(Screen('\n'.join(plain) + '\n', None), 318, 71)


# A framed rest whose finished turns' prose says 'esc to interrupt', rebuilt as structure only: completion clocks at
# rows 8, 24, 36 and 56, the last reply after 56 (bullets, a continuation, blanks, the padded spacer), and on rows 14
# and 17 continuation rows of an earlier reply holding the phrase. Only those positions are measured; every other row
# is generated filler. The screen reader leaves the activity unknown; only old markers cause it.
FRAMED_MARKED = ('c300 c200 _ _ u60 c150 _ _ k29 _ b120 _ c300 c310 c200 c250 _ c180 _ _ u53 c300 _ _ k29 _ b100 _ '
                 'c200 _ _ u53 c310 c200 _ _ k28 _ b90 _ c140 _ _ u60 c300 c312 c310 c200 c150 c100 c80 c60 c40 c20 _ '
                 '_ k29 _ b120 _ c140 _ b90 _ b25 s315')
MARKER_PROSE = '  ' + 'x' * 60 + ' press esc to interrupt ' + 'x' * 80


def framed_marked(**rows):
    """The marked framed rest with the rows given (row number to its text) in place, padded to the width."""
    width, _ = FRAMED
    lines = framed(FRAMED_MARKED).splitlines()
    assert [at for at, line in enumerate(lines) if line.startswith('▸ Worked for')] == [8, 24, 36, 56]
    assert lines[14].startswith('  x') and lines[17].startswith('  x') and lines[64].startswith('• ')
    for at, text in {'r14': MARKER_PROSE, 'r17': MARKER_PROSE, **rows}.items():
        lines[int(at.removeprefix('r'))] = text.ljust(width)
    return '\n'.join(lines) + '\n'


def test_old_markers_above_the_last_clock_leave_the_reader_unknown_and_the_framed_rest_stands():
    screen = read_framed(framed_marked())
    assert type(screen) is codex.FramedScreen and screen.working is None and screen.box == ''
    assert forms.activity_class(screen) == forms.MENTION
    assert census.framed_history(screen, *FRAMED) and census.history_rest(screen)
    assert census.empty_framed(screen, *FRAMED)
    assert not census.empty(screen, *FRAMED)  # the plain form stays exactly as it was


@pytest.mark.parametrize('rows', [
    {'r60': MARKER_PROSE},
    {'r62': '• Working (12s • esc to interrupt)'},
    {'r62': '• Ran generated (3s • esc to interrupt)'},
    {'r60': '  ' + 'x' * 40 + ' (4s)'},
    {'r63': 'tab to queue message'},
    {'r40': 'Queued follow-up inputs'},
    {'r40': '  GPT-6.3 Astra high · ~/generated · label'},
], ids=['phrase-after-clock', 'live-heading-after-clock', 'live-row-after-clock', 'elapsed-after-clock',
        'queue-hint', 'preview', 'second-status'])
def test_every_live_sign_after_the_clock_and_every_whole_screen_sign_still_holds(rows):
    screen = read_framed(framed_marked(**rows))
    assert not census.framed_history(screen, *FRAMED) or not census.empty_framed(screen, *FRAMED)
    assert not census.empty_framed(screen, *FRAMED)


def test_a_scrolled_off_clock_holds():
    lines = framed_marked().splitlines()
    for at, line in enumerate(lines):
        if line.startswith('▸ Worked for'):
            lines[at] = ' ' * FRAMED[0]
    screen = read_framed('\n'.join(lines) + '\n')
    assert not census.framed_history(screen, *FRAMED) and not census.empty_framed(screen, *FRAMED)


def test_the_proof_holds_off_the_measured_form():
    screen = read_framed(framed_marked())
    assert not census.framed_history(screen, 319, 77)
    assert not census.framed_history(replace(screen, box='generated'), *FRAMED)
    assert not census.framed_history(Screen(screen.text, ''), *FRAMED)
    quiet = read_framed(framed(FRAMED_SEATS['two-bullets'][0]))
    assert quiet.working is False and not census.framed_history(quiet, *FRAMED)  # nothing to prove: no marker


@pytest.mark.parametrize('size', SIZES)
def test_the_plain_forms_keep_every_marker_as_a_hold(size):
    rows = frame(size).splitlines()
    rows[3] = MARKER_PROSE.ljust(size[0])
    screen = Screen('\n'.join(rows) + '\n', None)
    assert not census.empty(screen, *size) and not census.history_rest(screen)


def history_seat(harness='codex', version='0.180.0'):
    launch = SimpleNamespace(version=version)
    return SimpleNamespace(harness=SimpleNamespace(name=harness, program_pin=None), launched=lambda: launch)


@pytest.mark.parametrize('case', ['closed', 'open', 'unknown-turn', 'after-clock', 'plain', 'other-program',
                                  'other-release', 'known'])
def test_the_refresh_and_readiness_screen_check_takes_the_same_reading_on_a_closed_turn(case):
    """idle.history_rest, which the refresh gate and the plain refresh route read the screen through: not working only
    where the record shows the turn closed and the framed proof holds; every other screen exactly as it is."""
    from quarterdeck import idle
    text = framed_marked(**({'r60': MARKER_PROSE} if case == 'after-clock' else {}))
    screen = Screen(text, '') if case == 'plain' else read_framed(text)
    if case == 'known':
        screen = read_framed(framed(FRAMED_SEATS['two-bullets'][0]))
    state = SimpleNamespace(turn_open={'open': True, 'unknown-turn': None}.get(case, False), pending_tools=())
    changed = {'other-program': dict(harness='claude'), 'other-release': dict(version='0.177.1')}.get(case, {})
    seat = history_seat(**changed)
    read = idle.history_rest(seat, state, screen)
    if case == 'closed':
        assert read == replace(screen, working=False)
    else:
        assert read is screen
    door = SimpleNamespace(seat=seat, screen=lambda: screen)
    assert idle.refresh_screen(door, state) == read  # the gate's own ordinary reading, no census asked


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_the_marked_framed_rest_proves_only_with_the_record_and_the_process_census(crew, tmp_path, monkeypatch):
    """The old markers' proof admits the census as the quiet framed rest does; the ended record and the pinned process
    tree still decide, and a live child of the program holds."""
    live = scene(crew, FRAMED, tmp_path, monkeypatch)
    live.text = framed_marked()
    helper(live)
    complete(live.native)
    proved = idle.reading(crew.seat)
    assert proved.hold is None and proved.witness == idle.RECORD_AND_SCREEN
    process(live.root, 131, 123, 8 * HZ)
    thread(live.root, 123, 123, '131 ')
    assert idle.reading(crew.seat).hold is not None


def test_a_second_sign_after_an_accepted_live_row_holds_on_the_plain_form():
    """The plain reading accepts one live heading in its place; a second sign after it holds, never raises."""
    rows = [''] * 71
    rows[67] = '› ' + codex.PLACEHOLDER
    rows[64] = '• Working (12s • esc to interrupt)'
    assert forms._crew_activity(rows, 67, (-3,), empty=True) is True
    rows[65] = '  ' + 'x' * 20 + ' esc to interrupt'
    assert forms._crew_activity(rows, 67, (-3,), empty=True) is None
    rows[65] = '  ' + 'x' * 20 + ' (4s)'
    assert forms._crew_activity(rows, 67, (-3,), empty=True) is None
    assert forms._crew_activity(rows, 67, (-3,), empty=True, live_rows=range(60, 71)) is None
    assert forms._crew_activity(rows, 67, (-3,), empty=True, live_rows=range(66, 71)) is False



@pytest.mark.parametrize('rows', [
    {'r30': '• Working (3s • esc to interrupt)'},
    {'r14': '  ' + 'x' * 40 + ' (esc to interrupt'},
], ids=['live-heading-in-history', 'wrapped-marker'])
def test_a_live_heading_or_a_wrapped_marker_above_the_last_clock_is_history(rows):
    """Above a completion clock every activity sign is quoted text, whatever the door's transcript reading says."""
    screen = read_framed(framed_marked(**rows))
    assert forms.activity_class(screen) != forms.MENTION  # the door's own reading is unchanged, and holds
    assert census.framed_history(screen, *FRAMED) and census.empty_framed(screen, *FRAMED)


def test_the_quiet_rest_with_a_live_heading_in_history_stands():
    tokens, status = FRAMED_SEATS['two-bullets']
    rows = framed(tokens, status).splitlines()
    rows[20] = '• Working (3s • esc to interrupt)'.ljust(FRAMED[0])
    screen = read_framed('\n'.join(rows) + '\n')
    assert screen.working is None and census.empty_framed(screen, *FRAMED)


# A framed rest whose finished replies quote the live row, rebuilt as structure only: completion clocks at rows 18,
# 30 and 60, the last reply after 60, on row 8 a marker quoted in an earlier reply's prose, and on row 45 an earlier
# reply's indented list row that quotes the live heading's form with its time elided. Every other row is filler.
FRAMED_QUOTED = ('c300 c200 _ _ u60 c150 _ b120 c314 c200 _ _ u53 c300 c100 c50 _ _ k29 _ b100 _ c200 _ _ u53 c310 '
                 'c100 _ _ k28 _ b90 _ c300 c310 c200 _ b120 _ c300 c310 c250 _ c200 c238 c150 _ _ u60 c300 c312 c310 '
                 'c200 c150 c100 c80 c40 _ _ k29 _ b139 _ b25 s315')
QUOTED_MARKER = '  ' + 'x' * 38 + " ('esc to interrupt' " + 'x' * 200
QUOTED_LIVE = '  • ' + 'x' * 25 + ' • Working (… • esc to interrupt) ' + 'x' * 150


def framed_quoted(**rows):
    width, _ = FRAMED
    lines = framed(FRAMED_QUOTED).splitlines()
    assert [at for at, line in enumerate(lines) if line.startswith('▸ Worked for')] == [18, 30, 60]
    assert lines[8].startswith('  x') and lines[45].startswith('  x') and lines[64].startswith('• ')
    for at, text in {'r8': QUOTED_MARKER, 'r45': QUOTED_LIVE, **rows}.items():
        lines[int(at.removeprefix('r'))] = text.ljust(width)
    return '\n'.join(lines) + '\n'


@pytest.mark.parametrize('rows', [{}, {'r8': '  ' + 'x' * 300}], ids=['quoted-marker-and-live-form', 'live-form-only'])
def test_a_reply_quoting_the_live_row_above_the_last_clock_is_history(rows):
    screen = read_framed(framed_quoted(**rows))
    assert type(screen) is codex.FramedScreen and screen.working is None and screen.box == ''
    assert forms.activity_class(screen) == 'live-form'  # the door's own reading is unchanged
    assert census.framed_history(screen, *FRAMED) and census.history_rest(screen)
    assert census.empty_framed(screen, *FRAMED)


@pytest.mark.parametrize('rows', [
    {'r62': '• ' + 'x' * 30 + ' • Working (… • esc to interrupt) ' + 'x' * 40},
    {'r62': '• Working (12s • esc to interrupt)'},
    {'r40': '  2 background terminals running · /ps to view · /stop to close'},
    {'r62': '• ' + 'x' * 30 + ' 2 background ' + 'x' * 40},
], ids=['quoted-live-form-after-clock', 'live-heading-after-clock', 'terminal-row-above-clock', 'count-after-clock'])
def test_the_quoted_shape_holds_on_any_sign_after_the_clock_or_a_terminal_row_anywhere(rows):
    screen = read_framed(framed_quoted(**rows))
    assert not census.framed_history(screen, *FRAMED) and not census.empty_framed(screen, *FRAMED)


def test_the_refresh_screen_check_reads_the_quoted_shape_on_a_closed_turn():
    from quarterdeck import idle
    screen = read_framed(framed_quoted())
    state = SimpleNamespace(turn_open=False, pending_tools=())
    assert idle.history_rest(history_seat(), state, screen) == replace(screen, working=False)
    assert idle.history_rest(history_seat(), SimpleNamespace(turn_open=True, pending_tools=()), screen) is screen


@pytest.mark.parametrize('crew', ['codex'], indirect=True)
def test_the_quoted_framed_rest_proves_only_with_the_record_and_the_process_census(crew, tmp_path, monkeypatch):
    live = scene(crew, FRAMED, tmp_path, monkeypatch)
    live.text = framed_quoted()
    helper(live)
    complete(live.native)
    proved = idle.reading(crew.seat)
    assert proved.hold is None and proved.witness == idle.RECORD_AND_SCREEN
    process(live.root, 131, 123, 8 * HZ)
    thread(live.root, 123, 123, '131 ')
    assert idle.reading(crew.seat).hold is not None
