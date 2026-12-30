"""A sender's note on a person's seat: a recent watch delivery is said as such, never as an armed watch, and only on
the proof of the seat's current generation and launch (inbox_watch.recent_delivery). Synthetic stores, a real accepted
print made by the existing helpers, and an injected clock: nothing live."""

from datetime import timedelta
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import cli, inbox_watch, post, post_dir, trusted_files, watch_marker_retirement

from .test_post_retirement import service, watch_batch

NAME = 'builder'
GENERATION = 'a' * 32
LAUNCH = {'pid': 100, 'at': '2026-12-14T00:00:00+00:00', 'pane': '%1', 'pool': 'synthetic-pool', 'harness': 'fake'}
RECENT = f'recent watch delivery on {NAME}; waits in the inbox'
ABSENT = f'no watch armed on {NAME}; waits in the inbox'


def write_launch(runtime, data=LAUNCH):
    path = trusted_files.path(runtime, NAME, trusted_files.LAUNCH)
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


REGISTERED = '2026-12-14T00:00:01+00:00'
ABSENT_FIELD = object()


def write_offer(runtime, generation, launch_hash, *, launch=LAUNCH, seat=NAME, watch=f'4242 {REGISTERED}'):
    _, offered = watch_marker_retirement._names(generation)
    identity = {f'launch_{key}': launch.get(key) for key in ('at', 'pid', 'pane', 'pool', 'harness')}
    raw = dict(seat=seat, generation=generation, launch=launch_hash, **identity)
    if watch is not ABSENT_FIELD:
        raw['watch'] = watch
    path = runtime / 'post' / 'attempts' / offered
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(raw))
    return path


def write_generation(runtime, generation):
    path = post.watch_file(runtime, NAME).parent / 'watch-generation'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(generation)


