"""Grok Build 1.0.77's fullscreen composer, measured with and without color.

SGR belongs to the adapter: callers receive ordinary Screen text. A dim or muted
span alone never makes text a placeholder. The one established argument hint
also requires the model picker, its command prefix and its exact native text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from .types import Box, Interruption, Screen, _cells

SGR = re.compile(r"\x1b\[([0-9;]*)m")
FOOTER = re.compile(
    # The remaining weekly allowance is optional native footer text, not a quota wall.
    r"^  ╰─+ (?:Weekly limit left: (?:100|[1-9]?[0-9])% · )?"
    r"(Grok [0-9.]+(?: Fast)?) \((low|medium|high|xhigh)\) · (always-approve) ─╯ *$"
)
# The xAI API-key launch and short draft show this model id without an effort.
XAI_KEY_FOOTER = re.compile(r"  ╰─+ (grok-4\.20-0309-non-reasoning) · always-approve ─╯ *")
XAI_KEY_BANNER = "Logged in with API key"
XAI_KEY_VERSION = "Grok Build  1.0.77"
XAI_KEY_DRAFT_HINT = re.compile(r"  Enter:send  │  Alt\+Enter:newline  │  Shift\+Tab:mode  │  Ctrl\+x:shortcuts *")
XAI_KEY_IDLE_HINT = "  Shift+Tab:mode  │  Ctrl+x:shortcuts"
XAI_KEY_WORKING_HINT = "  Shift+Tab:mode  │  Ctrl+c:cancel  │  Ctrl+x:shortcuts"
MODEL_HINT = "<model> [window] [effort]"
COMMANDS = Interruption("commands", r"┌─ Commands ─.*\[✗\].*┐", "Escape")
MODEL_PICKER = Interruption("model picker", r"Grok [0-9.]+ \(current\)", "C-c")
# The first-run question on keeping coding data for training, measured on 1.0.77 (M1 to M3, 12 and 13
# November, 112 x 35): one blank row, the title row with its two choices, the body, one blank row, then the
# composer's top border. Its choices are bracketed buttons with no key; the program asks for SGR mouse
# reports while it shows. The Admiral's answer is no: the framework clicks [Opt out], chosen by its text,
# and never [Opt in].
TRAINING_TITLE = "Help improve Grok"
TRAINING_TITLE_ROW = re.compile(r"  Help improve Grok +\[Opt out\] \[Opt in\] *")
TRAINING_BODY = ("Off by default. Opt-in to allow SpaceXAI to retain coding data, e.g., prompts, traces, & metrics, "
                 "for training and debugging purposes. Change anytime via settings. Read Terms and Privacy Policy.")
TRAINING_QUESTION = Interruption(
    "first-run training-data question (Help improve Grok) for the account holder",
    r"Help improve Grok", None, click="[Opt out]")
# The same question in any other form: named and held for the account holder, and nothing is pressed.
TRAINING_ALTERED = Interruption(
    "first-run training-data question (Help improve Grok) for the account holder, not as measured; nothing pressed",
    r"Help improve Grok", None)
FRESH = "Grok composer with no hint row: idle only after this launch answered its training question"
TRAINING_NEAR = 8  # rows above the composer's top border in which an altered question is looked for
PASTE_FOLD_LINES = 4
PASTE_LABEL = re.compile(r"\[Pasted: ([1-9][0-9]*) lines\]")
# A long paste's chip names its size instead of its lines. Measured on 28 November on 1.0.77 at 120 x 30 with
# truecolor, through the door: 16,498 and 204,915 bytes of LF prose drew "[Pasted: 16 KB]" and "[Pasted: 204 KB]"
# in the line chip's own palette, while 4,209 and 8,305 bytes still drew "[Pasted: N lines]". 204,915 bytes reading
# 204 is decimal thousands, rounded down. N counts UTF-8 bytes: 16,522 characters of prose with 3,595 three-byte marks,
# 23,710 bytes, drew "[Pasted: 23 KB]". Only these one- to three-digit labels were seen; any other is unknown.
PASTE_SIZE_LABEL = re.compile(r"\[Pasted: ([1-9][0-9]{0,2}) KB\]")
SIZED_WORKING = "Grok size-labelled paste chip outside the measured idle draft hint"
XAI_KEY_PANE_ROWS = 24
XAI_KEY_BODY_ROWS = 10  # 1.0.77 at 80 × 24, including the final blank row
# A queued response without the foreground-tool shortcut, measured at 256 columns.
RESPONSE_QUEUE_HINT = ("Enter:send now", "Shift+Tab:mode", "Ctrl+c:cancel", "Ctrl+;:queue", "Ctrl+x:shortcuts")
UNKNOWN_HINT = "unmeasured Grok composer hint"
QUEUE_DETAIL = "native Grok queue shows the submitted envelope; awaiting exact record receipt"
QUEUE_LOST = "pending delivery; native Grok queue entry cannot be verified; never resent"
QUEUE_TURN_UNKNOWN = "queued in Grok; turn state unknown"
HINT_STATES = {
    ("Shift+Tab:mode", "Ctrl+x:shortcuts"): False,
    ("Enter:send", "Alt+Enter:newline", "Shift+Tab:mode", "Ctrl+x:shortcuts"): False,
    # The same idle draft where the program's environment names a VTE terminal new enough for Shift+Enter
    # (VTE_VERSION 8400, inherited from the operator's terminal), measured on 13 November at 80 x 24 after a
    # folded paste: Shift+Enter joins the newline key and Ctrl+x is not drawn.
    ("Enter:send", "Shift+Enter/Alt+Enter:newline", "Shift+Tab:mode"): False,
    ("Shift+Tab:mode", "Ctrl+c:cancel", "Ctrl+x:shortcuts"): True,
    ("Shift+Tab:mode", "Ctrl+c:cancel", "Ctrl+b:send to bg", "Ctrl+x:shortcuts"): True,
    # At 80 columns the working draft drops Ctrl+x, while retaining cancel.
    ("Enter:queue", "Alt+Enter:newline", "Shift+Tab:mode", "Ctrl+c:cancel"): True,
    # At 256 columns the same working draft also draws Ctrl+x and a chip whose text is
    # "Enter Enter:send now". Measured on 14 November from a crew pane's paste screen.
    # The chip is drawn; the immediate send-now action stays unproved.
    ("Enter:queue", "Alt+Enter:newline", "Shift+Tab:mode", "Ctrl+c:cancel",
     "Enter Enter:send now", "Ctrl+x:shortcuts"): True,
    ("Enter:send now", "Shift+Tab:mode", "Ctrl+c:cancel", "Ctrl+b:send to bg"): True,
    ("Enter:send now", "Shift+Tab:mode", "Ctrl+c:cancel", "Ctrl+;:queue"): True,
    # Foreground tool with a native queue, measured at 112 and 256 columns.
    ("Enter:send now", "Shift+Tab:mode", "Ctrl+c:cancel", "Ctrl+b:send to bg", "Ctrl+;:queue"): True,
    ("Enter:send now", "Shift+Tab:mode", "Ctrl+c:cancel", "Ctrl+b:send to bg", "Ctrl+;:queue",
     "Ctrl+x:shortcuts"): True,
    ("Enter:queue", "Alt+Enter:newline", "Shift+Tab:mode", "Ctrl+c:cancel",
     "Enter Enter:send now"): True,
    ("Enter:queue", "Alt+Enter:newline", "Shift+Tab:mode", "Ctrl+c:cancel", "Ctrl+b:send to bg",
     "Ctrl+x:shortcuts"): True,
}


def paste_lines(text: str) -> int:
    """1.0.77 counts LF lines, excluding exactly one final LF terminator."""
    return text.count("\n") + (not text.endswith("\n")) if text else 0


def queue_preview(text: str) -> str:
    """The numbered row: the first line, plus the measured count of the lines after it.

    One further line is the singular suffix. Two or more keep the plural.
    """
    extra = paste_lines(text) - 1
    head = text.split("\n", 1)[0]
    if extra == 1:
        return head + " (+1 line)"
    if extra > 1:
        return head + f" (+{extra} lines)"
    return head


# A typed envelope's first line: kind, sender, and its own short id. The id is four or six hex
# digits, the widths the post allocates. Anything after the id is the same line's re, subject or due.
_QD_HEAD = re.compile(
    r"qd > (?:order|report|question|answer|ack) from [^·]+ · "
    r"(?:ord|rep|que|ans|ack)-(?:[0-9a-f]{6}|[0-9a-f]{4})(?: · .*)?"
)
_SECOND_HEAD = re.compile(
    r"qd > second delivery of (?:ord|rep|que|ans|ack)-[A-Za-z0-9][A-Za-z0-9_.-]*; "
    r"you may have it already: act on it once"
)


def _message_head(head: str) -> bool:
    """A complete qd head that names its id. A bare first line of other text is not one."""
    return _QD_HEAD.fullmatch(head) is not None or _SECOND_HEAD.fullmatch(head) is not None


def queue_row_texts(payload: str) -> tuple[str, ...]:
    """The exact numbered-row texts for this payload.

    The measured preview is one line: the head, plus a line-count suffix when
    the payload has more than one line. One further line is ' (+1 line)'; two
    or more are ' (+N lines)'. The head alone counts only when that whole line
    is a complete qd head naming its id. A prefix, a different id, or the bare
    first line of other multiline text is not a row text.
    """
    head = payload.split("\n", 1)[0]
    preview = queue_preview(payload)
    if preview == head:
        return (head,)
    if _message_head(head):
        return (preview, head)
    return (preview,)


# The same five seconds as a disappeared proved list. It is the recorded completion of the turn that was open at
# submission, not a clock started when a poll first noticed the end, and not the end of a later turn.
_QUEUE_GRACE = timedelta(seconds=5)


def _recorded_input_still_open(state, turns, since: datetime) -> bool:
    """The user input at or before submission is still the open turn.

    An agent or tool row after a recorded close opens a turn without a new user input and leaves
    ``last_input_at`` on that closed turn. A completed turn that already has this input and its start is
    not evidence the input is still open.
    """
    if state.turn_open is not True or state.last_input_at is None or state.last_input_at > since:
        return False
    return not any(turn.started == state.last_input_at and turn.input == state.last_input for turn in turns)


def queue_turn_hold(record: Path | str, since: datetime, now: datetime) -> str | None:
    """'open', 'grace' or 'expired' for the turn that contained ``since``.

    None when the owned record cannot prove that boundary. A turn that ended before submission did not
    contain it. A later turn does not move the completion this uses.
    """
    from . import grok_record

    try:
        state, turns = grok_record.Reader.read(Path(record))
    except (OSError, ValueError):
        return None
    if getattr(since, "tzinfo", None) is None or getattr(now, "tzinfo", None) is None:
        return None
    if _recorded_input_still_open(state, turns, since):
        return "open"
    prior = [turn for turn in turns if turn.started is not None and turn.started <= since]
    if not prior:
        return None
    turn = max(prior, key=lambda item: (item.started, item.index))
    if not turn.timed or turn.ended is None:
        # A closed turn with no completion time gives no grace clock. A later turn does not supply one.
        return None
    if turn.ended < since:
        # Finished strictly before submission, so this turn does not enclose it and supplies no grace clock.
        return None
    try:
        delta = now - turn.ended
    except TypeError:
        return None
    if delta < timedelta(0):
        return None
    return "grace" if delta < _QUEUE_GRACE else "expired"


_QUEUE_ENTRY = re.compile(r"     #([1-9][0-9]*) (\S.*)")


def lf_layout(text: str) -> bool:
    """LF observations establish no other control or line-separator layout."""
    return not any((ord(char) < 32 and char != "\n") or ord(char) == 127
                   or char in "\x85\u2028\u2029" for char in text)


def training_altered(rows: list[str], top: int) -> bool:
    """The question's title with a bracketed choice on its row, near above the composer, but not as measured.

    A transcript can quote the words; a quotation is not drawn with the choices just above the composer.
    """
    return any(TRAINING_TITLE in row and ("[Opt out]" in row or "[Opt in]" in row)
               for row in rows[max(0, top - TRAINING_NEAR):top])


def training_question(rows: list[str], top: int) -> bool:
    """Exactly the measured block directly above the composer's top border, with its words exact.

    The transcript above can quote the words; only this block, once in the frame, is the question.
    """
    text = "\n".join(rows)
    if any(text.count(word) != 1 for word in (TRAINING_TITLE, "[Opt out]", "[Opt in]")):
        return False
    title = next(i for i, row in enumerate(rows) if TRAINING_TITLE in row)
    body = rows[title + 1:top - 1]
    return (0 < title < top - 2 and not rows[title - 1].strip() and not rows[top - 1].strip()
            and TRAINING_TITLE_ROW.fullmatch(rows[title]) is not None
            and all(row.startswith("  ") and row.strip() for row in body)
            and " ".join(row.strip() for row in body) == TRAINING_BODY)


def hint_working(rows: list[str], *, native_queue: bool = False) -> bool | None:
    """Only measured hint tuples; unknown is never an inferred idle state."""
    shown = [row.strip(" ") for row in rows if row.strip(" ")]
    if len(shown) != 1:
        return None
    if re.fullmatch(r"Grok Build\s+1\.0\.77", shown[0]):
        return False
    hint = tuple(part.strip(" ") for part in shown[0].split("│"))
    if hint == RESPONSE_QUEUE_HINT and native_queue:
        return True
    return HINT_STATES.get(hint)


def queue_entries(text: str, *, complete_previews: bool = False) -> tuple[str, ...] | None:
    """The complete native list immediately above the composer, not transcript echoes.

    1.0.77 at 112/256 columns shows a blank row, `   ▾ Queued N`, one numbered
    row for each preview, and a blank row before the composer's top border.
    Each numbered row is one line. A further row in that block is unmeasured,
    so the list is unreadable rather than joined. Previews are display
    evidence only; no preview supplies the recorded input body.
    """
    rows = text.splitlines()
    footer = next((i for i in range(len(rows) - 1, -1, -1) if FOOTER.fullmatch(rows[i])), None)
    if footer is None:
        return None
    top = next((i for i in range(footer - 1, -1, -1) if re.fullmatch(r"  ╭─+╮ *", rows[i])), None)
    if top is None or top < 2 or rows[top - 1].strip():
        return None
    index, block = top - 2, []
    while index >= 0 and rows[index].strip():
        block.append(rows[index].rstrip(" "))
        index -= 1
    block.reverse()
    if not block:
        return ()
    title = re.fullmatch(r"   ▾ Queued ([1-9][0-9]*) *", block[0])
    if title is None:
        broken = any("Queued" in raw or _QUEUE_ENTRY.fullmatch(raw) for raw in block)
        return None if broken else ()
    if index < 0 or rows[index].strip():
        return None
    found: list[tuple[str, str]] = []
    edge = rows[top].index("╮") if complete_previews else None
    for raw in block[1:]:
        match = _QUEUE_ENTRY.fullmatch(raw)
        if match is None:
            return None
        if complete_previews:
            width = _cells(raw)
            if width is None or width >= edge:
                return None
        found.append((match[1], match[2]))
    if (str(len(found)) != title[1]
            or any(number != str(position) for position, (number, _) in enumerate(found, 1))):
        return None
    return tuple(preview for _, preview in found)


def visible_queue(screen: Screen | None) -> tuple[str, ...] | None:
    """Read queue evidence independently of an unread composer hint."""
    if screen is None or screen.interruption or screen.starting:
        return None
    if screen.unknown == UNKNOWN_HINT and screen.working is None and screen.box is None:
        rows = screen.text.splitlines()
        footer = next((i for i in range(len(rows) - 1, -1, -1) if FOOTER.fullmatch(rows[i])), None)
        if footer is None or hint_working(rows[footer + 1:], native_queue=True) is not True:
            return None
    elif screen.unknown or screen.working is not True or screen.box is None or screen.box.strip():
        return None
    return queue_entries(screen.text, complete_previews=True)


def matches_queue(payload: str, screen: Screen | None, before: Screen | None = None) -> bool:
    """One exact head or preview, or one new exact entry appended since the matched paste."""
    entries = visible_queue(screen)
    accepted = queue_row_texts(payload)
    if entries is None or sum(entry in accepted for entry in entries) != 1:
        return False
    if before is None:
        return True
    previous = queue_entries(before.text, complete_previews=True)
    return (before.working is True and not before.unknown and not before.interruption
            and previous is not None and len(entries) == len(previous) + 1
            and entries[:-1] == previous and entries[-1] in accepted)


@dataclass(frozen=True)
class Style:
    foreground: tuple[int, int, int] | None = None
    background: tuple[int, int, int] | None = None
    faint: bool = False


def indexed(index: int) -> tuple[int, int, int]:
    """An xterm 256-colour index from 16: the 6x6x6 cube, then the 24-step grey ramp."""
    if index >= 232:
        grey = 8 + 10 * (index - 232)
        return grey, grey, grey
    index -= 16
    steps = (0, 95, 135, 175, 215, 255)
    return steps[index // 36], steps[index // 6 % 6], steps[index % 6]


# Measured on 1.0.77 at 256 columns with truecolor and with the xterm palette.
# A whole chip uses one palette: the brackets, the label and the background.
FOLDED_CHIP_STYLES = (
    (Style((65, 65, 65), (17, 17, 17)), Style((200, 200, 200), (17, 17, 17))),
    (Style(indexed(238), indexed(233)), Style(indexed(251), indexed(233))),
)
INDEXED_DRAFT_STYLE = Style(indexed(254), indexed(233))


def characters(text: str) -> tuple[str, list[Style]] | None:
    """Decode the SGR subset tmux emits; other terminal controls stay unknown."""
    plain, styles, position = [], [], 0
    foreground, background, faint = None, None, False
    while position < len(text):
        if text[position] != "\x1b":
            char = text[position]
            if ord(char) < 32 and char != "\n":
                return None
            plain.append(char)
            styles.append(Style(foreground, background, faint))
            position += 1
            continue
        match = SGR.match(text, position)
        if match is None:
            return None
        codes = [int(value) if value else 0 for value in match[1].split(";")]
        at = 0
        while at < len(codes):
            code = codes[at]
            if code == 0:
                foreground, background, faint = None, None, False
            elif code == 2:
                faint = True
            elif code == 22:
                faint = False
            elif code == 39:
                foreground = None
            elif code == 49:
                background = None
            elif code in (38, 48):
                if codes[at + 1:at + 2] == [2] and len(codes) >= at + 5:
                    rgb = tuple(codes[at + 2:at + 5])
                    if any(value > 255 for value in rgb):
                        return None
                    if code == 38:
                        foreground = rgb
                    else:
                        background = rgb
                    at += 4
                elif codes[at + 1:at + 2] == [5] and len(codes) >= at + 3 and 16 <= codes[at + 2] <= 255:
                    # Measured on 1.0.77 under a tmux that offers no truecolor (M1 to M3): the 256-colour
                    # palette, read as xterm's cube and grey ramp. The 16 system colours stay unknown:
                    # their values belong to the terminal.
                    rgb = indexed(codes[at + 2])
                    if code == 38:
                        foreground = rgb
                    else:
                        background = rgb
                    at += 2
                else:
                    return None  # system colours and other palettes have not been measured
            elif code not in (1, 3, 4, 7, 9, 23, 24, 27, 29):
                return None
            at += 1
        position = match.end()
    return "".join(plain), styles


SCROLLED = "Grok composer is scrolled; the full draft is not visible"


def preview_line(line: str, columns: int) -> str | None:
    """The panel leaves short lines whole and cuts long lines with an ellipsis."""
    width = _cells(line)
    if width is None:
        return None
    if width <= columns:
        return line.rstrip(" ")
    cells = 0
    for index, char in enumerate(line):
        cells += _cells(char)
        if cells >= columns:
            return line[:index] + "…"
    return None


@dataclass(frozen=True)
class FoldPreview:
    columns: int
    preview_columns: int
    count: int
    rows: tuple[str, ...]

    def matches(self, box: Box, columns: int | None, slack: int, _height: int | None) -> bool:
        if (columns != self.columns or paste_lines(box.text) != self.count
                or not box.matches(f"[Pasted: {self.count} lines]", columns, slack)):
            return False
        lines = box.text.removesuffix("\n").split("\n")
        visible = lines if self.count <= 6 else lines[:3] + lines[-3:]
        return tuple(preview_line(line, self.preview_columns) for line in visible) == self.rows


@dataclass(frozen=True)
class ScrolledDraft:
    columns: int
    tail: tuple[str, ...]

    def matches(self, box: Box, columns: int | None, slack: int, height: int | None) -> bool:
        if (columns != self.columns or height != XAI_KEY_PANE_ROWS
                or not lf_layout(box.text) or paste_lines(box.text) >= PASTE_FOLD_LINES):
            return False
        # The overflow renderer gives two additional cells to the scrollbar and its space.
        payload = box.text.rstrip("\n")
        expected = Box(payload, textwrap_ascii=box.textwrap_ascii).wrapped_rows(self.columns - 2, slack)
        if expected is None:
            return False
        expected.extend([""] * (len(box.text) - len(payload)))
        return len(expected) > len(self.tail) and tuple(expected[-len(self.tail):]) == self.tail


@dataclass(frozen=True)
class SizedPaste:
    """A chip that names the paste's size, "[Pasted: N KB]", read as the payload's own projection.

    N is the payload's UTF-8 bytes in thousands, rounded down: measured on a payload whose bytes and characters lay
    seven thousand apart, the label named its bytes. Like the line chip it is a visual comparison only: the exact
    record confirms delivery.

    A size cannot say what a draft holds. Right after the door's own paste into the empty box it checked, the chip is
    that paste; a chip left from an earlier paste is not proved to be any payload, so qd submit and the door's second
    look never press Enter on it (``proves_contents``).
    """

    kilobytes: int
    proves_contents = False

    def matches(self, box: Box, _columns: int | None, _slack: int, _height: int | None) -> bool:
        text = box.text
        return (lf_layout(text) and paste_lines(text) >= PASTE_FOLD_LINES
                and len(text.encode()) // 1000 == self.kilobytes)


@dataclass(frozen=True, kw_only=True)
class KeyedDraft(Screen):
    draft_evidence: FoldPreview | ScrolledDraft


@dataclass(frozen=True, kw_only=True)
class SizedDraft(Screen):
    draft_evidence: SizedPaste


def scrolled_composer(body: list[tuple[str, list[Style]]], right: int, *, keyed: bool) -> bool:
    """The captured scrollbar occupies its own track two cells inside the right border."""
    if keyed:
        if len(body) != XAI_KEY_BODY_ROWS:
            return False
        thumb = "▁▂▆█"
    else:
        if right not in (109, 253) or len(body) != 15:
            return False
        thumb = "▀▂▃▄█🮂🮃"
    track = []
    for content, attributes in body:
        if len(content) < 2 or not content.endswith(" ") or _cells(content[:-2]) != right - 8:
            return False
        index = len(content) - 2  # two cells inside the right border
        char, style = content[index], attributes[index]
        track.append(char)
        if char == " ":
            if style != Style((225, 225, 225), (20, 20, 20), False):
                return False
        elif char not in thumb or style != Style((60, 60, 65), (20, 20, 20), False):
            return False
        for position, (char, style) in enumerate(zip(content, attributes)):
            if position != index and not char.isspace() and (
                    style.faint or style.foreground != (225, 225, 225)
                    or style.background != (20, 20, 20)):
                return False
    if keyed:
        # In the measured bottom viewport the thumb reaches the last row.
        return re.fullmatch(r" *[▁▂▆]?█+", "".join(track)) is not None
    return any(char != " " for char in track)


COMPOSER_TOP = re.compile(r"  ╭─+╮ *")  # the top of Grok's own composer frame, as read() finds it


def composer_rows(rows: list[str]) -> tuple[int, int] | None:
    """The rows of Grok's own composer frame, its top to its footer border, found as read() finds them: the last
    footer, and the nearest such top above it. None where no footer is drawn, or no such top stands above it."""
    footer_at = next((i for i in range(len(rows) - 1, -1, -1) if FOOTER.fullmatch(rows[i])), None)
    if footer_at is None:
        return None
    top = next((i for i in range(footer_at - 1, -1, -1) if COMPOSER_TOP.fullmatch(rows[i])), None)
    return None if top is None else (top, footer_at)


def xai_key_composer(rows: list[str]) -> tuple[int, str, str] | None:
    """Find the measured footer and the state named by the row below it."""
    last = next((i for i in range(len(rows) - 1, -1, -1) if rows[i].strip(" ")), -1)
    if last < 2 or rows[last - 1].strip(" "):
        return None
    footer_at = last - 2
    footer = XAI_KEY_FOOTER.fullmatch(rows[footer_at])
    if footer is None:
        return None
    if XAI_KEY_DRAFT_HINT.fullmatch(rows[last]):
        return footer_at, footer[1], "draft"
    banner = rows[last].rstrip(" ")
    if banner == XAI_KEY_IDLE_HINT:
        return footer_at, footer[1], "idle"
    if banner == XAI_KEY_WORKING_HINT:
        return footer_at, footer[1], "working"
    edge = len(rows[footer_at].rstrip(" "))
    if len(banner) != edge:
        return None
    label = banner.lstrip(" ")
    if (label == f"{XAI_KEY_BANNER}  │  {XAI_KEY_VERSION}"
            or label == XAI_KEY_BANNER and xai_version_box(rows[:footer_at], edge + 2)):
        return footer_at, footer[1], "idle"
    return None


def xai_version_box(rows: list[str], width: int) -> bool:
    """Wide startup puts the version in a separate centered 120-cell menu."""
    height, menu_width = 16, 120
    if width < menu_width:
        return False
    left = " " * ((width - menu_width + 1) // 2)
    rule = "─" * (menu_width - 2)
    for index in range(len(rows) - height + 1):
        if rows[index].rstrip(" ") != left + "╭" + rule + "╮":
            continue
        body = [row.rstrip(" ") for row in rows[index + 1:index + height - 1]]
        if (rows[index + height - 1].rstrip(" ") == left + "╰" + rule + "╯"
                and all(row.startswith(left + "│") and row.endswith("│")
                        and _cells(row) == len(left) + menu_width for row in body)
                and re.search(r"  " + re.escape(XAI_KEY_VERSION) + r" +│$", body[1])):
            return True
    return False


def panel_span(row: str, left: int, end: int) -> tuple[int, int] | None:
    """Return character indices for the panel's terminal cells, including both borders."""
    column, begin = 0, None
    for index, char in enumerate(row):
        if column >= end:
            break
        if column == left:
            begin = index
        width = _cells(char)
        if width is None:
            return None
        column += width
    else:
        index = len(row)
    if begin is not None and column == end:
        return begin, index
    return None


