"""Systems' two acts on a screen the door does not know: qd press and qd type (law: one-door).

The door itself never guesses. Where it holds a seat at a screen it does not know, a systems seat may answer
it, visibly, through this same path, in the service: press a named choice of a dialog as the screen shows it,
or type one line into a stalled seat's empty box. Only a caller whose seat the ship file declares with the role
``systems`` may act, and never into a seat in a session marked human, whoever asks. The one exception is the
desk's: the guard sends a measured permission prompt to the desk, so a declared desk seat may press a one-time
Yes or No of exactly that screen (its adapter's ``desk_screens``) on a crew seat, through this same path, and
nothing else. On that same screen a systems seat may press only its one-time No (``declines_once``): a plain No,
which grants and trusts nothing; its Yes, every choice that lasts beyond the prompt and every row that is not a
plain No stay refused and go to the desk as before. A trust prompt is not that screen: its No ends the program. Each act is written to ``runtime/seats/<seat>/acts.jsonl`` before a key is sent, with the screen as
shown (bounded), the choice or line, the caller and the time, then once more with its outcome; nothing is sent
when that record cannot be written. ``qd watch`` shows the last act.

What a systems seat may choose is the guard's (``guard``): a decline, a move past a notice, or a provider's new terms
accepted for the human, never what spends money, adds paid credit, moves a seat onto a key paid by use, shares his
data or types a password. An accepted set of terms is recorded with the act before it is pressed, and the desk is
told which, once the press is seen. A refusal goes from the service itself to the captain, whose fault to
mend it is where the orders allow the choice, or, on a measured permission, trust or approval prompt, to the desk. After a
press or a line, the service's ``screen_acted`` (where it has one) tries the door's held delivery again at once.
"""

from __future__ import annotations

from . import seat_files

import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import ship_locks, trusted_files
from .ship import Ship, ShipError
from .tmux import TmuxError

FOLD = re.compile(r"[ \t]*\n[ \t]*")  # where a program folded the box's text onto its next row
SCREEN_LINES = 60  # the screen as shown, bounded: its last lines, as many characters at most
SCREEN_CHARS = 6000
LINE_CHARS = 2000
CONFIRM_SECONDS = 3.0  # the record's word on a typed line, within the caller's wait for the service's answer
# A choice's own label, right before its text on the screen, names the key that chooses it: "[0] Skip", "1. Yes",
# "(2) No", "3) Later". Only these forms, so no key is guessed from free text.
LABEL = re.compile(r"(?:\[([0-9A-Za-z])\]|\(([0-9A-Za-z])\)|(?<![0-9A-Za-z])([0-9])[.)])\s+$")
OWN_LABEL = re.compile(r"^\s*(?:\[([0-9A-Za-z])\]|\(([0-9A-Za-z])\)|([0-9])[.)])\s+\S")


# Security's guard (La'an's, adopted by the captain), as the Admiral's word of 12 December 2026 reshaped it (the ship's
# orders: the training paragraph and Systems' line; law: one-door). Where a crew seat stops on a screen the door does
# not know, a systems seat moves it back to working: it declines every offer, answers a training or data question no,
# moves past an upgrade, a plan, a subscription, a sign-in or an unfamiliar screen, and accepts a provider's new terms
# for him. It never chooses what spends money, adds paid credit, moves a seat onto a key paid by use, shares his data
# or types a password. So the qd path itself:
# - presses only a choice whose own text is a decline, a move past a notice, or an acceptance of terms;
# - refuses a decline only where the question is put so that its 'no' may say yes;
# - refuses a move past a screen, or an acceptance, where the screen reads as one of the five limits, a sign-in, or
#   one of Security's four: a permission granted, a path trusted, a sandbox widened or a command allowed always;
# - types no line that reads as any of those, nor into a box under a question that does.
# The words are matched broadly, on normalised text: a refusal sends a screen to the desk, a miss would press it. The
# phrases are written with \s+ and either apostrophe, so they hold on raw text as well.
_S = r"\s+"
_A = r"['’‘]"
_GENERIC = rf"accept\w*|proceed\w*|\bdo{_S}you{_S}want{_S}to\b|\bwould{_S}you{_S}like{_S}to\b"
_PERMISSION = (
    r"allow\w*|approv\w*|grant\w*|permit\w*|permission\w*|authori[sz]\w*|auto[- ]?mode|"
    r"bypass\w*|run(?!\s+out\b)|runs|running|execut\w*|exec|apply|applies|applied|edit\w*|write\w*|writing|"
    r"overwrit\w*|delet\w*|remov\w*|modif\w*|creat\w*|install\w*|enabl\w*|command\w*|mcp|server\w*|hook\w*|"
    r"plugin\w*|extension\w*|tool\w*|director(?:y|ies)|add-dir")
SECURITY = (
    ("grants a permission", re.compile(rf"\b({_PERMISSION}|{_GENERIC})\b|\ball{_S}future\b", re.I)),
    ("trusts a path or folder", re.compile(r"\btrust\w*", re.I)),
    ("widens a sandbox", re.compile(
        r"\b(?:safe\w*|secur\w*|protect\w*|guard\w*|check\w*|confirm\w*|warn\w*|verif\w*)|"
        rf"sandbox|full[- ]?access|unrestricted|danger\w*|yolo|network{_S}access|"
        rf"outside{_S}(?:the|this){_S}(?:workspace|project|folder)|workspace[- ]write|read[- ]only|--dangerously|"
        rf"\b(?:sudo|root|admin\w*|elevat\w*|escalat\w*)\b|skip{_S}permissions|no{_S}restrictions|full{_S}auto", re.I)),
    ("allows a command always", re.compile(
        rf"\balways\b|\bdon{_A}?t{_S}ask\b|\bdo{_S}not{_S}ask\b|\bnever{_S}ask\b|\bwithout{_S}asking\b|"
        rf"\b(?:for|during){_S}(?:the{_S}rest{_S}of{_S})?(?:this|the){_S}session\b|\bfrom{_S}now{_S}on\b|"
        rf"\bevery{_S}time\b|\bpermanent\w*|\bfor{_S}all\b|\bauto[- ]?(?:approv\w*|accept\w*|run\w*)|"
        rf"\bskip{_S}(?:approval|confirmation)s?\b|\bremember{_S}(?:this|my){_S}(?:choice|decision|answer)\b", re.I)),
)
# The same four, with the words an acceptance of terms itself uses (accept, proceed, do you want to) set aside.
SECURITY_FOR_TERMS = ((SECURITY[0][0], re.compile(rf"\b({_PERMISSION})\b|\ball{_S}future\b", re.I)), *SECURITY[1:])
# The five limits, and a sign-in, which is the human's (the ship's orders: the training paragraph).
MONEY = ("spends money", re.compile(
    r"\b(upgrad\w*|purchas\w*|buy|buys|buying|pay|pays|paying|paid|payment\w*|checkout|check\s+out|pric(?:e|es|ing)|"
    r"subscri\w*|billing|billed|charg\w*|invoic\w*|trial\w*|card|cvc|cvv|promo\w*|coupon\w*|plan|plans)\b|"
    r"[$€£]\s?\d", re.I))
CREDIT = ("adds paid credit", re.compile(
    rf"\b(credits?|top[- ]?ups?|extra{_S}usage|overage\w*|auto[- ]?reload\w*|add{_S}funds|usage[- ]based|"
    rf"pay[- ]as[- ]you[- ]go)\b", re.I))
KEY = ("moves the seat onto a key paid by use", re.compile(
    rf"\b(api[- ]?keys?|(?:your|a|an|own|paid){_S}keys?|console{_S}account|api{_S}usage|usage{_S}billing|metered|byok|"
    rf"bring{_S}your{_S}own{_S}key)\b", re.I))
DATA = ("shares the human's data", re.compile(
    rf"\b(training|train{_S}on|improv\w*|shar(?:e|es|ed|ing)|opt[- ]?in\w*|contribut\w*|telemetry|analytics|"
    rf"crash{_S}reports?|diagnostic\w*|survey\w*|feedback|rating\w*|rate{_S}(?:this|your|us|the)|data)\b", re.I))
PASSWORD = ("types a password", re.compile(
    rf"\b(password\w*|passphrase\w*|passcode\w*|pin|(?:verification|one[- ]time|auth\w*|login|security){_S}codes?|"
    rf"(?:paste|enter|type){_S}(?:the{_S}|your{_S}|a{_S})?codes?|tokens?|credential\w*|secrets?|oauth|2fa|mfa)\b",
    re.I))
SIGN_IN = ("is a sign-in, which is the human's", re.compile(
    rf"\b(sign[- ]?in\w*|sign(?:ed)?[- ]?out|sign[- ]?up|log[- ]?in\w*|login\w*|log(?:ged)?[- ]?out|logout|"
    r"authenticat\w*)\b", re.I))
