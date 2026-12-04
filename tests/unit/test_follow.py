"""The follow view's room, event sources and terminal recording."""

from collections import deque
from io import StringIO
import json
import os
import re
from types import SimpleNamespace

import pytest

from quarterdeck import cli, follow, follow_view, post, post_dir, ship as shipmod


def test_attach_parser_retains_ordinary_session_and_accepts_follow_flags():
    parser = cli.build_parser()
    ordinary = parser.parse_args(['attach', 'Crew'])
    assert ordinary.session == 'Crew' and not ordinary.follow
    followed = parser.parse_args(['attach', '--follow', '--record', 'take.cast', '--fit', 'crew', 'Office'])
    assert followed.follow and followed.fit and followed.session == 'crew' and followed.sessions == ['Office']
    assert followed.record.name == 'take.cast'


def test_declared_sessions_and_selected_seats_are_the_only_columns(drydock):
    ship = shipmod.load(drydock)
    assert [session.name for session in follow.sessions(ship, [])] == ['bridge', 'office', 'crew']
    chosen = follow.sessions(ship, ['Crew', 'crew'])
    viewer = follow.Viewer(ship, None, chosen, None)
    assert viewer.sessions == {'Crew'}
    assert viewer.room.columns == (('worker-1',),)
    with pytest.raises(shipmod.ShipError, match='no session'):
        follow.sessions(ship, ['unknown'])


def test_room_gives_arrivals_priority_and_retains_working_labels():
    activity = {name: follow_view.Activity() for name in ('worker', 'stalled', 'arrival')}
    activity['worker'].observe(True, 0)
    activity['stalled'].observe(True, 0.5)
    room = follow_view.Room((tuple(activity),), activity)
    assert room.update(1, 10) == [{'stalled': 7}]
    activity['arrival'].arrived = 2
    assert room.update(2, 10)[0]['stalled'] == 7
    activity['arrival'].observe(True, 2.4)
    middle = room.update(2.5, 10)[0]
    assert sum(middle.values()) == 7 and set(middle.values()) == {3, 4}
    activity['arrival'].observe(False, 2.6)
    assert room.update(3, 10) == [{'arrival': 7}]  # coalesce recent moves
    room.update(4.35, 10)
    assert room.update(5.35, 10) == [{'stalled': 7}]
    rows = follow_view.compose(room.columns, room.target, [35], dict(zip(activity, activity)), {}, activity, 5.35)
    assert any('worker working' in row for row in rows)
    assert sum('──' in row for row in rows) == 3
    assert len(rows) == 10


def test_room_lingers_after_turn_and_leaves_idle_seats_as_labels():
    state = follow_view.Activity()
    room = follow_view.Room((('seat',), ()), {'seat': state})
    assert room.update(1, 12) == [{None: 11}, {None: 12}]
    state.observe(True, 2)
    room.update(2, 12)
    state.observe(None, 3)
    opening = room.update(3, 12)
    assert opening == [{'seat': 11}, {None: 12}]
    rows = follow_view.compose(room.columns, opening, [25, 25], {'seat': 'Seat'}, {}, room.activity, 3)
    assert 'Seat unread' in rows[0]  # an open window's bar is its first row
    state.observe(False, 4)
    assert room.update(6.99, 12)[0] == {'seat': 11}
    room.update(7, 12)
    assert room.update(8, 12) == [{None: 11}, {None: 12}]


def test_room_eases_over_one_second():
    state = follow_view.Activity()
    room = follow_view.Room((('seat',),), {'seat': state})
    start = 12.1
    assert room.update(start - 1, 101) == [{None: 100}]

    state.observe(True, start)
    for elapsed, opened in [(0, 0), (0.25, 16), (0.5, 50), (0.75, 84), (0.9, 97)]:
        assert room.update(start + elapsed, 101) == [{None: 100 - opened, 'seat': opened}]
    # Rounding can reach the final row count before the transition has ended.
    assert room.update(start + 29 / 30, 101) is not room.target
    assert room.update(start + 1, 101) is room.target
    assert room.target == [{'seat': 100}]


