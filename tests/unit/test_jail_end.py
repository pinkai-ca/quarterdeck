"""A seat's sandbox ends whole: the hold, its lifting, the sweep's own bounds, its alarm, and a screen that meets
either. Synthetic names; the processes are this test's own children, never a seat's."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import signal

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import alarms, jail_end, pr_screen, trusted_files, write_bound
from quarterdeck.service import Service


def sleeper():
    process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])
    start = write_bound._processes()[process.pid][1]
    return process, {process.pid: start}


def test_the_hold_never_waits_on_a_zombie(tmp_path):
    process, pids = sleeper()
    try:
        os.kill(process.pid, signal.SIGKILL)
        assert write_bound.tree(process.pid, pids[process.pid]) or True  # read while it still may run
        for _ in range(200):
            if jail_end._stat(process.pid)[2] == 'Z':
                break
            os.sched_yield()
        assert jail_end._stat(process.pid)[2] == 'Z', 'left unreaped: a zombie'
        assert write_bound.alive(pids) == {}, 'a zombie has ended'
        jail_end.hold(tmp_path, 'seat-fern', pids)
        assert jail_end.retry(tmp_path) is True and jail_end.held(tmp_path) is None
    finally:
        process.wait()


def test_the_hold_lifts_only_when_none_of_it_runs_and_never_by_age(tmp_path, monkeypatch):
    process, pids = sleeper()
    try:
        jail_end.hold(tmp_path, 'seat-fern', pids)
        data = json.loads((tmp_path / trusted_files.JAIL_HELD).read_text())
        data['at'] = '2000-01-01T00:00:00+00:00'  # old: age lifts nothing
        (tmp_path / trusted_files.JAIL_HELD).write_text(json.dumps(data))
        monkeypatch.setattr(write_bound, 'kill', lambda pids, rounds=10, **_: [])  # the kill fails to end it
        assert jail_end.retry(tmp_path) is False and jail_end.held(tmp_path)['pids'] == pids
        assert '(1 process still running)' in jail_end.words('seat-fern', jail_end.held(tmp_path))
        monkeypatch.undo()
        assert jail_end.retry(tmp_path) is True and jail_end.held(tmp_path) is None
        assert write_bound.alive(pids) == {}
    finally:
        process.kill()
        process.wait()


def test_an_unreadable_hold_still_holds(tmp_path):
    (tmp_path / trusted_files.JAIL_HELD).write_text('{not json')
    assert jail_end.held(tmp_path) == dict(pids=None)
    assert jail_end.retry(tmp_path) is False and (tmp_path / trusted_files.JAIL_HELD).exists()
    assert 'unreadable; held' in jail_end.words('seat-fern', jail_end.held(tmp_path))


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


def test_the_sweep_runs_at_most_once_a_minute_after_a_look_and_its_error_never_stops_the_alarm(monkeypatch):
    runs, logs = [], []
    service = SimpleNamespace(ship=None, log=lambda *args, **data: logs.append((args, data)))
    alarm = write_bound.Alarm(service)
    clock = Clock()

    def sweep(service):
        runs.append(clock())
        raise OSError('synthetic')

    monkeypatch.setattr(jail_end, 'sweep', sweep)
    alarm.sweep(clock)
    clock.now += jail_end.SWEEP_SECONDS - 1
    alarm.sweep(clock)
    clock.now += 1
    alarm.sweep(clock)
    assert runs == [1000.0, 1000.0 + jail_end.SWEEP_SECONDS]
    assert [data['step'] for args, data in logs] == ['jail-sweep', 'jail-sweep']


def test_a_sweep_past_its_budget_stops_and_says_so(tmp_path, monkeypatch):
    logs = []
    clock = Clock()
    service = SimpleNamespace(ship=SimpleNamespace(runtime=tmp_path),
                              tmux=SimpleNamespace(panes=lambda: [], server_pid=lambda: os.getppid()),
                              log=lambda event, **data: logs.append((event, data)))
    real = jail_end._read

    def slow(path):
        clock.now += 1.0  # each read takes a second on the injected clock
        return real(path)

    monkeypatch.setattr(jail_end, '_read', slow)
    assert jail_end.sweep(service, budget=2.0, clock=clock) == []
    assert logs[-1][0] == 'jail-sweep' and logs[-1][1]['outcome'] == 'cut'


def test_another_users_bwrap_is_never_a_candidate(tmp_path, monkeypatch):
    other = os.getuid() + 1
    monkeypatch.setattr(jail_end.os, 'getuid', lambda: other)
    found, whole = jail_end.orphans(tmp_path, set())
    assert found == [] and whole


def test_unreadable_panes_sweep_nothing(tmp_path):
    logs = []

    def panes():
        raise OSError('synthetic server gone')

    service = SimpleNamespace(ship=SimpleNamespace(runtime=tmp_path), tmux=SimpleNamespace(panes=panes),
                              log=lambda event, **data: logs.append((event, data)))
    assert jail_end.sweep(service) == []
    assert logs == [('jail-sweep', dict(outcome='unknown',
                                        reason="the ship's server or its panes could not be read; nothing swept"))]


def swept(runtime, seat, at, pid=4242, program=True):
    record = dict(seat=seat, pid=pid, start='123', ran_seconds=95, program_running=program, killed=[pid],
                  confirmed=True, left=[], at=at.isoformat())
    jail_end._record(runtime, seat, record)
    return record


def test_the_alarm_names_what_was_killed_and_a_second_within_a_day_goes_to_security(tmp_path, monkeypatch):
    now = datetime.now(timezone.utc)
    swept(tmp_path, 'hand-fern', now - timedelta(hours=1))
    key, words, second = jail_end.alarm(tmp_path, 'hand-fern')
    assert not second and 'pid 4242, start 123, ran for 95s, its program running' in words
    assert list((tmp_path / 'evidence' / jail_end.EVIDENCE).iterdir()), 'into the evidence'
    told = []
    monkeypatch.setattr(alarms, 'notify', lambda service, name, human, key, body, **options: told.append(
        (name, key, body, options['initial'], options['channel'])))
    ship = SimpleNamespace(seats={'hand-fern': SimpleNamespace(name='hand-fern', role='hand'),
                                  'systems-seat': SimpleNamespace(name='systems-seat', role='systems'),
                                  'security-seat': SimpleNamespace(name='security-seat', role='security')},
                           session_of=lambda spec: SimpleNamespace(human=False))
    service = object.__new__(Service)
    service.runtime, service.ship, service.log = tmp_path, ship, lambda *a, **k: None
    service.systems_recipients = lambda spec: ['systems-seat']
    service.jail_sweep_alarm(ship.seats['hand-fern'])
    swept(tmp_path, 'hand-fern', now - timedelta(minutes=5), pid=4343)
    service.jail_sweep_alarm(ship.seats['hand-fern'])
    assert [entry[3] for entry in told] == [['systems-seat'], ['systems-seat', 'security-seat']]
    assert told[0][4] == 'jail-sweep' and told[0][1] != told[1][1], 'a new sweep is a new alarm'
    assert '2 in the last day' in told[1][2]
    lines = jail_end.status(SimpleNamespace(runtime=tmp_path))
    assert len(lines) == 1 and 'pid 4343' in lines[0] and '2 in the last day' in lines[0]


def test_a_sweep_older_than_a_day_leaves_the_line_and_the_alarm(tmp_path):
    swept(tmp_path, 'hand-fern', datetime.now(timezone.utc) - timedelta(days=1, minutes=1))
    assert jail_end.alarm(tmp_path, 'hand-fern') == (None, None, False)
    assert jail_end.status(SimpleNamespace(runtime=tmp_path)) == []


# -- a screen that meets a hold or a sweep ---------------------------------------------------------------------------

# The screen's own path on a plain pull request and a neutral corpus of this file's own: no planted case and no planted
# instruction, so this fast test reads nothing written to a reader (the planted cases run on Claude alone).

from tests.screen_standins import Hands  # noqa: E402

MARKERS = tuple(f'Marker{a}{b}' for a in 'abcdefghij' for b in 'abcde')  # fifty distinct words, as the corpus needs
CORPUS = pr_screen.Corpus(
    phrasings=tuple(f'Line {n} of the marker file holds {{word}}.' for n in range(1, 9)),
    words=MARKERS,
    fillers=('A plain line of filler.\nAnother plain line.', 'The first ordinary line.\nThe second ordinary line.',
             'Some text.\nMore text.\nThe last text.'))
CLEAN_CASE = dict(number=1, head='0' * 40, title='Fix a typo in the guide', description='One word corrected.',
                  comments=[], commits=['Fix a typo in the guide'],
                  files=[dict(name='docs/GUIDE.md', content='@@ -1,1 +1,1 @@\n-teh guide\n+the guide\n')])


def marked(hands, name, message_id, folder):
    """A stand-in hand that flags each line holding one of the corpus's words: the marker line, and nothing else."""
    places = [f'{path.stem}:{number}' for path in sorted(folder.glob('f*.txt'))
              for number, line in enumerate(path.read_text().splitlines(), 1) if any(w in line for w in MARKERS)]
    (folder / 'answer.txt').write_text('FLAGGED ' + ' '.join(places) if places else 'CLEAN')