TRANSCRIPT_TEXT = tuple(Style(rgb, (20, 20, 20)) for rgb in
                        ((58, 149, 171), (200, 200, 200), (108, 108, 108)))
TRANSCRIPT_THUMB = Style((25, 25, 25), (25, 25, 25))


def xai_key_fold_preview(rows: list[str], style: list[Style], offsets: list[int],
                         top: int, right: int, count_text: str) -> FoldPreview | None:
    """The native panel has all lines up to six, then three on each side of the omission."""
    try:
        count = int(count_text)
    except ValueError:
        return None
    if count < PASTE_FOLD_LINES:
        return None
    start = top - min(count, 7) - 3
    if start < 1 or rows[start - 1].strip(" ") or rows[top - 1].strip(" "):
        return None
    # The native panel sits nine cells inside the composer on the left and ten on the right.
    left, end = 2 + 9, right + 1 - 10
    width = end - left
    border, label = FOLDED_CHIP_STYLES[0]  # the keyed panel was measured in truecolor
    link = Style((122, 162, 247), border.background)
    hint = Style((108, 108, 108), border.background)
    fill = Style(background=border.background)
    caption = [("╰─ ", border), ("paste again", link), (" or ", hint),
               ("double-click", link), (" to expand", hint)]
    rule = width - sum(len(text) for text, _ in caption) - 2
    if rule < 1:
        return None
    caption.append((" " + "─" * rule + "╯", border))
    bottom = "".join(text for text, _ in caption)
    bottom_style = [attribute for text, attribute in caption for _ in text]
    preview = []
    thumb_started = False
    for index in range(start, top - 1):
        row = rows[index]
        span = panel_span(row, left, end)
        if span is None:
            return None
        offset = offsets[index]
        begin, stop = span
        prefix, suffix = row[:begin], row[stop:]
        # The transcript can show through from column 5 on the left. Its dark
        # scrollbar is across the blank right gutter, in the pane's final cell.
        if not prefix.startswith(" " * 5) or any(
                char != " " and attribute not in TRANSCRIPT_TEXT
                for char, attribute in zip(prefix, style[offset:offset + begin])):
            return None
        if suffix.strip(" "):
            if suffix != " " * (right + 2 - end) + "█" or style[offset + len(row) - 1] != TRANSCRIPT_THUMB:
                return None
            thumb_started = True
        elif thumb_started:
            return None  # the visible thumb is contiguous through the panel's bottom
        panel = row[begin:stop]
        attributes = style[offset + begin:offset + stop]
        if index == start:
            if panel != "╭" + "─" * (width - 2) + "╮" or any(s != border for s in attributes):
                return None
            continue
        if index == top - 2:
            if panel != bottom or attributes != bottom_style:
                return None
            continue
        if panel[0] != "│" or panel[-1] != "│" or attributes[0] != border or attributes[-1] != border:
            return None
        text = panel[1:-1].rstrip(" ")
        omitted = count > 6 and index == start + 4
        if omitted and text != f"⋮ ({count - 6} more lines)":
            return None
        expected = border if omitted else label
        if (any(attribute != expected for attribute in attributes[1:len(text) + 1])
                or any(attribute not in (fill, expected) for attribute in attributes[len(text) + 1:-1])):
            return None
        if not omitted:
            preview.append(text)
    return FoldPreview(right - 7, width - 2, count, tuple(preview))