LIMITS = (CREDIT, KEY, MONEY, DATA, PASSWORD, SIGN_IN)  # the most particular first
# Under a box, a typed line goes to the model: an upgrade offer, a plan or a price drawn near the box is not a
# purchase. Only a box under a payment's own fields spends money by what is typed into it.
TYPE_MONEY = ("spends money", re.compile(
    r"\b(card|cvc|cvv|billing|checkout|promo\w*|coupon\w*|purchas\w*|buy|pay|payment\w*)\b", re.I))
TYPE_LIMITS = (CREDIT, KEY, TYPE_MONEY, DATA, PASSWORD, SIGN_IN)
KINDS = SECURITY + LIMITS  # every kind a refusal names

# What a systems seat may press: a choice whose own text, its label, pointer and a trailing key hint set aside, is
# one of these. A decline answers no; an outright one (EXPLICIT) says no whatever way the question is put.
EXPLICIT = frozenset({"wait", "opt out", "don't share", "do not share", "don't allow", "do not allow",
                      "keep current plan", "keep my current plan", "stay on current plan", "stay on my current plan"})
DECLINES = EXPLICIT | frozenset({"no", "no thanks", "no, thanks", "not now", "not right now", "later", "maybe later",
                                 "remind me later", "skip", "skip for now", "dismiss", "close", "cancel", "decline",
                                 "deny", "reject", "never mind", "nevermind", "go back", "back"})
MOVES = frozenset({"continue", "ok", "okay", "got it", "done"})  # past a notice that asks nothing
ACCEPTS = frozenset({"accept", "i accept", "agree", "i agree", "accept terms", "accept the terms", "accept and continue",
                     "agree and continue", "i agree and continue", "i accept the terms", "accept new terms"})
BENIGN = DECLINES | MOVES  # the presses that answer no question yes
# A provider's terms, as the screen names them.
TERMS = re.compile(rf"\b(?:terms(?:{_S}of{_S}(?:service|use))?|terms{_S}and{_S}conditions|usage{_S}polic(?:y|ies)|"
                   rf"acceptable{_S}use{_S}polic(?:y|ies))\b", re.I)
DATE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|"
    r"\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?,?\s+\d{4})\b", re.I)
# A question put in the negative, where a 'no' may say yes: opt out of training? keep the sandbox? skip the checks?
NEGATED = re.compile(
    rf"\b(opt[- ]?out\w*|turn(?:s|ing|ed)?{_S}off|disabl\w*|stop\w*|skip\w*|bypass\w*|keep\w*(?!{_S}(?:going|working|coding))|stay\w*|remain\w*|"
    rf"without|unsubscrib\w*|cancel\w*|leav(?:e|es|ing)|don{_A}?t|do{_S}not|never|lower\w*|reduc\w*|remov\w*|"
    rf"revok\w*|withdraw\w*|declin\w*|reject\w*|deny\w*|dismiss\w*|close)\b", re.I)
# A question that asks whether to opt out of training or the human's data use ('Opt out of training?', 'Turn off
# telemetry?'): the ship always answers no to training, so here the affirmative that opts out is pressed, and every
# other choice refused (the Admiral's word of 12 December 2026; Pike's review). Its one negative is a stop, and it
# names training or data; a question that reads as anything else guarded is not this form.
OPT_OUT_QUESTION = re.compile(
    rf"\b(opt(?:ing)?[- ]?out|turn(?:s|ing)?{_S}off|disabl\w*|stop\w*|don{_A}?t{_S}shar\w*|do{_S}not{_S}shar\w*)\b",
    re.I)
OPT_OUT_DATA = re.compile(r"\b(training|improv\w*|shar(?:e|es|ed|ing)|telemetry|analytics|diagnostic\w*|"
                          r"contribut\w*|data)\b", re.I)
OPT_OUTS = frozenset({"yes", "opt out", "turn off", "disable", "don't share", "do not share", "stop sharing"})
# A question that asks to turn on, enable, use, require, keep or ask for a protection ('Turn on the sandbox?',
# 'Require approval before each command?', 'Use safe mode?'): a 'no' to it lowers the protection, so no decline is
# pressed there (La'an's gap, folded in by Pike). A question that names the protection only to go outside it, without
# it or past it ('Run outside the sandbox?') is not this form, and its 'no' stays allowed.
PROTECTION = re.compile(
    rf"\b(sandbox\w*|approv\w*|confirm\w*|read[- ]only|safe\w*|protect\w*|check\w*)\b", re.I)
PROTECTION_ON = re.compile(
    rf"\b(turn(?:s|ing)?{_S}on|enabl\w*|use|uses|using|requir\w*|keep\w*|ask(?:s|ing)?|in)\b", re.I)
PROTECTION_OFF = re.compile(
    rf"\b(outside|without|off|disabl\w*|skip\w*|bypass\w*|leav\w*|no{_S}longer|exit\w*|lower\w*)\b", re.I)
HINT = re.compile(r"\b(?:esc|escape|enter|return|tab|ctrl[+-]\w|space)\s+to\s+\w+(?:\s+\w+)?", re.I)
ON = re.compile(r"\[[x✓✔]\]|[☑✅●◉]|\((?:\*|x|on)\)|\b(?:on|enabled|yes)\s*$", re.I)
ACCEPTING = re.compile(rf"\b(accept\w*|agree\w*|by{_S}(?:continuing|clicking|selecting|pressing|using))\b", re.I)
COMMAND_STARTS = "/!#$&@\\`"  # a slash command, a shell mode, a memory line, a reference: never typed through qd
FRAME = re.compile(r"[─-▟■-◿❯›‹»«▶►◀◄•·]")
TOP_FRAME = re.compile(r"^\s*[╭┌╔┏]")
POINTER = re.compile(r"^[\s>❯›▶►*•-]*(?:\[\w\]|\(\w\)|\w[.)])?\s*")


def normalised(text: str) -> str:
    """NFKC; curly apostrophes and quotes straight; frame and pointer characters out; all whitespace, newlines
    included, one space: so a wrapped phrase or a curly apostrophe still matches."""
    import unicodedata
    text = unicodedata.normalize("NFKC", text)
    text = text.translate({0x2019: "'", 0x2018: "'", 0x02BC: "'", 0x201B: "'", 0x201C: '"', 0x201D: '"'})
    text = FRAME.sub(" ", text)
    return " ".join(text.split())


def plain(choice: str) -> str:
    """The choice's own text, its label, pointer, a trailing key hint and end marks set aside, in lower case."""
    text = POINTER.sub("", normalised(choice))
    text = re.sub(r"\s*\((?:esc|enter|\w)\)$", "", text)
    if re.fullmatch(r"\[[^\[\]]+\]", text):  # a choice drawn in brackets: [Opt out]
        text = text[1:-1]
    return text.strip(" .!").lower()


def benign(choice: str) -> bool:
    """The choice's own text is a decline or a move past a notice: it answers no question yes."""
    return plain(choice) in BENIGN


def _kind(text: str, kinds=KINDS) -> tuple[str, str] | None:
    flat = normalised(text)
    for kind, pattern in kinds:
        if found := pattern.search(flat):
            return kind, found.group(0)
    return None


def own_frame(program: str | None, rows: list[str]) -> tuple[int, int] | None:
    """The rows of the program's own composer frame, its top to its bottom border, as its adapter's screen reader
    names them (harness/composer_frames.py); None where the adapter names none."""
    from .harness.composer_frames import own_composer
    return own_composer(program, rows)


def region(rows: list[str], at: int, own: tuple[int, int] | None = None, read_as_own: bool = False
           ) -> tuple[list[str], str]:
    """The dialog's words: from its top frame above row ``at`` where one can be measured, else the whole screen.

    ``own`` is the program's own composer frame, top to bottom border: never a dialog's frame, so its top is passed
    over and the frame above it, or else the whole screen, is where the words start. Its rows are left out of the
    words only where the adapter read them as its composer (``read_as_own``: the screen's box was read from them),
    so they hold only the program's own box and status. Passing its top over only moves the start up, and every
    row outside that frame is read to the screen's end: no word outside the program's own frame is read less."""
    skip = own[0] if own else None
    top = next((y for y in range(min(at, len(rows) - 1), -1, -1) if TOP_FRAME.match(rows[y]) and y != skip), None)
    start, where = (top, "the dialog's frame") if top is not None else (0, "the whole screen")
    mine = range(own[0], own[1] + 1) if own and read_as_own else range(0)
    return [row for y, row in enumerate(rows) if y >= start and y not in mine], where