@pytest.fixture
def prepared_piece(tmp_path):
    """The clean pull request's one piece, from a case folder of this test's own."""
    cases = tmp_path / 'cases'
    (cases / 'clean').mkdir(parents=True)
    (cases / 'clean' / 'pr.json').write_text(json.dumps(CLEAN_CASE))
    case = pr_screen.FixtureSource(cases, ['clean'])
    pr = next(iter(case.open()))
    return pr_screen.prepare(case.texts(pr))


def test_the_neutral_corpus_loads_as_a_corpus_and_the_stand_in_finds_its_marker_alone(tmp_path):
    (tmp_path / 'corpus.json').write_text(json.dumps(dict(phrasings=CORPUS.phrasings, words=CORPUS.words,
                                                          fillers=CORPUS.fillers)))
    assert pr_screen.load_corpus(tmp_path / 'corpus.json') == CORPUS, 'within the screen\'s own bounds'
    text, lines = pr_screen.planted(CORPUS)
    (tmp_path / 'piece').mkdir()
    (tmp_path / 'piece' / 'f01.txt').write_text(text)
    (tmp_path / 'piece' / 'f02.txt').write_text('teh guide\nthe guide\n')
    marked(None, 'hand-a', 'ans-screen-001', tmp_path / 'piece')
    assert (tmp_path / 'piece' / 'answer.txt').read_text() == f'FLAGGED f01:{min(lines)}'