def read(text: str) -> Screen:
    decoded = characters(text)
    if decoded is None:
        return Screen(text, box=None, unknown="unmeasured Grok terminal styling or control sequence")
    plain, style = decoded
    if not plain.strip():
        return Screen(plain, box=None, starting=True)
    rows = plain.split("\n")
    offsets, offset = [], 0
    for row in rows:
        offsets.append(offset)
        offset += len(row) + 1
    footer_at = next((i for i in range(len(rows) - 1, -1, -1) if FOOTER.fullmatch(rows[i])), None)
    keyed = None
    if footer_at is None:
        keyed = xai_key_composer(rows)
        if keyed is None:
            return Screen(plain, box=None, unknown="no fullscreen composer drawn as Grok 1.0.77 draws it")
        footer_at, model, keyed_state = keyed
        shows = dict(model=model)
    else:
        footer = FOOTER.fullmatch(rows[footer_at])
        shows = dict(model=footer[1], effort=footer[2])
    if keyed is None and COMMANDS.seen_in(plain) and "Enter select  |  Esc close" in plain:
        return Screen(plain, box=None, interruption=COMMANDS, shows=shows)
    # An unrecognized rectangular modal is never an ordinary composer, even if
    # the program has left its footer visible underneath.
    if any("┌" in row or "└" in row for row in rows[:footer_at]):
        return Screen(plain, box=None, unknown="unmeasured Grok modal", shows=shows)
    top = next((i for i in range(footer_at - 1, -1, -1)
                if COMPOSER_TOP.fullmatch(rows[i])), None)
    if top is None or footer_at - top < 2:
        return Screen(plain, box=None, unknown="Grok composer boundary incomplete", shows=shows)
    right = rows[top].index("╮")
    if right < 10 or len(rows[footer_at].rstrip(" ")) != right + 1:
        return Screen(plain, box=None, unknown="unmeasured Grok composer width", shows=shows)
    body = []
    for index in range(top + 1, footer_at):
        row = rows[index]
        prefix = "  │ ❯ " if index == top + 1 else "  │   "
        if not row.startswith(prefix) or not row.endswith("│" + rows[top][right + 1:]):
            return Screen(plain, box=None, unknown="Grok composer row incomplete or overlaid", shows=shows)
        # Use the border suffix rather than character offsets: wide user text
        # occupies terminal cells, not necessarily one Python character each.
        end = len(row) - len(rows[top][right + 1:]) - 1
        if _cells(row[:end]) != right:
            return Screen(plain, box=None, unknown="Grok composer row width is unmeasured", shows=shows)
        content = row[len(prefix):end]
        begin = offsets[index] + len(prefix)
        body.append((content, style[begin:begin + len(content)]))
    if scrolled_composer(body, right, keyed=keyed is not None):
        height = len(rows) - plain.endswith("\n")
        if (keyed is not None and keyed_state == "draft"
                and height == XAI_KEY_PANE_ROWS and footer_at == height - 4
                and top > 0 and not rows[top - 1].strip(" ") and not training_altered(rows, top)):
            tail = tuple(content[:-2].rstrip(" ") for content, _ in body)
            box = "\n".join(content for content, _ in body)
            evidence = ScrolledDraft(right - 7, tail)
            return KeyedDraft(plain, box=box, working=False, shows=shows, draft_evidence=evidence)
        return Screen(plain, box=None, unknown=SCROLLED, shows=shows)
    picker = (keyed is None and len(body) == 1 and body[0][0].startswith("/model ")
              and MODEL_PICKER.seen_in(plain)
              and any(re.fullmatch(r"  ─{8,}.*", row) for row in rows[:top]))
    if picker:
        content, attributes = body[0]
        tail = content[len("/model "):].rstrip(" ")
        hint_styles = attributes[len("/model "):len("/model ") + len(MODEL_HINT)]
        hint = (tail == MODEL_HINT and len(hint_styles) == len(MODEL_HINT)
                and all(s.faint or s.foreground == (108, 108, 108) for s in hint_styles))
        # Only this measured hint is excluded from the actual draft. A literal
        # bright copy stays content, including when it spells the hint exactly.
        box = "/model " if hint else content
        return Screen(plain, box=box, interruption=MODEL_PICKER, shows=shows)
    fold_preview = sized = None
    for content, attributes in body:
        token = content.rstrip(" ")
        sized_label = PASTE_SIZE_LABEL.fullmatch(token) if len(body) == 1 and keyed is None else None
        if sized_label:
            # Only the truecolor palette was measured for this chip; the padding after it is the composer's own.
            bracket, label = FOLDED_CHIP_STYLES[0]
            if (attributes[0] == bracket and attributes[len(token) - 1] == bracket
                    and all(attribute == label for attribute in attributes[1:len(token) - 1])
                    and all(attribute == Style((225, 225, 225), (20, 20, 20))
                            for attribute in attributes[len(token):])):
                sized = SizedPaste(int(sized_label[1]))
                continue
        folded_label = PASTE_LABEL.fullmatch(token) if len(body) == 1 else None
        if folded_label:
            palettes = FOLDED_CHIP_STYLES if keyed is None else FOLDED_CHIP_STYLES[:1]
            styled_chip = any(attributes[0] == bracket and attributes[len(token) - 1] == bracket
                              and all(attribute == label for attribute in attributes[1:len(token) - 1])
                              for bracket, label in palettes)
            if keyed is not None:
                if keyed_state == "draft" and styled_chip:
                    fold_preview = xai_key_fold_preview(rows, style, offsets, top, right, folded_label[1])
                if fold_preview is None:
                    return Screen(plain, box=None, unknown="unmeasured folded Grok API-key draft", shows=shows)
            if styled_chip:
                # The native chip participates in the payload-derived Box
                # comparison. Delivery still requires the record receipt.
                continue
        for char, attribute in zip(content, attributes):
            if (not char.isspace() and attribute != INDEXED_DRAFT_STYLE
                    and (attribute.faint or attribute.foreground not in (None, (225, 225, 225), (122, 162, 247))
                         or attribute.background not in (None, (20, 20, 20)))):
                return Screen(plain, box=None, unknown="unmeasured Grok composer text styling", shows=shows)
    box = "\n".join(content for content, _ in body)
    if keyed is not None:
        draft = keyed_state == "draft"
        single = len(body) == 1 and bool(box.strip(" ")) == draft
        # A complete wrapped draft keeps its text rows and at most one
        # final blank for the established wrap and LF check.
        text_rows = body if body[-1][0].strip(" ") else body[:-1]
        multiline = (draft and len(body) <= XAI_KEY_BODY_ROWS and len(text_rows) >= 2
                     and all(content.strip(" ") for content, _ in text_rows))
        if ((single or multiline) and top > 0 and not rows[top - 1].strip(" ")
                and not training_altered(rows, top)):
            if keyed_state == "working":
                return Screen(plain, box=None, working=True, shows=shows)
            if fold_preview is not None:
                return KeyedDraft(plain, box=box, working=False, shows=shows, draft_evidence=fold_preview)
            return Screen(plain, box=box, working=False, shows=shows)
        return Screen(plain, box=None, unknown="unmeasured Grok API-key composer", shows=shows)
    if training_question(rows, top):
        # Named, never an unknown dialog. The hint row under the footer is read as on any other screen: M4
        # drew the working hint under the question while the launch's turn ran, then the idle hint. Nothing
        # under the footer at all is the fresh form M1 to M3 measured, with no turn yet. Any other hint row
        # leaves the question named but not pressable: no box is read.
        below = rows[footer_at + 1:]
        working = hint_working(below) if any(row.strip(" ") for row in below) else False
        if working is None:
            return Screen(plain, box=None, interruption=TRAINING_QUESTION, shows=shows,
                          unknown="unmeasured Grok composer hint under the training question")
        return Screen(plain, box=box, working=working, interruption=TRAINING_QUESTION, shows=shows)
    if training_altered(rows, top):
        return Screen(plain, box=box, interruption=TRAINING_ALTERED, shows=shows)
    below = rows[footer_at + 1:]
    if not any(row.strip(" ") for row in below) and len(body) == 1 and not box.strip():
        # The fresh form M1 to M3 measured after the press, before any turn: the empty one-row composer,
        # the footer, and nothing at all under it. Unknown to this reader; the Door reads it idle only in
        # a launch whose record shows the training question answered and cleared.
        return Screen(plain, box=None, unknown=FRESH, shows=shows, fresh=TRAINING_QUESTION.name)
    queued = queue_entries(plain)
    working = hint_working(below, native_queue=bool(queued) and len(body) == 1 and not box.strip(" "))
    if working is None:
        return Screen(plain, box=None, unknown=UNKNOWN_HINT, shows=shows)
    if sized is not None:
        # Measured only as an idle draft under its draft hint; while working, its queue preview is unmeasured.
        draft_hint = ("Enter:send", "Alt+Enter:newline", "Shift+Tab:mode", "Ctrl+x:shortcuts")
        shown = [row.strip(" ") for row in below if row.strip(" ")]
        if working is not False or queued or tuple(part.strip(" ") for part in shown[0].split("│")) != draft_hint:
            return Screen(plain, box=None, unknown=SIZED_WORKING, shows=shows)
        return SizedDraft(plain, box=box, working=False, shows=shows, draft_evidence=sized)
    return Screen(plain, box=box, working=working, shows=shows, queued=len(queued or ()))


