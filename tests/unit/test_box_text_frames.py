"""The frame the door read when it raised 'text in the box' for a Codex crew seat, kept by the service's alarm transition
as private runtime evidence (box_text_frames). Generated frames on a synthetic pane: no program runs.
"""

import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import auth_failure, box_text_frames, durable, watch
from quarterdeck.door import Door
from quarterdeck.ship import SeatSpec, Session
from .test_door_unread_screen import READABLE, crew  # noqa: F401 -- a synthetic Codex crew seat past its start bound
from .test_pending_delivery import setup  # noqa: F401


@pytest.fixture
def drafted(crew, tmp_path):
    """The crew seat with a draft in its box, beside a systems seat that its door alarm goes to."""
    svc, seat, live, record = crew
    svc.ship.seats['spock'] = SeatSpec('spock', 'bridge', 'systems', 'codex', ('test',), cwd=tmp_path)
    svc.systems_recipients = lambda _seat: ['spock']
    live.update(form=READABLE, box='a generated draft', below='')
    return svc, seat, live


def folder(seat):
    return seat.ship.runtime / box_text_frames.FOLDER / seat.name


def kept(seat):
    path = folder(seat)
    return sorted(p.read_text() for p in path.iterdir()) if path.is_dir() else []


def shown(live):
    return READABLE.format(box=live['box'].replace('\n', '\n  '))


def alarm_bodies(svc):
    return [message.body for message in svc.store.all() if message.to == 'spock']


def service_log(svc):
    return svc.log_path.read_text() if svc.log_path.exists() else ''


def test_the_alarm_keeps_the_exact_frame_the_door_read_privately_and_nowhere_else(drafted):
    svc, seat, live = drafted
    svc.needs_human(seat)
    assert svc.told[seat.name] == box_text_frames.REASON
    assert kept(seat) == [shown(live)]
    [path] = folder(seat).iterdir()
    assert path.stat().st_mode & 0o777 == 0o600 and folder(seat).stat().st_mode & 0o777 == 0o700
    assert any(box_text_frames.REASON in body for body in alarm_bodies(svc)), 'the alarm is raised as before'
    assert not any('a generated draft' in body for body in alarm_bodies(svc)), 'no frame in an alert body'
    assert 'a generated draft' not in service_log(svc), 'no frame in a log'


def test_the_frame_kept_is_the_one_already_read_never_a_later_capture(drafted):
    svc, seat, live = drafted
    frames = iter([shown(live)])
    later = shown({'box': 'a later screen'})
    svc.tmux.capture = lambda *a, **k: next(frames, later)
    svc.needs_human(seat)
    assert kept(seat) == [shown(live)]


def test_only_the_transition_keeps_a_frame_and_an_unchanged_frame_is_not_written_again(drafted):
    svc, seat, live = drafted
    svc.needs_human(seat)
    live['box'] = 'a generated draft, edited'
    svc.needs_human(seat)  # the reason stands: no transition, nothing kept
    assert kept(seat) == [shown({'box': 'a generated draft'})]
    live['box'] = ''
    svc.needs_human(seat)
    assert svc.told[seat.name] != box_text_frames.REASON
    live['box'] = 'a generated draft'
    svc.needs_human(seat)  # raised again on the same frame: kept already
    assert len(kept(seat)) == 1
    live['box'] = ''
    svc.needs_human(seat)
    live['box'] = 'another generated draft'
    svc.needs_human(seat)
    assert kept(seat) == sorted([shown({'box': 'a generated draft'}), shown(live)])


def test_frames_rotate_oldest_first_within_their_bound(drafted, monkeypatch):
    svc, seat, live = drafted
    monkeypatch.setattr(box_text_frames, 'KEEP', 3)
    drafts = [f'generated draft {n}' for n in range(5)]
    for draft in drafts:
        live['box'] = draft
        svc.needs_human(seat)
        live['box'] = ''
        svc.needs_human(seat)
    assert kept(seat) == sorted(shown({'box': draft}) for draft in drafts[-3:])


def test_a_frame_over_its_bound_is_not_kept_and_the_alarm_stands(drafted, monkeypatch):
    svc, seat, live = drafted
    monkeypatch.setattr(box_text_frames, 'MAX_BYTES', 16)
    svc.needs_human(seat)
    assert kept(seat) == [] and svc.told[seat.name] == box_text_frames.REASON
    assert any(box_text_frames.REASON in body for body in alarm_bodies(svc))
    lines = [json.loads(line) for line in service_log(svc).splitlines()]
    assert {'event': 'box-frame-not-kept', 'seat': seat.name, 'error': 'ValueError'}.items() <= lines[-1].items()


