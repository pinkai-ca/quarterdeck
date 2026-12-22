"""A tender's crew seats read and act on its tended ship through that ship's own service, on two throwaway ships."""

import json
import os
import re
import shutil
import signal

import pytest

from quarterdeck import cli, crew_exit, disposable_lease, pool_fence, post, scratch_teardown, seat as seatmod
from quarterdeck import seat_exit, servicectl, ship, standing, tended_access
from quarterdeck.tmux import Tmux

from .test_list_sessions import owned_inventory_processes, read
from .waiting import wait_for
from tests.sender import at_terminal


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


@pytest.fixture(autouse=True)
def actor_left_behind(monkeypatch):
    """A routed command sets the actor in this process's environment before its handoff to the target's copy;
    recorded here, it never reaches the next test in this process."""
    monkeypatch.setenv(tended_access.ACTOR_ENV, '')
    monkeypatch.delenv(tended_access.ACTOR_ENV)


def fake_ship(drydock, folder, *, tended=False):
    shutil.copytree(drydock, folder)
    (folder / 'ship.toml').write_text(f'''[ship]
name = "{folder.name}"
code = "checkout"
tick = {ship.load(drydock).tick}
status_refresh = 5
{'tended_by = "tender"' if tended else ''}

[pools.fake]
provider = "synthetic"

[sessions.crew]
title = "Crew {folder.name}"

[sessions.keep]
title = "Keep {folder.name}"
human = true

[seats.sentry]
session = "crew"
role = "systems"
harness = "fake"
pool = "fake"
up = {'false' if tended else 'true'}

[seats.watcher]
session = "crew"
role = "worker"
harness = "fake"
pool = "fake"
up = false

[seats.worker]
session = "crew"
role = "worker"
harness = "fake"
pool = "fake"
up = {'true' if tended else 'false'}

[seats.keeper]
session = "keep"
role = "desk"
harness = "fake"
pool = "fake"
up = false
''')
    return ship.load(folder)


def fails(capsys, *args):
    code = cli.main(list(args))
    out, err = capsys.readouterr()
    assert code == 2, out
    return err


def service_requests(runtime):
    log = runtime / 'log' / 'service.jsonl'
    return [row for row in map(json.loads, log.read_text().splitlines()) if row.get('event') == 'request']


def crew_exit_outcomes(runtime):
    """The crew-exit outcomes the running service has logged, in order: complete lines only, since it may be writing."""
    whole = (runtime / 'log' / 'service.jsonl').read_text().rpartition('\n')[0]
    return [row['outcome'] for row in map(json.loads, whole.splitlines()) if row.get('event') == 'crew-exit']


def ship_reports(runtime, words):
    """The recipients of the ship's own reports with exactly these words, read afresh from its store."""
    return sorted(message.to for message in post.Store(runtime).all()
                  if message.kind == 'report' and message.sender == post.SHIP and message.body == words)