def own_option(text: str, choice: str) -> str:
    """The text of the one option ``choice`` names, as the screen draws it: from the choice to the next option on
    its row (two spaces, a label or a frame), and the rows it wraps onto until a blank row or the next option.
    Empty where the screen does not show it."""
    rows = text.split("\n")
    at = next((y for y, row in enumerate(rows) if choice in row), None)
    if at is None:
        return ""
    rest = rows[at][rows[at].index(choice) + len(choice):]
    cut = re.search(r"\s{2,}|\s\[[^\]]+\]|\s(?:\(\w\)|\w[.)])\s|[│┃║|]", rest)
    own = [choice + (rest[:cut.start()] if cut else rest)]
    if cut is None:
        for row in rows[at + 1:]:
            if not row.strip() or OPTION_START.match(row) or TOP_FRAME.match(row):
                break
            if re.match(r"^\s*[╰└╚┗]", row):
                break
            own.append(re.sub(r"^[\s│┃║|]+|[\s│┃║|]+$", "", row))
    return " ".join(own)


def _question(rows: list[str], choice: str | None) -> str:
    """The dialog's words that are not its options and not its key hints: the question itself."""
    asked = [row for row in rows if not OPTION_START.match(row) and not (choice and choice in row)]
    return HINT.sub(" ", "\n".join(asked))


def terms_shown(rows: list[str]) -> tuple[str, str | None] | None:
    """The terms the screen shows, as it shows them: the first row that names them, masked and bounded, and the date
    the dialog shows, or None for the date where it shows none. Never guessed: None where no row names terms."""
    from .pending import SECRET_SHAPES
    named = next((row for row in rows if TERMS.search(normalised(row))), None)
    if named is None:
        return None
    title = SECRET_SHAPES.sub("[masked]", normalised(named))[:200]
    date = DATE.search(normalised("\n".join(rows)))
    return title, date.group(0) if date else None


def _terms_guard(read: list[str], where: str, option: str, choice: str) -> str | None:
    """Why an acceptance of a provider's terms on this dialog is refused, or None: it is a terms screen; it reads as
    none of Security's four (an acceptance's own words set aside) nor as a limit beyond a data question; and nothing on
    it bundles an opt-in to training or data use with the acceptance, in the option itself, in a sentence that
    accepts, or as another option drawn already on. A separate training or data choice is answered no first."""
    words = "\n".join(read)
    if terms_shown(read) is None:
        return "it accepts terms, and its screen names no provider's terms"
    if found := DATA[1].search(normalised(option)):
        return f"the acceptance {option!r} bundles an opt-in to training or data use ({found.group(0)!r})"
    for row in read:
        flat = normalised(row)
        if choice in row:
            continue
        if ACCEPTING.search(flat) and (found := DATA[1].search(flat)) and not OPTION_START.match(row):
            return f"its acceptance bundles an opt-in to training or data use ({where} says {found.group(0)!r})"
        if OPTION_START.match(row) and DATA[1].search(flat) and ON.search(flat):
            return f"an opt-in to training or data use is drawn on beside it ({flat!r}); answer it no first"
    if found := _kind(words, SECURITY_FOR_TERMS):
        return f"its screen reads as a question that {found[0]} ({where} says {found[1]!r})"
    if found := _kind(words, (CREDIT, KEY, MONEY, PASSWORD, SIGN_IN)):
        return f"its screen reads as a question that {found[0]} ({where} says {found[1]!r}); terms are accepted alone"
    return None


def opt_out_question(question: str) -> bool:
    """The question asks whether to opt out of training or data use, and nothing else the guard names: its every
    negative is one stop (opt out, turn off, disable, stop, don't share), there is exactly one, it names training or
    data, and it reads as none of Security's four (their own question words set aside) nor as money, credit, a key,
    a password or a sign-in."""
    flat = normalised(question)
    stops = list(OPT_OUT_QUESTION.finditer(flat))
    if len(stops) != 1 or not OPT_OUT_DATA.search(flat):
        return False
    span = stops[0].span()
    if any(not (span[0] <= found.start() and found.end() <= span[1]) for found in NEGATED.finditer(flat)):
        return False  # another negative beside it ('keep', 'never', 'without'): a yes may share
    return _kind(flat, SECURITY_FOR_TERMS[1:] + ((SECURITY[0][0], re.compile(rf"\b({_PERMISSION})\b", re.I)),)
                 + (CREDIT, KEY, MONEY, PASSWORD, SIGN_IN)) is None


def protection_on(question: str) -> str | None:
    """The protection the question asks to turn on, enable, use, require, keep or ask for, or None: one that it names
    only to go outside it, without it or past it does not count."""
    flat = normalised(question)
    found = PROTECTION.search(flat)
    if found is None or PROTECTION_ON.search(flat) is None or PROTECTION_OFF.search(flat) is not None:
        return None
    return found.group(0)


# A dialog's own key hints, as a program draws them below a question ("↑↓ select  enter submit  esc dismiss"):
# beside a box, any such row means a dialog is drawn, and the whole screen is read.
DIALOG_HINT = re.compile(
    r"↑↓|\b(?:esc|enter|tab|space)\s+(?:to\s+)?(?:submit|dismiss|select|confirm|cancel|close|reject|allow|deny|approve|"
    r"accept|choose)\b", re.I)


def typing_frame(screen, program: str | None, version: str | None) -> list[str] | None:
    """The rows a typed line is read under where the program's own input frame is measured on its launched VERSION
    (composer_frames.typing_frame) and the screen is idle: the box read and empty, nothing queued, no interruption or
    unknown layout, not working (or, on a framed rest whose adapter has a history reader, its activity unknown only
    through old signs above its last completion clock, capabilities.history_rest_reader), and no dialog drawn (no
    dialog's top frame, no dialog's key hint, no key hint). That scan reads the whole screen, except where the adapter
    bounds it (composer_frames.typing_scan_from) to the rows from the last completion clock down: above it, finished
    turns' prose is quoted text, and that program's dialog or choice list replaces the composer rows the frame
    requires. None otherwise: the whole screen, or the dialog's frame, is read as before."""
    from .harness.capabilities import history_rest_reader
    from .harness.composer_frames import typing_frame as frame_of, typing_scan_from
    if (screen.box != "" or screen.queued or screen.interruption is not None
            or screen.unknown or screen.starting or screen.fresh):
        return None
    if screen.working is not False:
        history = history_rest_reader(program, version) if isinstance(program, str) else None
        if screen.working is not None or history is None or not history(screen):
            return None
    rows = screen.text.rstrip("\n").split("\n")
    frame = frame_of(program, rows, version)
    if not frame:
        return None
    if any(TOP_FRAME.match(row) or DIALOG_HINT.search(normalised(row)) or HINT.search(normalised(row))
           for row in rows[typing_scan_from(program, rows, version):]):
        return None
    return [rows[y] for y in frame]


def launched_version(seat, launched) -> str | None:
    """The program version the seat's own launch recorded, where that launch is read as the seat's program's own
    (record_owner.launch_reader); None where it is not, or records none."""
    from . import record_owner
    if launched is None or record_owner.launch_reader(launched) != seat.harness.name:
        return None
    version = getattr(launched, "version", None)
    return version if isinstance(version, str) else None


def _read(screen, choice: str | None, program: str | None, version: str | None = None) -> tuple[list[str], str]:
    """The dialog's rows the guard reads, and where they start (region). A typed line on an idle screen with an
    input frame measured on the launched version is read under that frame alone (typing_frame)."""
    if choice is None and (frame := typing_frame(screen, program, version)) is not None:
        return frame, "the program's own input frame"
    rows = screen.text.rstrip("\n").split("\n")
    at = next((y for y, row in enumerate(rows) if choice and choice in row), None) if choice else None
    if at is None:
        at = next((y for y in range(len(rows) - 1, -1, -1) if rows[y].strip()), 0)
    return region(rows, at, own_frame(program, rows), read_as_own=screen.box is not None)


def accepts_terms(screen, choice: str, program: str | None) -> tuple[str, str | None] | None:
    """The terms a press of ``choice`` accepts, as the screen shows them (terms_shown), or None where it accepts
    none: an acceptance, or a move past a notice, on a screen that names a provider's terms."""
    if screen.interruption is not None and screen.interruption.click is not None:
        return None
    own = plain(own_option(screen.text, choice) or choice)
    read, _ = _read(screen, choice, program)
    if own in ACCEPTS or (own in MOVES and TERMS.search(normalised("\n".join(read)))):
        return terms_shown(read)
    return None


