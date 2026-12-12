"""Codex 0.177.1 with a message typed during a turn, in generated screens of the measured forms, and the door's hold.

Measured on throwaways (unframed and framed, fast and not; structure only, synthetic text): with text in the box
during a turn, the footer row holds 'tab to queue message'. The shuttle's seats showed the activity row under the
program's own task header instead of 'Working', which the reader took for no activity, so it read no box and the door
sent no Enter. Now that row counts as working where it is the nearest above the composer.
"""
import pytest

from quarterdeck.harness.codex import CodexHarness, FramedScreen

NATIVE = CodexHarness()
HEADER = '• Planning the change (42m 28s • esc to interrupt) · 1 background terminal running · /ps to view · /stop to close'
HINT = '  tab to queue message'


def unframed(box_rows, *, tier=' fast', above=HEADER, last=HINT):
    status = f'  GPT-6.3-Astra max{tier} · ~/work/project'
    return '\n'.join(['• Generated reply.', '  generated detail', '', above, '', '', *box_rows, '', '', status,
                      last + ' ' * 19]) + '\n'


@pytest.mark.parametrize('tier', [' fast', ''], ids=['fast', 'plain'])
def test_a_task_header_beside_the_composer_reads_working_and_the_box_its_text(tier):
    read = NATIVE.screen_at_width(unframed(['› generated draft', '  its second row'], tier=tier), 319)
    assert read.box == 'generated draft\nits second row' and read.working is True and not read.unknown


@pytest.mark.parametrize('tier', [' fast', ''], ids=['fast', 'plain'])
def test_an_empty_box_beside_a_task_header_reads_working(tier):
    text = '\n'.join(['• earlier', HEADER, '', '', '› Ask Codex to do anything', '',
                      f'  GPT-6.3-Astra max{tier} · ~/work/project', '  ← for agents · ? for shortcuts']) + '\n'
    read = NATIVE.screen_at_width(text, 319)
    assert read.box == '' and read.working is True


def test_a_framed_composer_beside_a_task_header_reads_working():
    rule = '─' * 319
    text = '\n'.join(['• earlier', HEADER, '', rule, '› generated draft', rule, '  GPT-6.3-Astra max · ~/work/project',
                      HINT]) + '\n'
    read = NATIVE.screen_at_width(text, 319)
    assert isinstance(read, FramedScreen) and read.box == 'generated draft' and read.working is True


@pytest.mark.parametrize('text', [
    unframed(['› generated draft'], above='• a later transcript bullet'),  # no activity row next to the composer
    '\n'.join([HEADER, '• a later transcript bullet', '', '› Ask Codex to do anything', '',
               '  GPT-6.3-Astra max · ~/w', '  ← for agents · ? for shortcuts']) + '\n',
    unframed(['› generated draft'], above=HEADER.replace(' • esc to interrupt', '')),  # no interrupt hint
    unframed(['› generated draft'], above=HEADER.replace('(42m 28s', '(soon')),  # not the elapsed form
], ids=['the hint with no activity row', 'a header further up', 'no interrupt hint', 'not the elapsed form'])
def test_an_activity_row_counts_only_in_its_measured_form_next_to_the_composer(text):
    read = NATIVE.screen_at_width(text, 319)
    assert read.working is not True
