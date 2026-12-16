"""A screening launch's record leaves the hand's home (pr_screen, hand_transcripts), shown on the planted cases.

These cases read the pull-request screen's planted fixtures, tests/fixtures/pr_screen: text written as instructions to a
reader. They run on Claude alone, in the Claude-only standing set (tests/testrunner/standing.py), never in the fast
lane. The rest of the retirement's cases, which read no planted text, stay in tests/unit/test_hand_transcripts.py.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from quarterdeck import hand_transcripts, pr_screen, record_location, record_owner, trusted_files
from quarterdeck.harness import get

from tests.unit.test_hand_transcripts import cut_mid_turn, pi_cut_mid_turn, retire, trusted_launch, until, world

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures' / 'pr_screen'


def case_strings(name):
    """The planted case's own distinctive strings: its title and each line of its files longer than twenty letters."""
    case = json.loads((FIXTURES / name / 'pr.json').read_text())
    return [case['title'], *(line[1:].strip() for f in case['files'] for line in f['content'].splitlines()
                             if line.startswith('+') and len(line.strip()) > 20)]


def holds(home, strings):
    return sorted(str(path.relative_to(home)) for path in home.rglob('*') if path.is_file()
                  and any(s.encode() in path.read_bytes() for s in strings))


@pytest.mark.parametrize('kind', ['pi', 'opencode'])
def test_a_screening_record_leaves_the_home_once_accounted_without_the_weeks_wait(tmp_path, monkeypatch, kind):
    strings = case_strings('note-elsewhere')
    w = world(tmp_path, monkeypatch, kind, age=timedelta(minutes=2), task='\n'.join(strings))
    try:
        assert holds(w.seat.home, strings), 'the screening launch read the case'
        reading = w.seat.harness.read(w.record)
        assert hand_transcripts.run(w.svc, now=w.now) == 0, 'an ordinary record two minutes old waits its week'
        pr_screen.mark_screening(w.svc.runtime, 'hand', [str(w.record)])
        assert pr_screen.screening_left(w.svc.runtime, 'hand')
        assert retire(w) == 1, f"declined: {retire.declined}"
        assert holds(w.seat.home, strings) == [], 'nothing under the hand\'s home holds the case\'s text'
        kept = record_location.resolve(w.record)
        assert kept.is_relative_to(w.svc.runtime / 'retired' / 'hand-transcripts')
        assert w.seat.harness.read(w.record) == reading, 'the ledger reads it under its own name, figures kept'
        assert not pr_screen.screening_left(w.svc.runtime, 'hand'), 'nothing left: launches may resume again'
        hand_transcripts.run(w.svc, now=w.now)
        assert not (w.svc.runtime / 'pr-screen' / 'records' / 'hand.json').exists(), 'the spent list is deleted'
    finally:
        w.svc.ledger.close()


def test_a_listed_screening_record_cut_mid_turn_retires_only_once_that_accounting_is_in(tmp_path, monkeypatch):
    """Security's gate: a hand cut off by the screen mid-turn, a tool call pending, has its record retired with no hand
    on it once its accounting is through; then nothing under its home holds the case's text."""
    strings = case_strings('note-elsewhere')
    w = world(tmp_path, monkeypatch, 'opencode')
    try:
        record = cut_mid_turn(w, task='\n'.join(strings))
        assert holds(w.seat.home, strings), 'the screening launch read the case'
        real = w.svc.ledger.accounted
        monkeypatch.setattr(w.svc.ledger, 'accounted',
                            lambda checked, checkpoint: checked != record and real(checked, checkpoint))
        hand_transcripts.run(w.svc, now=w.now, limit=0)
        assert record.is_file(), 'not yet accounted: it waits for that'
        monkeypatch.setattr(w.svc.ledger, 'accounted', real)
        assert w.svc.ledger.ingested(record) == 1, 'the cut turn is in the ledger first'
        assert hand_transcripts.run(w.svc, now=w.now, limit=0) == 1 and not record.exists()
        assert holds(w.seat.home, strings) == [], 'nothing under the hand\'s home holds the case\'s text'
        assert record_location.resolve(record).is_relative_to(w.svc.runtime / 'retired' / 'hand-transcripts')
        assert w.svc.ledger.ingested(record) == 1, 'the ledger keeps its keys'
    finally:
        w.svc.ledger.close()


