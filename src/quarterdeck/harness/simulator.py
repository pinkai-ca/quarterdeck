"""qd-fakeharness: a small terminal program in the shape of Claude Code, Codex or pi.

It shows a box that folds a long paste, a dialog, a program that queues while working and
one that does not; it takes a message, works through steps, writes the record in the
shape of the program it imitates, and replies. Lines of the message beginning ``$ `` are
run as tool calls, so a drill can ask it to do something and check that it did; in them
``{this}`` is the id of the order or question being worked, read from its header as an
agent would.

    qd-fakeharness --as claude|codex|pi [--model M] [--effort E] [--brief FILE]
                   [--resume ID | --session-id UUID] [--first TEXT]

Its home is ``QD_FAKE_HOME``; its own keys arrive as ``QD_FAKE_<KEY>``: QUEUES (1 or 0),
DIALOG (daybreak, unknown), STEPS, STEP_SECONDS, and ACCEPT_SECONDS, the time it takes to
write a submitted message into its record, as a real program may. For pi-shaped records,
END_REASON selects the measured stop or length terminal label (default stop).
"""

from __future__ import annotations

import argparse
import codecs
import os
import re
import select
import subprocess
import sys
import termios
import tty
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .synthetic_record import ClaudeShape, CodexShape, PiShape
from .synthetic_control import event, pause

RULE = "─" * 40
PASTE_START, PASTE_END = "\x1b[200~", "\x1b[201~"
DIALOGS = {
    "daybreak": ("Daybreak", "What is new in this build", "Press Esc to dismiss", "\x1b"),
    "unknown": ("Something else", "A notice nobody has seen before", "Press 1 to continue", "1"),
}


