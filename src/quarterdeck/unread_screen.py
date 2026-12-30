"""The screens the door does not type into even where it cannot read them (law: one-door).

Where the door cannot read a crew seat's screen, it types the message anyway and confirms it by the record. A screen
that shows a sign of a kind the ship names is never typed into: the door holds that one delivery and wakes a systems
seat at once, which reads the screen and moves the seat back to working; the delivery then goes on as usual. The
named kinds, found by plain signs, not by a reading:

- a training, data, contributor or survey question, sought over the whole capture (a digit in a message would rate a
  survey);
- an upgrade offer, a plan, a subscription or a payment, on the bottom rows;
- a sign-in, on the bottom rows;
- a provider's new terms, on the bottom rows;
- an undo, rewind, delete or restore, on the bottom rows (at least twelve, more where a program's tallest dialog needs
  them) and by the program's own phrases over the whole capture;
- and a list of choices with no box: the program's own measured safe 'no' refuses it first where one is measured
  (refusal_key), once for that list in a launch (list_mark); where none is, or the list still shows after its
  refusal, it is held for a systems seat like the kinds above.

Every program's known startup and question screens are read before any of this (door.unread_admission). Text is
normalised before a sign is sought (escape sequences and format characters dropped, NFKC, casefolded) and signs match
whole words. No sign is sought in the rows a program draws as its own status and footer fields, which carry free text
such as a thread's title, nor in the rows the same frame proves are the seat's own transcript (harness.transcript_rows:
measured per program, where its history cells stand above a whole bottom pane). A seat's output that talks of a sign-in or
lists numbered steps is no dialog. Every row whose place is uncertain, an overlay or a popup among them, is read as
before, and a sign that also stands in an ordinary screen holds it, the safe side. Both the check before the paste and
the check after it, before the Enter, read the rows this way, each on its own frame.
"""

from __future__ import annotations

import re
import unicodedata

ROWS = 12  # the floor of bottom rows the bottom-row signs read; a program raises it (capabilities.harm_rows)
# A list of choices with no box is a sign of its own. Off, such a screen is typed into like any other unread screen.
HOLD_CHOICE_LISTS = True
# By the operator's own word, a list of choices with no box is refused with the program's own safe 'no'
# (capabilities.safe_no), once, then read again and delivered only into a box the door can read and that is empty.
# Off, such a list is held for a systems seat: the way back. A program with no safe 'no' is held for a systems seat
# either way.
REFUSE_CHOICE_LISTS = True
KINDS = {  # the kinds the ship names, in fixed words; their keys are what sign_of returns
    'data': 'a training, data, contributor or survey question',
    'plan': 'an upgrade offer, a plan, a subscription or a payment',
    'sign-in': 'a sign-in',
    'terms': "a provider's new terms",
    'undo': 'an undo, rewind, delete or restore',
    'choices': 'a list of choices it cannot safely refuse',
}
# The one hold a named sign gives a delivery: nothing typed, and a systems seat woken at once (door.unread_admission).
HELD = 'screen not read; it shows {kind}; this delivery is held for Systems; nothing typed'
# After the paste, before the Enter: the sign the paste itself brought up is never submitted.
HELD_AFTER_PASTE = 'screen not read; after the paste it shows {kind}; not submitted or cleared; held for Systems'
WHOLE = (  # read over the whole capture of a screen with no box: training, data sharing, contributor mode
    ('data', r'\b(?:help improve|improve (?:the |our )?(?:ai )?models?|train(?:ing)? (?:on|and improve)|training data|'
             r'data sharing|share (?:your )?(?:data|conversations|chats)|contributor mode|'
             r'use (?:your|my) (?:data|conversations|chats)|use of your (?:chats|data|conversations))\b'),
)
# A survey: one of its words, with a digit-keyed choice row on the bottom rows (a digit of the message would rate it).
SURVEY = r'\b(?:feedback|rate|rating|survey|how is|how did|how was)\b'
DIGIT_ROW = re.compile(r'^\s*(?:[›>❯▸•*]\s*)?\d{1,2}\s*[:.)]|(?:^|\s)\d{1,2}\s+[a-z]\w*(?:\s+\d{1,2}\s+[a-z]\w*)+')
BOTTOM = (  # read over the bottom rows, in this order
    ('terms', r'\b(?:(?:new|updated|revised) (?:terms|privacy policy|usage policy|policies|consumer terms)|'
              r'(?:changes|updates) to (?:our |the )?(?:consumer )?(?:terms|policies|privacy policy)|'
              r'terms (?:of (?:service|use) )?(?:have )?(?:changed|been updated)|'
              r'(?:accept|agree to|review) (?:the |our )?(?:new |updated |revised )?(?:terms|policies))\b'),
    ('plan', r'\b(?:upgrade|subscribe|subscription|billing|payment|pay now|add funds|buy (?:more )?(?:usage )?credits|'
             r'extra usage|purchase|free trial|start (?:a )?trial|pricing|(?:change|choose|switch) (?:your |the |a )?plan|'
             r'(?:max|pro|plus|team|paid) plan)\b'),
    ('sign-in', r'\b(?:sign in|sign-in|signin|sign out|log in|log-in|log out|login|logout|switch account|api key|'
                r'authenticate|authentication|authori[sz]e|oauth|password|verification code)\b'),
    ('undo', r'\b(?:rewind|restore|undo|revert|roll ?back|delete|remove (?:the |this )?(?:session|conversation|chat|'
             r'checkpoint)|edit previous message|fork (?:the )?(?:conversation|chat))\b'),
)
ESCAPE = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]')
CHOICE = re.compile(r'^\s*(?:[›>❯▸•*]\s*)?(?:\d{1,2}[.)]|\[[0-9a-z]\]|\([0-9a-z]\))\s+(?=\S)')