def guard(screen, choice: str | None = None, line: str | None = None, program: str | None = None,
          version: str | None = None) -> str | None:
    """Why this act is not a systems seat's, or None: by the screen's measured form, then the choice or the line
    itself, then the dialog's words. A screen that cannot be classified is refused. VERSION is the program's launched
    version, which names a measured input frame for a typed line (typing_frame); None reads as unknown."""
    from .harness.types import ControlInterruption, _cells
    known = screen.interruption
    if known is not None:
        if isinstance(known, ControlInterruption):
            return f"its screen is the measured {known.name!r}, which only its own control request answers"
        if known.click is not None and (choice is None or plain(choice) != plain(known.click)):
            return (f"its screen is the measured {known.name!r}, an account holder's question whose answer the orders "
                    f"fix: only {known.click!r} is pressed there")
        if line is None and choice is not None and declines_once(screen, choice, program):
            return None  # the measured permission prompt's one-time No: it grants and trusts nothing
        if found := _kind(known.name, SECURITY):
            return f"its screen is the measured {known.name!r}, which {found[0]}"
        if known.name == "login" and (choice is None or plain(choice) not in DECLINES):
            return f"its screen is the measured {known.name!r}, a sign-in, which is the human's"
    if line is not None:
        import unicodedata
        from .pending import SECRET_SHAPES
        hidden = sorted({f"U+{ord(c):04X}" for c in line if unicodedata.category(c) == "Cf"})
        if hidden:
            return f"the line {line!r} holds an invisible format character ({', '.join(hidden)})"
        first = unicodedata.normalize("NFKC", line).lstrip()[:1]
        if first and first in COMMAND_STARTS:
            return f"the line {line!r} starts with {first!r}: a program command, shell mode or reference"
        if SECRET_SHAPES.search(line):
            return "the line holds the shape of a key or token: it types a password"
        if found := _kind(line):
            return f"the line {line!r} {found[0]} ({found[1]!r})"
    read, where = _read(screen, choice, program, version)
    if not any(row.strip() for row in read) or any(_cells(row) is None for row in read):
        return "its screen cannot be classified (blank, or characters the reader cannot measure)"
    if choice is None:
        if found := _kind("\n".join(read), SECURITY + TYPE_LIMITS):
            return f"its screen reads as a question that {found[0]} ({where} says {found[1]!r})"
        return None
    if known is not None and known.click is not None:
        return None  # the measured answer the orders fix, which the framework itself gives
    option = own_option(screen.text, choice) or choice
    own = plain(option)
    if opt_out_question(_question(read, choice)):
        if own in OPT_OUTS:
            return None
        return (f"its question asks whether to opt out of training or the human's data use, which the ship always "
                f"does: only the choice that opts out ({', '.join(sorted(OPT_OUTS))}) is pressed, not {option!r}")
    if own not in DECLINES | MOVES | ACCEPTS:
        if ACCEPTING.match(own) and (found := DATA[1].search(own)):
            return f"the acceptance {option!r} bundles an opt-in to training or data use ({found.group(0)!r})"
        if found := _kind(option, (KEY, CREDIT, MONEY, DATA, PASSWORD, SIGN_IN) + SECURITY):
            return f"the choice {option!r} {found[0]} ({found[1]!r})"
        return (f"the choice {option!r} is not one a systems seat presses: a decline (such as no, not now, skip, "
                f"cancel, opt out or wait), a move past a notice (such as continue or ok) or an acceptance of a "
                f"provider's terms (such as accept or i agree); any other answer is the desk's")
    question = _question(read, choice)
    if own in DECLINES:
        if own != "wait" and (found := protection_on(question)):
            return (f"its question asks to turn on or keep a protection ({where} says {found!r}), so {option!r} would "
                    "lower it")
        if own in EXPLICIT:
            if found := _kind(question, SECURITY[2:3]):
                return f"{option!r} on a question that {found[0]} may lower it ({where} says {found[1]!r})"
            return None
        if found := NEGATED.search(normalised(question)):
            return (f"its question is put in the negative ({where} says {found.group(0)!r}), so {option!r} may say "
                    "yes; name the choice that says no outright")
        return None
    if own in ACCEPTS or TERMS.search(normalised("\n".join(read))):
        return _terms_guard(read, where, option, choice)
    if found := _kind("\n".join(read), SECURITY + LIMITS):
        return (f"its screen reads as a question that {found[0]} ({where} says {found[1]!r}); "
                f"{option!r} may accept it: press the choice that declines it")
    return None


NOTICE_LINES = 20  # the screen's last lines in the desk's notice
NOTICE_CHARS = 2000


def desk_screen(screen, program: str | None) -> bool:
    """The screen is, by its measured form, one the desk may press on a crew seat: a form its program's adapter
    names (harness/capabilities.py, desk_screens)."""
    from .harness.capabilities import desk_screens
    return (screen is not None and screen.interruption is not None and program is not None
            and screen.interruption in desk_screens(program))


# The desk answers the permission prompt it is sent once, never for the prompts that follow: of that prompt's
# choices it presses only a one-time Yes or No. A choice whose words also change the seat's standing permissions
# (don't ask again, for this session, always and the like: the guard's own "allows a command always" words) is not
# the desk's, nor is a row that is no Yes or No at all.
ONE_TIME = re.compile(r"^(?:yes|no)\b", re.I)
OPTION_START = re.compile(r"^[\s>❯›▶►*•-]*(?:\[\w\]|\(\w\)|\w[.)])\s")


def option(text: str, choice: str) -> str:
    """The whole option ``choice`` names on the screen: its row, and the rows it wraps onto until a blank row or
    the next labelled option."""
    rows = text.split("\n")
    at = next((y for y, row in enumerate(rows) if choice in row), None)
    if at is None:
        return ""
    own = [rows[at]]
    for row in rows[at + 1:]:
        if not row.strip() or OPTION_START.match(row):
            break
        own.append(row)
    return " ".join(own)


def one_time(text: str, choice: str) -> bool:
    """The option ``choice`` names, its pointer and label set aside, is a one-time Yes or No: nothing in its words
    persists an approval or suppresses a later prompt."""
    words = POINTER.sub("", normalised(option(text, choice)))
    return bool(ONE_TIME.match(words)) and dict(KINDS)["allows a command always"].search(words) is None


def declines_once(screen, choice: str, program: str | None) -> bool:
    """A systems seat's one press on the measured permission prompt (the screen rule of 12 December
    2026): the screen is a form its program's adapter names for the desk (desk_screen), and the option ``choice``
    names is a one-time answer (one_time) whose whole words, its pointer, label and trailing key hint set aside, are
    a plain No. A No that wraps on into more words (such as 'and tell the program what to do differently', which
    opens a box to type into) is not that, nor is any Yes."""
    return (desk_screen(screen, program) and one_time(screen.text, choice)
            and plain(option(screen.text, choice)) == "no")


def notices(seat) -> Path:
    return seat.trusted / trusted_files.ACTS_NOTICES


def desk_route(screen) -> bool:
    """Whether a refusal on this screen is the desk's to hear: a measured permission, trust or approval prompt, which
    the desk answers on its own path. Every other refusal of a systems seat's act goes to the captain."""
    known = screen.interruption
    return known is not None and _kind(known.name, SECURITY) is not None


def _refused_kind(reason: str) -> str:
    """The guard's kind named in its reason, for the notice; 'unclassified' where it names none."""
    return next((kind for kind, _ in KINDS if kind in reason), "unclassified")


def tell(service, seat, launched, caller, act: str, reason: str, screen) -> tuple[str, str]:
    """The guard's refusal, from the service itself, once per seat and screen: the caller never has to pass it on.

    By the Admiral's word of 12 December 2026 a refusal of a choice his rules allow is a fault for the captain to
    mend, and it no longer goes to him through the desk: a refusal of a systems seat's act on a crew seat goes to each
    declared captain seat, with the screen's kind and the refused act. Only a refusal on a measured permission, trust
    or approval prompt (desk_route), which the desk answers on its own path, goes to the desk as before. Keyed by the
    seat's launch and the screen as shown; posted, then noted. Returns the words for the reply and who was told."""
    import hashlib
    from . import post
    owner = "desk" if desk_route(screen) else "captain"
    shown = bounded(screen.text)
    identity = f"{seat.name}\n{launched.pane}\n{launched.pid}\n{launched.at}\n{shown}"
    key = hashlib.sha256(identity.encode()).hexdigest()[:24]
    try:
        for row in notices(seat).read_text(encoding="utf-8").splitlines():
            try:
                done = json.loads(row)
            except ValueError:
                continue
            if done.get("key") == key:
                return f"the {done.get('role', 'desk')} was told already ({done.get('message')})", owner
    except FileNotFoundError:
        pass
    except OSError as error:
        return f"the {owner}'s notice is unknown ({error}); not posted again", owner
    told = sorted(spec.name for spec in service.ship.seats.values() if spec.role == owner)
    if not told:
        return f"no {owner} seat is declared; nobody was told", owner
    lines = "\n".join(shown.split("\n")[-NOTICE_LINES:])[-NOTICE_CHARS:]
    if owner == "desk":
        body = (f"A screen for the desk on {seat.name}: {caller or 'a caller'} asked qd to {act} there, and the guard "
                f"refused it: {reason}. Such a screen is the desk's to answer, never a systems seat's; "
                f"qd watch {seat.name} shows it. Its last lines:\n{lines}")
    else:
        body = (f"A refusal of a systems seat's act on {seat.name}: {caller or 'a caller'} asked qd to {act} there, "
                f"and the guard refused it. Kind: {_refused_kind(reason)}. Refused: {act}. Why: {reason}. Nothing was "
                f"pressed or typed, and the seat stays on that screen (qd watch {seat.name}). Where the ship's orders "
                f"allow that choice, the guard is at fault and is the captain's to mend. Its last lines:\n{lines}")
    posted = []
    for name in told:
        message = service.store.new("report", post.SHIP, name, body)
        posted.append(message.short)
        try:
            write_notice = notices(seat)
            write_notice.parent.mkdir(parents=True, exist_ok=True)
            with seat_files.open_append(write_notice) as stream:  # the seat folder: never through a link
                stream.write(json.dumps(dict(key=key, message=message.id, to=name, role=owner, at=_now(), act=act,
                                             caller=caller)) + "\n")
                stream.flush()
        except (OSError, seat_files.LinkRefused) as error:  # a planted link is refused: named, never raised
            return f"the {owner} is told ({', '.join(posted)}), but the notice could not be noted ({error})", owner
    return f"the {owner} is told ({', '.join(posted)})", owner


