"""Two completion notices measured on 2.1.331 for an own Bash task delivered by the end-of-turn dequeue.

A Bash call made with no description is named in its notice by its command, with & < > written as XML entities
(five witnesses, background and timed-out). An owned, timed-out Bash whose command exited 1 completes with the
program's own reading, 'completed (exit code 1: No matches found)' (one witness). Generated rows only, in the
witnessed shapes: a call, its acknowledgement, a turn end, then the notice's enqueue, dequeue and recorded row.
Everything outside the ruled bounds stays held.
"""

import pytest

from quarterdeck import idle
from quarterdeck.harness import claude, claude_background
from tests.contract.test_claude_2331_background import (
    SHELL_CALL, absorbed_bash_transcript, bash_notice, duration, fixture, timeout_bash_transcript)

OUTPUT = '/synthetic/shell.output'
MEASURED = 'Background command "Synthetic" completed (exit code 0)'
COMMAND = 'grep -c synthetic /synthetic/input.txt && wc -l /synthetic/input.txt > /synthetic/count.txt'
ESCAPED = 'grep -c synthetic /synthetic/input.txt &amp;&amp; wc -l /synthetic/input.txt &gt; /synthetic/count.txt'


def call_start(form, command=COMMAND, *, described=False):
    """The call and its acknowledgement: a background call (its cwd-hint acknowledgement) or a timed-out one."""
    start, _, _ = absorbed_bash_transcript() if form == 'background' else timeout_bash_transcript()
    arguments = start[1]['message']['content'][0]['input']
    arguments['command'] = command
    if not described:
        del arguments['description']
    return start


def delivered(start, summary):
    """The witnessed delivery: the turn ends, then the notice is enqueued, dequeued and recorded as its own turn."""
    notices = bash_notice(7, output=OUTPUT)
    text = notices[0]['content'].replace(MEASURED, summary)
    assert text != notices[0]['content'] or summary == MEASURED
    notices[0]['content'] = notices[-1]['message']['content'] = text
    return [*start, duration(5), *notices, duration(9)]


def read(tmp_path, rows):
    record = fixture(tmp_path, rows)
    return record, claude.state(record), claude._Reader(record).background.tasks.get(SHELL_CALL)


def assert_settled(tmp_path, rows):
    record, state, task = read(tmp_path, rows)
    assert state.queue_error is None and state.turn_open is False and idle.check(state) is None
    assert state.pending_tools == state.active_tools == ()
    assert task is not None and task.terminal == 'completed'
    assert [item.text for item in claude.inputs(record)] == ['synthetic prompt']
    assert not claude.inputs(record).skipped


def assert_held(tmp_path, rows):
    _, state, task = read(tmp_path, rows)
    assert state.queue_error == 'task notification queue unresolved' and idle.check(state) is not None
    assert task is None or task.terminal is None


# -- (a) a call with no description, named by its escaped command ---------------------------------------------------

def at_limit():
    """A command exactly as long as the longest witness, with every escaped character."""
    head = 'grep -c "a<b" \'/in\' && wc -l /in > /o\necho '
    command = head + 'x' * (claude_background.UNDESCRIBED_COMMAND_LIMIT - len(head))
    assert len(command) == claude_background.UNDESCRIBED_COMMAND_LIMIT == 491
    return command


SHAPES = {
    'ampersand-greater': COMMAND,
    'less-than': 'sort < /synthetic/input.txt > /synthetic/sorted.txt',
    'quotes': 'grep -c "synthetic" \'/synthetic/input.txt\' > /synthetic/count.txt',
    'line-break': 'cd /synthetic && make check\necho done > /synthetic/done.txt',
    'at-limit': at_limit(),
}


def escaped(command):
    return command.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def named(command):
    return f'Background command "{escaped(command)}" completed (exit code 0)'


@pytest.mark.parametrize('form', ['background', 'timed-out'])
@pytest.mark.parametrize('shape', sorted(SHAPES))
def test_a_call_with_no_description_completes_under_its_escaped_command(tmp_path, form, shape):
    command = SHAPES[shape]
    assert claude_background.command_summary_name(command) == escaped(command)
    assert_settled(tmp_path, delivered(call_start(form, command), named(command)))