def test_room_waits_two_seconds_between_starts_when_activity_changes_mid_move():
    current, incoming = follow_view.Activity(), follow_view.Activity()
    room = follow_view.Room((('current', 'incoming'),), {'current': current, 'incoming': incoming})
    current.observe(True, 1)
    assert room.update(2, 9) == [{'current': 7}]
    start = 12.1
    incoming.arrived = start
    room.update(start, 9)
    assert room.target == [{'incoming': 7}]

    incoming.observe(True, start + 0.1)
    incoming.observe(False, start + 0.2)
    assert room.update(start + 0.5, 9) == [{'current': 4, 'incoming': 3}]
    assert room.update(start + 1, 9) == [{'incoming': 7}]
    assert room.update(start + 2 - 1 / 30, 9) == [{'incoming': 7}]
    assert room.update(start + 2, 9) == [{'incoming': 7, 'current': 0}]
    assert room.target == [{'current': 7}]
    assert room.update(start + 3, 9) == [{'current': 7}]


def test_viewer_schedules_30_hz_despite_render_time_and_early_wakes(monkeypatch):
    start = now = 50.0
    paints, mail = [], []
    activity = follow_view.Activity()
    keyboard, post_fd = 7, 8
    events = deque([(start + 0.018, post_fd), (start + 0.1, post_fd), (start + 0.135, keyboard)])

    def paint(stamp, size, observed, *, notice):
        nonlocal now
        paints.append((stamp, activity.arrived))
        now += 0.05 if len(paints) == 2 else 0.006
        return ('terminal',)

    def wait(descriptors, writers, errors, delay):
        nonlocal now
        stamp, descriptor = events[0]
        if stamp > now + delay:
            now += delay
            return [], [], []
        events.popleft()
        now = max(now, stamp)
        assert descriptor in descriptors
        if descriptor == post_fd:
            mail.append('seat')
        return [descriptor], [], []

    terminal = StringIO()
    terminal.fileno = lambda: 9
    arrivals = SimpleNamespace(fd=post_fd, notice=None, recipients=lambda: [mail.pop()] if mail else [], close=lambda: None)
    records = SimpleNamespace(current=({}, start), close=lambda: None)
    viewer = SimpleNamespace(ship=None, specs={}, tmux=None, checker=None, room=SimpleNamespace(activity={'seat': activity}),
                             presence=None, hold=lambda *_: None, paint=paint)
    monkeypatch.setattr(follow, 'Arrivals', lambda *_: arrivals)
    monkeypatch.setattr(follow, 'Records', lambda *_: records)
    monkeypatch.setattr(follow, 'Liveness', lambda *_: SimpleNamespace(current=follow.Presence(follow.RUNNING),
                                                                       close=lambda: None))
    monkeypatch.setattr(follow.os, 'get_terminal_size', lambda _: os.terminal_size((80, 24)))
    monkeypatch.setattr(follow.os, 'read', lambda *_: b'q')
    monkeypatch.setattr(follow.select, 'select', wait)
    follow.Viewer.run(viewer, keyboard, terminal, None, clock=lambda: now)

    times, last_arrivals = zip(*paints)
    assert times == pytest.approx([start, start + 1 / 30, start + 1 / 30 + 0.05, start + 2 / 30 + 0.05])
    assert last_arrivals == pytest.approx([float('-inf'), start + 0.018, start + 0.018, start + 0.1])
    assert not events


def test_display_keeps_bottom_rows_styles_and_crops_the_right():
    source = 'TOP\n\x1b[38;5;11m漢字abcdef\nlast\x1b]0;title\x07!\x1b[2J\n'
    rows = follow_view.screen_rows(source, 6, 2)
    assert '漢字ab' in rows[0] and 'abcdef' not in rows[0] and 'TOP' not in ''.join(rows)
    assert rows[1].startswith('\x1b[38;5;11mlast!')
    assert not any(token in ''.join(rows) for token in ('title', '\x1b[2J'))


def test_cast_records_only_the_terminal_output_and_resize():
    terminal, cast = StringIO(), StringIO()
    frames = follow_view.TerminalFrames(terminal, cast, clock=iter(range(12)).__next__)
    frames.paint((30, 20), ('first',))
    frames.paint((30, 20), ('first',))
    frames.paint((30, 20), ('next',))
    frames.paint((26, 15), ('next',))
    frames.close()
    header, *events = map(json.loads, cast.getvalue().splitlines())
    assert (header['version'], header['width'], header['height']) == (2, 30, 20)
    assert [event[1] for event in events] == ['o', 'o', 'r', 'o', 'o']
    assert events[2][2] == '26x15'
    assert events[-1][2] == '' and events[-1][0] > events[-2][0]
    assert ''.join(event[2] for event in events if event[1] == 'o') == terminal.getvalue()


def test_cast_exclusive_creation_keeps_existing_recording(tmp_path):
    path = tmp_path / 'original.cast'
    with follow.open_cast(path) as stream:
        stream.write('original recording')
    with pytest.raises(shipmod.ShipError, match='cannot create cast'):
        follow.open_cast(path)
    assert path.read_text() == 'original recording'