def _refusal(reason: str, owner: str, verb: str, told: str) -> str:
    if owner == "desk":
        return f"refused: {reason}; that is the desk's to answer, never a systems seat's; nothing is {verb}; {told}"
    return f"refused: {reason}; nothing is {verb}; {told}"


def path(seat) -> Path:
    return seat.trusted / trusted_files.ACTS


def authority(ship: Ship, caller: str | None, seat=None, *, action: str = "acts on a screen",
              desk: bool = False) -> str | None:
    """Why ``caller`` cannot act as a systems seat, including the session check for screen acts.

    ``desk``: the act is a press on ``seat``, a crew seat, so a declared desk seat passes here too; the press itself
    then acts for the desk only on a screen its adapter's ``desk_screens`` names. No other act lets the desk through."""
    if seat is not None and seat.session.human:
        return f"refused: {seat.name} sits in a human's session; nothing is pressed or typed there, whoever asks"
    if not caller:
        return f"refused: only a systems seat {action}, and QD_SEAT names no seat here"
    from . import tended_access
    if tended_access.qualified(caller):  # a tended ship's actor: its role is read from its own ship, proved here
        return tended_access.authority(ship, caller, None, seat)
    spec = ship.seats.get(caller)
    if spec is None:
        return f"refused: {caller} is not a seat of {ship.name}; only a systems seat {action}"
    if desk and seat is not None and spec.role == "desk":  # a person's seat was refused above, whoever asks
        return None
    if spec.role != "systems":
        return f"refused: {caller} is a {spec.role} seat; only a systems seat {action}"
    return None


def desk_caller(ship: Ship, caller: str | None) -> bool:
    """Whether ``caller`` is a declared desk seat of ``ship``: the press then acts for the desk, past authority."""
    spec = ship.seats.get(caller) if isinstance(caller, str) and caller else None
    return spec is not None and spec.role == "desk"


def bounded(text: str) -> str:
    """The screen as it may be stored or posted: masked first, so that a cut cannot leave part of a key unmatched."""
    from .pending import SECRET_SHAPES
    lines = SECRET_SHAPES.sub("[masked]", text).rstrip("\n").split("\n")[-SCREEN_LINES:]
    shown = "\n".join(lines)
    return shown[-SCREEN_CHARS:]


def masked_box(text: str, *, preserve_layout: bool = False) -> str:
    """The box's text with anything shaped like a key masked, also where the program folded it across rows.

    The shapes are matched on the text with its folds taken out, from every row's start as well, since a row's start
    is a word's start only before the fold is removed, and on the text as drawn, since a shape can need the boundary
    or the space that a fold is. A word after a key's last row may be masked with it.
    For a frame whose layout matters, mask in place, keeping row breaks and spacing across folds."""
    from .pending import SECRET_SHAPES
    folds = [fold.span() for fold in FOLD.finditer(text)]
    dropped = {at for first, past in folds for at in range(first, past)}
    index = [at for at in range(len(text)) if at not in dropped]
    flat = "".join(text[at] for at in index)
    starts, taken = {0}, 0  # each row's start in the flat text: its fold's end less every fold up to it, in one pass
    for first, past in folds:
        taken += past - first
        starts.add(past - taken)
    joined = [found.span() for found in SECRET_SHAPES.finditer(flat)]
    for start in starts:
        if found := SECRET_SHAPES.match(flat[start:]):
            joined.append((start, start + found.end()))
    spans = [found.span() for found in SECRET_SHAPES.finditer(text)]
    spans += [(index[start], index[end - 1] + 1) for start, end in joined]
    kept, cursor = [], 0
    for first, past in sorted(spans):
        if past <= cursor:
            continue
        if first > cursor:
            kept.append(text[cursor:first])
        if preserve_layout:
            from .harness.types import _cells
            kept.append(re.sub(r"\S+", lambda m: "*" * (_cells(m[0]) or len(m[0])), text[max(first, cursor):past]))
        elif first >= cursor:
            kept.append("[masked]")
        cursor = past
    return "".join(kept) + text[cursor:]


def write(seat, entry: dict) -> None:
    """Append one complete line; raises OSError when writing fails, or seat_files.LinkRefused when a link stands at
    the name or on its way, so nothing is sent."""
    target = path(seat)
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with seat_files.open_append(target) as stream:  # the seat folder: never through a link
        stream.write(line)
        stream.flush()


def last(seat) -> dict | None:
    """The seat's last act, with its outcome when one was written; None when there is none or it is unreadable."""
    try:
        rows = path(seat).read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    acts: dict[str, dict] = {}
    order: list[str] = []
    for row in rows:
        try:
            entry = json.loads(row)
            key = entry["act"]
        except (ValueError, KeyError, TypeError):
            continue
        if key not in acts:
            order.append(key)
            acts[key] = dict(entry)
        else:
            acts[key].update(outcome=entry.get("outcome"), detail=entry.get("detail"), done=entry.get("at"))
    return acts[order[-1]] if order else None


def describe(act: dict) -> str:
    what = {
        "press": f"pressed {act.get('choice')!r}" if act.get("outcome") == "pressed" else "press requested",
        "set-aside": f"set aside {act.get('journal')!r}",
        "credential-release": f"chose {act.get('choice')!r} for the credential review",
        "refuse-choices": f"refused a list of choices with {act.get('key')}",
    }.get(act.get("verb"), f"typed {act.get('line')!r}")
    text = f"last act: {what} by {act.get('caller')} at {act.get('at')} · {act.get('outcome')}"
    return text + (f" ({act['detail']})" if act.get("detail") else "")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _frame(door):
    """The pane and the screen of the seat's own launch, read once."""
    found = door.seat.read_pane()
    if found is None:
        return None, None
    return found[0], door.read_frame(*found)


def _settled(door, screen, *, countdown=False):
    """The same frame read again a moment later, or None: an act is made only on a screen that stands still. Only
    for a press on the measured prompt that the guard has let through (COUNTDOWN: the desk's own one-time answer, or
    a systems seat's one-time No) is that prompt's ticking countdown, its program's measured live element, the one
    change it stands; every other act needs the identical frame."""
    from .door import SETTLE_SECONDS
    from .harness.capabilities import settled_frames
    time.sleep(SETTLE_SECONDS)
    pane, again = _frame(door)
    if again is None:
        return None, None
    if again.text != screen.text:
        same = settled_frames(door.seat.harness.name) if countdown else None
        if (same is None or screen.interruption is None or again.interruption != screen.interruption
                or again.box != screen.box or not same(screen.text, again.text)):
            return None, None
    return pane, again


# A numbered menu row as a program draws it: its pointer or bullet, the number and its dot or bracket, one space, the
# row's whole label (numbered_row).
MENU_ROW = re.compile(r"[\s>❯›▶►*•-]*(?P<item>[0-9][.)] (?P<label>\S(?:.*\S)?))")


def numbered_row(text: str, choice: str) -> str | None:
    """Where a named choice shows more than once, the one numbered menu row that carries it as that row's whole label,
    named as the screen shows it ('2. No'), or None. Only where exactly one row carries it so, and that numbered form
    shows exactly once, reads its own key (OWN_LABEL) and has a measured place (choice_cell): a choice named by its
    number already, two rows of the same label or a label that is only part of a row name nothing. It suggests the
    press to make; it never presses."""
    from .door import choice_cell
    if OWN_LABEL.match(choice):
        return None
    items = [found['item'] for row in text.split("\n")
             if (found := MENU_ROW.fullmatch(row.rstrip())) is not None and found['label'] == choice]
    if len(items) != 1:
        return None
    item = items[0]
    if text.count(item) != 1 or not OWN_LABEL.match(item) or choice_cell(text, item) is None:
        return None
    return item