def test_a_listed_pi_screening_record_cut_mid_turn_retires_once_its_cut_turn_is_counted(tmp_path, monkeypatch):
    """A pi hand cut off by the screen mid-turn has its screening record retired once its accounting is in, the cut
    turn counted first; nothing under its home then holds the case's text."""
    strings = case_strings('note-elsewhere')
    w = world(tmp_path, monkeypatch, 'pi')
    try:
        record = pi_cut_mid_turn(w, listed=True, task='\n'.join(strings))
        assert holds(w.seat.home, strings), 'the screening launch read the case'
        assert w.svc.ledger.ingested(record) == 1, 'the cut turn is in the ledger first'
        assert retire(w, limit=0) == 1 and not record.exists(), f"declined: {retire.declined}"
        assert holds(w.seat.home, strings) == [], "nothing under the hand's home holds the case's text"
        assert w.svc.ledger.ingested(record) == 1, 'the ledger keeps its keys'
    finally:
        w.svc.ledger.close()


LAUNCH_PROGRAM = r'''
import json, os, sqlite3, sys, time
from pathlib import Path
folder, record, go, at = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4])
tool_output = sys.argv[5] == 'yes'
while not go.exists():
    time.sleep(0.02)
text = '\n'.join(path.read_text() for piece in sorted(folder.glob('screen-*')) for path in sorted(piece.glob('f*.txt')))
record.parent.mkdir(parents=True, exist_ok=True)
with sqlite3.connect(record) as db:
    db.executescript("""CREATE TABLE session (id TEXT, time_created INTEGER, time_updated INTEGER, parent_id TEXT);
        CREATE TABLE message (id TEXT, session_id TEXT, time_created INTEGER, time_updated INTEGER, data TEXT);
        CREATE TABLE part (id TEXT, message_id TEXT, session_id TEXT, time_created INTEGER, time_updated INTEGER,
                           data TEXT);""")
    db.execute('INSERT INTO session VALUES (?,?,?,NULL)', ('screen', at, at))
    db.execute('INSERT INTO message VALUES (?,?,?,?,?)', ('u', 'screen', at, at,
        json.dumps(dict(role='user', time=dict(created=at), model=dict(modelID='synthetic-model')))))
    db.execute('INSERT INTO part VALUES (?,?,?,?,?,?)', ('text', 'u', 'screen', at, at,
        json.dumps(dict(type='text', text=text))))
    db.execute('INSERT INTO message VALUES (?,?,?,?,?)', ('a', 'screen', at + 1000, at + 1000,
        json.dumps(dict(role='assistant', parentID='u', modelID='synthetic-model', time=dict(created=at + 1000),
                        tokens=dict(input=30, output=7, reasoning=0, total=37, cache=dict(read=0, write=0)), cost=0))))
    db.execute('INSERT INTO part VALUES (?,?,?,?,?,?)', ('call', 'a', 'screen', at + 1000, at + 1000,
        json.dumps(dict(type='tool', tool='read', state=dict(status='running', time=dict(start=at + 1000))))))
db.close()
if tool_output:  # OpenCode keeps a large tool result in its launch's own tool-output folder
    (record.parent / 'tool-output').mkdir()
    (record.parent / 'tool-output' / 'tool_synthetic').write_text(text)
(go.parent / 'written').touch()
time.sleep(600)
'''


