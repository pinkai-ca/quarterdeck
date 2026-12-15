#!/usr/bin/env -S python3 -I
"""A disposable stand-in for Claude Code 2.1.331, for one proof only: a seat's turn left open by a subscription limit
refusal after completed work, and its move to the next named pool, resumed on the same conversation.

It is never Claude and never reaches a provider. It opens no socket, starts no process and reads no credential. It
runs only inside the throwaway that spent_turn_route builds: everything it checks is named in gate() and leg(), and
anything else refuses with one fixed word on stderr and writes nothing.

On the SPENT pool (the seat home's sign-in link names the state file's 'spent' folder), the first typed input
records a completed tool exchange and then the program's own synthetic usage-limit refusal, in Claude Code 2.1.331's
measured row shapes, and leaves the turn open. On the DESTINATION pool (--resume, the link names 'destination'), it
resumes that same record and answers the next input as an ordinary completed turn. Rows are appended, one JSON line
each, and never rewritten.

TEMPLATES are the measured rows of tests/fixtures/claude/2.1.331/notice-forms-and-resume.jsonl (rows 9, 35, 36, 103
and 104), already synthetic there; every identity, time and text in them is replaced as each row is written.
test_claude_spent_turn_standin holds them equal to the fixture."""

import json
import os
import re
import select
import signal
import stat
import sys
import termios
import tty
import uuid
from datetime import datetime, timedelta, timezone

VERSION = "2.1.331"
STATE = "claude-standin.json"
SCRATCH = ".qd-disposable"  # pool_fence.SCRATCH
RECORD = "scratch.json"  # pool_fence.RECORD
CREDENTIAL = ".credentials.json"  # the Claude adapter's credential_file
WINDOWS = ("five_hour", "seven_day")
STATE_KEYS = frozenset(("root", "spent", "destination", "window"))
STATE_LIMIT = 4096
ROW_LIMIT = 1 << 20
NETWORK_VARIABLES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN",
                     "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
VALUED = frozenset(("--setting-sources", "--append-system-prompt-file", "--name", "--model", "--effort",
                    "--session-id", "--resume"))
MODELS = frozenset(("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"))
MARK = "standin-"  # every message id and request this program writes begins so; a record without it is not its own
RULE = "─"
PROMPT = "❯ "
BOTTOM = "  ⏵⏵ bypass permissions on (shift+tab to cycle)"
LIMIT_TEXT = "You've hit your limit · resets in 1 hour"

