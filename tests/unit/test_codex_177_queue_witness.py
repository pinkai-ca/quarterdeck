"""Codex 0.177.1's waiting input, read before a hand restart or fresh start; generated frames only.

Read at rust-v0.177.1 (pending_input_preview.rs, bottom_pane/mod.rs, chatwidget/input_queue.rs): the preview's
headers and items are 0.166.0's, drawn above the composer whenever input waits, idle or not, but not while a popup
covers the composer, and its slot can be clipped. The plain rest frames are built as test_codex_plain_rest builds
them, and the framed ones as test_codex_background_177 does.
"""
from dataclasses import replace
import hashlib
from types import SimpleNamespace

import pytest

from quarterdeck.door import Door
from quarterdeck.harness import codex_screen_forms as forms, queue_witness
from quarterdeck.harness.codex import CodexHarness

from .test_codex_background_177 import framed
from .test_codex_plain_rest import HEIGHT, VERSION, WIDTH, current_launch, idle_state, rows, seat_with

NATIVE = CodexHarness()
TALL = SimpleNamespace(height=HEIGHT)
NO_REST = ("Its screen is not its program's measured resting form",
           'Its screen shows its program working, or cannot show that it is not')


def plain(lines=None):
    seat = seat_with(rows() if lines is None else lines)
    return seat, Door(seat).screen()


def framed_screen(text=None):
    return NATIVE.screen(framed() if text is None else text)


def preview(screen, *, pane=TALL, seat=None, version=VERSION, launch=None):
    seat = seat or SimpleNamespace(harness=NATIVE)
    return queue_witness.preview(seat, screen, pane, version, idle_state(), launch or current_launch())


def test_the_plain_measured_rest_proves_nothing_waits():
    seat, screen = plain()
    assert type(screen) is forms.PlainRestCapture
    assert preview(screen, seat=seat, launch=seat.launched()) is None


def test_the_framed_measured_rest_proves_nothing_waits():
    assert preview(framed_screen()) is None


def test_the_plain_capture_alone_needs_its_own_launch():
    seat, screen = plain()
    other = SimpleNamespace(**{**vars(seat.launched()), 'pid': 1})
    assert preview(screen, seat=seat, launch=other) == "Its screen is not its program's measured resting form"


def with_rows(lines, *added):
    """The plain rest with ``added`` drawn directly above its composer block, as the program draws its preview."""
    lines = list(lines)
    at = len(lines) - 6
    lines[at - len(added):at] = list(added)
    return lines


@pytest.mark.parametrize('header', queue_witness.CODEX_PREVIEW)
def test_each_preview_header_holds(header):
    seat, screen = plain(with_rows(rows(), f'• {header}', '  ↳ a generated queued line', ''))
    assert preview(screen, seat=seat, launch=seat.launched()) == 'Its screen shows input waiting in its program'


def test_the_questions_only_header_holds_without_an_item():
    seat, screen = plain(with_rows(rows(), '• Queued follow-up inputs', ''))
    assert preview(screen, seat=seat, launch=seat.launched()) == 'Its screen shows input waiting in its program'


def test_an_item_row_alone_holds():
    seat, screen = plain(with_rows(rows(), '  ↳ a generated item with no header in view', ''))
    assert preview(screen, seat=seat, launch=seat.launched()) == 'Its screen shows input waiting in its program'


def test_a_framed_preview_holds():
    text = framed().replace('\n\n\n', '\n• Messages to be submitted at end of turn\n  ↳ generated\n\n', 1)
    assert preview(NATIVE.screen(text)) == 'Its screen shows input waiting in its program'


def test_a_popup_over_the_composer_holds():
    """A bottom-pane view replaces the composer, and the preview is not drawn under it."""
    text = framed().replace('› Ask Codex to do anything', '› 1. Generated choice  ', 1)
    assert preview(NATIVE.screen(text)) in NO_REST


@pytest.mark.parametrize('working', [True, None])
def test_working_or_unknown_activity_holds(working):
    screen = replace(framed_screen(), working=working)
    assert preview(screen) == 'Its screen shows its program working, or cannot show that it is not'