@pytest.mark.parametrize('form', ['background', 'timed-out'])
@pytest.mark.parametrize('case', [
    'unescaped-summary', 'less-than-unescaped', 'quote-escaped', 'description-in-summary', 'other-command',
    'too-long', 'empty-description', 'failed', 'no-matches',
])
def test_a_call_with_no_description_stays_held_outside_the_measured_form(tmp_path, form, case):
    command, described, summary = COMMAND, False, named(COMMAND)
    if case == 'unescaped-summary':
        summary = f'Background command "{COMMAND}" completed (exit code 0)'
    elif case == 'less-than-unescaped':
        command = SHAPES['less-than']
        summary = named(command).replace('&lt;', '<')
    elif case == 'quote-escaped':
        command = SHAPES['quotes']
        summary = named(command).replace('"synthetic"', '&quot;synthetic&quot;')
    elif case == 'description-in-summary':
        summary = MEASURED  # the call has no description to name
    elif case == 'other-command':
        summary = summary.replace('input.txt', 'other.txt', 1)
    elif case == 'too-long':
        command = at_limit() + 'x'  # one past the longest witness: a shortened form is not measured
        summary = named(command)
    elif case == 'empty-description':
        described = True  # an empty description is not an absent one
    elif case == 'failed':
        summary = f'Background command "{ESCAPED}" failed with exit code 1'
    elif case == 'no-matches':
        summary = f'Background command "{ESCAPED}" {claude_background.NO_MATCHES}'
    start = call_start(form, command, described=described)
    if case == 'empty-description':
        start[1]['message']['content'][0]['input']['description'] = ''
    rows = delivered(start, summary)
    if case == 'failed':
        rows[-4]['content'] = rows[-2]['message']['content'] = rows[-4]['content'].replace(
            '<status>completed', '<status>failed')
    assert_held(tmp_path, rows)


def test_a_described_call_keeps_its_description(tmp_path):
    # The measured form stays as it was: a described call is named by its description, never by its command.
    assert_settled(tmp_path, delivered(call_start('background', described=True), MEASURED))
    assert_held(tmp_path / 'command', delivered(call_start('background', described=True),
                                                f'Background command "{ESCAPED}" completed (exit code 0)'))


# -- (b) exit code 1 with the program's 'No matches found' --------------------------------------------------------

NO_MATCHES = f'Background command "Synthetic" {claude_background.NO_MATCHES}'


def test_a_timed_out_call_that_exits_one_completes_with_no_matches_found(tmp_path):
    assert_settled(tmp_path, delivered(call_start('timed-out', described=True), NO_MATCHES))


@pytest.mark.parametrize('case', ['background', 'exit-two', 'other-reason', 'no-reason-text', 'pattern-reason',
                                  'other-description', 'no-description'])
def test_no_matches_found_is_one_exact_form(tmp_path, case):
    form, described, summary = 'timed-out', True, NO_MATCHES
    if case == 'background':
        form = 'background'  # the witness is the timed-out acknowledgement alone
    elif case == 'exit-two':
        summary = NO_MATCHES.replace('exit code 1', 'exit code 2')
    elif case == 'other-reason':
        summary = NO_MATCHES.replace('No matches found', 'Files differ')
    elif case == 'no-reason-text':
        summary = NO_MATCHES.replace(': No matches found', '')
    elif case == 'pattern-reason':
        summary = NO_MATCHES.replace('No matches found', 'No matches found here')
    elif case == 'other-description':
        summary = NO_MATCHES.replace('"Synthetic"', '"Unrelated"')
    elif case == 'no-description':
        described, summary = False, f'Background command "{ESCAPED}" {claude_background.NO_MATCHES}'
    assert_held(tmp_path, delivered(call_start(form, described=described), summary))


def test_the_exit_zero_form_of_a_timed_out_call_is_unchanged(tmp_path):
    assert_settled(tmp_path, delivered(call_start('timed-out', described=True), MEASURED))