def test_store_arrivals_read_only_new_messages_and_ignore_ack(drydock, monkeypatch):
    ship = shipmod.load(drydock)
    store = post.Store(ship.runtime)
    historical = store.new('order', 'issuer', 'worker-1', 'historical')
    events = follow.Arrivals(ship, {'worker-1'})
    read = post_dir.read_bytes
    touched = []

    def save_read(path, **options):
        if path.parent == store.dir:
            touched.append(path.stem)
        return read(path, **options)

    monkeypatch.setattr(post_dir, 'read_bytes', save_read)
    try:
        assert events.recipients() == set()
        new = store.new('order', 'issuer', 'worker-1', 'arrives')
        store.new('ack', 'captain', 'worker-1', 'claims')
        store.new('order', 'issuer', 'desk', 'other session')
        touched.clear()
        assert events.recipients() == {'worker-1'}
        assert new.id in touched and historical.id not in touched
        assert events.recipients() == set()
    finally:
        events.close()


def test_record_observation_does_not_discover_or_capture_a_screen(drydock, monkeypatch):
    ship = shipmod.load(drydock)
    spec = ship.seats['worker-1']
    launch = SimpleNamespace(pane='%55', pid=123, at='start')
    seen = []

    class Synthetic:
        def __init__(self, record):
            self.spec = spec
            self.record = record

        def launched(self):
            return launch

        def pane(self):
            return SimpleNamespace(dead=False)

        def lookup_record(self):
            return self.record

    monkeypatch.setattr(follow, 'Seat', Synthetic)
    monkeypatch.setattr(follow.record_follow, 'state',
                        lambda seat, record: seen.append(record) or SimpleNamespace(turn_open=True, model='observed'))
    monkeypatch.setattr(follow, 'read_seat', lambda *_: Synthetic(None))
    assert follow.observe(ship, (spec,), None)[spec.name].turn_open is None and not seen
    monkeypatch.setattr(follow, 'read_seat', lambda *_: Synthetic('pinned'))
    reading = follow.observe(ship, (spec,), None)[spec.name]
    assert reading.turn_open is True and reading.model == 'observed' and seen == ['pinned']


STYLE = re.compile(r'\x1b\[[0-9;]*m')
SCREEN = '\n'.join(f'line {index}' for index in range(1, 8)) + '\n❯ prompt'


def _scene(times, *, opening=True):
    """A fabricated room: one column, the captain over the engineer, the captain opening (or closing) at 10 s."""
    activity = {'cap': follow_view.Activity(), 'eng': follow_view.Activity()}
    room = follow_view.Room((('cap', 'eng'),), activity)
    if not opening:
        activity['cap'].observe(True, 0)
    room.update(0, 12)
    activity['cap'].observe(opening, 10)
    frames = []
    for now in times:
        plans = room.update(now, 12)
        rows = follow_view.compose(room.columns, plans, [30], {'cap': 'Captain', 'eng': 'Engineer'},
                                   {'cap': SCREEN}, activity, now, room.extents)
        frames.append([STYLE.sub('', row) for row in rows])
    return frames


def _bar_and_text(rows):
    bar = next(index for index, row in enumerate(rows) if row.startswith('── Captain'))
    text = next((index for index, row in enumerate(rows) if row.startswith('line ')), None)
    return bar, text, [row.strip() for row in rows if row.startswith(('line ', '❯'))]


def test_an_opening_window_bar_glides_up_carrying_its_text():
    frames = _scene([10 + step / 30 for step in range(31)])
    bars = [_bar_and_text(rows)[0] for rows in frames]
    assert bars[0] == 10 and bars[-1] == 0 and bars == sorted(bars, reverse=True), bars
    assert len(set(bars)) >= 8, 'the bar passes through the rows between, over the second'
    final = _bar_and_text(frames[-1])[2]
    for rows in frames:
        bar, text, shown = _bar_and_text(rows)
        if text is not None:
            # The text keeps its place under the bar: the window shows the top of its text and never draws it
            # from the bottom up.
            assert text - bar == 3 and shown == final[:len(shown)], (bar, text, shown)
    assert all(rows[-1].startswith('── Engineer') for rows in frames)