TEMPLATES = json.loads(r'''{
 "prompt": {
  "parentUuid": null,
  "isSidechain": false,
  "promptId": "00000000-0000-4000-8000-000000000006",
  "type": "user",
  "message": {
   "role": "user",
   "content": "Synthetic text 2."
  },
  "uuid": "00000000-0000-4000-8000-000000000005",
  "timestamp": "2026-01-01T00:00:00.868Z",
  "permissionMode": "bypassPermissions",
  "origin": {
   "kind": "human"
  },
  "promptSource": "typed",
  "turnOrigin": "human",
  "turnPromptId": "00000000-0000-4000-8000-000000000006",
  "turnPosition": {
   "promptIndex": 1,
   "turnIndex": 1
  },
  "userType": "external",
  "entrypoint": "cli",
  "cwd": "/synthetic/project",
  "sessionId": "00000000-0000-4000-8000-000000000001",
  "version": "2.1.331",
  "gitBranch": "HEAD",
  "dataFlowOn": true
 },
 "tool_use": {
  "parentUuid": "00000000-0000-4000-8000-000000000018",
  "isSidechain": false,
  "message": {
   "model": "claude-opus-5-5",
   "id": "Synthetic text 332.",
   "type": "message",
   "role": "assistant",
   "content": [
    {
     "type": "tool_use",
     "id": "toolu_synthetic0001",
     "name": "Bash",
     "input": {
      "command": "Synthetic text 334.",
      "description": "Synthetic text 335."
     },
     "caller": {
      "type": "direct"
     }
    }
   ],
   "container": null,
   "stop_reason": "tool_use",
   "stop_sequence": null,
   "stop_details": null,
   "usage": {
    "input_tokens": 2,
    "cache_creation_input_tokens": 10244,
    "cache_read_input_tokens": 29675,
    "output_tokens": 205,
    "output_tokens_details": {
     "thinking_tokens": 9
    },
    "server_tool_use": {
     "web_search_requests": 0,
     "web_fetch_requests": 0
    },
    "service_tier": "standard",
    "cache_creation": {
     "ephemeral_1h_input_tokens": 10244,
     "ephemeral_5m_input_tokens": 0
    },
    "inference_geo": "global",
    "iterations": [
     {
      "input_tokens": 2,
      "output_tokens": 205,
      "cache_read_input_tokens": 29675,
      "cache_creation_input_tokens": 10244,
      "cache_creation": {
       "ephemeral_5m_input_tokens": 0,
       "ephemeral_1h_input_tokens": 10244
      },
      "type": "message"
     }
    ],
    "speed": "standard",
    "fallback_credit": null
   },
   "input_transformations": [],
   "diagnostics": null,
   "context_management": null
  },
  "toolInputStreamMs": 1195,
  "wireToolInputs": {
   "toolu_01BMERkydkpMVAELtUq3Pqyz": {
    "command": "Synthetic text 334.",
    "description": "Synthetic text 335."
   }
  },
  "apiBlockIndex": 1,
  "requestId": "Synthetic text 333.",
  "requestRef": "00000000-0000-4000-8000-000000000013",
  "requestedModel": "claude-opus-5-5",
  "promptCacheRequested": "1h",
  "type": "assistant",
  "uuid": "00000000-0000-4000-8000-000000000019",
  "timestamp": "2026-01-01T00:00:02.906Z",
  "advisorModel": "claude-opus-5-5",
  "effort": "medium",
  "perTurnEffort": "medium",
  "madeBy": "model",
  "session_id": "00000000-0000-4000-8000-000000000001",
  "userType": "external",
  "entrypoint": "cli",
  "cwd": "/synthetic/project",
  "sessionId": "00000000-0000-4000-8000-000000000001",
  "version": "2.1.331",
  "gitBranch": "HEAD",
  "dataFlowOn": true
 },
 "tool_result": {
  "parentUuid": "00000000-0000-4000-8000-000000000019",
  "isSidechain": false,
  "promptId": "00000000-0000-4000-8000-000000000006",
  "type": "user",
  "message": {
   "role": "user",
   "content": [
    {
     "tool_use_id": "toolu_synthetic0001",
     "type": "tool_result",
     "content": "Synthetic text 336.",
     "is_error": false
    }
   ]
  },
  "uuid": "00000000-0000-4000-8000-000000000020",
  "timestamp": "2026-01-01T00:00:03.701Z",
  "toolUseResult": {
   "stdout": "Synthetic text 336.",
   "stderr": "",
   "interrupted": false,
   "isImage": false,
   "noOutputExpected": false
  },
  "sandboxed": false,
  "sourceToolAssistantUUID": "00000000-0000-4000-8000-000000000019",
  "permissionDecision": {
   "decision": "accept",
   "source": "config",
   "reasonType": "mode"
  },
  "session_id": "00000000-0000-4000-8000-000000000001",
  "userType": "external",
  "entrypoint": "cli",
  "cwd": "/synthetic/project",
  "sessionId": "00000000-0000-4000-8000-000000000001",
  "version": "2.1.331",
  "gitBranch": "HEAD",
  "dataFlowOn": true
 },
 "reply": {
  "parentUuid": "00000000-0000-4000-8000-000000000056",
  "isSidechain": false,
  "message": {
   "model": "claude-opus-5-5",
   "id": "Synthetic text 424.",
   "type": "message",
   "role": "assistant",
   "content": [
    {
     "type": "text",
     "text": "Synthetic text 425."
    }
   ],
   "container": null,
   "stop_reason": "end_turn",
   "stop_sequence": null,
   "stop_details": null,
   "usage": {
    "input_tokens": 2,
    "cache_creation_input_tokens": 372,
    "cache_read_input_tokens": 46538,
    "output_tokens": 201,
    "output_tokens_details": {
     "thinking_tokens": 0
    },
    "server_tool_use": {
     "web_search_requests": 0,
     "web_fetch_requests": 0
    },
    "service_tier": "standard",
    "cache_creation": {
     "ephemeral_1h_input_tokens": 372,
     "ephemeral_5m_input_tokens": 0
    },
    "inference_geo": "global",
    "iterations": [
     {
      "input_tokens": 2,
      "output_tokens": 201,
      "cache_read_input_tokens": 46538,
      "cache_creation_input_tokens": 372,
      "cache_creation": {
       "ephemeral_5m_input_tokens": 0,
       "ephemeral_1h_input_tokens": 372
      },
      "type": "message"
     }
    ],
    "speed": "standard",
    "fallback_credit": null
   },
   "input_transformations": [],
   "diagnostics": null,
   "context_management": null
  },
  "apiBlockIndex": 0,
  "requestId": "Synthetic text 426.",
  "requestRef": "00000000-0000-4000-8000-000000000057",
  "requestedModel": "claude-opus-5-5",
  "promptCacheRequested": "1h",
  "type": "assistant",
  "uuid": "00000000-0000-4000-8000-000000000058",
  "timestamp": "2026-01-01T00:00:23.720Z",
  "advisorModel": "claude-opus-5-5",
  "effort": "medium",
  "perTurnEffort": "medium",
  "madeBy": "model",
  "session_id": "00000000-0000-4000-8000-000000000001",
  "userType": "external",
  "entrypoint": "cli",
  "cwd": "/synthetic/project",
  "sessionId": "00000000-0000-4000-8000-000000000001",
  "version": "2.1.331",
  "gitBranch": "HEAD",
  "dataFlowOn": true
 },
 "duration": {
  "parentUuid": "00000000-0000-4000-8000-000000000058",
  "isSidechain": false,
  "type": "system",
  "subtype": "turn_duration",
  "durationMs": 22938,
  "messageCount": 41,
  "timestamp": "2026-01-01T00:00:23.732Z",
  "uuid": "00000000-0000-4000-8000-000000000059",
  "isMeta": false,
  "userType": "external",
  "entrypoint": "cli",
  "cwd": "/synthetic/project",
  "sessionId": "00000000-0000-4000-8000-000000000001",
  "version": "2.1.331",
  "gitBranch": "HEAD",
  "dataFlowOn": true
 }
}''')