@pytest.mark.parametrize('blocked', ['file', 'link'])
def test_a_folder_that_cannot_be_written_changes_no_decision(drafted, blocked, tmp_path):
    svc, seat, live = drafted
    evidence = seat.ship.runtime / 'evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    target = evidence / 'box-text-frames'
    if blocked == 'file':
        target.write_text('')
    else:
        elsewhere = tmp_path / 'elsewhere'
        elsewhere.mkdir()
        target.symlink_to(elsewhere)
    svc.needs_human(seat)
    assert svc.told[seat.name] == box_text_frames.REASON
    assert any(box_text_frames.REASON in body for body in alarm_bodies(svc))
    assert 'box-frame-not-kept' in service_log(svc) and 'a generated draft' not in service_log(svc)
    if blocked == 'link':
        assert list((tmp_path / 'elsewhere').iterdir()) == [], 'nothing written through a link'


def test_a_person_s_session_keeps_no_frame(drafted, monkeypatch):
    svc, seat, live = drafted
    monkeypatch.setitem(svc.ship.sessions, 'bridge', Session('bridge', 'Test', human=True))
    svc.needs_human(seat)
    assert not folder(seat).exists()


def test_a_superseding_reason_keeps_no_frame(drafted, monkeypatch):
    svc, seat, live = drafted
    monkeypatch.setattr(auth_failure, 'status', lambda seat: 'signed out, generated')
    svc.needs_human(seat)
    assert svc.told[seat.name] == 'signed out, generated' and not folder(seat).exists()


def test_status_and_watch_readings_write_nothing(drafted):
    svc, seat, live = drafted
    assert Door(seat).reading().reason == box_text_frames.REASON
    Door(seat).human_obstruction()
    watch.reading(seat)
    assert not (seat.ship.runtime / box_text_frames.FOLDER).exists()


@pytest.mark.parametrize(('human', 'harness', 'reason', 'before', 'wanted'), [
    (False, 'codex', 'text in the box', None, True),
    (False, 'codex', 'text in the box', 'box not found on the screen', True),
    (False, 'codex', 'text in the box', 'text in the box', False),  # no transition
    (True, 'codex', 'text in the box', None, False),  # a person's session
    (None, 'codex', 'text in the box', None, False),  # ownership unknown
    (False, 'claude', 'text in the box', None, False),
    (False, 'codex', 'box not found on the screen', None, False),
    (False, 'codex', None, None, False),
])
def test_only_a_codex_crew_seat_s_transition_into_the_door_s_reason_is_wanted(human, harness, reason, before, wanted):
    seat = SimpleNamespace(session=SimpleNamespace(human=human), harness=SimpleNamespace(name=harness))
    assert box_text_frames.wanted(seat, reason, before) is wanted


def test_a_frame_lies_in_its_own_ship_s_runtime(tmp_path):
    """A seat of a tended ship keeps its frame in that ship's runtime, whichever service reads it."""
    logged = []
    service = SimpleNamespace(ship=SimpleNamespace(runtime=tmp_path / 'this'), log=lambda *a, **k: logged.append(a))
    seat = SimpleNamespace(name='worker', session=SimpleNamespace(human=False), harness=SimpleNamespace(name='codex'),
                           ship=SimpleNamespace(runtime=tmp_path / 'tended' / 'runtime'))
    seat.ship.runtime.mkdir(parents=True)
    door = SimpleNamespace(captured_text='› a generated draft\n')
    reading = SimpleNamespace(reason=box_text_frames.REASON)
    path = box_text_frames.keep(service, seat, door, reading, box_text_frames.REASON, None)
    assert path is not None and path.parent == tmp_path / 'tended' / 'runtime' / box_text_frames.FOLDER / 'worker'
    assert not (tmp_path / 'this').exists() and logged == []


def test_a_reading_that_did_not_raise_the_reason_keeps_nothing(tmp_path):
    service = SimpleNamespace(log=lambda *a, **k: None)
    seat = SimpleNamespace(name='worker', session=SimpleNamespace(human=False), harness=SimpleNamespace(name='codex'),
                           ship=SimpleNamespace(runtime=tmp_path))
    for reading, text in ((SimpleNamespace(reason='box not found on the screen'), '› x\n'),
                          (SimpleNamespace(reason=box_text_frames.REASON), None)):
        assert box_text_frames.keep(service, seat, SimpleNamespace(captured_text=text), reading,
                                    box_text_frames.REASON, None) is None
    assert not os.path.exists(tmp_path / 'evidence')


def test_anything_shaped_like_a_credential_is_masked_in_the_kept_frame(drafted):
    svc, seat, live = drafted
    live['box'] = 'token: ' + 'g' * 24
    svc.needs_human(seat)
    [frame] = kept(seat)
    assert 'g' * 24 not in frame and '[masked]' in frame


_KEY = 'sk-' + 'q7Zr' * 10  # generated: shaped like a key, and nobody's