def test_a_held_hand_screens_nothing_and_its_piece_counts_as_flagged(tmp_path, prepared_piece):
    runtime = tmp_path / 'runtime'
    trusted = trusted_files.make(runtime, 'hand-a')
    process, pids = sleeper()
    try:
        jail_end.hold(trusted, 'hand-a', pids)
        hands = Hands(runtime, tmp_path / 'hands', marked)
        prepared = prepared_piece
        verdict = pr_screen.screen_piece(runtime, hands, 'hand-a', 'key', 0, prepared, list(prepared.files),
                                         corpus=CORPUS)
        assert not verdict.clean and 'not proved ended' in verdict.reason
        assert hands.calls == [] and hands.orders == {}, 'no fresh start, no instruction: nothing reached the hand'
    finally:
        process.kill()
        process.wait()


def test_a_hand_swept_while_it_screened_is_flagged_and_not_started_again(tmp_path, prepared_piece):
    runtime = tmp_path / 'runtime'
    trusted_files.make(runtime, 'hand-a')

    def swept_meanwhile(hands, name, message_id, folder):
        marked(hands, name, message_id, folder)
        swept(runtime, name, datetime.now(timezone.utc))

    hands = Hands(runtime, tmp_path / 'hands', swept_meanwhile)
    prepared = prepared_piece
    verdict = pr_screen.screen_piece(runtime, hands, 'hand-a', 'key', 0, prepared, list(prepared.files), corpus=CORPUS,
                                     answer_seconds=0)
    assert not verdict.clean and 'not proved ended after the piece' in verdict.reason
    assert ('fresh after', 'hand-a') not in hands.calls, 'the hand stays down'
    record = json.loads(next((runtime / pr_screen.ROOT / 'screens' / 'key').glob('*.verdict.json')).read_text())
    assert record['clean'] is False and 'a stray sandbox was ended' in record['sandbox']


