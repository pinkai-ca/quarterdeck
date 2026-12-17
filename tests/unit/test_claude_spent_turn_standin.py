"""Generated: the disposable Claude 2.1.331 stand-in for proof (2) of the spent-turn move, and its synthetic route.

The stand-in refuses everywhere but its throwaway, tells its two legs apart by the seat home's sign-in link alone,
writes the measured 2.1.331 row shapes that the production reader reads as a completed tool exchange and then a
usage-limit refusal left open, resumes that same record on the destination, and draws a composer the production
screen reader reads. The route builds the throwaway from generated sign-ins only; no program is launched here."""
from __future__ import annotations

import ast
from datetime import datetime, timezone
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import termios
import time
import uuid

import pytest

from quarterdeck import credential, pool_fence
from quarterdeck.harness import claude, claude_limits

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "standins" / "claude_spent_turn.py"
FIXTURE = ROOT / "fixtures" / "claude" / "2.1.331" / "notice-forms-and-resume.jsonl"
TEMPLATE_ROWS = {"prompt": 9, "tool_use": 35, "tool_result": 36, "reply": 103, "duration": 104}
SESSION_OR_MESSAGE_ID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")


def load_program():
    spec = importlib.util.spec_from_file_location("claude_spent_turn_under_test", PROGRAM)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


standin = load_program()


# -- a synthetic scratch, laid out as the route lays it out, without the route ----------------------------------

