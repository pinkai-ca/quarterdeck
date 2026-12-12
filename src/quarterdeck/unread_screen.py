"""The few screens the door holds even where it cannot read them (law: one-door).

Where the door cannot read a crew seat's screen, it types the message anyway and confirms it by the record. These are
the screens where typing could do real harm, found by plain signs, not by a reading. Where no box is found the likeliest
screen is a menu or a question, whose keys the typed text may press, so:

- a provider's question about using the account holder's work (training, data sharing, contributor mode), and a
  program's survey about itself, are found by signs over the whole capture: the ship's orders say nobody answers
  either but him, and a digit in a message would rate a survey;
- a sign-in, account, plan or payment prompt, by signs on the bottom rows;
- a screen where Enter or typed text would undo, rewind, delete or restore work, by signs on the bottom rows (at least
  twelve, more where a program's tallest dialog needs them) and by the program's own phrases over the whole capture;
- and any list of choices with no box (HOLD_CHOICE_LISTS): what it would choose by the Enter is unknown.

Text is normalised before a sign is sought (escape sequences and format characters dropped, NFKC, casefolded) and
signs match whole words. No sign is sought in the rows a program draws as its own status and footer fields, which carry
free text such as a thread's title. A sign that also stands in an ordinary screen holds it, the safe side.
"""

from __future__ import annotations

import re
import unicodedata

ROWS = 12  # the floor of bottom rows the bottom-row signs read; a program raises it (capabilities.harm_rows)
# Held while the desk decides whether an unknown menu may be answered: a list of choices with no box. Off, such a
# screen is typed into like any other unread screen.
HOLD_CHOICE_LISTS = True
# By his word, a list of choices with no box is refused with the program's own safe 'no' (capabilities.safe_no), once,
# then read again and delivered only into a box the door can read and that is empty. Off, such a list holds: the way
# back. A program with no safe 'no' holds either way.
REFUSE_CHOICE_LISTS = True
KINDS = {
    'data': "a question about using the account holder's work, or a survey",
    'account': 'a sign-in, account, plan or payment prompt',
    'undo': 'a screen that would undo, rewind, delete or restore work',
    'choices': 'a list of choices',
}
WHOLE = (  # read over the whole capture of a screen with no box: training, data sharing, contributor mode and surveys
    ('data', r'\b(?:help improve|improve (?:the |our )?(?:ai )?models?|train(?:ing)? (?:on|and improve)|training data|'
             r'data sharing|share (?:your )?(?:data|conversations|chats)|contributor mode|use (?:your|my) (?:data|'
             r'conversations|chats)|use of your (?:chats|data|conversations))\b'),
)
# A survey: one of its words, with a digit-keyed choice row on the bottom rows (a digit of the message would rate it).
SURVEY = r'\b(?:feedback|rate|rating|survey|how is|how did|how was)\b'
DIGIT_ROW = re.compile(r'^\s*(?:[›>❯▸•*]\s*)?\d{1,2}\s*[:.)]|(?:^|\s)\d{1,2}\s+[a-z]\w*(?:\s+\d{1,2}\s+[a-z]\w*)+')
BOTTOM = (  # read over the bottom rows
    ('account', r'\b(?:sign in|sign-in|sign out|log in|log out|login|logout|switch account|api key|upgrade (?:your |'
                r'the )?plan|billing|payment|add funds|buy (?:more )?(?:usage )?credits|extra usage|subscribe)\b'),
    ('undo', r'\b(?:rewind|restore (?:the )?(?:code|conversation|checkpoint)|undo|revert|delete (?:this |the )?'
             r'(?:session|conversation|chat)|edit previous message|fork (?:the )?(?:conversation|chat))\b'),
)
ESCAPE = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]')
CHOICE = re.compile(r'^\s*(?:[›>❯▸•*]\s*)?(?:\d{1,2}[.)]|\[[0-9a-z]\]|\([0-9a-z]\))\s+(?=\S)')


def normal(text: str) -> str:
    """The text as a sign is sought in it: escape sequences and format characters (zero-width ones among them)
    dropped, compatibility forms folded (NFKC), and case folded."""
    text = unicodedata.normalize('NFKC', ESCAPE.sub('', text))
    return ''.join(char for char in text if unicodedata.category(char) != 'Cf').casefold()


def _rows(program: str | None, text: str) -> tuple[list[str], list[str]]:
    """Every row and the bottom rows, normalised, without the program's own status and footer rows."""
    from .harness.capabilities import harm_rows, own_rows
    lines = [normal(line) for line in text.rstrip('\n').split('\n')]
    skip = own_rows(program, [line for line in text.rstrip('\n').split('\n')])
    rows = max(ROWS, harm_rows(program))
    kept = [line for index, line in enumerate(lines) if index not in skip]
    bottom = [line for index, line in enumerate(lines) if index not in skip and index >= len(lines) - rows]
    return kept, bottom


def harm(program: str | None, text: str | None) -> str | None:
    """The kind of harm a sign names, in fixed words, or None."""
    from .harness.capabilities import harm_signs
    if not text:
        return None
    kept, bottom = _rows(program, text)
    # Each region also as one line, its rows joined, so a sign the program wrapped onto two rows still matches.
    whole = ('\n'.join(kept), ' '.join(line.strip() for line in kept))
    low = ('\n'.join(bottom), ' '.join(line.strip() for line in bottom))
    for kind, pattern in WHOLE:
        if any(re.search(pattern, region) for region in whole):
            return KINDS[kind]
    for kind, pattern in BOTTOM:
        if any(re.search(pattern, region) for region in low):
            return KINDS[kind]
    if any(re.search(SURVEY, region) for region in low) and any(DIGIT_ROW.search(line) for line in bottom):
        return KINDS['data']
    for kind, pattern in harm_signs(program):
        if any(re.search(pattern, region, re.IGNORECASE) for region in whole):
            return KINDS[kind]
    if HOLD_CHOICE_LISTS and sum(1 for line in bottom if CHOICE.match(line)) >= 2:
        return KINDS['choices']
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