class Refused(Exception):
    """One fixed word; nothing written."""


def refuse(word):
    raise Refused(word)


# -- the gate: before any read or write of its own ----------------------------------------------------------------

def _owned_folder(path, *, private):
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
            and (not private or info.st_mode & 0o077 == 0))


def _owned_file(path, limit):
    try:
        info = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_size > limit:
        return None
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    with os.fdopen(fd, "rb") as stream:
        raw = stream.read(limit + 1)
    return raw if len(raw) <= limit else None


def inside(path, root):
    path, root = os.path.abspath(path), os.path.abspath(root)
    return path == root or path.startswith(root + os.sep)


def gate(environ, program):
    """Every mode, --version included: the private root, its state file, the fenced scratch it names and this
    program's own place inside it. Returns the state."""
    private = environ.get("QD_PRIVATE_ROOT")
    if not private or not os.path.isabs(private) or not _owned_folder(private, private=True):
        refuse("no private root")
    raw = _owned_file(os.path.join(private, STATE), STATE_LIMIT)
    if raw is None:
        refuse("no state file")
    try:
        state = json.loads(raw)
    except ValueError:
        refuse("state file unreadable")
    if not isinstance(state, dict) or state.keys() != STATE_KEYS or state["window"] not in WINDOWS:
        refuse("state file not its form")
    root = state["root"]
    folders = (state["spent"], state["destination"])
    if (not all(isinstance(value, str) and os.path.isabs(value) for value in (root, *folders))
            or os.path.abspath(root) != os.path.abspath(private) or folders[0] == folders[1]
            or not all(inside(folder, root) for folder in folders)):
        refuse("state file not its form")
    if (not _owned_folder(os.path.join(root, SCRATCH), private=True)
            or _owned_file(os.path.join(root, SCRATCH, RECORD), 256 * 1024) is None):
        refuse("not a fenced scratch")
    if not inside(os.path.realpath(program), root):
        refuse("program outside the scratch")
    return state