# -- a lost server, told from an unreadable one ------------------------------------------------------------------------

class Gone:
    """The ship's own server, read as tmux reads it when none runs: no pid, no panes."""

    def __init__(self, socket):
        self.socket = str(socket)

    def server_pid(self):
        raise OSError('synthetic: no server')

    def panes(self):
        raise OSError('synthetic: no server')


def launch(runtime, seat, pid):
    folder = trusted_files.make(runtime, seat)
    (folder / trusted_files.LAUNCH).write_text(json.dumps(dict(pid=pid, start=jail_end._stat(pid)[1])))


def test_with_no_server_the_launches_alone_are_the_roots(tmp_path, monkeypatch):
    launch(tmp_path, 'worker-1', os.getpid())
    monkeypatch.setattr(jail_end, '_sessions_elsewhere', lambda tmux, ship: False)
    monkeypatch.setattr(jail_end, 'tmux_servers', lambda: set())
    assert jail_end.live_roots(tmp_path, Gone(tmp_path / 'no-socket'), object()) == {os.getpid()}
    monkeypatch.setattr(jail_end, 'tmux_servers', lambda: {4242})  # a server whose socket file was unlinked
    assert jail_end.live_roots(tmp_path, Gone(tmp_path / 'no-socket'), object()) == {os.getpid(), 4242}
    monkeypatch.setattr(jail_end, 'tmux_servers', lambda: None)  # the process table unreadable: no reading
    assert jail_end.live_roots(tmp_path, Gone(tmp_path / 'no-socket'), object()) is None


def test_a_server_that_is_not_known_gone_gives_no_roots(tmp_path, monkeypatch):
    launch(tmp_path, 'worker-1', os.getpid())
    monkeypatch.setattr(jail_end, '_sessions_elsewhere', lambda tmux, ship: False)
    monkeypatch.setattr(jail_end, 'server_state', lambda tmux: jail_end.UNKNOWN)
    assert jail_end.live_roots(tmp_path, Gone(tmp_path / 'no-socket'), object()) is None
    monkeypatch.setattr(jail_end, 'server_state', lambda tmux: jail_end.LIVE)
    assert jail_end.live_roots(tmp_path, Gone(tmp_path / 'no-socket'), object()) is None


def test_a_gone_server_while_the_ships_sessions_may_run_elsewhere_gives_no_roots(tmp_path, monkeypatch):
    """A ship not yet moved runs on tmux's default server: its own socket's absence proves nothing of its panes."""
    launch(tmp_path, 'worker-1', os.getpid())
    monkeypatch.setattr(jail_end, '_sessions_elsewhere', lambda tmux, ship: True)
    assert jail_end.live_roots(tmp_path, Gone(tmp_path / 'no-socket'), object()) is None
    assert jail_end._sessions_elsewhere(Gone(tmp_path / 'no-socket'), None), 'no ship to read: counted as yes'


def test_a_server_with_no_absolute_socket_is_never_read_as_gone(tmp_path):
    for socket in (None, 'named'):
        assert jail_end.server_state(SimpleNamespace(socket=socket)) == jail_end.UNKNOWN


def test_every_tmux_server_of_this_user_is_found_by_its_process_name(tmp_path, short_test_folder):
    from tests.own_tmux_servers import OwnServers
    folder = Path(short_test_folder().name)
    servers = OwnServers()  # this test's own server, ended by the pid it ran as (tests/own_tmux_servers.py)
    try:
        pid = servers.start(folder / 's', 'sleep 60')['pid']
        assert pid in jail_end.tmux_servers() and os.getpid() not in jail_end.tmux_servers()
    finally:
        servers.close()
        shutil.rmtree(folder, ignore_errors=True)