class Scratch:
    def __init__(self, tmp_path):
        self.root = tmp_path / "scratch"
        self.root.mkdir(mode=0o700)
        (self.root / ".qd-disposable").mkdir(mode=0o700)
        (self.root / ".qd-disposable" / "scratch.json").write_text("{}")
        self.ship = self.root / "standin"
        self.programs = self.ship / "runtime" / "programs"
        self.programs.mkdir(parents=True)
        self.program = self.programs / "claude-2.1.331"
        shutil.copyfile(PROGRAM, self.program)
        self.home = self.ship / "runtime" / "seats" / "desk" / "home"
        self.home.mkdir(parents=True)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.pools = {name: self.root / ".qd-disposable" / "pools" / name for name in ("spent", "destination")}
        for folder in self.pools.values():
            folder.mkdir(parents=True)
            (folder / ".credentials.json").write_text("{}")
        names = {}
        for name in ("HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
            folder = self.root / "private-home" / name.lower()
            folder.mkdir(parents=True)
            names[name] = str(folder)
        self.environ = {**names, "QD_PRIVATE_ROOT": str(self.root), "QD_PRIVATE_NAMES": ":".join(names),
                        "CLAUDE_CONFIG_DIR": str(self.home), "QD_SHIP": str(self.ship), "PATH": "/usr/bin"}
        self.write_state()
        self.sign_in("spent")

    def write_state(self, **changes):
        state = dict(root=str(self.root), spent=str(self.pools["spent"]),
                     destination=str(self.pools["destination"]), window="five_hour")
        state.update(changes)
        (self.root / standin.STATE).write_text(json.dumps(state))

    def sign_in(self, pool):
        link = self.home / ".credentials.json"
        link.unlink(missing_ok=True)
        link.symlink_to(self.pools[pool] / ".credentials.json")

    def snapshot(self):
        found = {}
        for folder, _, files in os.walk(self.root):
            for name in files:
                path = Path(folder) / name
                info = path.lstat()
                found[str(path)] = (info.st_mode, info.st_size, info.st_mtime_ns)
        return found


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    world = Scratch(tmp_path)
    monkeypatch.chdir(world.workspace)
    return world


def serve(world, argv, environ=None):
    return standin.serve(world.environ if environ is None else environ, argv, str(world.program))


# -- the gate ---------------------------------------------------------------------------------------------------

def _without(name):
    return lambda world: world.environ.pop(name)


GATE = {
    "no private root": _without("QD_PRIVATE_ROOT"),
    "root not private": lambda world: world.root.chmod(0o755),
    "no state file": lambda world: (world.root / standin.STATE).unlink(),
    "state file unreadable": lambda world: (world.root / standin.STATE).write_text("{"),
    "state names another root": lambda world: world.write_state(root=str(world.workspace)),
    "the two pools are one": lambda world: world.write_state(destination=str(world.pools["spent"])),
    "a pool outside the root": lambda world: world.write_state(spent="/synthetic/elsewhere"),
    "an extra state key": lambda world: world.write_state(other=1),
    "another window": lambda world: world.write_state(window="overage"),
    "not a fenced scratch": lambda world: (world.root / ".qd-disposable" / "scratch.json").unlink(),
    "program outside the scratch": None,  # set in the test: the program run from its own source folder
}


@pytest.mark.parametrize("case", sorted(GATE))
@pytest.mark.parametrize("argv", [["--version"], ["--session-id", str(uuid.uuid4())]], ids=["version", "launch"])
def test_every_mode_refuses_outside_its_throwaway_and_writes_nothing(scratch, case, argv):
    program = str(scratch.program)
    if GATE[case] is None:
        program = str(PROGRAM)
    else:
        GATE[case](scratch)
    before = scratch.snapshot()
    with pytest.raises(standin.Refused):
        standin.serve(scratch.environ, argv, program)
    assert scratch.snapshot() == before


FULL = {
    "a private name outside": lambda world: world.environ.update(HOME="/synthetic/home"),
    "config dir outside": lambda world: world.environ.update(CLAUDE_CONFIG_DIR="/synthetic/config"),
    "another ship": lambda world: world.environ.update(QD_SHIP=str(world.workspace)),
    "an API key": lambda world: world.environ.update(ANTHROPIC_API_KEY="synthetic"),
    "an endpoint": lambda world: world.environ.update(ANTHROPIC_BASE_URL="http://127.0.0.1:1"),
    "a proxy": lambda world: world.environ.update(https_proxy="http://127.0.0.1:1"),
    "sign-in not a link": lambda world: ((world.home / ".credentials.json").unlink(),
                                         (world.home / ".credentials.json").write_text("{}")),
    "sign-in names neither pool": lambda world: ((world.home / ".credentials.json").unlink(),
                                                 (world.home / ".credentials.json").symlink_to(
                                                     world.workspace / ".credentials.json")),
    "no sign-in": lambda world: (world.home / ".credentials.json").unlink(),
}


@pytest.mark.parametrize("case", sorted(FULL))
def test_a_launch_refuses_any_other_context_and_writes_nothing(scratch, case):
    FULL[case](scratch)
    before = scratch.snapshot()
    with pytest.raises(standin.Refused):
        serve(scratch, ["--session-id", str(uuid.uuid4())])
    assert scratch.snapshot() == before


def test_a_launch_outside_its_working_folder_refuses(scratch, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(standin.Refused, match="working folder"):
        serve(scratch, ["--session-id", str(uuid.uuid4())])


@pytest.mark.parametrize("argv", [
    ["--session-id", "not-a-uuid"], [], ["--remote-control", "desk", "--session-id", str(uuid.uuid4())],
    ["--session-id", str(uuid.uuid4()), "an opening", "another"], ["--session-id", str(uuid.uuid4()), ""],
    ["--session-id", str(uuid.uuid4()), "--model", "other"],
    ["--session-id", str(uuid.uuid4()), "--resume", str(uuid.uuid4())], ["--print", "x"],
], ids=["bad-session", "no-session", "remote-control", "two-openings", "empty-opening", "model", "both", "unserved"])
def test_only_the_adapters_own_launch_arguments_are_served(scratch, argv):
    with pytest.raises(standin.Refused):
        serve(scratch, argv)


def test_one_positional_opening_is_served_as_the_adapter_appends_it():
    session = str(uuid.uuid4())
    text = "qd > synthetic opening\nits second line"
    options, parsed, opening = standin.parse(["--setting-sources", "user", "--resume", session, text])
    assert (options["--resume"], parsed, opening) == (session, session, text)
    assert standin.parse(["--session-id", session])[2] is None
    for argv in (["--resume", session, text, text], [text, "--resume", session, "another"]):
        with pytest.raises(standin.Refused, match="arguments not its form"):
            standin.parse(argv)


@pytest.mark.parametrize(("pool", "argv"), [("spent", "--resume"), ("destination", "--session-id")])
def test_the_spent_pool_only_starts_and_the_destination_only_resumes(scratch, pool, argv):
    scratch.sign_in(pool)
    with pytest.raises(standin.Refused, match="spent pool resumes nothing|destination only resumes"):
        serve(scratch, [argv, str(uuid.uuid4())])


def test_the_leg_is_read_from_the_links_target_and_the_sign_in_is_never_opened(scratch, monkeypatch):
    opened = []
    real = os.open

    def watched(path, *args, **kwargs):
        opened.append(str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "open", watched)
    state = standin.gate(scratch.environ, str(scratch.program))
    home = standin.full_gate(scratch.environ, state, str(scratch.program))
    assert standin.leg(home, state) == "spent"
    scratch.sign_in("destination")
    assert standin.leg(home, state) == "destination"
    assert not any(path.endswith(".credentials.json") for path in opened)


def test_version_is_answered_inside_the_throwaway_as_the_adapter_reads_it(scratch, monkeypatch, capsys):
    assert serve(scratch, ["--version"]) == 0
    line = capsys.readouterr().out
    from quarterdeck import version_reading
    assert version_reading.VERSION.search(line)[0] == "2.1.331"


def test_the_program_reaches_nothing_and_starts_nothing():
    """By its own text: only these standard modules, and no call that could open a connection or a process."""
    tree = ast.parse(PROGRAM.read_text())
    imported = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import)
                for alias in node.names}
    imported |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported <= {"json", "os", "re", "select", "signal", "stat", "sys", "termios", "tty", "uuid",
                        "datetime"}
    called = {node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
              for node in ast.walk(tree) if isinstance(node, ast.Call)}
    assert not called & {"system", "popen", "fork", "forkpty", "execv", "execve", "execvp", "execvpe", "spawnv",
                         "posix_spawn", "socket", "create_connection", "urlopen"}
    credential_uses = [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == "CREDENTIAL"
                       and isinstance(node.ctx, ast.Load)]
    assert len(credential_uses) == 2  # the link's own path and its name check, in leg() alone