def full_gate(environ, state):
    """Every mode but --version: the seat's whole context inside the private root, and nothing that reaches out."""
    root = state["root"]
    names = environ.get("QD_PRIVATE_NAMES", "")
    if not names or any(not environ.get(name) or not inside(environ[name], root) for name in names.split(":")):
        refuse("private names outside the root")
    home = environ.get("CLAUDE_CONFIG_DIR")
    if not home or not os.path.isabs(home) or not inside(home, root) or not _owned_folder(home, private=False):
        refuse("config dir outside the root")
    ship = environ.get("QD_SHIP")
    if not ship or os.path.dirname(os.path.abspath(ship)) != os.path.abspath(root):
        refuse("not the scratch's ship")
    if not inside(os.getcwd(), root):
        refuse("working folder outside the root")
    if any(environ.get(name) for name in NETWORK_VARIABLES):
        refuse("a key, endpoint or proxy is set")
    return home


def leg(home, state):
    """Which pool this launch runs on, by the seat home's sign-in LINK alone: its target, never its content."""
    link = os.path.join(home, CREDENTIAL)
    try:
        if not stat.S_ISLNK(os.lstat(link).st_mode):
            refuse("sign-in is not a link")
        target = os.readlink(link)
    except OSError:
        refuse("sign-in is not a link")
    folder = os.path.normpath(os.path.join(home, os.path.dirname(target)))
    if os.path.basename(target) != CREDENTIAL:
        refuse("sign-in link not its form")
    for name in ("spent", "destination"):
        if folder == os.path.normpath(state[name]):
            return name
    refuse("sign-in names neither pool")


def parse(argv):
    options, opening = {}, None
    words = list(argv)
    while words:
        word = words.pop(0)
        if word in VALUED:
            if not words or word in options:
                refuse("arguments not its form")
            options[word] = words.pop(0)
        elif word.startswith("-"):
            refuse("an unserved flag")
        elif opening is None:
            opening = word
        else:
            refuse("arguments not its form")
    if opening is not None:
        refuse("an opening is not served")
    if ("--session-id" in options) == ("--resume" in options):
        refuse("neither a new nor a resumed conversation")
    session = options.get("--session-id") or options["--resume"]
    try:
        if str(uuid.UUID(session)) != session:
            raise ValueError
    except ValueError:
        refuse("session not its form")
    model = options.get("--model")
    if model is not None and model not in MODELS:
        refuse("model not served")
    return options, session


# -- the record -------------------------------------------------------------------------------------------------

def record_path(home, session):
    return os.path.join(home, "projects", re.sub(r"[^A-Za-z0-9]", "-", os.getcwd()), f"{session}.jsonl")


def own_rows(path, session):
    """The rows of a record this program wrote, whole and in order; anything else refuses."""
    raw = _owned_file(path, 64 * ROW_LIMIT)
    if raw is None or not raw.endswith(b"\n"):
        refuse("not its own record")
    rows = []
    for line in raw.split(b"\n")[:-1]:
        try:
            row = json.loads(line)
        except ValueError:
            refuse("not its own record")
        if not isinstance(row, dict) or row.get("sessionId") != session:
            refuse("not its own record")
        if row.get("type") in ("user", "assistant", "system") and row.get("version") != VERSION:
            refuse("not its own record")
        message = row.get("message")
        if row.get("type") == "assistant" and not (isinstance(message, dict)
                                                   and str(message.get("id", "")).startswith(MARK)):
            refuse("not its own record")
        rows.append(row)
    if not rows:
        refuse("not its own record")
    return rows