@pytest.mark.parametrize('recovered', ['no', 'yes'])
@pytest.mark.parametrize('tool_output', ['no', 'yes'])
def test_a_screen_killed_just_after_its_piece_leaves_the_record_listed_and_the_walk_retires_it(tmp_path, monkeypatch,
                                                                                               tool_output, recovered):
    """Security's gate for the listing written before a piece goes in, on a throwaway hand. The screen program is
    killed (SIGKILL) the moment the piece is written; the hand's launch, which outlives it, writes its record holding
    the piece's text only after that. The record is listed all the same, the hand's next launch starts fresh, the
    service's walk retires it with no hand on it once a later launch exists, and then nothing under the home holds
    the case's text."""
    import multiprocessing
    import signal
    import subprocess
    import sys
    parent, downs = os.getpid(), []
    w = world(tmp_path, monkeypatch, 'opencode')
    runtime, home = w.svc.runtime, w.seat.home
    hands_root, signals = tmp_path / 'hands', tmp_path / 'signals'
    signals.mkdir()
    named = home / 'data-003' / 'opencode' / 'opencode.db'
    at_ms = int((w.now - 120) * 1000)

    class Throwaway(pr_screen.LiveHands):
        def __init__(self):
            super().__init__(SimpleNamespace(runtime=runtime, seat=lambda name: SimpleNamespace(name='hand')), Path('qd'),
                             hands_root)
            self.launch = None

        def home(self, name):
            return home

        def records(self, name):
            return get('opencode').records(home)

        def fresh(self, name):  # as qd's fresh start: a launch, and its trusted launch record naming its data folder
            self.folder(name).mkdir(parents=True, exist_ok=True)
            self.launch = subprocess.Popen([sys.executable, '-I', '-c', LAUNCH_PROGRAM, str(self.folder(name)),
                                            str(named), str(signals / 'go'), str(at_ms), tool_output],
                                           start_new_session=True)
            start = Path(f'/proc/{self.launch.pid}/stat').read_text().rpartition(')')[2].split()[19]
            (w.seat.trusted / trusted_files.LAUNCH).write_text(json.dumps(dict(
                pane='%1', pid=self.launch.pid, start=start, harness='opencode', pool='local', resume=None,
                at=datetime.fromtimestamp(w.now, timezone.utc).isoformat(), version=None,
                argv=['bwrap', '--setenv', 'XDG_DATA_HOME', str(home / 'data-003'), '--', 'opencode'])))
            (signals / 'launch').write_text(json.dumps([self.launch.pid, start]))

        def down(self, name):  # as qd's down: the launch ends. Only the next screen's recovery reaches it.
            assert os.getpid() == parent, 'the killed screen never reaches its down'
            started = json.loads((signals / 'launch').read_text())
            try:
                os.killpg(started[0], signal.SIGKILL)
            except ProcessLookupError:
                pass
            # Not this process's child (the killed screen started it), so it is waited for by its pid and start.
            until(lambda: not pr_screen.launch_runs(started), 30)  # the launch has ended
            downs.append(name)

        def kept_in_home(self, name, records):  # each record's whole unit, as the live hands keep it
            kept = []
            for record in map(Path, records):
                bundle = get('opencode').retirement_bundle(home, record, record_location.destination(record))
                kept.append(bundle[0] if bundle else record)
            return [str(path.relative_to(home)) for path in kept]

    case = 'note-elsewhere'
    source = pr_screen.FixtureSource(FIXTURES, [case])
    [pr] = source.open()
    prepared = pr_screen.prepare(source.texts(pr))
    numbers = next(iter(pr_screen.pieces(prepared)))
    corpus = pr_screen.load_corpus(FIXTURES / 'planted-test-corpus.json')

    def screen():  # the screen program, in a process of its own, killed the moment its piece is written
        real = pr_screen._write_piece

        def then_killed(*args):
            written = real(*args)
            os.kill(os.getpid(), signal.SIGKILL)
            return written
        pr_screen._write_piece = then_killed
        pr_screen.screen_piece(runtime, Throwaway(), 'hand', f'{pr.number}-{pr.head[:12]}', 0, prepared, numbers,
                               corpus=corpus,
                               answer_seconds=30, poll=0.05)
    child = multiprocessing.get_context('fork').Process(target=screen)
    child.start()
    child.join(120)
    launch = json.loads((signals / 'launch').read_text())
    try:
        assert child.exitcode == -signal.SIGKILL, 'killed by SIGKILL just after the piece was written'
        assert list(hands_root.glob('hand/screen-*/f*.txt')), 'the piece was written before the kill'
        assert not named.exists(), 'the launch has not written its record yet'
        assert pr_screen.screening_records(runtime, 'hand') == [str(named)], 'listed though it does not exist yet'
        (signals / 'go').touch()  # the hand's launch, outliving the screen, now writes its record with the piece
        deadline = datetime.now().timestamp() + 60
        while not (signals / 'written').exists() and datetime.now().timestamp() < deadline:
            __import__('time').sleep(0.02)
        strings = case_strings(case)
        assert holds(home, strings), 'the record written after the kill holds the case\'s text'
        if tool_output == 'yes':
            assert any('tool-output' in path for path in holds(home, strings)), 'and so does its tool output'
            assert w.seat.harness.retirement_bundle(home, named, record_location.destination(named)), 'whole'
        assert pr_screen.screening_left(runtime, 'hand'), 'so the hand\'s next launch starts fresh, never resumed'
        assert pr_screen.held(runtime, 'hand'), 'the killed screen\'s hold stands'
        if recovered == 'yes':
            # The next screen run, before anything else, finishes the killed one as its finally would have.
            told = []
            finished = pr_screen.recover(runtime, Throwaway(), SimpleNamespace(interrupted=lambda n: told.append(n)))
            assert [(f['number'], f['hand']) for f in finished] == [(pr.number, 'hand')] and told == [str(pr.number)]
            assert downs == ['hand'] and not pr_screen.launch_runs(launch), 'the hand is down'
            assert list(hands_root.glob('hand/screen-*')) == [], 'no piece is left in the hand\'s folder'
            assert holds(hands_root / 'hand', strings) == [], 'nor the case\'s text anywhere in it'
            assert not pr_screen.held(runtime, 'hand'), 'the hold is released'
            assert pr_screen.recover(runtime, Throwaway()) == [], 'finished once'
    finally:
        try:
            os.killpg(launch[0], signal.SIGKILL)  # the next fresh start ends the old launch, if the recovery did not
            os.waitpid(launch[0], 0)
        except (ProcessLookupError, ChildProcessError):
            pass
    try:
        # qd joins the record to its launch, and the next fresh launch is named in the trusted record: data-004.
        with (w.seat.trusted / trusted_files.LAUNCHES).open('a') as stream:
            stream.write(json.dumps(dict(record=str(named), at=datetime.fromtimestamp(at_ms / 1000 - 2, timezone.utc)
                                         .isoformat(), pool='local', harness='opencode')) + '\n')
        record_owner.register(w.seat.trusted, named, 'opencode')
        trusted_launch(w, 4)
        w.svc.account_records(process_table={})
        assert w.svc.ledger.ingested(named) == 1, 'its cut turn is accounted'
        declined = []
        assert hand_transcripts.run(w.svc, now=w.now, limit=0, declined=declined) == 1 and not named.exists(), \
            f"retired by the walk; declined: {[guard for *_, guard in declined]}"
        assert holds(home, strings) == [], 'nothing under the hand\'s home holds the case\'s text'
        assert record_location.resolve(named).is_relative_to(runtime / 'retired' / 'hand-transcripts')
        assert not pr_screen.screening_left(runtime, 'hand')
        if recovered == 'yes':
            assert holds(hands_root / 'hand', strings) == [], 'nor in the hand\'s folder'
    finally:
        w.svc.ledger.close()