def blank_ids(value):
    if isinstance(value, dict):
        return {key: blank_ids(item) for key, item in value.items()}
    if isinstance(value, list):
        return [blank_ids(item) for item in value]
    if isinstance(value, str) and SESSION_OR_MESSAGE_ID.fullmatch(value):
        return ""  # as the repository's own rule names one (test_repository.UUID)
    return value


def test_its_templates_are_the_measured_rows():
    rows = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
    assert standin.TEMPLATES == {name: blank_ids(rows[index - 1]) for name, index in TEMPLATE_ROWS.items()}


# -- the screen -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("width", "height"), [(80, 24), (120, 50)])
def test_the_composer_reads_idle_and_empty_then_as_typed(scratch, width, height):
    harness = claude.ClaudeHarness()
    screen = standin.Screen("claude-haiku-5-5")
    lines, (row, column) = screen.frame(width, height)
    read = harness.screen("\n".join(lines))
    assert (read.box, read.working, read.interruption, read.queued) == ("", False, None, 0)
    assert harness.background(read, "2.1.331") == ()
    assert len(lines) == height and all(len(line) <= width for line in lines) and column == 3
    screen.box = "Synthetic wake"
    lines, (row, column) = screen.frame(width, height)
    assert harness.screen("\n".join(lines)).box == "Synthetic wake"
    assert lines[row - 1].endswith("Synthetic wake") and column == 3 + len("Synthetic wake")


def test_keys_take_a_bracketed_paste_and_submit_once():
    screen = standin.Screen(None)
    assert standin.keys(screen, b"\x1b[200~one\rtwo\x1b[201~") == []
    assert screen.box == "one\ntwo"
    assert standin.keys(screen, b"\x7f\x7fo!\r") == ["one\nto!"]
    assert screen.box == "" and standin.keys(screen, b"\r") == []
    assert standin.keys(screen, b"abc\x15") == [] and screen.box == ""
    assert standin.keys(screen, b"\x1b[20") == [] and standin.keys(screen, b"0~x\x1b[201~\r") == ["x"]