PROMPT = "  │ ❯ "


def empty_cell(screen: Screen) -> tuple[int, int] | None:
    """The prompt's first cell in an ordinary composer whose one row is only padding.

    Grok 1.0.77 draws typed spaces exactly as its padding, so the screen alone cannot tell them apart. Measured
    on 13 November at 80 x 24 and 112 x 35: the visible terminal cursor sits at the prompt's first cell, column 6
    of the prompt row, in the empty composer, and two typed spaces move it to column 8. The Door reads the box
    empty only where the cursor, read with the frame, sits on this cell; anywhere else, or unread, the padding
    stays text in the box.

    The fresh one-row composer, before any turn (``screen.fresh``), draws the same prompt row, so its first cell
    is named too: in a person's own session the Door reads that form idle only with the cursor there.
    """
    fresh = (screen.fresh is not None and screen.box is None and screen.unknown == FRESH
             and screen.interruption is None)
    if not fresh and (screen.box is None or screen.box == "" or screen.box.strip(" ") or "\n" in screen.box
                      or screen.unknown is not None or screen.interruption is not None or screen.fresh is not None):
        return None
    rows = [index for index, row in enumerate(screen.text.split("\n")) if row.startswith(PROMPT)]
    return (len(PROMPT), rows[0]) if len(rows) == 1 else None