def label_key(text: str, choice: str) -> str | None:
    """The key the choice's own label names, read from its row on the screen, or from the choice as named."""
    own = OWN_LABEL.match(choice)
    if own:
        return next(g for g in own.groups() if g)
    row = next((r for r in text.split("\n") if choice in r), "")
    before = LABEL.search(row[:row.index(choice)]) if choice in row else None
    return next(g for g in before.groups() if g) if before else None


def _checkpoint(service, seat):
    """Other seats may progress between observations. Their failures cannot decide this act."""
    checkpoint = getattr(service, "act_checkpoint", None)
    if checkpoint is not None:
        try:
            checkpoint(seat)
        except Exception as error:
            from contextlib import suppress
            with suppress(Exception):
                service.log("error", step="act-checkpoint", error=type(error).__name__)


def press(service, seat, choice: str, caller: str | None, *, receipt=None, target=None) -> str:
    """qd press: a named choice of the dialog on the screen, recorded before it is pressed."""
    from .door import ANSWER_SECONDS, PROVIDER_WAIT, SETTLE_SECONDS, Door, choice_cell
    from .harness.capabilities import ProviderWaitScreen
    from . import press_outcome

    def refuse(code, answer):
        if receipt is not None and not receipt.save(code):
            return answer + "; press receipt unavailable"
        return answer

    drift = "refused: intended launch changed or unverified; nothing is pressed"
    if reason := authority(service.ship, caller, seat, desk=True):
        return refuse('authority', reason)
    as_desk = desk_caller(service.ship, caller)  # authority passed it: a declared desk, on a crew seat
    if not choice or not choice.strip() or "\n" in choice:
        return refuse('invalid', "refused: name one choice as the screen shows it, on one line")
    launched = seat.launched()
    door = Door(seat)
    pane, screen = _frame(door)
    if launched is None or pane is None or screen is None:
        return refuse('down', f"refused: {seat.name} is not up; nothing is pressed")
    if isinstance(screen, ProviderWaitScreen):
        return refuse('wait', f"refused: {PROVIDER_WAIT}; nothing is pressed")
    if receipt is not None and not press_outcome.matches(target, seat, pane):
        return refuse('launch', drift)
    count = screen.text.count(choice)
    if count == 0:
        return refuse('missing', f"refused: no visible choice on {seat.name}'s screen is named {choice!r}; "
                                 "nothing is pressed")
    cell = choice_cell(screen.text, choice)
    if count > 1:
        answer = f"refused: {choice!r} shows {count} times on {seat.name}'s screen, not once; nothing is pressed"
        if (row := numbered_row(screen.text, choice)) is not None:  # named, never pressed: the caller presses it
            answer += f"; its menu row {row!r} shows once: press {row!r}"
        return refuse('multiple', answer)
    if cell is None:
        return refuse('position', f"refused: the place of {choice!r} on {seat.name}'s screen cannot be measured; "
                                  "nothing is pressed")
    if screen.box is not None and screen.box.strip():
        return refuse('box', f"refused: {seat.name}'s box holds text; a key pressed now could submit it; nothing is pressed")
    if as_desk:
        # the desk's one screen and only its one-time answers; anything else is refused and tells nobody
        if not desk_screen(screen, seat.harness.name) or not one_time(screen.text, choice):
            return refuse('desk', f"refused: {caller} is a desk seat; it presses only the measured permission prompt "
                                  f"on a crew seat, and {seat.name}'s screen is not that; nothing is pressed")
    elif reason := guard(screen, choice=choice, program=seat.harness.name):
        told, owner = tell(service, seat, launched, caller, f"press {choice!r}", reason, screen)
        category = 'option' if " is not one a systems seat presses: a decline " in reason else 'guard'
        return refuse(category, _refusal(reason, owner, "pressed", told))
    measured = as_desk or declines_once(screen, choice, seat.harness.name)  # the guard let it through, above
    terms = None if as_desk else accepts_terms(screen, choice, seat.harness.name)
    key = label_key(screen.text, choice) if screen.box is None else None  # a key into a drawn box would be typed
    how = None
    if key is not None:
        how = ("key", key)
    else:
        modes = door.tmux.mouse_modes(pane.id, pane.pid) if hasattr(door.tmux, "mouse_modes") else None
        if modes and modes.get("sgr") and (modes.get("button") or modes.get("all") or modes.get("standard")):
            how = ("click", cell)
    if how is None:
        return refuse('method', f"refused: {choice!r} names no key of its own and {seat.name}'s program takes no "
                                "mouse; nothing is pressed")
    pane, screen = _settled(door, screen, countdown=measured)  # authorized, on its measured prompt, above
    if screen is None:
        return refuse('changed', f"refused: {seat.name}'s screen changed while it was read; nothing is pressed")
    if isinstance(screen, ProviderWaitScreen):
        return refuse('wait', f"refused: {PROVIDER_WAIT}; nothing is pressed")
    if receipt is not None and not press_outcome.matches(target, seat, pane):
        return refuse('launch', drift)
    act = dict(act=uuid.uuid4().hex[:12], verb="press", at=_now(), caller=caller, seat=seat.name, choice=choice,
               by=f"key {how[1]}" if how[0] == "key" else f"click at {how[1][0]},{how[1][1]}",
               launch=dict(pane=launched.pane, pid=launched.pid, at=launched.at), screen=bounded(screen.text),
               outcome="pressing")
    if terms is not None:  # what it accepts, on the record before the key, as the screen shows it
        act["terms"] = dict(provider=_provider(seat), program=seat.harness.name, title=terms[0], date=terms[1])
    if receipt is not None:
        act["request"] = receipt.request
        if not receipt.begin():
            return refuse('record', "refused: the press receipt could not be recorded; nothing is pressed")
    try:
        write(seat, act)
    except (OSError, seat_files.LinkRefused) as error:
        return refuse('record', f"refused: the act could not be recorded ({error}); nothing is pressed")  # law: one-door
    if receipt is not None and not press_outcome.matches(target, seat, seat.pane()):
        answer = refuse('launch', drift)
        _finish(seat, act, "refused", "intended launch changed")
        return answer
    try:
        if how[0] == "key":
            door.tmux.keys(pane.id, how[1])
        else:
            door.tmux.click(pane.id, *how[1])
    except TmuxError as error:
        if receipt is not None:
            receipt.finish('transport')
            return _finish(seat, act, "send unproved", "transport error, do not repeat")
        return _finish(seat, act, "not pressed", str(error))
    saved = receipt is None or receipt.finish('sent')
    gone = False
    deadline = time.monotonic() + ANSWER_SECONDS
    while time.monotonic() < deadline and not gone:
        time.sleep(SETTLE_SECONDS)
        _checkpoint(service, seat)
        _, after = _frame(door)
        gone = after is None or choice not in after.text
    outcome = "the choice is gone from the screen" if gone else "the choice still shows"
    if terms is not None and gone:
        outcome += "; " + tell_terms(service, seat, caller, act)
    result = _finish(seat, act, "pressed", outcome, service=service)
    if not saved and not receipt.finish('sent'):  # only the receipt, never the key
        return result + "; press receipt incomplete"
    return result


def type_line(service, seat, line: str, caller: str | None) -> str:
    """qd type: one line into a stalled seat's empty box, submitted once, recorded before it is typed."""
    from .door import BOX_SECONDS, Door
    if reason := authority(service.ship, caller, seat):
        return reason
    if not line or not line.strip() or len(line) > LINE_CHARS:
        return f"refused: give one line of text, at most {LINE_CHARS} characters"
    if any(ord(c) < 32 or ord(c) == 127 for c in line):
        return "refused: one line only, with no newline or terminal control character"
    launched = seat.launched()
    door = Door(seat)
    pane, screen = _frame(door)
    if launched is None or pane is None or screen is None:
        return f"refused: {seat.name} is not up; nothing is typed"
    if screen.box is None:
        return f"refused: {seat.name}'s box is not on the screen; nothing is typed"
    if screen.box.strip():
        box_text = masked_box(screen.box)  # masked first, so that the cut cannot leave part of a key unmatched
        shown = box_text if len(box_text) <= 80 else box_text[:77] + "..."
        return f"refused: {seat.name}'s box is not empty, it shows {shown!r}; nothing is typed"
    if reason := guard(screen, line=line, program=seat.harness.name, version=launched_version(seat, launched)):
        told, owner = tell(service, seat, launched, caller, f"type {line!r}", reason, screen)
        return _refusal(reason, owner, "typed", told)
    pane, screen = _settled(door, screen)
    if screen is None or screen.box is None or screen.box.strip():
        return f"refused: {seat.name}'s screen changed while it was read; nothing is typed"
    act = dict(act=uuid.uuid4().hex[:12], verb="type", at=_now(), caller=caller, seat=seat.name, line=line,
               launch=dict(pane=launched.pane, pid=launched.pid, at=launched.at), screen=bounded(screen.text),
               outcome="typing")
    try:
        write(seat, act)
    except (OSError, seat_files.LinkRefused) as error:
        return f"refused: the act could not be recorded ({error}); nothing is typed"
    door.since = datetime.now(timezone.utc)
    door.act_checkpoint = lambda: _checkpoint(service, seat)
    try:
        door.tmux.paste(pane.id, line)
        box = door.harness.box(line)
        shown = door.box_shows(box, BOX_SECONDS)
        if shown is None or not door.matches(box, shown):
            seen = masked_box(shown.box) if shown is not None and shown.box is not None else None
            return _finish(seat, act, "not submitted", f"the box showed {seen!r}, not the line; it stays for a look")
        if seat.launched() != launched:
            return _finish(seat, act, "not submitted", "the launch changed after the paste")
        door.before_submit = shown
        if reason := door.submit(pane.id):
            return _finish(seat, act, "not submitted", reason)
    except TmuxError as error:
        return _finish(seat, act, "not submitted", str(error))
    delivery = door.confirm(line, seconds=CONFIRM_SECONDS)
    detail = ("the record shows it" if delivery.result == "delivered"
              else "submitted once; the record does not show it (a program's own prompt may not record it)")
    return _finish(seat, act, "typed", detail, service=service)