# -- the two legs, read by the production reader ------------------------------------------------------------------

def source_record(world, session):
    record = standin.Record(standin.record_path(str(world.home), session), session, fresh=True,
                            model="claude-haiku-5-5", effort="low")
    standin.opening_rows(record, "desk")
    row, prompt = standin.prompt_row(record, "Synthetic wake")
    record.append(row)
    standin.tool_rows(record, prompt)
    resets = int(datetime.now(timezone.utc).timestamp()) + 3600
    record.append(standin.refusal_row(record, "five_hour", resets))
    return record


def test_the_spent_leg_leaves_a_completed_tool_exchange_then_its_refusal_open(scratch):
    session = str(uuid.uuid4())
    record = source_record(scratch, session)
    path = Path(record.path)
    assert path.stem == session and path.parent.parent == scratch.home / "projects"
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    last = rows[-1]
    assert claude_limits.rejected_limit_info(last)["rateLimitType"] == "five_hour"
    assert claude.terminal_api_error_shape(last, last["message"])
    assert last["parentUuid"] == rows[-2]["uuid"] and rows[-2]["message"]["content"][0]["type"] == "tool_result"
    assert last["sessionId"] == session and last["uuid"] and last["isSidechain"] is False
    state, turns = claude.ClaudeHarness().reader(path)
    assert state.turn_open is True and turns == []
    assert state.pending_tools == ()


def test_the_destination_resumes_the_same_record_and_completes_its_turn(scratch):
    session = str(uuid.uuid4())
    source_record(scratch, session)
    path = Path(standin.record_path(str(scratch.home), session))
    before = path.read_bytes()
    record = standin.Record(str(path), session, fresh=False, model="claude-haiku-5-5", effort="low")
    started = standin.clock()
    row, prompt = standin.prompt_row(record, "Synthetic wake again")
    record.append(row)
    standin.reply_rows(record, prompt, started)
    after = path.read_bytes()
    assert after.startswith(before) and len(after) > len(before)  # appended, nothing rewritten
    rows = [json.loads(line) for line in after.splitlines()]
    assert len({row["uuid"] for row in rows if "uuid" in row}) == sum(1 for row in rows if "uuid" in row)
    assert {row.get("sessionId") for row in rows} == {session}
    state, turns = claude.ClaudeHarness().reader(path)
    assert state.turn_open is False and len(turns) >= 1 and turns[-1].successful is True


# -- an opening on the command line, as the adapter appends it: the leg's one input, with no key pressed -------------

class Running:
    """The stand-in itself, run from the scratch under a pseudo-terminal of 80 x 24, its screen drained as it draws."""

    def __init__(self, world, argv):
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
        self.process = subprocess.Popen([sys.executable, "-I", str(world.program), *argv], stdin=slave, stdout=slave,
                                        stderr=slave, cwd=world.workspace, env=world.environ, close_fds=True,
                                        start_new_session=True)
        os.close(slave)
        self.screen = b""

    def drain(self, seconds):
        ready, _, _ = select.select([self.master], [], [], seconds)
        if ready:
            try:
                self.screen += os.read(self.master, 65536)
            except OSError:
                pass

    def drain_rest(self, seconds=10):
        """After the process has ended, what it drew may still wait in the terminal: read it to its end (EIO once the
        terminal's other side is closed and empty), within a bound."""
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            ready, _, _ = select.select([self.master], [], [], left)
            if not ready:
                return
            try:
                data = os.read(self.master, 65536)
            except OSError:
                return
            if not data:
                return
            self.screen += data

    def until(self, check, seconds=20):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if check():
                return True
            if self.process.poll() is not None:
                self.drain_rest()
                return check()
            self.drain(0.1)
        return check()

    def type(self, data):
        os.write(self.master, data)

    def stop(self):
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
        try:
            status = self.process.wait(10)
        finally:
            os.close(self.master)
        return status