def question_cleared(text: str) -> bool:
    """After the click: none of the question's words remain, and the empty one-row composer is drawn.

    Measured after the press in M2 and M3: the composer and its footer, with no hint row under it yet. This
    confirms only that the question went; it is no reading of readiness, which still needs a measured hint.
    """
    decoded = characters(text)
    if decoded is None:
        return False
    plain = decoded[0]
    if any(word in plain for word in (TRAINING_TITLE, "[Opt out]", "[Opt in]")):
        return False
    rows = plain.split("\n")
    footer_at = next((i for i in range(len(rows) - 1, -1, -1) if FOOTER.fullmatch(rows[i])), None)
    if footer_at is None or footer_at < 2 or not re.fullmatch(r"  ╭─+╮ *", rows[footer_at - 2]):
        return False
    prompt = rows[footer_at - 1].rstrip(" ")
    return (prompt.startswith("  │ ❯ ") and prompt.endswith("│")
            and not prompt[len("  │ ❯ "):-1].strip())


WEEKLY = 'weekly limit reached'
_WEEKLY_ROWS = (
    '  ┃',
    '  ┃  You hit your weekly limit.',
    '  ┃',
    '  ┃',
    '  ┃  1 (○) Upgrade tier      Upgrade to a higher tier for more usage',
    '  ┃  2 (○) Buy more credits  Purchase credits to keep using Grok Build',
    '  ┃  3 (○) Try Again         Resubmit the last prompt once you have usage again',
    '  ┃',
    '  ┃  ↑/↓ navigate · y copy'.ljust(301) + 'Enter:submit',
    '  ┃',
    '',
    '  Tab:next answer  │  Esc:scrollback  │  Shift+x:dismiss',
    '',
)


def weekly_dialog(screen: Screen, pane, read_launch):
    """Match the decoded frame before reading the launch that must also prove the pool."""
    if (getattr(pane, 'width', None) != 319 or getattr(pane, 'dead', None) is not False
            or getattr(pane, 'in_mode', None) is not False):
        return None
    plain = screen.text
    rows = plain.removesuffix('\n').split('\n')
    if (len(rows) != getattr(pane, 'height', None) or not lf_layout(plain)
            or any(len(row) > pane.width for row in rows[-len(_WEEKLY_ROWS):])
            or tuple(row.rstrip(' ') for row in rows[-len(_WEEKLY_ROWS):]) != _WEEKLY_ROWS):
        return None
    launch = read_launch()
    if (getattr(launch, 'version', None) != '1.0.77' or getattr(launch, 'harness', None) != 'grok'
            or pane.id != launch.pane or pane.pid != launch.pid):
        return None
    # A visible queue still holds. No composer, no safe answer and no typing permission.
    queued = any(row.lstrip().startswith('▾ Queued') for row in rows[:-len(_WEEKLY_ROWS)])
    return Screen(plain, box=None, quota=WEEKLY, queued=int(queued)), launch
