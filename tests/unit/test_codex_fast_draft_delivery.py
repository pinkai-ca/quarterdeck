"""The door's delivery on Codex 0.177.1's unframed fast-mode composer, in generated screens of the measured form.

Measured on a throwaway seat (structure only, at 319x78, synthetic text): the door's paste is bracketed and its
message ends in a newline. Once the box holds text the program blanks the agents footer's row, so the composer is the
box's rows (the message's trailing empty row among them), one blank row, the fast status row and that blank row last.
Before this was read, the door saw no box after its paste and sent no Enter: the message stayed in the box. Now it
reads its own message there, submits it once and confirms by the record; and a box that already holds earlier text is
read as text in the box, so nothing is pasted on top of it.
"""
import pytest

from quarterdeck import door, pending
from quarterdeck.harness import codex
from .test_door_box_waits import Clock
from .test_pending_delivery import setup, send  # noqa: F401 -- a synthetic Codex seat on a stand-in pane

STATUS = '  GPT-6.3-Astra max fast · ~/work/project'
FOOTER = '  ← for agents · ? for shortcuts'


def composer(raw: str) -> str:
    """The measured unframed fast composer: the footer while the box is empty, its row blanked once it holds text."""
    if not raw:
        return '\n'.join(['• Generated reply.', '', '', '› Ask Codex to do anything', '', STATUS, FOOTER]) + '\n'
    rows = raw.split('\n')
    return '\n'.join(['• Generated reply.', '', '', '› ' + rows[0], *[('  ' + r) if r else '' for r in rows[1:]],
                      '', STATUS, ' ' * 32]) + '\n'


@pytest.fixture
def fast(setup):
    svc, seat, live, record = setup
    live['raw'] = ''

    def paste(*args):
        live['pasted'] += 1
        live['raw'] += args[1]  # the program keeps the message's own trailing newline as an empty row

    svc.tmux.capture = lambda *a, **k: composer(live['raw'])
    svc.tmux.paste = paste
    return svc, seat, live, record


def test_the_door_reads_its_own_message_in_the_fast_box_and_submits_it_once(fast):
    svc, seat, live, record = fast
    message, proof = send(svc, seat, 'a generated order\nits second line\n')
    assert live['pasted'] == 1 and live['submitted'] == 1
    assert svc.attempts.latest()[message.id] == 'pending' and proof.data['phase'] == 'submitted'
    svc.deliveries()
    assert live['pasted'] == 1 and live['submitted'] == 1, 'never typed or submitted again by itself'


def test_a_door_shaped_message_with_indentation_and_a_blank_line_is_submitted_once(fast):
    svc, seat, live, record = fast
    message, proof = send(svc, seat, 'a generated order\n\n    an indented line\nafter it\n')
    assert live['pasted'] == 1 and live['submitted'] == 1 and svc.attempts.latest()[message.id] == 'pending'


def test_without_the_text_form_the_door_saw_no_box_and_sent_no_enter(fast, monkeypatch):
    """The fault as measured: the paste lands, the box is not read, and no Enter goes."""
    svc, seat, live, record = fast
    monkeypatch.setattr(codex, '_unframed_fast_draft', lambda text, box_start: False)
    # This generated frame never changes. Run the original wait to its deadline on a clock
    # advanced by its own sleeps, leaving the rest of the delivery on ordinary time.
    original = door.Door.box_shows
    capture = svc.tmux.capture
    clock = Clock()
    frames = []

    def observe(*args, **kwargs):
        if live['raw']:
            frames.append(clock())
        return capture(*args, **kwargs)

    def wait(self, box, seconds=None):
        with monkeypatch.context() as patch:
            patch.setattr(door, '_clock', clock)
            patch.setattr(door, '_sleep', clock.sleep)
            patch.setattr(svc.tmux, 'capture', observe)
            screen = original(self, box, seconds)
        assert self._box_wait_timed_out
        return screen

    monkeypatch.setattr(door.Door, 'box_shows', wait)
    message, proof = send(svc, seat, 'a generated order\nits second line\n')
    assert len(frames) > 1 and frames[-1] - frames[0] >= door.PASTE_SHOWN_SECONDS
    assert live['pasted'] == 1 and live['submitted'] == 0
    assert svc.attempts.latest()[message.id] == 'blind'


def test_an_earlier_draft_in_the_fast_box_is_read_as_text_and_nothing_is_pasted_on_it(fast):
    svc, seat, live, record = fast
    live['raw'] = 'an earlier generated draft'
    message = svc.store.new('order', 'desk', seat.name, 'a generated order')
    svc.deliver(seat, [message])
    assert live['pasted'] == 0 and live['submitted'] == 0 and pending.active(seat) == []
    assert 'text in the box' in str(svc.attempts.latest().get(message.id, '')) or message.id not in svc.attempts.latest()