def rows_of(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def written_rows(path):
    """The rows a running stand-in has written so far. Each row is one write, but a read beside it may end inside the
    last: that unended line is not yet written, and is left for the next read. Every ended line must parse."""
    if not path.exists():
        return []
    data = path.read_bytes()
    return [json.loads(line) for line in data[:data.rfind(b"\n") + 1].decode().splitlines()]


def prompts(rows):
    return [row for row in rows if row.get("type") == "user" and isinstance(row["message"]["content"], str)]


LAUNCH = ["--setting-sources", "user", "--name", "desk", "--model", "claude-haiku-5-5", "--effort", "low"]
OPENING = "qd > synthetic opening: one message waits\nits second line\n\tand an indented third"


def spent_with_opening(world, session):
    """The spent leg launched with an opening: its tool exchange and refusal written with no key pressed."""
    path = Path(standin.record_path(str(world.home), session))
    run = Running(world, [*LAUNCH, "--session-id", session, OPENING])
    try:
        assert run.until(lambda: (rows := written_rows(path)) and rows[-1].get("apiError") == "usage_limit_reached"), \
            run.screen.decode(errors="replace")[-400:]
        assert run.process.poll() is None, "it stays up after its opening, as after a typed input"
        # It writes its refusal before it draws the tool line: wait for the drawing, not the record.
        assert run.until(lambda: "Bash(true)" in run.screen.decode(errors="replace")), \
            run.screen.decode(errors="replace")[-400:]
    finally:
        assert run.stop() == 0
    return path


def test_a_fresh_launchs_opening_is_its_typed_input_and_leaves_the_measured_refusal_open(scratch):
    session = str(uuid.uuid4())
    path = spent_with_opening(scratch, session)
    rows = rows_of(path)
    [prompt] = prompts(rows)
    assert prompt["message"]["content"] == OPENING, "the opening's text, multiline, exactly once"
    typed = prompts(rows_of(Path(source_record(scratch, str(uuid.uuid4())).path)))[0]
    assert prompt.keys() == typed.keys() and prompt["promptSource"] == typed["promptSource"]
    assert [row["type"] for row in rows[4:]] == ["user", "assistant", "user", "assistant"]
    last = rows[-1]
    assert claude_limits.rejected_limit_info(last)["rateLimitType"] == "five_hour"
    assert claude.terminal_api_error_shape(last, last["message"])
    assert last["parentUuid"] == rows[-2]["uuid"] and rows[-2]["message"]["content"][0]["type"] == "tool_result"
    state, turns = claude.ClaudeHarness().reader(path)
    assert state.turn_open is True and turns == [] and state.pending_tools == ()


def test_a_resumes_opening_is_the_resumed_input_and_completes_on_the_same_record(scratch):
    session = str(uuid.uuid4())
    path = spent_with_opening(scratch, session)
    before = path.read_bytes()
    scratch.sign_in("destination")
    resumed = "qd > synthetic index of open messages\nline two"
    run = Running(scratch, [*LAUNCH, "--resume", session, resumed])
    try:
        assert run.until(lambda: written_rows(path)[-1].get("subtype") == "turn_duration"), \
            run.screen.decode(errors="replace")[-400:]
        assert run.process.poll() is None, "it stays up after its opening, as after a typed input"
    finally:
        assert run.stop() == 0
    after = path.read_bytes()
    assert after.startswith(before) and len(after) > len(before), "the earlier record is left byte for byte"
    rows = rows_of(path)
    assert [row["message"]["content"] for row in prompts(rows)] == [OPENING, resumed], "each opening once, in order"
    assert len({row["uuid"] for row in rows if "uuid" in row}) == sum(1 for row in rows if "uuid" in row)
    assert {row.get("sessionId") for row in rows} == {session}
    state, turns = claude.ClaudeHarness().reader(path)
    assert state.turn_open is False and len(turns) >= 1 and turns[-1].successful is True


def test_after_an_opening_a_typed_input_is_a_second_input_and_refuses_writing_nothing(scratch):
    session = str(uuid.uuid4())
    path = spent_with_opening(scratch, session)
    scratch.sign_in("destination")
    run = Running(scratch, [*LAUNCH, "--resume", session, "qd > synthetic index"])
    try:
        assert run.until(lambda: written_rows(path)[-1].get("subtype") == "turn_duration")
        written = path.read_bytes()
        run.type(b"Synthetic typed input\r")
        assert run.until(lambda: run.process.poll() is not None)
        assert run.process.returncode == 2 and b"a second input is not served" in run.screen
        assert path.read_bytes() == written
    finally:
        run.stop()


def test_without_an_opening_it_waits_for_the_typed_input_as_before(scratch):
    session = str(uuid.uuid4())
    path = Path(standin.record_path(str(scratch.home), session))
    run = Running(scratch, [*LAUNCH, "--session-id", session])
    try:
        assert run.until(lambda: b"bypass permissions" in run.screen)
        run.until(lambda: False, seconds=1)
        assert rows_of(path) == [] and run.process.poll() is None, "nothing is written before a key"
        run.type(b"Synthetic typed input\r")
        assert run.until(lambda: (rows := written_rows(path)) and rows[-1].get("apiError") == "usage_limit_reached")
    finally:
        assert run.stop() == 0
    [prompt] = prompts(rows_of(path))
    assert prompt["message"]["content"] == "Synthetic typed input"


def test_a_record_it_did_not_write_is_never_resumed(scratch):
    session = json.loads(FIXTURE.read_text().splitlines()[0])["sessionId"]
    path = Path(standin.record_path(str(scratch.home), session))
    path.parent.mkdir(parents=True)
    shutil.copyfile(FIXTURE, path)
    with pytest.raises(standin.Refused, match="not its own record"):
        standin.Record(str(path), session, fresh=False, model=None, effort=None)


# -- the route: wholly synthetic, no launch -----------------------------------------------------------------------

def test_the_route_is_synthetic_end_to_end_and_opens_nothing_outside_its_server(tmp_path, monkeypatch):
    from tests.standins import spent_turn_route

    connections = []
    real_connect = socket.socket.connect

    def connect(self, address):
        connections.append((self.family, address))
        if self.family != socket.AF_UNIX:
            raise AssertionError("an outbound connection")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail("an outbound connection"))
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: pytest.fail("an outbound request"))
    with spent_turn_route.route(where=tmp_path) as built:
        ship = built.ship
        assert ship.code == "checkout" and set(ship.pools) == {"spent", "destination"}
        assert pool_fence.ship_entry(ship.folder) is not None
        signins = (built.origin.parent / "signins").resolve()
        now = datetime.now(timezone.utc)
        for name in ("spent", "destination"):
            pool = ship.pool(name)
            assert pool.provider == "anthropic" and pool.kind == "subscription"
            staged = built.staged(name)
            assert str(staged.resolve()).startswith(str(built.root.resolve()) + os.sep)
            link = staged / ".credentials.json"
            assert stat.S_ISLNK(link.lstat().st_mode)
            target = Path(os.readlink(link)).resolve()
            assert target.parent == signins / name  # the generated sign-in, never another
            assert json.loads(target.read_text())["claudeAiOauth"]["accessToken"].startswith("synthetic-")
            assert credential.sign_in_status(pool, link, now) == "valid"
            assert pool_fence.refusal(pool) is None
        pin = ship.program_pins["claude"]
        pinned = pin.verified()
        assert str(pinned.resolve()).startswith(str(built.root.resolve()) + os.sep)
        assert pin.sha256 == hashlib.sha256(PROGRAM.read_bytes()).hexdigest()
        assert built.home["server"] == "private"
        state = json.loads(built.state_file().read_text())
        assert state == dict(root=str(built.root), window="five_hour", spent=str(built.staged("spent")),
                             destination=str(built.staged("destination")))
        assert standin.gate(built.env, str(pinned)) == state  # its --version is answered from the first probe on
        with pytest.raises(standin.Refused, match="program outside the scratch"):
            standin.gate(built.env, str(PROGRAM))  # the same file anywhere else answers nothing
        assert built.env["QD_PRIVATE_ROOT"] == str(built.root) and built.env["QD_SHIP"] == str(ship.folder)
        assert built.tmux.sessions() == []  # nothing launched
        assert not (ship.runtime / "seats" / "desk" / "home").exists()
        root, origin = built.root, built.origin
    assert built.retained is None
    assert not root.exists() and not origin.parent.exists()
    assert all(family == socket.AF_UNIX for family, _ in connections)