def whole(data: bytes) -> tuple[bytes, bytes]:
    """``data`` cut where its input stops being whole, and the rest, held for the next read: from an
    unfinished paste's start marker, or from a paste start marker cut short at the end."""
    start, end = PASTE_START.encode(), PASTE_END.encode()
    opened = data.rfind(start)
    if opened >= 0 and data.find(end, opened) < 0:
        return data[:opened], data[opened:]
    for size in range(len(start) - 1, 1, -1):  # "\x1b[" up to "\x1b[200": a lone ESC is a key
        if data.endswith(start[:size]):
            return data[:-size], data[-size:]
    return data, b""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Program:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.home = Path(os.environ["QD_FAKE_HOME"])
        self.queues = os.environ.get("QD_FAKE_QUEUES", "1") != "0"
        self.steps = int(os.environ.get("QD_FAKE_STEPS", "2"))
        self.step_seconds = float(os.environ.get("QD_FAKE_STEP_SECONDS", "0.3"))
        self.accept_seconds = float(os.environ.get("QD_FAKE_ACCEPT_SECONDS", "0"))
        self.dialog = DIALOGS.get(os.environ.get("QD_FAKE_DIALOG", ""))
        self.model, self.effort = args.model, args.effort
        shape = {"claude": ClaudeShape, "codex": CodexShape, "pi": PiShape}[args.shape]
        session = args.resume or str(getattr(args, "session_id", None) or uuid.uuid4())
        self.record = shape(self.home, Path.cwd(), session, self.model)
        if args.shape == 'pi':
            reason = os.environ.get('QD_FAKE_END_REASON', 'stop')
            if reason not in ('stop', 'length'):
                raise ValueError('fake pi end_reason must be stop or length')
            self.record.end_reason = reason
        self.box = ""
        self.unread = b""  # input held back until it is whole: an unfinished paste, a cut paste marker
        self.spent_escape = False  # the last read ended in a lone ESC, taken as the key
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")  # a character cut between reads stays whole
        self.queue: list[str] = []
        self.enqueued: list[str] = []
        self.take_now = False
        self.working = False
        self.interrupted = False
        self.box_lines = 0
        self.pastes = 0

    # -- drawing -----------------------------------------------------------------------

    def say(self, line: str) -> None:
        """A transcript line: erase the box, print the line, draw the box again."""
        self.erase_box()
        sys.stdout.write(line + "\r\n")
        self.draw_box()

    def erase_box(self) -> None:
        if self.box_lines:
            sys.stdout.write(f"\x1b[{self.box_lines}A\r\x1b[J")
        self.box_lines = 0

    def draw_box(self) -> None:
        shown = self.shown_box()
        status = f"fake {self.args.shape} · model {self.model} · effort {self.effort} · {self.status()}"
        lines = [RULE, *[("> " if i == 0 else "  ") + l for i, l in enumerate(shown.split("\n"))], RULE, status]
        sys.stdout.write("\r\n".join(lines) + "\r")
        sys.stdout.flush()
        width = max(os.get_terminal_size().columns, 1) if sys.stdout.isatty() else 80
        self.box_lines = sum(max(1, (len(l) + width - 1) // width) for l in lines) - 1

    def shown_box(self) -> str:
        if "\n" in self.box:
            return f"[Pasted text #{self.pastes} +{self.box.count(chr(10))} lines]"
        return self.box

    def status(self) -> str:
        state = "working" if self.working else "idle"
        if self.queue:
            state += f" · queued {len(self.queue)}"
        return state

    def show_dialog(self) -> None:
        title, body, hint, _ = self.dialog
        width = max(len(body), len(hint)) + 2
        for line in (f"┌ {title} " + "─" * (width - len(title) - 2) + "┐",
                     f"│ {body.ljust(width - 1)}│", f"│ {hint.ljust(width - 1)}│", "└" + "─" * width + "┘"):
            self.say(line)

    # -- input -------------------------------------------------------------------------

    def read(self, timeout: float) -> str:
        """What has arrived and is whole. A paste is acted on only once its end marker has come, however
        long the rest of it takes: a terminal program reads a bracketed paste as one, whatever the reads."""
        ready, _, _ = select.select([sys.stdin], [], [], timeout)
        if not ready:
            return ""
        data = self.unread + os.read(sys.stdin.fileno(), 65536)
        # A paste's start marker cut right after its ESC: that ESC was taken as the key (below); the rest of
        # the marker still opens the paste, so the message is taken whole and once, however late it came.
        rest = PASTE_START[1:].encode()
        if self.spent_escape and (data.startswith(rest) or rest.startswith(data)):
            data = PASTE_START[:1].encode() + data
        # A lone ESC is a key (the door's interrupt, which nothing follows) or the first byte of a sequence.
        # No byte tells them apart: like a terminal program, the simulator decides by a short wait. A key
        # has no end to wait for, so this one wait stays; what it can misread is mended just above.
        while data.endswith(b"\x1b"):
            more, _, _ = select.select([sys.stdin], [], [], 0.05)
            if not more:
                break
            data += os.read(sys.stdin.fileno(), 65536)
        data, self.unread = whole(data)
        self.spent_escape = data.endswith(b"\x1b")
        return self.decoder.decode(data)

    @staticmethod
    def tokens(data: str):
        """The input stream as a terminal program sees it: pastes, keys and escape sequences."""
        while data:
            if data.startswith(PASTE_START):
                end = data.find(PASTE_END)
                yield "paste", data[len(PASTE_START):end if end >= 0 else None]
                data = data[end + len(PASTE_END):] if end >= 0 else ""
            elif data.startswith("\x1b["):
                length = 2
                while length < len(data) and not data[length].isalpha() and data[length] != "~":
                    length += 1
                yield "sequence", data[: length + 1]
                data = data[length + 1:]
            elif data.startswith("\x18\x13"):
                yield "chord", "C-x C-s"
                data = data[2:]
            else:
                yield "key", data[0]
                data = data[1:]

    def handle(self, data: str) -> None:
        if data.endswith("\x18"):
            data += self.read(0.3)
        for kind, value in self.tokens(data):
            if self.dialog:
                if kind == "key" and value == self.dialog[3]:
                    self.dismiss()
            elif kind == "paste":
                self.paste(value)
            elif kind == "chord":
                self.send_now()
            elif kind == "key":
                self.key(value)

    def dismiss(self) -> None:
        self.dialog = None
        self.erase_box()
        sys.stdout.write("\x1b[4A\r\x1b[J")  # the dialog's four lines go with it
        self.draw_box()
        self.say("· notice dismissed")

    def paste(self, text: str) -> None:
        if self.working and not self.queues:
            return
        self.pastes += 1
        self.box += text.replace("\r\n", "\n").replace("\r", "\n")
        self.draw()

    def key(self, char: str) -> None:
        if char == "\x1b":
            self.escape()
        elif char == "\x03":
            raise SystemExit(0)
        elif char == "\x15":
            self.box = ""
            self.draw()
        elif self.working and not self.queues:
            return
        elif char in "\r\n":
            self.submit()
            self.draw()
        elif char == "\x7f":
            self.box = self.box[:-1]
            self.draw()
        elif char >= " ":
            self.box += char
            self.draw()

    def draw(self) -> None:
        self.erase_box()
        self.draw_box()

    def escape(self) -> None:
        if self.working:
            self.interrupted = True
            self.say("· interrupted")
        else:
            self.box = ""
            self.draw()

    def send_now(self) -> None:
        """The chord: what is queued, or in the box, is read at the next step of this turn."""
        if not self.working:
            return
        if self.box.strip():
            self.queue.insert(0, self.box.strip())
            self.enqueued.append(self.queue[0])
            self.record.queued(self.queue[0])
            self.box = ""
        if self.queue:
            self.take_now = True
            self.say(f"· sent now: {self.queue[0].splitlines()[0]}")

    def submit(self) -> None:
        text = self.box.strip()
        self.box = ""
        if not text:
            return
        event(self.home, "submitted", text)
        pause(self.home, "accept", text, self.wait)
        if text.startswith("/"):
            self.command(text)
        elif self.working:
            self.queue.append(text)
            self.enqueued.append(text)
            self.record.queued(text)
            self.say(f"queued: {text.splitlines()[0]}")
        else:
            self.queue.append(text)

    def command(self, text: str) -> None:
        name, _, value = text[1:].partition(" ")
        if name in ("model", "effort") and value:
            setattr(self, name, value)
            output = (f"Set model to {value} and saved as your default for new sessions"
                      if name == 'model' else f"{name} set to {value}")
            self.record.command(text, output)
            self.say(f"· {name} set to {value}")
        else:
            self.say(f"· unknown command {text}")

    # -- turns -------------------------------------------------------------------------

    def turn(self, text: str) -> None:
        self.working, self.interrupted = True, False
        first, extra = text.splitlines()[0], text.count("\n")
        self.say(f"> {first}" + (f"  … (+{extra} lines)" if extra else ""))
        self.wait(self.accept_seconds)
        pause(self.home, "turn", text, self.wait)
        if text in self.enqueued:
            self.enqueued.remove(text)
            self.record.dequeued(text)
        self.record.begin(text, self.model, self.effort)
        event(self.home, "accepted", text)
        self.turn_text = text
        commands = self.commands(text)
        for command in commands or [None] * self.steps:
            if self.interrupted:
                break
            self.step(command)
            self.consume_now()
        reply = next((l[7:] for l in text.splitlines() if l.startswith("reply: ")), f"done: {first}")
        if self.interrupted:
            self.record.abort()
        else:
            self.say(f"⏺ {reply}")
            self.record.end(reply)
        self.working = False
        self.draw()

    def consume_now(self) -> None:
        """A requested queue entry is consumed once, at a tool boundary in this turn."""
        if not self.take_now or not self.queue or self.interrupted:
            return
        self.take_now = False
        text = self.queue.pop(0)
        self.enqueued.remove(text)
        self.record.consumed(text)
        event(self.home, "consumed", text)
        pause(self.home, "consumed", text, self.wait)
        for command in self.commands(text):
            if not self.interrupted:
                self.step(command)
        self.draw()

    @staticmethod
    def commands(text: str) -> list[str]:
        """The ``$ `` lines, each with ``{this}`` resolved to the message it sits under, as an agent reads them."""
        found, this = [], "{this}"
        for line in text.splitlines():
            header = re.match(r"^qd > (?:order|question) from \S+ · (\S+)", line)
            if header:
                this = header.group(1)
            elif line.startswith("$ "):
                found.append(line[2:].replace("{this}", this))
        return found

    def step(self, command: str | None) -> None:
        """One tool call: opened in the record, run or waited through, then closed with its result."""
        if command is None:
            self.record.tool_start("Read", "a file")
            pause(self.home, "step", self.turn_text, self.wait)
            self.wait(self.step_seconds)
            self.record.tool_end("contents", False)
            return
        self.say(f"⏺ Bash({command})")
        self.record.tool_start("Bash", command)
        pause(self.home, "step", self.turn_text, self.wait)
        done = subprocess.run(command, shell=True, capture_output=True, text=True)
        output = (done.stdout + done.stderr).strip()
        self.say(f"  ⎿ {output.splitlines()[0] if output else '(no output)'}")
        self.record.tool_end(output, done.returncode != 0)
        self.wait(self.step_seconds)

    def wait(self, seconds: float) -> None:
        """Keep reading the keyboard while a step runs, as a real program does."""
        deadline = datetime.now().timestamp() + seconds
        while (remaining := deadline - datetime.now().timestamp()) > 0:
            data = self.read(remaining)
            if data:
                self.handle(data)
            if self.interrupted:
                return

    # -- main loop ---------------------------------------------------------------------

    def run(self) -> int:
        if self.args.brief:
            self.say(f"briefed: {Path(self.args.brief).stat().st_size} bytes from {self.args.brief}")
        if self.args.resume:
            self.say(f"resumed {self.args.resume} · {self.record.turns_before()} turns")
        if self.dialog:
            self.show_dialog()
        if self.args.first:
            self.queue.append(self.args.first)
        self.draw()
        if token := os.environ.get("QD_FAKE_STARTUP_NONCE"):
            (self.home / "synthetic-ready").write_text(token)
        while True:
            if self.queue and not self.dialog:
                self.turn(self.queue.pop(0))
                continue
            data = self.read(1.0)
            if data:
                self.handle(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="qd-fakeharness", description=__doc__.split("\n\n")[0])
    parser.add_argument("--as", dest="shape", choices=("claude", "codex", "pi"), default="claude")
    parser.add_argument("--model", default="fake-1")
    parser.add_argument("--effort", default="medium")
    parser.add_argument("--brief")
    conversation = parser.add_mutually_exclusive_group()
    conversation.add_argument("--resume")
    conversation.add_argument("--session-id", type=uuid.UUID)
    parser.add_argument("--first")
    # Taken and ignored: a test that gives the synthetic adapter Remote Control proves where the link reaches the
    # command line; the simulator opens nothing to any phone.
    parser.add_argument("--remote-control")
    args = parser.parse_args(argv)
    if "QD_FAKE_HOME" not in os.environ:
        print("qd-fakeharness: QD_FAKE_HOME is not set; it never runs in a real home", file=sys.stderr)
        return 2
    if linger := float(os.environ.get("QD_FAKE_LINGER_SECONDS", "0")):
        # A program that outlives its closed pane for a while, as a real one may while it writes its state.
        import signal
        import time
        signal.signal(signal.SIGHUP, lambda *_: (time.sleep(linger), os._exit(0)))
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    tty.setraw(fd)
    sys.stdout.write("\x1b[?2004h")
    try:
        return Program(args).run()
    except SystemExit as stop:
        return int(stop.code or 0)
    finally:
        sys.stdout.write("\x1b[?2004l\r\n")
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


if __name__ == "__main__":
    sys.exit(main())
