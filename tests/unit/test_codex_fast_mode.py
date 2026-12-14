"""Codex 0.177.1's composer with fast mode on, in generated screens of the measured form.

Measured on the subscription, structure only, with service_tier 'fast' from launch at 319x78 (the shuttle's geometry):
at start, while working and at rest the framed composer is unchanged, and the status row alone carries the tier's
name after the effort, 'GPT-6.3-Astra max fast · <path>[ · <title>]', as the program's source composes it. Only that
measured word is read, and only through the matched 0.177.1 frame; an unframed screen with it reads as it always did,
and any other tier name, case or repetition stays unknown.
"""
import re

import pytest

from quarterdeck.harness import codex
from quarterdeck.harness.codex import CodexHarness, FramedScreen

NATIVE = CodexHarness()
FOOTER = '  ← for agents · ? for shortcuts'
PATH = '~/dev/quarterdeck/ships/enterprise/runtime/release-qualifications/qd-daily-live-0123456789abcdef/workspace'
WORKING = '• Working (0s • esc to interrupt)'


def screen(width, status, *, above='', box='Ask Codex to do anything'):
    rule = '─' * width
    return '\n'.join(['', '', above, '', rule, '› ' + box, rule, *status, FOOTER]) + '\n'


START = ('  GPT-6.3-Astra max fast · ' + PATH,)
REST = ('  GPT-6.3-Astra max fast · ' + PATH + ' · Generated title',)
# The same status at 80 columns, wrapped first fit two columns in, the path broken after '-' before a non-digit:
# the long-path geometry 3457905d reads as the status line's own wrap (76 and 73 cells).
WRAPPED = ('  GPT-6.3-Astra max fast · ~/dev/quarterdeck/ships/enterprise/runtime/release-',
           '  qualifications/qd-daily-live-0123456789abcdef/workspace · Generated title')


@pytest.mark.parametrize(('width', 'status', 'above', 'working'), [
    (319, START, '', False),
    (319, START, WORKING, True),
    (319, REST, '', False),
    (80, WRAPPED, '', False),
], ids=['start', 'working', 'rest', 'wrapped at 80'])
def test_the_measured_fast_mode_screens_read_as_the_framed_composer(width, status, above, working):
    read = NATIVE.screen_at_width(screen(width, status, above=above), width)
    assert isinstance(read, FramedScreen) and read.frame_width == width
    assert read.box == '' and read.working is working and not read.unknown and not read.starting
    assert read.shows == {'model': 'gpt-6.3-astra', 'effort': 'max', 'service_tier': 'fast'}


@pytest.mark.parametrize(('width', 'status'), [(319, START), (319, REST), (80, WRAPPED)])
def test_fast_mode_at_rest_keeps_the_background_reading(width, status):
    read = NATIVE.screen(screen(width, status))
    assert NATIVE.background(read, '0.177.1') == ()
    assert NATIVE.background_failure(read, '0.177.1') == 'passed'


def test_a_draft_is_read_in_fast_mode_as_in_any_other():
    read = NATIVE.screen_at_width(screen(319, START, box='generated draft'), 319)
    assert read.box == 'generated draft'


@pytest.mark.parametrize('tier', ['flex', 'Fast', 'FAST', 'ultrafast', 'ultra fast', 'fast fast', 'priority', 'fast,'])
def test_any_other_tier_word_stays_unknown(tier):
    status = ('  GPT-6.3-Astra max ' + tier + ' · ' + PATH,)
    read = NATIVE.screen_at_width(screen(319, status), 319)
    assert read.box is None and not isinstance(read, FramedScreen)


def test_the_tier_stands_only_after_the_effort():
    for status in ('  GPT-6.3-Astra fast max · ' + PATH, '  fast GPT-6.3-Astra max · ' + PATH):
        assert NATIVE.screen_at_width(screen(319, (status,)), 319).box is None


