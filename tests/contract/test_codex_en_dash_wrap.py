"""Codex 0.177.1 breaks a composer row directly after an en dash; generated text in the two kept frames' shape.

The comparison is the pinned line-break table's (codex_editor.table_matches); its own tests are in
tests/unit/test_codex_linebreak_0177.py.

The two kept frames: a pane 319 columns wide (316 text columns), a 2-line payload (a head carrying its message's
own id, then one long body line), painted as 4 rows of 317 cells. The first body row breaks at a space; the second
ends directly after U+2013 between two digits, with no space, because the next piece did not fit. Every row is
padded with spaces to 317 cells. No text here comes from a message or a record.
"""

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace

import pytest

from quarterdeck import input_receipt
from quarterdeck.door import Door
from quarterdeck.harness.capabilities import complete_box_wrap_rules
from quarterdeck.harness.codex import CodexHarness
from quarterdeck.harness.codex_editor import table_matches as en_dash_matches
from quarterdeck.tmux import Pane

from .test_padded_box import capture

EN_DASH = '\u2013'
WIDTH, HEIGHT = 319, 77
COLUMNS = 316  # CodexHarness().box_columns(WIDTH)
PAINTED = 317  # each row's cells, padding included, as both frames show
WORDS = ('amber', 'basalt', 'cobalt', 'dune', 'ember', 'fjord', 'garnet', 'harbor', 'indigo', 'juniper')


def filler(length: int, seed: int = 0) -> str:
    """Exactly ``length`` characters of generated words with single spaces, ending in a word."""
    words, size, index = [], -1, seed
    while size + 1 + len(WORDS[index % len(WORDS)]) <= length - 6:
        words.append(WORDS[index % len(WORDS)])
        size += 1 + len(words[-1])
        index += 1
    words.append('x' * (length - size - 1))
    text = ' '.join(words)
    assert len(text) == length and not text.endswith(' ')
    return text


def head(message: str, re: str) -> str:
    return f'qd > answer from tester · ans-{message} · re que-{re}'


def body(second: int = 315, dash: str = EN_DASH, extra: str = '') -> str:
    """Row one of COLUMNS characters, then a space, then ``second`` characters that end in ``09:00`` and a dash,
    then the rest, which begins with a piece that cannot fit on the second row."""
    first = filler(COLUMNS, seed=0)
    second_row = filler(second - len(' stamp 09:00') - 1, seed=3) + ' stamp 09:00' + dash
    return f'{first} {second_row}09:40 or {filler(58, seed=6)}{extra}'


def payload(message: str = 'a1b2c3', re: str = 'd4e5f6', **shape) -> str:
    return f'{head(message, re)}\n{body(**shape)}\n'


def rows(text: str, second: int = 315, painted: int = PAINTED) -> list[str]:
    """The program's rows for ``text`` in the kept frames' shape, each padded to ``painted`` cells."""
    first_line, line = text.rstrip('\n').split('\n')
    cut = line.index(' ', COLUMNS - 1)
    assert cut == COLUMNS
    one, rest = line[:cut], line[cut + 1:]
    two, three = rest[:second], rest[second:]
    return [row.ljust(painted) for row in (first_line, one, two, three)]


def frame(text: str, **shape) -> str:
    return '\n'.join(rows(text, **shape))


def door_on(box: str, version: str = '0.177.1', pid: int | None = None):
    pane = Pane('%1', 'Measurement', 'draft', 123, WIDTH, HEIGHT, False, False, None)
    screen_text = capture('codex', box, width=WIDTH)
    launch = SimpleNamespace(version=version, pane=pane.id, pid=pane.pid if pid is None else pid)
    seat = SimpleNamespace(harness=CodexHarness(), pane=lambda: pane, read_pane=lambda: (pane, screen_text),
                           launched=lambda: launch, tmux=SimpleNamespace())
    door = Door(seat)
    return door, door.screen()


def test_the_generated_frame_has_the_kept_frames_shape():
    text = payload()
    shown = rows(text)
    assert CodexHarness().box_columns(WIDTH) == COLUMNS
    assert [len(row) for row in shown] == [PAINTED] * 4
    assert [len(row.rstrip(' ')) for row in shown] == [len(head('a1b2c3', 'd4e5f6')), COLUMNS, 315, 67]
    assert shown[2].rstrip(' ').endswith('09:00' + EN_DASH) and shown[3].startswith('09:40 ')


def test_codex_0_177_1_matches_its_own_paste_where_a_row_breaks_after_an_en_dash():
    text = payload()
    door, screen = door_on(frame(text))
    box = CodexHarness().box(text)
    assert not box.matches(screen.box, COLUMNS)  # the ordinary comparison cannot place the break
    assert door.matches(box, screen)
    assert door.held_matches(box, screen)  # qd submit and the second look follow the door's own comparison


@pytest.mark.parametrize('launch', [dict(version='0.166.0'), dict(version='0.178.0'), dict(version=None),
                                    dict(pid=456)])
def test_the_rule_needs_the_exact_release_and_the_same_launch(launch):
    text = payload()
    door, screen = door_on(frame(text), **launch)
    box = CodexHarness().box(text)
    assert not door.matches(box, screen)
    assert not door.held_matches(box, screen)