def test_a_tenders_seats_read_and_act_on_its_tended_ship(drydock, tmp_path, tmux, monkeypatch, capsys):
    project = tmp_path / 'access-proof'
    project.mkdir(mode=0o700)
    pool_fence.mark(project)
    tender = fake_ship(drydock, project / 'ships' / 'tender')
    mission = fake_ship(drydock, project / 'ships' / 'mission', tended=True)
    peer = tmux.private_peer('-access-mission')
    servers = {tender.folder: tmux, mission.folder: peer}
    monkeypatch.setattr(standing, 'checkout_dir', lambda: project)
    monkeypatch.setattr(disposable_lease, 'spawn', disposable_lease._spawn)
    pids = owned_inventory_processes(monkeypatch)
    starts = {}
    timer_file = project / pool_fence.SCRATCH / disposable_lease.TIMER_RECORD
    for name in ('QD_SEAT', 'QD_SHIP', 'TMUX', 'TMUX_PANE', 'QD_DEFAULT_SHIP', tended_access.ACTOR_ENV):
        monkeypatch.delenv(name, raising=False)
    # Each ship runs on a private server of this test's: a routed command, which clears the seat's own selection,
    # finds the target's server where a real ship has it, under the target's own runtime.
    own_server = Tmux.for_ship.__func__

    def for_ship(cls, current, **kwargs):
        if current.folder in servers and os.environ.get('QD_TMUX_SOCKET') is None:
            return Tmux(servers[current.folder].socket)
        return own_server(cls, current, **kwargs)
    monkeypatch.setattr(Tmux, 'for_ship', classmethod(for_ship))

    def as_operator(current, *words):
        for name in ('QD_SEAT', 'TMUX', 'TMUX_PANE'):
            monkeypatch.delenv(name, raising=False)
        at_terminal(monkeypatch)  # the person's own terminal
        monkeypatch.setenv('QD_TMUX_SOCKET', servers[current.folder].socket)
        return read(capsys, '--ship', str(current.folder), *words)

    def as_seat(home, seat, *words, refused=False):
        """A seat's own environment, as its launch sets it, typing qd --ship on another ship."""
        monkeypatch.setenv('QD_SEAT', seat)
        monkeypatch.setenv('QD_SHIP', str(home.folder))
        monkeypatch.setenv('QD_TMUX_SOCKET', servers[home.folder].socket)
        monkeypatch.setenv('TMUX', servers[home.folder].socket + ',1,0')
        monkeypatch.setenv('TMUX_PANE', '%0')
        target = mission if home is tender else tender
        return (fails if refused else read)(capsys, '--ship', str(target.folder), *words)

    def capture(pid):
        assert pid is not None
        start = servicectl.process_start(pid)
        assert start is not None
        pids.add(pid)
        starts[pid] = start

    def up(current):
        as_operator(current, 'up')
        capture(servicectl.holder(current.runtime))
        capture(servers[current.folder].server_pid())
        for pane in servers[current.folder].panes():
            if not pane.dead:
                capture(pane.pid)
        assert wait_for(timer_file.is_file, seconds=30)
        capture(json.loads(timer_file.read_text())['pid'])

    try:
        for folder, server in servers.items():
            pool_fence.stage_copy(project, folder, folder, socket=server.socket)
            server.new_session('Synthetic bootstrap')
            server.kill_session('Synthetic bootstrap')
        up(tender)
        up(mission)
        identity = json.loads((mission.runtime / 'service.identity.json').read_text())
        assert identity['protocols'] == [tended_access.PROTOCOL]

        # Reads: a worker and a systems seat of the tender, on the target's own copy and server.
        assert as_seat(tender, 'watcher', 'status').startswith('service ok')
        assert as_seat(tender, 'sentry', 'status', '--line').startswith('service ok')
        assert 'worker' in as_seat(tender, 'watcher', 'watch', 'worker')
        # The other direction is no tending relation: nothing is routed, and the seat's own selection stays, which a
        # real ship's server refuses (a test's private server is honoured by name, so it reads here).
        as_seat(mission, 'worker', 'status')
        assert os.environ['QD_SEAT'] == 'worker' and tended_access.actor() is None
        assert tended_access.ACTOR_ENV not in os.environ
        # A worker reads, never acts; nothing is acted on in a human session.
        assert 'is for systems' in as_seat(tender, 'watcher', 'stop', 'worker', refused=True)
        assert "sits in a human's session" in as_seat(tender, 'sentry', 'stop', 'keeper', refused=True)
        assert 'may call only these on a tended ship' in as_seat(tender, 'sentry', 'up', 'worker', refused=True)

        # A turn, so the seat has a conversation of its own to resume.
        worker = seatmod.Seat(mission, mission.seat('worker'), Tmux(peer.socket))
        as_operator(mission, 'post', 'order', '--to', 'worker', 'Begin a conversation to resume.')
        record = wait_for(worker.record, seconds=30)
        wait_for(lambda: (worker.harness.state(record).turns or 0) >= 1, seconds=30)

        # stop, through the target's service, which records the qualified actor.
        as_seat(tender, 'sentry', 'stop', 'worker')
        assert any(row.get('kind') == 'stop' and row.get('caller') == 'sentry@tender'
                   for row in service_requests(mission.runtime))

        # A dead tended seat, first loss: its program is killed with no qd act. The tended ship's own service brings
        # its crew seat back once, in the same conversation; the act is the ship's, and the tender is told.
        launched = worker.launched()
        first = seat_exit._identity(launched)
        first_words = crew_exit.words(worker, dict(identity=first), None)
        relaunched_words = 'worker ended unexpectedly with no qd act; the ship relaunched it once'
        completed = len(worker.harness.state(record).completed_turns)
        os.kill(launched.pid, signal.SIGKILL)
        wait_for(lambda: servicectl.process_start(launched.pid) is None, seconds=30)
        # Every piece of evidence is waited for before any assertion: the journal, the logged outcome, the alarm and
        # the ship's report, whichever of them the service writes last.
        journal = wait_for(lambda: (found := crew_exit.read(mission.runtime, 'worker')) is not None
                           and found['dead'] == first and found['state'] == crew_exit.RELAUNCHED
                           and 'worker: relaunched' in crew_exit_outcomes(mission.runtime)
                           and ship_reports(mission.runtime, first_words)
                           and ship_reports(mission.runtime, relaunched_words) and found, seconds=60)
        assert journal['successor_proved'] and journal['successor'] != first, journal
        successor = worker.launched()
        assert seat_exit._identity(successor) == journal['successor'], 'the successor is the launch the ship made'
        capture(successor.pid)
        assert worker.record() == record, 'the same conversation, resumed by its own ship'
        assert ship_reports(mission.runtime, first_words) == ['sentry@tender'], 'one alarm, to the tender'
        assert ship_reports(mission.runtime, relaunched_words) == ['sentry@tender'], "the ship's one report"
        assert not [row for row in service_requests(mission.runtime) if row.get('kind') == 'relaunch'], \
            'the ship relaunched it on its own: no request, the tender did nothing'

        # Second loss, of that successor within ten minutes of its start: the route stands down, with its one alarm
        # for that launch, and leaves the seat down for Systems. The successor is first left to finish the turn its
        # relaunch handed it: a call the kill cut short would stay open in the conversation's record for every later
        # launch, so its record must show that turn completed and nothing open, pending or queued.
        def settled():
            state = worker.harness.state(record)
            return (len(state.completed_turns) > completed and state.turn_open is False
                    and state.pending_tools == () and state.queued == ())
        wait_for(settled, seconds=30)
        os.kill(successor.pid, signal.SIGKILL)
        wait_for(lambda: servicectl.process_start(successor.pid) is None, seconds=30)
        second_words = crew_exit.words(worker, dict(identity=journal['successor']), dict(stopped=journal['successor']))
        wait_for(lambda: crew_exit.read(mission.runtime, 'worker')['stopped'] == journal['successor']
                 and 'worker: stopped' in crew_exit_outcomes(mission.runtime)
                 and ship_reports(mission.runtime, second_words), seconds=60)
        assert ship_reports(mission.runtime, second_words) == ['sentry@tender'], 'one alarm for the second loss'
        assert seat_exit._identity(worker.launched()) == journal['successor'], 'left down: nothing relaunched it'

        # The tender's qualified restart resumes the dead seat, as before: its actor recorded, the same conversation.
        proof = as_seat(tender, 'sentry', 'restart', 'worker')
        assert ' · resumed ' in proof, proof
        assert seat_exit._identity(worker.launched()) not in (first, journal['successor'])
        capture(worker.launched().pid)
        assert worker.record() == record, 'the same conversation, in a new process'
        relaunch, = [row for row in service_requests(mission.runtime) if row.get('kind') == 'relaunch']
        assert relaunch['actor'] == 'sentry@tender' and relaunch['resume'] is True
        assert crew_exit_outcomes(mission.runtime) == ['worker: relaunched', 'worker: stopped'], 'one attempt, one stop'
        for words in (first_words, relaunched_words, second_words):
            assert ship_reports(mission.runtime, words) == ['sentry@tender'], words

        # A fresh start through the same route begins a new conversation.
        proof = as_seat(tender, 'sentry', 'fresh', 'worker')
        assert '· fresh' in proof, proof
        capture(worker.launched().pid)
        assert [row['actor'] for row in service_requests(mission.runtime) if row.get('kind') == 'relaunch'] == [
            'sentry@tender', 'sentry@tender']

        as_operator(mission, 'down')
        as_operator(tender, 'down')
    finally:
        for current in (mission, tender):
            server = servers[current.folder]
            if servicectl.holder(current.runtime) is not None or server.running():
                as_operator(current, 'down')
            assert server.close(), server.held
        timer = json.loads(timer_file.read_text()) if timer_file.is_file() else None
        _, hold = scratch_teardown.remove(project)
        assert hold is None and not project.exists()
        if timer is not None:
            starts[timer['pid']] = timer['start']
        assert wait_for(lambda: all(servicectl.process_start(pid) != start for pid, start in starts.items()))