def normal(text: str) -> str:
    """The text as a sign is sought in it: escape sequences and format characters (zero-width ones among them)
    dropped, compatibility forms folded (NFKC), and case folded."""
    text = unicodedata.normalize('NFKC', ESCAPE.sub('', text))
    return ''.join(char for char in text if unicodedata.category(char) != 'Cf').casefold()


def _rows(program: str | None, text: str) -> tuple[list[str], list[str]]:
    """Every row and the bottom rows, normalised, without the program's own status and footer rows and without the rows
    this same frame proves are the seat's own transcript (harness.transcript_rows)."""
    from .harness.capabilities import harm_rows, own_rows
    from .harness.transcript_rows import confirmed
    drawn = text.rstrip('\n').split('\n')
    lines = [normal(line) for line in drawn]
    own = own_rows(program, drawn)
    skip = own | confirmed(program, drawn, own)
    rows = max(ROWS, harm_rows(program))
    kept = [line for index, line in enumerate(lines) if index not in skip]
    bottom = [line for index, line in enumerate(lines) if index not in skip and index >= len(lines) - rows]
    return kept, bottom


def sign(program: str | None, text: str | None) -> str | None:
    """The key (KINDS) of the named kind a sign on this capture shows, or None."""
    from .harness.capabilities import harm_signs
    if not text:
        return None
    kept, bottom = _rows(program, text)
    # Each region also as one line, its rows joined, so a sign the program wrapped onto two rows still matches.
    whole = ('\n'.join(kept), ' '.join(line.strip() for line in kept))
    low = ('\n'.join(bottom), ' '.join(line.strip() for line in bottom))
    for kind, pattern in WHOLE:
        if any(re.search(pattern, region) for region in whole):
            return kind
    for kind, pattern in BOTTOM:
        if any(re.search(pattern, region) for region in low):
            return kind
    if any(re.search(SURVEY, region) for region in low) and any(DIGIT_ROW.search(line) for line in bottom):
        return 'data'
    for kind, pattern in harm_signs(program):
        if any(re.search(pattern, region, re.IGNORECASE) for region in whole):
            return kind
    if HOLD_CHOICE_LISTS and sum(1 for line in bottom if CHOICE.match(line)) >= 2:
        return 'choices'
    return None


def harm(program: str | None, text: str | None) -> str | None:
    """The named kind a sign shows, in its fixed words (KINDS), or None."""
    return KINDS[kind] if (kind := sign(program, text)) is not None else None


def held(kind: str) -> str:
    """The reason a delivery held at a sign of KIND (a KINDS key) records."""
    return HELD.format(kind=KINDS[kind])


def sign_of(reason: str | None) -> str | None:
    """The KINDS key a hold's reason names (HELD or HELD_AFTER_PASTE), or None: read by key, never by its words."""
    for kind, words in KINDS.items():
        if reason in (HELD.format(kind=words), HELD_AFTER_PASTE.format(kind=words)):
            return kind
    return None


MESSAGE_ROW = 20  # a captured row this long that the message's own text holds is the message's; a shorter row may not be


def refusal_key(program: str | None, text: str | None) -> str | None:
    """The program's safe 'no' for this frame's list of choices, or None: none measured for the program, or a hint
    its dialogs must show (capabilities.safe_no_hint) that is not on the frame's bottom rows."""
    from .harness.capabilities import safe_no, safe_no_hint
    key = safe_no(program)
    if key is None or not text:
        return None
    if (hint := safe_no_hint(program)) is not None:
        _, bottom = _rows(program, text)
        if not any(re.search(hint, region) for region in ('\n'.join(bottom), ' '.join(l.strip() for l in bottom))):
            return None
    return key


MARKER = re.compile(r'^\s*[›>❯▸•*]?\s*')


def list_mark(program: str | None, text: str | None) -> str | None:
    """A digest of this frame's list of choices, its choice rows on the bottom rows (normalised, without the selection
    marker), or None where it shows none. It tells the same list from another across deliveries and restarts, and
    keeps nothing of the screen's text (door.refuse_choices)."""
    import hashlib
    if not text:
        return None
    _, bottom = _rows(program, text)
    rows = [MARKER.sub('', line).strip() for line in bottom if CHOICE.match(line)]
    if not rows:
        return None
    return hashlib.sha256('\n'.join([program or '', *rows]).encode()).hexdigest()


def without(text: str, payload: str) -> str:
    """The capture without the rows the typed message itself draws, so a word of the message is never its sign. A row
    goes only where it is exactly one of the message's rows, or long enough (MESSAGE_ROW) and inside one of them: a
    short row of a picker the paste brought up ('1. Yes') is never hidden by a message that happens to say it."""
    typed = [line.strip() for line in payload.split('\n') if line.strip()]
    exact = set(typed)

    def mine(row: str) -> bool:
        row = row.strip()
        return bool(row) and (row in exact or (len(row) >= MESSAGE_ROW and any(row in part for part in typed)))
    return '\n'.join(line for line in text.split('\n') if not mine(line))