def test_only_codex_0_177_1_carries_the_en_dash_rule():
    assert [version for version, _ in complete_box_wrap_rules('codex')] == ['0.166.0', '0.177.1']
    assert [version for version, _ in complete_box_wrap_rules('pi')] == ['0.79.0']
    assert all(complete_box_wrap_rules(name) == () for name in ('claude', 'grok', 'opencode', 'antigravity', 'muse'))


def test_two_identical_bodies_in_succession_each_match_only_their_own_head():
    first, second = payload('a1b2c3', 'd4e5f6'), payload('f6e5d4', 'c3b2a1')
    assert first.split('\n')[1] == second.split('\n')[1]
    for own, other in ((first, second), (second, first)):
        door, screen = door_on(frame(own))
        assert door.matches(CodexHarness().box(own), screen)
        assert not door.matches(CodexHarness().box(other), screen)
        assert not door.held_matches(CodexHarness().box(other), screen)


def test_two_identical_bodies_in_succession_are_each_confirmed_only_by_their_own_record_input(tmp_path):
    start = datetime(2031, 3, 4, 5, 6, 7, tzinfo=timezone.utc)
    first, second = payload('a1b2c3', 'd4e5f6'), payload('f6e5d4', 'c3b2a1')

    def row(kind, item, seconds):
        return {'type': kind, 'timestamp': (start + timedelta(seconds=seconds)).isoformat(), 'payload': item}

    def user(text, seconds):
        return row('response_item', {'type': 'message', 'role': 'user',
                                     'content': [{'type': 'input_text', 'text': text}]}, seconds)

    def record(*inputs):
        path = tmp_path / f'rollout-{len(inputs)}.jsonl'
        lines = [row('session_meta', {'id': 'synthetic-session'}, 0), *inputs]
        path.write_text(''.join(json.dumps(line) + '\n' for line in lines))
        return path

    only_first = record(user(first, 1))
    assert input_receipt.confirmed('codex', only_first, first, start) == 'delivered'
    assert input_receipt.confirmed('codex', only_first, second, start) is None
    both = record(user(first, 1), user(second, 2))
    assert input_receipt.confirmed('codex', both, second, start + timedelta(seconds=2)) == 'delivered'
    assert input_receipt.confirmed('codex', both, second, start + timedelta(seconds=3)) is None


def changed(shown: str, at_row: int, old: str, new: str) -> str:
    lines = shown.split('\n')
    assert old in lines[at_row]
    lines[at_row] = lines[at_row].replace(old, new, 1)
    return '\n'.join(lines)


def near_misses():
    text = payload()
    shown = frame(text)
    yield 'the next piece would have fitted', payload(second=309), frame(payload(second=309), second=309)
    yield 'a non-breaking hyphen (GL)', payload(dash='\u2011'), frame(payload(dash='\u2011'))
    yield 'a combining mark in the line', payload(extra=' e\u0301'), frame(payload(extra=' e\u0301'))
    yield 'a hyphen-minus shown for the en dash', text, changed(shown, 2, EN_DASH, '-')
    yield 'one character changed', text, changed(shown, 1, 'basalt', 'basalt'[::-1])
    yield 'a space dropped inside a row', text, changed(shown, 3, ' or ', ' or')
    yield 'a space added at the wrap', text, changed(shown, 3, '09:40', ' 09:40')
    yield "the previous message's head", payload('f6e5d4', 'c3b2a1'), shown
    yield 'a partial paste', text, '\n'.join(shown.split('\n')[:3])
    yield 'the last row cut short', text, '\n'.join([*shown.split('\n')[:3], rows(text)[3][:40]])
    yield 'padding past the pane', text, '\n'.join(row + ' ' * (WIDTH + 2) for row in shown.split('\n'))
    yield 'a body with trailing spaces', payload(extra='  '), frame(payload(extra='  '))
    yield 'a break before the en dash', text, frame(text, second=314)


@pytest.mark.parametrize(('text', 'shown'), [pytest.param(t, s, id=name) for name, t, s in near_misses()])
def test_near_misses_hold(text, shown):
    assert not en_dash_matches(text, shown, COLUMNS)
    door, screen = door_on(shown)
    box = CodexHarness().box(text)
    assert not door.matches(box, screen)
    assert not door.held_matches(box, screen)


@pytest.mark.parametrize('dash', ['\u2014', '\u2012', '|'], ids=['em dash (B2)', 'figure dash (BA)', 'bar (BA)'])
def test_the_table_places_other_breaks_after_a_dash_the_same_way(dash):
    text = payload(dash=dash)
    door, screen = door_on(frame(text))
    assert door.matches(CodexHarness().box(text), screen)
    if dash != '|':  # the established table classes '|' already; the two dashes it does not
        assert not CodexHarness().box(text).matches(screen.box, COLUMNS)


def test_a_typed_double_space_inside_a_row_is_kept_and_never_taken_for_padding():
    text = payload()
    doubled = text.replace(' or ', ' or  ', 1)
    assert en_dash_matches(doubled, frame(doubled), COLUMNS)
    assert not en_dash_matches(doubled, frame(text), COLUMNS)
    assert not en_dash_matches(text, frame(doubled), COLUMNS)


def test_without_an_en_dash_the_rule_adds_nothing():
    text = payload(dash=':')
    assert EN_DASH not in text and not CodexHarness().box(text).matches(frame(text), COLUMNS)
    assert not en_dash_matches(text, frame(text), COLUMNS)