@pytest.fixture
def world(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    s = service(runtime)
    _, attempts, companions = watch_batch(s, 2, generation=GENERATION)  # a real accepted, printed batch
    launch_hash = write_launch(runtime)
    write_offer(runtime, GENERATION, launch_hash)
    write_generation(runtime, GENERATION)  # the watch printed and exited: no watch file, the generation stays
    launched = SimpleNamespace(pid=LAUNCH['pid'], pane=LAUNCH['pane'], at=LAUNCH['at'])
    seat = SimpleNamespace(ship=SimpleNamespace(runtime=runtime), name=NAME, session=SimpleNamespace(human=True),
                           trusted=trusted_files.folder(runtime, NAME), launched=lambda: launched)
    spec = SimpleNamespace(session='people', sandbox=False)
    ship = SimpleNamespace(runtime=runtime, forward={}, seats={NAME: spec}, seat=lambda name: spec,
                           session_of=lambda spec: SimpleNamespace(human=True))
    monkeypatch.delenv('QD_SEAT', raising=False)
    monkeypatch.setattr(cli, 'seat_of', lambda *args: seat)
    delivered = max(attempt.when for attempt in attempts)

    def note(after):
        return cli.delivery_note(ship, NAME, now=delivered + after)

    return SimpleNamespace(runtime=runtime, seat=seat, ship=ship, note=note, delivered=delivered,
                           companions=companions, launch_hash=launch_hash)


def test_the_note_says_a_recent_delivery_before_and_not_at_expiry(world):
    assert world.note(timedelta(0)) == RECENT
    assert world.note(timedelta(seconds=29.999)) == RECENT
    assert world.note(timedelta(seconds=30)) == ABSENT  # exactly at expiry: as today
    assert world.note(timedelta(seconds=-0.001)) == ABSENT  # evidence ahead of now: no proof


def test_a_conflict_is_still_named_first_in_the_grace(world, monkeypatch):
    monkeypatch.setattr(inbox_watch, 'conflict', lambda seat: inbox_watch.RIVALS)
    assert world.note(timedelta(seconds=1)) == f'{inbox_watch.RIVALS} on {NAME}; waits in the inbox'


def test_a_restricted_view_says_nothing_of_the_watch(world, monkeypatch):
    monkeypatch.setattr(cli, '_post_view_restricted', lambda ship: True)
    assert world.note(timedelta(seconds=1)) == 'human session; read it with qd inbox; watch state is not visible here'


def test_an_unknown_watch_reading_is_said_unknown(world):
    write_generation(world.runtime, 'not a generation')
    assert world.note(timedelta(seconds=1)) == f'watch state unknown on {NAME}; waits in the inbox'


def test_a_rearmed_watch_is_armed(world, monkeypatch):
    monkeypatch.setattr(cli.post, 'watch_reading', lambda runtime, seat: post.WatchReading(True, 'c' * 32))
    assert world.note(timedelta(seconds=1)) == 'watch armed, prints it'


def other_launch(world):
    world.seat.launched = lambda: SimpleNamespace(pid=101, pane=LAUNCH['pane'], at=LAUNCH['at'])


def other_generation(world):
    write_generation(world.runtime, 'b' * 32)  # a newer arm with no print of its own


def missing_evidence(world):
    for path in world.companions:
        path.unlink()
    world.companions[0].parent.rmdir()


def offer_of_another_launch(world):
    write_offer(world.runtime, GENERATION, '0' * 64)


def offer_of_another_seat(world):
    write_offer(world.runtime, GENERATION, world.launch_hash, seat='someone-else')


def too_many_entries(world):
    folder = world.companions[0].parent
    for number in range(inbox_watch.RECENT_MEMBERS):
        (folder / f'pad-{number}.tmp').write_text('')


def a_link_in_the_folder(world):
    folder = world.companions[0].parent
    os.symlink(world.companions[0], folder / 'linked.json')


def a_changed_print(world):
    evidence = json.loads(world.companions[0].read_text())
    evidence['print']['sha256'] = 'b' * 64
    world.companions[0].write_text(json.dumps(evidence))


def a_member_not_delivered_by_the_watch(world):
    name = world.companions[0].name
    path = post.attempt_path(world.runtime, name)
    data = json.loads(path.read_text())
    data['result'] = 'delivered'
    path.write_text(json.dumps(data))


@pytest.mark.parametrize('unproved', [other_launch, other_generation, missing_evidence, offer_of_another_launch,
                                      offer_of_another_seat, too_many_entries, a_link_in_the_folder,
                                      a_changed_print, a_member_not_delivered_by_the_watch])
def test_anything_unproved_keeps_the_note_as_today(world, unproved):
    unproved(world)
    assert world.note(timedelta(seconds=1)) == ABSENT


def test_a_generation_or_launch_that_moves_while_it_is_read_proves_nothing(world, monkeypatch):
    real, readings = post.watch_reading, []

    def moving(runtime, seat):
        readings.append(seat)
        reading = real(runtime, seat)
        return reading if len(readings) == 1 else post.WatchReading(False, 'd' * 32)

    monkeypatch.setattr(post, 'watch_reading', moving)
    assert world.note(timedelta(seconds=1)) == ABSENT
    assert len(readings) == 2  # the note's own reading, then the helper's at its end


def test_one_generation_by_exact_names_and_no_history(world, monkeypatch):
    listed = []
    scandir = os.scandir

    def recorded(target):
        listed.append(target)
        return scandir(target)

    def refused(*args, **kwargs):
        pytest.fail('the note never reads the whole history')

    monkeypatch.setattr(inbox_watch.os, 'scandir', recorded)
    monkeypatch.setattr(inbox_watch, 'accepted_prints', refused)
    monkeypatch.setattr(inbox_watch, 'accepted_batch', refused)
    monkeypatch.setattr(post_dir, 'json_paths', refused)
    monkeypatch.setattr(post_dir, 'list_children', refused)
    assert world.note(timedelta(seconds=1)) == RECENT
    assert len(listed) == 1, 'one bounded listing: the current generation folder alone'


@pytest.mark.parametrize('watch', [
    '4242',                                # no time
    f'4242 {REGISTERED} extra',            # a third field
    f'0 {REGISTERED}',                     # a pid that is not positive
    f'-1 {REGISTERED}',
    f'pid {REGISTERED}',                   # not a number
    '4242 2026-12-14T00:00:01',            # a time without its offset
    '4242 not-a-time',
    7,                                     # not the two-field text at all
    ABSENT_FIELD,
], ids=['no-time', 'extra-field', 'zero-pid', 'negative-pid', 'word-pid', 'naive-time', 'bad-time', 'number', 'absent'])
def test_a_damaged_registration_gives_the_ordinary_note_and_never_interrupts_the_post(world, watch):
    write_offer(world.runtime, GENERATION, world.launch_hash, watch=watch)
    assert world.note(timedelta(seconds=1)) == ABSENT


@pytest.mark.parametrize('change', ['vanished', 'changed'])
def test_an_offer_that_vanishes_or_changes_while_it_is_read_proves_nothing(world, monkeypatch, change):
    _, offered = watch_marker_retirement._names(GENERATION)
    path = world.runtime / 'post' / 'attempts' / offered
    real, readings = post.watch_reading, []

    def meanwhile(runtime, seat):
        readings.append(seat)
        if len(readings) == 2:  # the helper's own reading near its end: the offer moves before its last check
            if change == 'vanished':
                path.unlink()
            else:
                write_offer(world.runtime, GENERATION, world.launch_hash, watch=f'4343 {REGISTERED}')
        return real(runtime, seat)

    monkeypatch.setattr(post, 'watch_reading', meanwhile)
    assert world.note(timedelta(seconds=1)) == ABSENT
    assert len(readings) == 2