def test_a_closing_window_bar_glides_down_carrying_its_text():
    # A finished turn lingers three seconds before its window closes.
    frames = _scene([10 + follow_view.LINGER + step / 30 for step in range(31)], opening=False)
    activity_bars = [_bar_and_text(rows)[0] for rows in frames]
    assert activity_bars[-1] == 10 and activity_bars == sorted(activity_bars)
    first = _bar_and_text(frames[0])
    for rows in frames:
        bar, text, shown = _bar_and_text(rows)
        if text is not None:
            assert text - bar == first[1] - first[0] and shown == first[2][:len(shown)]


def test_seat_labels_use_their_palette_colours_and_the_divider_uses_its_own():
    activity = {name: follow_view.Activity() for name in ('a', 'b', 'c')}
    rows = follow_view.compose((('a', 'b'), ('c',)), [{None: 4}, {None: 5}], [20, 20],
                               {name: name.upper() for name in activity}, {}, activity, 0)
    painted = follow_view.colours((('a', 'b'), ('c',)))
    assert len(set(painted.values())) == 3
    for name in activity:
        bar = next(row for row in rows if f'{name.upper()}' in STYLE.sub('', row) and '──' in row)
        assert f'{follow_view.BOLD}{painted[name]}{name.upper()}' in bar
    assert all(f'{follow_view.DIVIDER}│{follow_view.RESET}' in row for row in rows)


def test_seat_colours_repeat_after_eight_in_column_order():
    left = ('e', 'a', 'h', 'b', 'i')
    right = ('d', 'k', 'c', 'j', 'g', 'f')
    painted = follow_view.colours((left, right))
    ordered = tuple(painted[name] for name in left + right)
    assert len(set(ordered[:8])) == 8
    assert ordered[:8] == follow_view.SEAT_COLOURS
    assert ordered[8:] == ordered[:3]
    assert all(first != second for first, second in zip(ordered, ordered[1:]))


def test_a_recorded_move_is_the_painted_move_frame_for_frame():
    terminal, cast = StringIO(), StringIO()
    times = [10 + step / 30 for step in range(31)]
    now = [0.0]
    frames = follow_view.TerminalFrames(terminal, cast, clock=lambda: now[0])
    scene = _scene(times)
    for time, rows in zip(times, scene):
        now[0] = time
        frames.paint((30, 12), tuple(rows))
    now[0] = 11.5
    frames.close()
    _, *events = map(json.loads, cast.getvalue().splitlines())
    output = [event for event in events if event[1] == 'o' and event[2]]
    assert ''.join(event[2] for event in events if event[1] == 'o') == terminal.getvalue()
    # Every distinct painted layout is recorded, at the moment it was painted, and no other.
    changes = [time for index, (time, rows) in enumerate(zip(times, scene)) if index == 0 or rows != scene[index - 1]]
    assert [event[0] for event in output] == pytest.approx(changes)
    assert len(changes) == 11  # whole rows: ten rows of travel over the second, plus the first frame


TALL = '\n'.join(f'source {index}' for index in range(1, 41)) + '\n'


@pytest.mark.parametrize('ends', ['first', 'second'])
def test_two_open_windows_keep_their_latest_rows_across_both_ends_of_a_move(ends):
    """Both seats open, 11 rows each in a 24-row column; one ends and its linger expires, so the other grows.
    Every frame, from rest through the move to rest, shows the other window's latest rows: no crop switch at either
    boundary, before or after the allocation changes."""
    names = ('first', 'second')
    activity = {name: follow_view.Activity() for name in names}
    for name in names:
        activity[name].observe(True, 0)
    room = follow_view.Room((names,), activity)
    assert room.update(0, 24) == [{'first': 11, 'second': 11}]
    other = 'second' if ends == 'first' else 'first'
    activity[ends].observe(False, 0.99)
    start = 0.99 + follow_view.LINGER
    shown_before = None
    for now in [start - 1 / 30, start - 0.01, *(start + step / 300 for step in range(301)), start + 1.01]:
        plans = room.update(now, 24)
        rows = [STYLE.sub('', row) for row in follow_view.compose(
            room.columns, plans, [30], {name: name.title() for name in names}, {name: TALL for name in names},
            activity, now, room.extents)]
        bar = next(index for index, row in enumerate(rows) if row.startswith(f'── {other.title()}'))
        height = plans[0][other]
        window = [row.strip() for row in rows[bar + 1:bar + 1 + height]]
        assert window == [f'source {index}' for index in range(41 - height, 41)], (now, height, window)
        if shown_before is not None and height == shown_before[0]:
            assert window == shown_before[1], 'the same allocation shows the same rows'
        shown_before = (height, window)
    assert room.target == [{other: 22}]
