"""Enumerate generated queue prefixes through length seven against the actual Claude reader.

The native model permits a textless dequeue to take any queued item. A manual boundary and a
command row dated from that dequeue up to the boundary, excluding the boundary itself, prove
that it took a /compact in either row order. A single row or a timestamp outside the span proves
no such choice. An ordinary turn does not by itself
take an item. A pending compaction is still in flight until the pair is complete.

Run with PYTHONPATH=src python3 -B -m tests.measure_claude_queue_compaction [length].
The event alphabet has one named human text, one unrecorded input, one local command, textless
and named human dequeues, the two compaction rows and a completed turn. The command row samples
times before, within and after the span, including the exact endpoints. Each simulated event can
write several native rows. Also compare skipped lines around a settling turn on the full, follower
and cached append paths. All timestamps and records are generated.
"""
from collections import Counter
from dataclasses import dataclass, replace
from datetime import timedelta
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from quarterdeck.harness import claude, claude_watch
from quarterdeck.harness.json_record import _Snapshot

from tests.unit.test_claude_queue_hold import AT, SESSION, SKIPPED_LINE_CASES, dequeue, enqueue, on_2331, skipped_line_state, turn
from tests.unit.test_claude_queued_compaction import COMPACT, HUMAN, LEAD, boundary, command


@dataclass(frozen=True)
class Native:
    waiting: tuple[str | None, ...] = ()
    took: str | None = None
    compactions: int = 0


@dataclass(frozen=True)
class Departure:
    at: int
    command_valid: bool | None = None
    boundary_seen: bool = False


BOUNDARY_OFFSET = 2
COMMAND_TIMES = (
    ('before dequeue', -0.001, False),
    ('at dequeue', 0, True),
    ('37 ms after dequeue', 0.037, True),
    ('just before boundary', BOUNDARY_OFFSET - 0.001, True),
    ('at boundary', BOUNDARY_OFFSET, False),
    ('after boundary', BOUNDARY_OFFSET + 0.001, False),
)


def compaction_options(departure, worlds, turn_available):
    events = []
    if not departure.boundary_seen:
        events.append(('boundary', boundary(departure.at + BOUNDARY_OFFSET), replace(departure, boundary_seen=True)))
    if departure.command_valid is None:
        events.extend((f'command {name}', command(departure.at + offset), replace(departure, command_valid=valid))
                      for name, offset, valid in COMMAND_TIMES)
    for event, row, pending in events:
        if not pending.boundary_seen or pending.command_valid is None:
            yield event, [row], worlds, pending, turn_available
        elif not pending.command_valid:
            yield event, [row], worlds, None, turn_available
        elif proved := frozenset(replace(world, took=None, compactions=world.compactions + 1)
                                 for world in worlds if world.took == COMPACT):
            yield event, [row], proved, None, turn_available


def options(at, worlds, departure, turn_available):
    for name, text in (('compact', COMPACT), ('typed', HUMAN), ('unrecorded', None)):
        yield f'enqueue {name}', [enqueue(at, text)], frozenset(
            replace(world, waiting=(*world.waiting, text)) for world in worlds), departure, turn_available
    taken = frozenset(replace(world, waiting=world.waiting[:index] + world.waiting[index + 1:], took=item)
                      for world in worlds for index, item in enumerate(world.waiting))
    if taken:
        yield 'textless dequeue', [dequeue(at)], taken, Departure(at), True
    named = frozenset(replace(world, waiting=world.waiting[:index] + world.waiting[index + 1:], took=None)
                      for world in worlds if HUMAN in world.waiting for index in [world.waiting.index(HUMAN)])
    if named:
        yield 'named dequeue', [dequeue(at, HUMAN)], named, None, True
    if turn_available:
        yield 'ordinary turn', on_2331(turn(at)), worlds, None, False
    if departure is not None:
        yield from compaction_options(departure, worlds, turn_available)


def explore(record, length):
    tally = Counter()
    examples = {}
    claude_watch.joined_launches = lambda path: ({'resume': None}, [(AT - timedelta(hours=1), 'synthetic-pool')])

    def count(kind, sequence):
        tally[kind] += 1
        examples.setdefault(kind, sequence)

    def walk(sequence, physical_rows, worlds, departure, turn_available):
        depth = len(sequence)
        if depth:
            snapshot = _Snapshot('', (), list(enumerate(physical_rows, 1)), [], None, 0, len(physical_rows))
            state = claude._Reader(record, snapshot).state()
            tally[f'prefixes at depth {depth}'] += 1
            tally['prefixes'] += 1
            tally['prefixes with a compaction row'] += any(
                event == 'boundary' or event.startswith('command ') for event in sequence)
            for name, _, _ in COMMAND_TIMES:
                tally[f'prefixes with command {name}'] += f'command {name}' in sequence
            if not state.queued and any(world.waiting for world in worlds):
                count('false empty', sequence)
            if state.consumed.count(COMPACT) > min(world.compactions for world in worlds):
                count('false compact consumption', sequence)
            if state.queued and all(not world.waiting for world in worlds):
                count('held with no item in the native queue', sequence)
            if state.consumed.count(COMPACT) and not state.queued:
                count('clear after consuming a compaction', sequence)
            if state.consumed.count(COMPACT) and state.queued:
                count('held after consuming a compaction', sequence)
        if depth == length:
            return
        for event, rows, possible, next_departure, next_turn in options(
                10 + 4 * depth, worlds, departure, turn_available):
            walk((*sequence, event), [*physical_rows, *rows], possible, next_departure, next_turn)

    walk((), LEAD, frozenset({Native()}), None, False)
    skipped_cases = {}
    for index, (feed, place) in enumerate(SKIPPED_LINE_CASES):
        case = record.parent / f'skipped-{index}'
        case.mkdir()
        state = skipped_line_state(case / record.name, feed, place)
        # A missing row before the close could be an additional enqueue. After it, the earlier hold has settled.
        false_empty = place != 'after' and not state.queued
        tally['skipped line false empties'] += false_empty
        if false_empty:
            count('false empty', (feed, place))
        skipped_cases[f'{feed}, {place}'] = {'held': bool(state.queued), 'false empty': false_empty}

    return {**tally, 'false empty': tally['false empty'], 'false compact consumption': tally['false compact consumption'],
            'skipped line cases': skipped_cases, 'examples': examples}


if __name__ == '__main__':
    depth = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    with TemporaryDirectory(prefix='queue-compaction-model-') as folder:
        result = explore(Path(folder) / f'{SESSION}.jsonl', depth)
    print(json.dumps(result, indent=2))
    raise SystemExit(bool(result['false empty'] or result['false compact consumption']))