def test_the_unmeasured_wrapped_tier_holds_as_a_continuation_without_the_mend(monkeypatch):
    """3457905d's wrap check joins the rows back into the status fields: without the measured tier there, a wrapped
    fast-mode status would hold as an unknown continuation. d6e892fd took any two indented rows."""
    read = NATIVE.screen(screen(80, WRAPPED))
    assert NATIVE.background_failure(read, '0.177.1') == 'passed'
    monkeypatch.setattr(codex, 'STATUS_FIELDS', re.compile(
        r"(\S+) (low|medium|high|xhigh|max|ultra) · ([~/]\S*)(?: · (\S.*))?"))
    assert NATIVE.background_failure(read, '0.177.1') == 'continuation'


def test_the_status_row_without_fast_mode_is_unchanged():
    status = ('  GPT-6.3-Astra max · ' + PATH,)
    read = NATIVE.screen_at_width(screen(319, status), 319)
    assert isinstance(read, FramedScreen) and read.box == ''


UNFRAMED = '\n'.join(['• Generated reply.', '', '› Ask Codex to do anything', '', '  GPT-6.3-Astra max fast · /tmp/w',
                       '  ? for shortcuts']) + '\n'  # 0.166.0's unframed layout, with the tier never measured there


@pytest.mark.parametrize('text', [
    UNFRAMED,
    screen(80, START).replace('─' * 80 + '\n› ', '› ', 1),  # only the lower rule: no matched frame
], ids=['0.166.0 layout', 'one rule'])  # the agents footer with no rules is the measured unframed form, read below
def test_an_unframed_fast_status_reads_exactly_as_without_the_tier(text):
    read = NATIVE.screen(text)
    assert not isinstance(read, FramedScreen) and read.box is None
    assert read == NATIVE._screen(text, fast=False)[0]


def test_a_fast_frame_at_another_width_stays_unmatched():
    text = screen(80, START)
    assert NATIVE.screen_at_width(text, 100).unknown == codex.FRAME_UNMATCHED
    assert isinstance(NATIVE.screen_at_width(text, 80), FramedScreen)


def test_the_ordinary_status_pattern_is_unchanged():
    assert codex.STATUS_LINE.pattern == r"^\s+(\S+) (low|medium|high|xhigh|max|ultra) · "
    assert not codex.STATUS_LINE.match(START[0]) and codex.FAST_STATUS_LINE.match(START[0])


# a measured fast-mode status row with a title
TITLED_FAST = 'GPT-6.3-Astra max fast · ~/work/project · Sort the green paper piles'
TITLED_ORDINARY = '  GPT-6.3-Astra max · ~/work/project'


@pytest.mark.parametrize('status', ['  ' + TITLED_FAST, TITLED_ORDINARY], ids=['fast with the title', 'ordinary'])
@pytest.mark.parametrize('above', ['', WORKING], ids=['rest', 'working'])
def test_the_titled_rows_read_as_the_framed_composer(status, above):
    read = NATIVE.screen_at_width(screen(319, (status,), above=above), 319)
    assert isinstance(read, FramedScreen) and read.frame_width == 319 and read.box == ''
    assert read.working is bool(above) and not read.unknown
    tier = 'fast' if ' fast · ' in status else 'standard'  # the framed status row's tier, or none: standard
    assert read.shows == {'model': 'gpt-6.3-astra', 'effort': 'max', 'service_tier': tier}
    if not above:
        assert NATIVE.background(NATIVE.screen(screen(319, (status,))), '0.177.1') == ()


def test_the_title_is_read_as_the_third_field_of_the_fast_status():
    match = codex.STATUS_FIELDS.fullmatch(TITLED_FAST)
    assert match is not None and match.groups() == ('GPT-6.3-Astra', 'max', '~/work/project', 'Sort the green paper piles')
    assert codex.FAST_STATUS_LINE.match('  ' + TITLED_FAST) and not codex.STATUS_LINE.match('  ' + TITLED_FAST)
    assert codex.STATUS_LINE.match(TITLED_ORDINARY) and not codex.FAST_STATUS_LINE.match(TITLED_ORDINARY)