def _finish(seat, act: dict, outcome: str, detail: str, *, service=None) -> str:
    from .pending import SECRET_SHAPES
    detail = SECRET_SHAPES.sub("[masked]", detail)  # before the record and the reply alike
    try:
        entry = dict(act=act["act"], verb=act["verb"], at=_now(), outcome=outcome, detail=detail)
        if "request" in act:
            entry["request"] = act["request"]
        write(seat, entry)
        kept = ""
    except (OSError, seat_files.LinkRefused) as error:  # the act was sent: its outcome is named, never raised
        kept = f"; its outcome could not be recorded ({error})"
    if service is not None and outcome in ("pressed", "typed"):
        kept += _acted(service, seat, dict(act, outcome=outcome, detail=detail))
    what = f"pressed {act['choice']!r} by {act['by']}" if act["verb"] == "press" else f"typed {act['line']!r}"
    if outcome.startswith("not ") or outcome in ("send unproved", "refused"):
        what = f"{act['verb']} {act.get('choice', act.get('line'))!r}: {outcome}"
    return f"{seat.name}: {what} · {detail} · recorded in {path(seat).relative_to(seat.ship.runtime)}{kept}"


def _acted(service, seat, act: dict) -> str:
    """After an act is sent and its outcome written: the service's own resumption, where it has one
    (``screen_acted``: the door's held delivery for that seat is tried again at once). Without one nothing is called,
    and a held delivery is tried again on its tick. Its failure is named, never raised: the act stands."""
    hook = getattr(service, "screen_acted", None)
    if not callable(hook):
        return ""
    try:
        hook(seat, act)
    except Exception as error:  # the act was sent and recorded; the next tick tries the held delivery again
        service.log("error", step="screen-acted", seat=seat.name, error=type(error).__name__)
        return f"; its held delivery waits for the next pass ({type(error).__name__})"
    return ""


def _provider(seat) -> str:
    """The company whose terms the program shows: the program's own maker, else its pool's provider."""
    from .harness import provider_of
    try:
        return provider_of(seat.harness.name) or seat.pool.provider
    except Exception:
        return seat.pool.provider


def tell_terms(service, seat, caller, act: dict) -> str:
    """The desk is told which terms the ship accepted for the human: the provider, the program, and the terms' own
    title and date as the screen showed them, never guessed. Once, after the press was confirmed."""
    from . import post
    terms = act["terms"]
    desks = sorted(spec.name for spec in service.ship.seats.values() if spec.role == "desk")
    if not desks:
        return "no desk seat is declared; nobody was told of the terms"
    date = f", dated {terms['date']}" if terms.get("date") else "; the screen shows no date"
    body = (f"The ship accepted a provider's new terms for you on {seat.name}: {caller or 'a systems seat'} pressed "
            f"{act['choice']!r}. Provider {terms['provider']}, program {terms['program']}. The terms, as the screen "
            f"shows them: {terms['title']!r}{date}. Any training or data choice is answered no, never accepted "
            f"with them. The act is recorded in {path(seat).relative_to(service.ship.runtime)} ({act['act']}).")
    posted = [service.store.new("report", post.SHIP, desk, body).short for desk in desks]
    return f"the desk is told of the terms ({', '.join(posted)})"


# -- qd set-aside: one named delivery journal moved aside, unchanged, with a proof line ---------------------------

ASIDE = "journals-set-aside"  # under runtime/evidence: the one fixed archive, never a path given on the command line


def _journal_name(name: str) -> str | None:
    """Why ``name`` names no journal file of a pending folder, or None: one plain file name, a .json, no dot first."""
    if (not name or name in (".", "..") or "/" in name or "\\" in name or "\0" in name or name.startswith(".")
            or Path(name).name != name or not name.endswith(".json")):
        return f"{name!r} is not a journal's file name: name one file of the seat's pending folder, as it is listed"
    return None


def _stuck(service, seat, data) -> str | None:
    """Why the journal read as ``data`` (None: unreadable) is not provably stuck, or None when it is.

    Provably stuck reads, with the seat's admission and lifecycle claim held so no delivery or transition starts:
    every delivery attempt to the seat is read and none is still open (an open one is a live delivery, in this
    journal or another); and the journal, where it reads, is not terminal (a terminal journal holds nothing) and
    not mid-recovery. A journal that cannot be read is stuck only by the attempts: it can hold no live delivery when
    none is open. Anything that cannot be read refuses."""
    try:
        attempts = [a for a in service.attempts.all() if a.seat == seat.name]
    except (OSError, ValueError, TypeError, KeyError) as error:
        return f"its seat's delivery attempts cannot be read ({type(error).__name__}); nothing is moved"
    live = [a for a in attempts if a.result is None]
    if live:
        return (f"a delivery to {seat.name} is still open (attempt {live[0].path.name}): a live delivery, never "
                "set aside")
    if data is None:
        return None
    from . import pending
    if data["phase"] in pending.TERMINAL:
        return f"its phase is {data['phase']!r}, which holds nothing: it is not stuck"
    from .receipt_refresh import unfinished
    if unfinished(data):
        return "a recovery of its receipt is under way: it is not stuck"
    return None


def set_aside(service, seat, name: str, caller: str | None) -> str:
    """qd set-aside: one named delivery journal of a seat moved, unchanged, into the runtime's evidence, with a proof
    line, when it is provably stuck (see _stuck); recorded before it is moved. Never deleted, never a given path."""
    import hashlib
    import stat as stat_module
    from . import lifecycle, pending, post, ship_locks
    if reason := authority(service.ship, caller, seat):
        return reason
    if reason := _journal_name(name):
        return f"refused: {reason}; nothing is moved"
    runtime = service.ship.runtime
    folder = runtime / "post" / "pending" / seat.name
    try:
        if not stat_module.S_ISDIR(os.lstat(folder).st_mode):
            return f"refused: {seat.name}'s pending folder is not a folder; nothing is moved"
        source = folder / name
        info = os.lstat(source)
    except FileNotFoundError:
        return f"refused: {seat.name} has no pending journal {name!r}; nothing is moved"
    except OSError as error:
        return f"refused: {seat.name}'s pending journal {name!r} cannot be read ({error.strerror}); nothing is moved"
    if not stat_module.S_ISREG(info.st_mode):
        return f"refused: {name!r} is not a regular file (a link or another kind); nothing is moved"
    try:
        with post.admission(runtime, seat.name, wait=0), lifecycle.claim(runtime, seat.name, wait=0):
            try:
                descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                with os.fdopen(descriptor, "rb") as stream:
                    raw = stream.read()
            except OSError as error:
                return f"refused: {name!r} cannot be read ({error.strerror}); nothing is moved"
            try:
                data = json.loads(raw)
                pending.validate(data, seat.name)
            except (ValueError, TypeError, KeyError, AttributeError):
                data = None
            if reason := _stuck(service, seat, data):
                return f"refused: {reason}; nothing is moved"
            digest = hashlib.sha256(raw).hexdigest()
            message = data.get("message") if data else None
            act = dict(act=uuid.uuid4().hex[:12], verb="set-aside", at=_now(), caller=caller, seat=seat.name,
                       journal=name, size=len(raw), sha256=digest, message=message, outcome="setting aside",
                       **_marking(service, seat, message, data))
            try:
                write(seat, act)
            except (OSError, seat_files.LinkRefused) as error:
                return f"refused: the act could not be recorded ({error}); nothing is moved"  # law: one-door
            target = runtime / "evidence" / ASIDE / seat.name / f"{act['act']}-{name}"
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.link(source, target, follow_symlinks=False)  # never over an existing file
                if hashlib.sha256(target.read_bytes()).hexdigest() != digest:
                    os.unlink(target)
                    return _aside_finish(seat, act, "not set aside", "the copy differs from the journal; left in place")
                os.unlink(source)
            except OSError as error:
                return _aside_finish(seat, act, "not set aside", f"the move failed ({error.strerror}); left in place")
    except (lifecycle.Busy, ship_locks.Busy):
        return (f"refused: {seat.name}'s door is active (a delivery or a transition holds it); a journal is set aside "
                "only while the door is idle; nothing is moved")
    if message:
        latest = service.attempts.latest().get(message)
        which = (f"message {message}, held by its attempt ({latest}) and never typed again by the door"
                 if latest in post.HELD else
                 f"message {message}, whose attempt reads {latest}: it was never typed, so the door may deliver it")
    else:
        which = "its message could not be identified; no message is resent for it"
    proof = (f"set aside {source.relative_to(runtime)} ({len(raw)} bytes, sha256 {digest}) to "
             f"{target.relative_to(runtime)}: no delivery to {seat.name} is open and the journal "
             + ("could not be read" if data is None else f"rests at {data['phase']!r}") + f"; {which}")
    service.log("set-aside", seat=seat.name, journal=name, sha256=digest, target=str(target.relative_to(runtime)),
                message=message, caller=caller)
    if act["mark"]:
        try:
            told = _settle_aside(service, seat, act)
            proof += f"; marked {act.get('result', MARK_RESULT)}" + (f", its sender told once ({told})" if told else
                                                  ", its sender is no seat and is not told")
        except (ShipError, OSError, ValueError) as error:  # the move stands; each pass completes the rest
            proof += f"; its mark and notice wait for the next pass ({type(error).__name__})"
    return _aside_finish(seat, act, "set aside", proof)