class Record:
    def __init__(self, path, session, *, fresh, model, effort):
        self.path, self.session, self.model, self.effort = path, session, model, effort
        if fresh:
            if os.path.lexists(path):
                refuse("a new conversation's record already exists")
            self.rows, self.last = [], None
        else:
            self.rows = own_rows(path, session)
            self.last = next((row["uuid"] for row in reversed(self.rows) if isinstance(row.get("uuid"), str)), None)
            if self.last is None:
                refuse("not its own record")
        self.prompts = sum(1 for row in self.rows if row.get("promptSource") == "typed")
        self.turns = self.prompts

    def append(self, row):
        line = json.dumps(row, ensure_ascii=False, separators=(", ", ": ")) + "\n"
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            os.write(fd, line.encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        self.rows.append(row)
        if isinstance(row.get("uuid"), str):
            self.last = row["uuid"]

    def common(self, row):
        row.update(sessionId=self.session, cwd=os.getcwd(), version=VERSION)
        if "session_id" in row:
            row["session_id"] = self.session
        return row


def stamp(at):
    return at.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def clock():
    """Strictly later each call, by at least a millisecond: every row its own time, after the launch."""
    last = getattr(clock, "last", None)
    now = datetime.now(timezone.utc)
    if last is not None and now <= last + timedelta(milliseconds=1):
        now = last + timedelta(milliseconds=2)
    clock.last = now
    return now


def template(name):
    return json.loads(json.dumps(TEMPLATES[name]))


def prompt_row(record, text):
    row = template("prompt")
    prompt = str(uuid.uuid4())
    record.prompts += 1
    record.turns += 1
    row.update(parentUuid=record.last, promptId=prompt, turnPromptId=prompt, uuid=str(uuid.uuid4()),
               timestamp=stamp(clock()), turnPosition=dict(promptIndex=record.prompts, turnIndex=record.turns))
    row["message"]["content"] = text
    return record.common(row), prompt


def assistant(record, name, prompt_id):
    row = template(name)
    request = MARK + uuid.uuid4().hex
    row.update(parentUuid=record.last, uuid=str(uuid.uuid4()), timestamp=stamp(clock()),
               requestId=request, requestRef=str(uuid.uuid4()))
    row["message"]["id"] = MARK + uuid.uuid4().hex
    for key in ("requestedModel", "advisorModel"):
        if record.model is not None and key in row:
            row[key] = record.model
    if record.model is not None:
        row["message"]["model"] = record.model
    if record.effort is not None:
        row.update(effort=record.effort, perTurnEffort=record.effort)
    return record.common(row)


def tool_rows(record, prompt_id):
    call = "toolu_" + MARK.rstrip("-") + uuid.uuid4().hex[:20]
    command = dict(command="true", description="Stand-in step")
    use = assistant(record, "tool_use", prompt_id)
    use["message"]["content"] = [dict(type="tool_use", id=call, name="Bash", input=command,
                                      caller=dict(type="direct"))]
    use["wireToolInputs"] = {call: command}
    record.append(use)
    result = template("tool_result")
    result.update(parentUuid=record.last, promptId=prompt_id, uuid=str(uuid.uuid4()), timestamp=stamp(clock()),
                  sourceToolAssistantUUID=use["uuid"])
    result["message"]["content"] = [dict(tool_use_id=call, type="tool_result", content="", is_error=False)]
    result["toolUseResult"] = dict(stdout="", stderr="", interrupted=False, isImage=False, noOutputExpected=False)
    record.append(record.common(result))


def refusal_row(record, window, resets):
    """Claude Code's own synthetic envelope for a request refused at a subscription's usage limit."""
    return record.common(dict(
        parentUuid=record.last, isSidechain=False, type="assistant", uuid=str(uuid.uuid4()), timestamp=stamp(clock()),
        message=dict(id=MARK + uuid.uuid4().hex, container=None, model="<synthetic>", role="assistant",
                     stop_reason="stop_sequence", stop_sequence="", stop_details=None, type="message",
                     usage=dict(input_tokens=0, output_tokens=0, cache_creation_input_tokens=0,
                                cache_read_input_tokens=0),
                     content=[dict(type="text", text=LIMIT_TEXT)], diagnostics=None),
        error="rate_limit", apiError="usage_limit_reached", apiErrorStatus=429, failedResponseHadNoToolCall=True,
        apiErrorParams=dict(rate_limit_info=dict(status="rejected", resetsAt=resets, rateLimitType=window,
                                                 isUsingOverage=False)),
        isApiErrorMessage=True, madeBy="model", session_id=record.session, userType="external", entrypoint="cli",
        gitBranch="HEAD"))


def reply_rows(record, prompt_id, started):
    reply = assistant(record, "reply", prompt_id)
    reply["message"]["content"] = [dict(type="text", text="Stand-in reply.")]
    record.append(reply)
    end = template("duration")
    at = clock()
    end.update(parentUuid=record.last, uuid=str(uuid.uuid4()), timestamp=stamp(at),
               durationMs=max(1, int((at - started).total_seconds() * 1000)),
               messageCount=sum(1 for row in record.rows if row.get("type") in ("user", "assistant")))
    record.append(record.common(end))


def opening_rows(record, name):
    for row in (dict(type="custom-title", customTitle=name), dict(type="agent-name", agentName=name),
                dict(type="mode", mode="normal"), dict(type="permission-mode", permissionMode="bypassPermissions")):
        row["sessionId"] = record.session
        record.append(row)


# -- the screen -------------------------------------------------------------------------------------------------

class Screen:
    def __init__(self, model):
        self.model = model or "Stand-in model"
        self.lines, self.box, self.paste, self.pending = [], "", None, b""

    def size(self):
        try:
            size = os.get_terminal_size(1)
            return max(size.columns, 40), max(size.lines, 12)
        except OSError:
            return 80, 24

    def wrapped(self, width):
        rows = []
        for line in self.box.split("\n"):
            words, current = line.split(" "), ""
            for word in words:
                candidate = word if not current else current + " " + word
                if len(candidate) <= width or not current:
                    current = candidate
                else:
                    rows.append(current)
                    current = word
            rows.append(current)
        return rows or [""]

    def frame(self, width, height):
        """The lines drawn and the cursor's 1-based (row, column): the header, the transcript, then the composer."""
        header = ["", " ▐▛███▜▌   Claude Code v" + VERSION, "▝▜█████▛▘  " + self.model,
                  "  ▘▘ ▝▝    " + os.getcwd()[:width - 12], ""]
        box = self.wrapped(width - 4)
        composer = [RULE * width, PROMPT + box[0], *("  " + line for line in box[1:]), RULE * width, BOTTOM]
        room = max(0, height - len(header) - len(composer))
        body = self.lines[-room:] if room else []
        body = body + [""] * (room - len(body))
        lines = [line[:width] for line in (*header, *body, *composer)][:height]
        return lines, (len(header) + room + len(box) + 1, min(3 + len(box[-1]), width))

    def draw(self):
        lines, (row, column) = self.frame(*self.size())
        os.write(1, ("\x1b[?25l\x1b[H\x1b[2J" + "\r\n".join(lines) + f"\x1b[{row};{column}H\x1b[?25h").encode())

    def say(self, *lines):
        self.lines.extend(lines)
        self.draw()


def keys(screen, data):
    """Bytes from the terminal: a bracketed paste, printable text, and the few editing keys. Returns submitted text."""
    screen.pending += data
    submitted = []
    while screen.pending:
        buffer = screen.pending
        if screen.paste is not None:
            end = buffer.find(b"\x1b[201~")
            if end < 0:
                screen.paste += buffer
                screen.pending = b""
                break
            screen.box += (screen.paste + buffer[:end]).decode("utf-8", "replace").replace("\r", "\n")
            screen.paste, screen.pending = None, buffer[end + 6:]
            continue
        if buffer.startswith(b"\x1b[200~"):
            screen.paste, screen.pending = b"", buffer[6:]
            continue
        if buffer.startswith(b"\x1b"):
            match = re.match(rb"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[@-_]", buffer)
            if match is None:
                if len(buffer) < 8:
                    break  # an escape still arriving
                screen.pending = buffer[1:]
                continue
            screen.pending = buffer[match.end():]
            continue
        byte = buffer[:1]
        if byte in (b"\r", b"\n"):
            screen.pending = buffer[1:]
            if screen.box.strip():
                submitted.append(screen.box)
                screen.box = ""
            continue
        if byte in (b"\x7f", b"\x08"):
            screen.box, screen.pending = screen.box[:-1], buffer[1:]
            continue
        if byte in (b"\x15", b"\x03"):
            screen.box, screen.pending = "", buffer[1:]
            continue
        if byte[0] < 0x20:
            screen.pending = buffer[1:]
            continue
        for size in (1, 2, 3, 4):
            try:
                text = buffer[:size].decode("utf-8")
            except UnicodeDecodeError:
                if size == 4 or len(buffer) <= size:
                    break
                continue
            screen.box += text
            screen.pending = buffer[size:]
            break
        else:
            break
        if screen.pending == buffer:
            break
    return submitted


# -- the two legs ----------------------------------------------------------------------------------------------

def readiness(home):
    path = os.path.join(home, ".claude.json")
    data = {}
    raw = _owned_file(path, ROW_LIMIT) if os.path.lexists(path) else None
    if os.path.lexists(path) and raw is None:
        refuse("readiness file not its own")
    if raw is not None:
        try:
            data = json.loads(raw)
        except ValueError:
            refuse("readiness file not its own")
        if not isinstance(data, dict):
            refuse("readiness file not its own")
    data["hasSeenAutoDefaultNudge"] = True
    temporary = path + f".standin-{os.getpid()}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "w") as stream:
        json.dump(data, stream)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def serve(environ, argv, program):
    state = gate(environ, program)
    if argv == ["--version"]:
        sys.stdout.write(f"{VERSION} (Claude Code)\n")
        return 0
    home = full_gate(environ, state)
    options, session = parse(argv)
    which = leg(home, state)
    fresh = "--session-id" in options
    if which == "spent" and not fresh:
        refuse("the spent pool resumes nothing")
    if which == "destination" and fresh:
        refuse("the destination only resumes")
    record = Record(record_path(home, session), session, fresh=fresh, model=options.get("--model"),
                    effort=options.get("--effort"))
    if not fresh and record.rows[-1].get("apiError") != "usage_limit_reached":
        refuse("the resumed record does not end at its refusal")
    readiness(home)
    screen = Screen(options.get("--model"))
    attributes = termios.tcgetattr(0)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    signal.signal(signal.SIGWINCH, lambda *_: screen.draw())
    try:
        tty.setraw(0)
        os.write(1, b"\x1b[?2004h")  # bracketed paste, as Claude Code enables it
        screen.draw()
        answered = False
        while True:
            ready, _, _ = select.select([0], [], [], 1.0)
            if not ready:
                continue
            data = os.read(0, 4096)
            if not data:
                return 0
            for text in keys(screen, data):
                if text.startswith("/"):
                    screen.say("❯ " + text.split("\n")[0], "  ⎿  Not served by the stand-in.")
                    continue
                if answered:
                    refuse("a second input is not served")
                answered = True
                started = clock()
                screen.say(*("❯ " + line for line in text.split("\n")))
                if fresh and not record.rows:
                    opening_rows(record, options.get("--name", "stand-in"))
                row, prompt = prompt_row(record, text)
                record.append(row)
                if which == "spent":
                    tool_rows(record, prompt)
                    resets = int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp())
                    record.append(refusal_row(record, state["window"], resets))
                    screen.say("⏺ Bash(true)", "  ⎿  (No output)", "  ⎿  " + LIMIT_TEXT)
                else:
                    reply_rows(record, prompt, started)
                    screen.say("⏺ Stand-in reply.")
            screen.draw()
    finally:
        os.write(1, b"\x1b[?2004l")
        termios.tcsetattr(0, termios.TCSADRAIN, attributes)


def main():
    try:
        return serve(os.environ, sys.argv[1:], sys.argv[0])
    except Refused as refusal:
        sys.stderr.write(f"claude stand-in refused: {refusal}\n")
        return 2


if __name__ == "__main__":
    sys.exit(main())