def test_a_status_row_without_its_inset_is_not_read():
    """Without the two-column inset the row is no measured form: no status row is read from it, framed or not."""
    assert not codex.FAST_STATUS_LINE.match(TITLED_FAST) and not codex.STATUS_LINE.match(TITLED_FAST)
    read = NATIVE.screen_at_width(screen(319, (TITLED_FAST,)), 319)
    assert not isinstance(read, FramedScreen) and read.box is None


# The unframed 0.177.1 composer with fast mode, as measured at rest (structure only): no rule of a frame, the box's
# one row, one blank row, the fast status row and the agents footer last. The working form adds the program's activity
# row above, generated from the measured rest form.
def unframed(box='Ask Codex to do anything', *, above='• Generated reply.', footer=FOOTER, status=None):
    status = status or '  GPT-6.3-Astra max fast · ~/work/project · Sort the green paper piles'
    return '\n'.join([above, '  generated detail', '', '', '› ' + box, '', status, footer]) + '\n'


# The generated working form has no measured indented placement under a fast status row: unknown, the box still read.
@pytest.mark.parametrize(('above', 'working'), [('• Generated reply.', False), (WORKING, None)], ids=['rest', 'working'])
def test_the_measured_unframed_fast_composer_reads_its_empty_box(above, working):
    read = NATIVE.screen(unframed(above=above))
    assert not isinstance(read, FramedScreen) and read.box == '' and read.working is working and not read.unknown
    assert read.shows == {'model': 'GPT-6.3-Astra', 'effort': 'max'}


@pytest.mark.parametrize('text', [
    unframed(footer='  ? for shortcuts'),
    unframed().replace('› Ask', '─' * 80 + '\n› Ask'),
    unframed().replace('\n\n  GPT', '\n\n\n  GPT'),
    unframed(box='line one\n  line two'),
    unframed(status='  GPT-6.3-Astra max flex · ~/work/project'),
    unframed().replace(FOOTER, FOOTER + '\n  generated extra row'),
], ids=['older footer', 'one rule of a frame', 'two blank rows', 'two box rows', 'another tier', 'a row after the footer'])
def test_any_other_unframed_fast_arrangement_reads_as_without_the_tier(text):
    read = NATIVE.screen(text)
    assert read.box is None and read == NATIVE._screen(text, fast=False)[0]


# With text in the box the measured unframed composer blanks the footer's row: the box's rows, one blank row, the
# fast status and that blank row last (measured with one row, three, twelve, a pasted summary and the door's own
# message, whose trailing newline stands as an empty box row). The blank row may be spaces or nothing.
def unframed_draft(*rows, last=' ' * 32, above='• Generated reply.'):
    status = '  GPT-6.3-Astra max fast · ~/work/project'
    return '\n'.join([above, '  generated detail', '', '', *rows, '', status, last]) + '\n'


@pytest.mark.parametrize(('rows', 'box'), [
    (['› generated draft'], 'generated draft'),
    (['› generated first', '  generated second', '  generated third'], 'generated first\ngenerated second\ngenerated third'),
    (['› generated row 1', *[f'  generated row {n}' for n in range(2, 13)]],
     '\n'.join(f'generated row {n}' for n in range(1, 13))),
    (['› [Pasted Content 1259 chars]'], '[Pasted Content 1259 chars]'),
    (['› qd > generated head', '  generated body', ''], 'qd > generated head\ngenerated body'),
    (['› qd > generated head', '  generated list:', '      - an indented item', '', '  generated after a blank'],
     'qd > generated head\ngenerated list:\n    - an indented item\n\ngenerated after a blank'),
], ids=['one row', 'three rows', 'twelve rows', 'pasted summary', 'message ending in a newline',
        'indented body and an intentional blank line'])
@pytest.mark.parametrize('last', [' ' * 32, ''], ids=['blank row of spaces', 'empty row'])
def test_the_measured_unframed_fast_composer_reads_the_text_in_its_box(rows, box, last):
    read = NATIVE.screen(unframed_draft(*rows, last=last))
    assert not isinstance(read, FramedScreen) and read.box == box and read.working is False and not read.unknown
    assert read.shows == {'model': 'GPT-6.3-Astra', 'effort': 'max'}