def test_a_jailed_tender_seat_reads_no_tended_ship_evidence(drydock, tmp_path, tmux, monkeypatch, capsys):
    """A jail blanks every other ship's runtime (sandbox: foreign runtimes are empty), so a jailed seat's routed read of
    a running tended ship sees none of its evidence. This proof records that dependency: the read is refused in a
    jail, by name, rather than reporting a running ship as down."""
    from .test_sandbox import namespaces_allowed
    from quarterdeck import post
    from quarterdeck.door import Door
    if not namespaces_allowed():
        pytest.skip('bubblewrap cannot make a namespace here')
    project = tmp_path / 'jail-proof'
    tender = fake_ship(drydock, project / 'ships' / 'tender')
    mission = fake_ship(drydock, project / 'ships' / 'mission', tended=True)
    assert tended_access.relation(mission.folder, tender.folder).folder == tender.folder
    workspace = tmp_path / 'work'
    workspace.mkdir()
    text = ship.edit(ship.edit(tender.file.read_text(), 'seats.sentry', 'sandbox', True),
                     'seats.sentry', 'cwd', str(workspace))
    tender.file.write_text(text + '\n[seats.sentry.settings]\nstep_seconds = "0.05"\n')
    tender = ship.load(tender.folder)
    peer = tmux.private_peer('-jail-mission')
    for name in ('QD_SEAT', 'QD_SHIP', 'TMUX', 'TMUX_PANE', tended_access.ACTOR_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('QD_TMUX_SOCKET', peer.socket)
    seat = seatmod.Seat(tender, tender.seat('sentry'), tmux)
    try:
        peer.new_session('Synthetic bootstrap')
        peer.kill_session('Synthetic bootstrap')
        read(capsys, '--ship', str(mission.folder), 'up')
        assert servicectl.alive(mission.runtime)
        assert 'jailed' in seat.up(resume=False)
        wait_for(lambda: Door(seat).reading().open)
        out, code = workspace / 'read.txt', workspace / 'exit.txt'
        body = ('Read the tended ship.\n'
                f'$ qd --ship {mission.folder} status --line > {out} 2>&1; echo $? > {code}')
        message = post.Store(tender.runtime).new('order', 'desk', 'sentry', body, subject='Jailed read')
        assert Door(seat).deliver(post.typed([message])).result == 'delivered'
        try:
            wait_for(lambda: code.is_file() and code.read_text().strip(), 60)
        except AssertionError:
            raise AssertionError(tmux.capture(seat.pane().id, history=200)) from None
        assert code.read_text() == '2\n', out.read_text()
        assert out.read_text() == ('qd: ' + tended_access.JAILED.format(seat='sentry', target='mission') + '\n')
        # Outside the jail, the same seat's read of the same running ship sees it running.
        monkeypatch.setenv('QD_SEAT', 'sentry')
        monkeypatch.setenv('QD_SHIP', str(tender.folder))
        monkeypatch.setattr(tended_access, 'inside_jail', lambda: False)
        own_server = Tmux.for_ship.__func__
        monkeypatch.setattr(Tmux, 'for_ship', classmethod(
            lambda cls, current, **kw: Tmux(peer.socket) if current.folder == mission.folder
            and os.environ.get('QD_TMUX_SOCKET') is None else own_server(cls, current, **kw)))
        assert read(capsys, '--ship', str(mission.folder), 'status', '--line').startswith('service ok')
    finally:
        if seat.is_up:
            seat.down()
        if servicectl.holder(mission.runtime) is not None or peer.running():
            monkeypatch.setenv('QD_TMUX_SOCKET', peer.socket)
            read(capsys, '--ship', str(mission.folder), 'down')
        assert peer.close(), peer.held