def test_a_pane_shorter_than_the_measured_rests_holds():
    why = preview(framed_screen(), pane=SimpleNamespace(height=HEIGHT - 1))
    assert why == f'Its pane is {HEIGHT - 1} rows, shorter than the 77 rows its program was measured at'


def test_a_draft_in_the_box_is_no_rest():
    assert preview(framed_screen(framed(box='a generated draft'))) in NO_REST
    lines = rows()
    lines[-4] = ('› a generated draft').ljust(WIDTH)
    seat, screen = plain(lines)
    assert preview(screen, seat=seat, launch=seat.launched()) in NO_REST


def test_another_version_has_no_resting_form_and_is_not_read():
    assert preview(framed_screen(), version='0.178.0') == 'Its program, Codex 0.178.0, has no measured resting form'
    why = queue_witness.unread('codex', '0.178.0', 'a restart')
    assert 'only Codex 0.166.0 and Codex 0.177.1 and Codex 0.180.0 have been read' in why
    assert queue_witness.unread('codex', VERSION, 'a restart') is None
    assert queue_witness.unread('codex', None, 'a restart') is not None


def test_only_0_177_1_and_0_180_0_read_the_record_first():
    assert queue_witness.record_first('codex', VERSION)
    assert queue_witness.record_first('codex', '0.180.0')
    assert not queue_witness.record_first('codex', '0.166.0')
    assert not queue_witness.record_first('claude', VERSION)


def test_each_version_is_proved_by_its_own_digest(tmp_path, monkeypatch):
    from quarterdeck import jail_end
    fake = tmp_path / 'codex'
    fake.write_bytes(b'generated stand-in bytes')
    digest = hashlib.sha256(fake.read_bytes()).hexdigest()
    monkeypatch.setattr(jail_end, 'snapshot', lambda launched: {7: '1'})
    links = {'/proc/7/exe': str(fake)}
    real_readlink, real_stat = queue_witness.os.readlink, queue_witness.os.stat
    monkeypatch.setattr(queue_witness.os, 'readlink', lambda path: links.get(path) or real_readlink(path))
    monkeypatch.setattr(queue_witness.os, 'stat', lambda path, *a, **k: real_stat(links.get(path, path), *a, **k))
    monkeypatch.setattr(queue_witness, 'open', lambda path, mode: open(links.get(path, path), mode), raising=False)
    monkeypatch.setattr(queue_witness, 'CODEX_DIGESTS', {'0.166.0': queue_witness.CODEX_SHA256, VERSION: digest})
    monkeypatch.setattr(queue_witness, '_PROVED', {})
    proved = queue_witness.executables(SimpleNamespace(version=VERSION))
    assert proved is not None and proved[0][0] == 7
    assert queue_witness.executables(SimpleNamespace(version='0.166.0')) is None  # the same bytes, another release
    assert queue_witness.executables(SimpleNamespace(version='0.178.0')) is None
    assert queue_witness.executables(SimpleNamespace()) is None


def test_the_pinned_digests_are_the_three_measured_releases():
    assert queue_witness.CODEX_DIGESTS == {
        '0.166.0': 'b8a11fedf24b2dfb59a70c9e52b030f9a508dcd49cd2dd0d41956f4c785156b8',
        '0.177.1': '601d7a778446c76f8d1df3521d5a72b4a302fd758785f07d533e6ae185230b40',
        '0.180.0': '046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b'}


def test_the_plain_rest_reading_is_unchanged_by_its_split():
    seat, screen = plain()
    assert forms.plain_rest(screen, idle_state(), VERSION, seat.launched()) == ()
    assert forms.plain_rest(screen, replace(idle_state(), turn_open=True), VERSION, seat.launched()) is None
    assert forms.plain_rest(screen, replace(idle_state(), pending_tools=()), VERSION, seat.launched()) is None
    assert forms.plain_rest_capture(screen, VERSION, seat.launched()) is True
    assert forms.plain_rest_capture(screen, '0.166.0', seat.launched()) is False