QUEUE = '  tab to queue message'


@pytest.mark.parametrize('last', [QUEUE, ' ' * 32], ids=['queue hint, as measured while working', 'blank row'])
def test_text_in_the_unframed_fast_box_while_working_is_read_with_its_activity(last):
    """The box and the queue hint read as before; the generated activity row over a draft is in no measured place."""
    read = NATIVE.screen(unframed_draft('› generated draft', above=WORKING, last=last))
    assert read.box == 'generated draft' and read.working is None and not read.unknown


@pytest.mark.parametrize('text', [
    unframed_draft('› generated draft', last=QUEUE),  # the hint without the working sign
    unframed_draft('› generated draft', above=WORKING, last='  tab to queue messages'),  # another wording
    unframed_draft('› generated draft', above=WORKING, last=QUEUE + ' · generated'),
], ids=['hint at rest', 'another wording', 'more after the hint'])
def test_the_queue_hint_is_read_only_as_measured(text):
    read = NATIVE.screen(text)
    assert read.box is None and read == NATIVE._screen(text, fast=False)[0]


@pytest.mark.parametrize('text', [
    unframed(box='generated draft'),  # text beside the footer: the program blanks the footer once the box holds text
    unframed_draft('› Ask Codex to do anything'),  # the placeholder beside a blanked footer
    unframed_draft('› generated draft', last='  generated row'),  # a row where the footer's row stands blank
    unframed_draft('› generated draft') + '\n',  # a second row after the blanked one
    unframed_draft('› generated draft', '• generated transcript row'),  # a row that is no box row
    unframed_draft('› generated draft').replace('› generated', '─' * 80 + '\n› generated'),  # a rule of a frame
    unframed_draft('› generated draft').replace('\n\n  GPT', '\n  GPT'),  # no blank row above the status
    unframed_draft('› generated draft').replace('max fast', 'max flex'),  # another tier word
], ids=['text beside the footer', 'placeholder', 'a row in the blanked row', 'a row after it', 'a transcript row',
        'a rule', 'no blank row above the status', 'another tier'])
def test_any_other_unframed_fast_draft_arrangement_reads_as_without_the_tier(text):
    read = NATIVE.screen(text)
    assert read.box is None and read == NATIVE._screen(text, fast=False)[0]


def test_ultra_keeps_its_own_marker_in_both_unframed_forms():
    ultra = '  GPT-6.3-Astra ultra fast · ~/work/project'
    empty = unframed(box='Ask Codex to do anything', status=ultra).replace('› Ask', '» Ask')
    assert NATIVE.screen(empty).box == '' and NATIVE.screen(empty).shows['effort'] == 'ultra'
    draft = '\n'.join(['• Generated reply.', '', '» generated draft', '', ultra, ' ' * 32]) + '\n'
    assert NATIVE.screen(draft).box == 'generated draft'
    placeholder = '\n'.join(['• Generated reply.', '', '» Ask Codex to do anything', '', ultra, ' ' * 32]) + '\n'
    assert NATIVE.screen(placeholder).box is None, 'the ultra placeholder beside a blanked footer is never a draft'


def test_a_framed_fast_draft_is_read_through_its_frame():  # generated: measured framed with text, plus the fast row
    rule = '─' * 319
    text = '\n'.join(['', '• Generated reply.', '', rule, '› generated first', '  generated second', rule,
                      '  GPT-6.3-Astra max fast · ~/work/project', ' ' * 32]) + '\n'
    read = NATIVE.screen_at_width(text, 319)
    assert isinstance(read, FramedScreen) and read.box == 'generated first\ngenerated second'


def test_the_unframed_ordinary_composer_is_unchanged():
    text = unframed(status='  GPT-6.3-Astra max · ~/work/project')
    assert NATIVE.screen(text) == NATIVE._screen(text, fast=False)[0] and NATIVE.screen(text).box == ''