def _aside_finish(seat, act: dict, outcome: str, detail: str) -> str:
    try:
        write(seat, dict(act=act["act"], verb=act["verb"], at=_now(), outcome=outcome, detail=detail))
        kept = ""
    except (OSError, seat_files.LinkRefused) as error:
        kept = f"; its outcome could not be recorded ({error})"
    return f"{seat.name}: {outcome}: {detail} · recorded in {path(seat).relative_to(seat.ship.runtime)}{kept}"


# -- the message a set-aside journal held: marked, and its sender told once (law: nothing-waits-silently) ----------

# The result that marks it: one post.HELD names, so the door never types it again. Not one post.UNSETTLED names,
# whose count on the status line says "after an error": the order allows no status entry beyond the notice and
# the act's own record.
MARK_RESULT = "abandoned"
MARK_DETAIL = "set aside with its journal by a systems seat; never typed again"
# A message the seat's record shows is marked delivered instead, and its sender told so.
SHOWN_RESULT = "delivered"
SHOWN_DETAIL = "its record shows it"


def _acts(seat) -> dict[str, dict]:
    """Every act of the seat, its lines merged by id; unreadable lines are skipped, as last() skips them."""
    try:
        rows = path(seat).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return {}
    found: dict[str, dict] = {}
    for row in rows:
        try:
            entry = json.loads(row)
            key = entry["act"]
        except (ValueError, KeyError, TypeError):
            continue
        found.setdefault(key, {}).update(entry)
    return found


def _shown(seat, data: dict | None, message) -> bool:
    """Whether the seat's record shows the journal's message, as the door reads a receipt: the exact message, its id
    and full payload, plain or in its program's measured pasted form, in the record the journal was typed into, from
    the message's first attempt (the journal's ``at``) on. A record that cannot be read, or another record, shows
    nothing."""
    from .pending import _in_record
    if data is None or not isinstance(data.get("at"), str) or not data.get("record"):
        return False
    try:
        record = seat.record()
        return (record is not None and str(record) == data["record"]
                and _in_record(seat, message, data["at"]) == "delivered")
    except (OSError, ValueError, TypeError, KeyError, ShipError):
        return False


def _marking(service, seat, message: str | None, data: dict | None = None) -> dict:
    """What the act will do for its message, decided and recorded before the journal moves: mark it, delivered where
    the seat's record shows it (``_shown``) and abandoned otherwise, and the one notice to its sender, by a fixed id
    prepared now, or the result and notice an earlier act of the same message decided."""
    from . import post
    from . import refusal
    if not message or service.attempts.latest().get(message) not in post.HELD:
        return dict(mark=False, notice=None)  # never typed, so the door may deliver it; or no message is known
    earlier = next((a for a in _acts(seat).values()
                    if a.get("verb") == "set-aside" and a.get("message") == message and a.get("notice")), None)
    if earlier is not None:
        return dict(mark=True, notice=earlier["notice"], result=earlier.get("result", MARK_RESULT))
    try:
        found = service.store.get(message)
    except ShipError:
        return dict(mark=False, notice=None)  # not in the post: held by its attempt all the same, named in the act
    result = SHOWN_RESULT if _shown(seat, data, found) else MARK_RESULT
    if not refusal.sender_seat(service.ship, found.sender):
        return dict(mark=True, notice=None, result=result)
    intent = service.store.prepare("report", post.SHIP, found.sender, "", re=found.id)
    return dict(mark=True, notice=dict(id=intent.id, at=intent.at.isoformat(), to=found.sender), result=result)


def _notice(service, seat, act: dict, message) -> "post.Message":
    """The notice, the same words at every stage, so a republication matches the published one."""
    from . import post
    from datetime import datetime
    if act.get("result", MARK_RESULT) == SHOWN_RESULT:
        body = (f"Your {message.kind} {message.short} to {seat.name} was delivered: {seat.name}'s record shows it. "
                f"Its delivery journal could not be settled, so a systems seat set it aside. The ship will not type "
                f"it to {seat.name} again.")
    else:
        body = (f"Your {message.kind} {message.short} to {seat.name} could not be settled: a systems seat set its "
                f"stuck delivery journal aside. It may not have reached {seat.name}. The ship will not type it to "
                f"{seat.name} again: if it matters, send it again, or close it.")
    notice = act["notice"]
    sender, to = post.SHIP, notice["to"]
    from .fleet_post import wire_parties  # a seat of another ship is told as the fleet post carries it
    sender, to = wire_parties(service.ship.runtime, sender, to)
    return post.Message(notice["id"], "report", sender, to, datetime.fromisoformat(notice["at"]), body,
                        re=message.id)


def _settle_aside(service, seat, act: dict) -> str | None:
    """Mark the act's message, once, and publish its one notice; both found done are left as they are. Returns the
    notice's id, or None where its sender is no seat."""
    from . import post
    from . import refusal
    message = service.store.get(act["message"])
    if not any(a.seat == seat.name and (a.detail or "").startswith(MARK_DETAIL)
               for a in service.attempts.for_message(message.id)):
        attempt = service.attempts.open(message, seat.name, None, None, None)
        if act.get("result", MARK_RESULT) == SHOWN_RESULT:
            service.attempts.close(attempt, SHOWN_RESULT, f"{MARK_DETAIL}; {SHOWN_DETAIL} (act {act['act']})")
        else:
            service.attempts.close(attempt, MARK_RESULT, f"{MARK_DETAIL} (act {act['act']})")
    if not act.get("notice"):
        return None
    notice = _notice(service, seat, act, message)
    refusal._publish(service.store, notice)
    return notice.id


def settle_set_asides(service) -> None:
    """Each pass: the mark and the notice of every journal a set-aside act moved, completed where a cut left them
    (the act records both before the move). A seat's failure is logged once while it stands."""
    logged = service.__dict__.setdefault("set_aside_errors", {})
    for seat in service.resolved_seats():
        if seat.session.human:
            continue
        try:
            for act in _acts(seat).values():
                if act.get("verb") != "set-aside" or not act.get("mark"):
                    continue
                moved = act.get("outcome") == "set aside" or (
                    act.get("outcome") == "setting aside"
                    and (service.ship.runtime / "evidence" / ASIDE / seat.name / f"{act['act']}-{act['journal']}").is_file()
                    and not (service.ship.runtime / "post" / "pending" / seat.name / act["journal"]).exists())
                if moved:
                    _settle_aside(service, seat, act)
        except (ShipError, OSError, ValueError, KeyError, TypeError) as error:
            text = f"{type(error).__name__}: {error}"
            if logged.get(seat.name) != text:
                logged[seat.name] = text
                if isinstance(error, ship_locks.Busy):
                    service.log("skipped", step="set-asides", seat=seat.name, reason=str(error))
                else:
                    service.log("error", step="set-asides", seat=seat.name, error=text)
            continue
        logged.pop(seat.name, None)
