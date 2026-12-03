"""An inbox watch armed with no description, in the shape measured on Claude Code 2.1.331 on
2 December 2026: the call's input holds only command and run_in_background, and the program names the shell by its
own command, so the notice's summary reads 'Background command "<command>" completed (exit code 0)'.

Only the seat's own absolute watch command is read so. Generated records only, built on test_claude_own_watch's
measured watch callback turn."""

import json

import pytest

from quarterdeck.harness import claude, claude_background

from .test_claude_own_watch import DESC, record, record_path, stamp, standalone_watch_callback, started_watch


def absolute(tmp_path):
    [command] = [c for c in claude_background.ship_watch_commands(record_path(tmp_path)) if c.startswith('/')]
    return command


def watch_turn(command, *, description=DESC, drop=False):
    """The watch armed with ``command``, then its callback turn. ``drop`` removes the description key, as the
    program records a call made without one; the notice then names the shell by its command, as measured."""
    rows = started_watch() + standalone_watch_callback()
    arm = rows[1]['message']['content'][0]['input']
    arm['command'] = command
    if drop:
        del arm['description']
    elif description != DESC:
        arm['description'] = description
    named = command if drop else description
    text = json.dumps(rows).replace(f'Background command \\"{DESC}\\"', f'Background command \\"{named}\\"')
    return json.loads(text)


def read(tmp_path, rows):
    path = record(tmp_path, rows)
    origins = [task.watch for task in claude._Reader(path).background.tasks.values()]
    return claude.state(path), origins


def counts(state, origins):
    """The watch is the seat's own, and its callback turn places its input at the callback's start."""
    return (origins and all(origin is not None for origin in origins) and state.queue_error is None
            and state.input_id == 'prompt-callback' and state.last_input_at.isoformat() == stamp(4.1)
            and state.turn_open is False)


@pytest.mark.parametrize('drop', [False, True], ids=['described', 'undescribed'])
def test_the_exact_absolute_watch_counts_with_or_without_a_description(tmp_path, drop):
    state, origins = read(tmp_path, watch_turn(absolute(tmp_path), drop=drop))
    assert counts(state, origins)


def test_both_forms_read_alike(tmp_path):
    described, _ = read(tmp_path / 'a', watch_turn(absolute(tmp_path / 'a')))
    undescribed, _ = read(tmp_path / 'b', watch_turn(absolute(tmp_path / 'b'), drop=True))
    assert (described.last_input_at, described.input_id, described.queue_error, described.pending_tools,
            described.completed_turns) == (undescribed.last_input_at, undescribed.input_id, undescribed.queue_error,
                                           undescribed.pending_tools, undescribed.completed_turns)


@pytest.mark.parametrize('command', [
    '/synthetic/elsewhere/runtime/bin/qd inbox --wait',  # another ship's qd: not this seat's watch
    'sleep 600',  # another command altogether
], ids=['another-qd', 'another-command'])
def test_an_undescribed_shell_with_another_command_never_counts(tmp_path, command):
    state, origins = read(tmp_path, watch_turn(command, drop=True))
    assert not counts(state, origins)
    assert all(origin is None for origin in origins)


@pytest.mark.parametrize('near', [
    lambda c: c + ' ',  # a trailing space
    lambda c: c.replace(' inbox --wait', ' inbox  --wait'),  # a doubled space
    lambda c: c.replace('--wait', '--wait --all'),  # an extra argument
    lambda c: c.replace('/runtime/bin/qd', '/runtime/bin/qd2'),  # another program beside it
    lambda c: c.replace('inbox --wait', 'inbox'),  # the inbox without waiting
], ids=['trailing-space', 'double-space', 'extra-argument', 'other-program', 'no-wait'])
def test_an_undescribed_near_miss_of_the_command_never_counts(tmp_path, near):
    state, origins = read(tmp_path, watch_turn(near(absolute(tmp_path)), drop=True))
    assert not counts(state, origins)
    assert all(origin is None for origin in origins)


def test_the_bare_command_without_a_description_does_not_count(tmp_path):
    """Pike's rule: the command must be the seat's own watch command, absolute."""
    state, origins = read(tmp_path, watch_turn('qd inbox --wait', drop=True))
    assert not counts(state, origins)


@pytest.mark.parametrize('description', ['', None], ids=['empty', 'null'])
def test_a_description_given_empty_or_null_keeps_the_old_rule(tmp_path, description):
    """Only a call with no description key at all is the measured form; an empty or null one is not."""
    rows = watch_turn(absolute(tmp_path), description='placeholder')
    rows[1]['message']['content'][0]['input']['description'] = description
    text = json.dumps(rows).replace('Background command \\"placeholder\\"', f'Background command \\"{absolute(tmp_path)}\\"')
    state, origins = read(tmp_path, json.loads(text))
    assert not counts(state, origins)