def test_a_key_the_program_folded_across_rows_is_masked_whole_in_the_kept_frame(drafted):
    svc, seat, live = drafted
    live['box'] = f'a generated note\n{_KEY[:20]}\n{_KEY[20:]}'
    svc.needs_human(seat)
    [frame] = kept(seat)
    assert _KEY[:20] not in frame and _KEY[20:] not in frame and _KEY[-8:] not in frame
    assert frame.startswith('› a generated note\n  [masked]'), 'the rows before the key are kept as they were'
    assert frame.endswith(' · /work\n')


def test_a_frame_with_no_key_is_kept_exactly_as_it_was_drawn(drafted):
    svc, seat, live = drafted
    live['box'] = '⣿⣷⡄ ⢸⣿\n⠙⠿⠋  the password\n    is short\n\na token of thanks   \nAKIA is a word here'
    svc.needs_human(seat)
    assert kept(seat) == [shown(live)]


def test_a_short_write_still_publishes_the_whole_frame(drafted, monkeypatch):
    svc, seat, live = drafted
    original = os.write
    monkeypatch.setattr(os, 'write', lambda fd, data: original(fd, bytes(data[:3])))
    svc.needs_human(seat)
    assert kept(seat) == [shown(live)]
    assert [p.name for p in folder(seat).iterdir() if not box_text_frames.NAME.fullmatch(p.name)] == []


def test_a_write_cut_part_way_leaves_no_frame_by_its_name_and_the_next_alarm_keeps_it_whole(drafted, monkeypatch):
    svc, seat, live = drafted
    original, publish = os.write, durable.replace_file

    def cut_publication(path, *args, **kwargs):
        """The frame's own publication writes five bytes, then its disk fails; every other write is as it was."""
        if path.parent != folder(seat):
            return publish(path, *args, **kwargs)
        calls = []

        def cut(fd, data):
            calls.append(fd)
            if len(calls) == 1:
                return original(fd, bytes(data[:5]))
            raise OSError(28, 'generated: no space left')
        monkeypatch.setattr(os, 'write', cut)
        try:
            return publish(path, *args, **kwargs)
        finally:
            monkeypatch.setattr(os, 'write', original)
    monkeypatch.setattr(durable, 'replace_file', cut_publication)
    svc.needs_human(seat)
    assert kept(seat) == [] and svc.told[seat.name] == box_text_frames.REASON
    assert any(box_text_frames.REASON in body for body in alarm_bodies(svc)), 'the alarm stands'
    assert 'box-frame-not-kept' in service_log(svc) and list(folder(seat).iterdir()) == []
    monkeypatch.setattr(durable, 'replace_file', publish)
    live['box'] = ''
    svc.needs_human(seat)
    live['box'] = 'a generated draft'
    svc.needs_human(seat)
    assert kept(seat) == [shown(live)], 'no partial file stands in for the whole frame'


def test_a_frame_that_cannot_make_room_is_not_written_and_the_bound_holds(drafted, monkeypatch):
    svc, seat, live = drafted
    monkeypatch.setattr(box_text_frames, 'KEEP', 2)
    for draft in ('generated draft 0', 'generated draft 1'):
        live['box'] = draft
        svc.needs_human(seat)
        live['box'] = ''
        svc.needs_human(seat)
    before = kept(seat)
    original = Path.unlink

    def refused(self, *args, **kwargs):
        if box_text_frames.NAME.fullmatch(self.name):
            raise PermissionError(13, 'generated: refused')
        return original(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', refused)
    for draft in ('generated draft 2', 'generated draft 3'):
        live['box'] = draft
        svc.needs_human(seat)
        assert svc.told[seat.name] == box_text_frames.REASON
        live['box'] = ''
        svc.needs_human(seat)
    assert kept(seat) == before and len(before) == 2
    assert service_log(svc).count('"box-frame-not-kept"') == 2 and 'PermissionError' in service_log(svc)


def test_only_files_of_its_own_name_count_or_rotate(drafted, monkeypatch):
    svc, seat, live = drafted
    monkeypatch.setattr(box_text_frames, 'KEEP', 1)
    path = folder(seat)
    path.mkdir(parents=True)
    foreign = ['notes.txt', '.20261213T000000000000Z-0123456789abcdef.txt.0a1b2c3d.tmp', '20261213-frame.txt']
    for name in foreign:
        (path / name).write_text('generated, not a frame')
    for draft in ('generated draft 0', 'generated draft 1'):
        live['box'] = draft
        svc.needs_human(seat)
        live['box'] = ''
        svc.needs_human(seat)
    names = sorted(p.name for p in path.iterdir())
    assert [n for n in names if n in foreign] == sorted(foreign), 'nothing else in the folder is touched'
    own = [n for n in names if box_text_frames.NAME.fullmatch(n)]
    assert len(own) == 1 and (path / own[0]).read_text() == shown({'box': 'generated draft 1'})
