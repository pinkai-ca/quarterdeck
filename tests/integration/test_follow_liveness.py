"""The follow viewer on a private server that is slow, busy, taken or gone, and on a terminal that hangs up."""

import os
import signal
import time

from quarterdeck import follow, follow_geometry, tmux_socket
from quarterdeck.follow import ENDED, HELD, REFUSED, RUNNING
from quarterdeck.tmux import Tmux

from .test_follow import disposable_rig, rig, size, viewer  # noqa: F401  (fixtures)
from .waiting import wait_for

OWNER = '/synthetic/ship'


def observer(tmux, seconds=0.5):
    """The viewer's kind of client: an observer of the creator's server, on its own command bound."""
    return Tmux(tmux.socket, command_timeout=seconds)


def test_a_stopped_server_is_held_and_answers_again_when_resumed(tmux):
    tmux.new_session('Crew', env={'QD_SHIP': OWNER})
    reader = observer(tmux)
    assert follow.presence(reader, {'Crew'}, OWNER).state == RUNNING
    os.kill(tmux._owned.pid, signal.SIGSTOP)
    try:
        reading = follow.presence(reader, {'Crew'}, OWNER)
    finally:
        os.kill(tmux._owned.pid, signal.SIGCONT)
    assert reading.state == HELD and 'did not answer within 0.5 s' in reading.reason
    assert follow.presence(reader, {'Crew'}, OWNER).state == RUNNING


def test_a_busy_namespace_is_held_not_lost(tmux):
    tmux.new_session('Crew', env={'QD_SHIP': OWNER})
    reader = observer(tmux)
    with tmux_socket.locked(tmux.socket, exclusive=True):
        reading = follow.presence(reader, {'Crew'}, OWNER)
    assert reading.state == HELD and 'private namespace busy' in reading.reason
    assert follow.presence(reader, {'Crew'}, OWNER).state == RUNNING


def test_a_changed_owner_refuses_and_ended_sessions_are_loss(tmux):
    tmux.new_session('Crew', env={'QD_SHIP': OWNER})
    tmux.new_session('Office', env={'QD_SHIP': OWNER})
    reader = observer(tmux)
    tmux.run('set-environment', '-t', 'Crew', 'QD_SHIP', '/another/ship')
    assert follow.presence(reader, {'Crew', 'Office'}, OWNER).state == RUNNING
    tmux.run('set-environment', '-t', 'Office', 'QD_SHIP', '/another/ship')
    assert follow.presence(reader, {'Crew', 'Office'}, OWNER) == follow.Presence(
        REFUSED, 'session Crew, Office runs for another ship, not this one')
    tmux.run('kill-session', '-t', 'Crew')
    tmux.run('kill-session', '-t', 'Office')
    assert follow.presence(reader, {'Crew', 'Office'}, OWNER) == follow.Presence(ENDED, 'no selected session is running')


def test_the_viewer_holds_through_a_busy_namespace_then_fits_and_restores(disposable_rig):
    ship, tmux, panes = disposable_rig
    with viewer(ship, '--fit', 'crew', 'office', dimensions=(81, 20)) as (_, terminal, poll, waited, output):
        def fitted():
            assert poll() is None, output.decode(errors='replace')
            return all(size(tmux, pane) == (40, 19) for pane in panes.values())

        wait_for(fitted, 120)
        with tmux_socket.locked(tmux.socket, exclusive=True):
            time.sleep(3 * follow.CHECK_INTERVAL)  # every reading the viewer makes meanwhile finds it busy
            assert poll() is None, output.decode(errors='replace')
        wait_for(fitted, 120)
        os.write(terminal, b'q')
        result, text = waited()
    assert result == 0, text
    assert 'follow view held' in text and 'window geometry was left as it was meanwhile' in text
    assert 'follow view ended' not in text
    wait_for(lambda: all(size(tmux, pane) == (130, 42) for pane in panes.values()), 120)
    assert not follow_geometry.journal_path(ship.runtime).exists()


def test_a_hung_up_terminal_ends_the_viewer_with_its_reason_and_restores(disposable_rig):
    ship, tmux, panes = disposable_rig
    with viewer(ship, '--fit', 'crew', 'office', dimensions=(81, 20)) as (child, _, poll, waited, output):
        def fitted():
            assert poll() is None, output.decode(errors='replace')
            return all(size(tmux, pane) == (40, 19) for pane in panes.values())

        wait_for(fitted, 120)
        os.kill(child, signal.SIGHUP)
        result, text = waited()
    assert result == 0, text
    assert 'follow view ended: the terminal hung up' in text
    wait_for(lambda: all(size(tmux, pane) == (130, 42) for pane in panes.values()), 120)
    assert not follow_geometry.journal_path(ship.runtime).exists()


def test_a_changed_owner_ends_the_viewer_with_its_refusal(rig):
    ship, tmux, _ = rig
    with viewer(ship) as (_, _, poll, waited, output):
        wait_for(lambda: poll() is None and b'worker-1' in output, 120)
        for title in ('Crew', 'Office'):
            tmux.run('set-environment', '-t', title, 'QD_SHIP', '/another/ship')
        result, text = waited()
    assert result == 2, text
    assert 'follow view: session Crew, Office runs for another ship, not this one' in text


def test_ended_sessions_end_the_viewer_with_their_reason(rig):
    ship, tmux, _ = rig
    with viewer(ship) as (_, _, poll, waited, output):
        wait_for(lambda: poll() is None and b'worker-1' in output, 120)
        for title in ('Crew', 'Office'):
            tmux.run('kill-session', '-t', title)
        result, text = waited()
    assert result == 0, text
    assert 'follow view ended: no selected session is running' in text
