"""The rows of an unread frame that are the seat's own transcript, proved by that same frame (unread_screen).

Measured for Codex alone (codex_rows below); every other program confirms none, and its signs are read as before.

Where the door cannot read a Codex screen, it seeks a sign of a kind the ship names on the frame's rows. The seat's
own output stands on those rows too, and can carry the same words: a sign-in, a restore, a numbered list. Such a row
is not a dialog, and is never read for a sign, but only where the frame itself proves that it is transcript. Every
other row, an overlay, a popup, anything whose place is uncertain, is read as before, so a sign there still holds.

The proof, from the forms Codex draws (tui history cells and bottom pane: 0.177.1's source, and 0.180.0's frames of
the morning of 30 December 2026):

- The bottom pane is drawn whole. The composer's first row starts at column 0 with '› ', and is the last such row.
  Below it come only its own draft's later rows (indented), blank rows, and then the program's own status row
  (capabilities.own_rows, or the composer status form the Codex reader measured, which a display name with a space
  such as GPT-6.3 Astra takes). An approval, a list
  of choices, a sign-in or any other view the bottom pane shows in the composer's place breaks this: no row is then
  confirmed.
- Above the composer, a history cell starts at column 0 with '• ' (an agent message, a command it ran, its working
  row) or with '› ' (a message the seat was given, drawn as its own cell above the composer: since a view in the
  composer's place breaks the proof above, every such row above a proven composer is history). Its later rows,
  wrapped text, a list and its nested items, a command and its output, are indented by at least two spaces. A row
  that starts at column 0 with anything else ends the cell and is not confirmed, and neither is any row above the
  first cell on the frame, whose cell may have begun off the screen. A row at column 0 whose mark is followed by a
  choice's key ('› 1. ', '› [a] ') is a list of choices' selected row, never a cell: it ends the cell, and neither it
  nor the indented choices under it are confirmed, so the list is read as before.

Only those cell rows are confirmed. The composer row itself and every row below it are read as before.
"""

from __future__ import annotations

import re

BULLET = '• '  # a history cell's first row, at column 0
COMPOSER = '› '  # the composer's first row, at column 0
INDENT = '  '  # a history cell's later rows
# A row at column 0 whose text after its mark is a choice's key ('› 1. Yes', '• [a] No'): the selected row of a list of
# choices, never a cell's first row, so it ends the cell and neither it nor the rows under it are confirmed.
CHOICE_ROW = re.compile(r'^[›•] (?:\d{1,2}[.)]|\[[0-9a-z]\]|\([0-9a-z]\))\s', re.IGNORECASE)


def _status(line: str) -> bool:
    """The composer's status row in a form the Codex reader measured (codex._COMPOSER_STATUS: a model's display name,
    spaces and all, as GPT-6.3 Astra draws, then its effort and the fast tier where it shows), beside the program's own
    status rows (capabilities.own_rows), whose form does not take a display name with a space."""
    from .codex import _COMPOSER_STATUS
    return bool(_COMPOSER_STATUS.match(line))


def _composer(line: str) -> bool:
    return line.startswith(COMPOSER) or line.rstrip() == COMPOSER.rstrip()


def confirmed(program: str | None, lines: list[str], own: set[int]) -> set[int]:
    """The rows of this frame confirmed as the seat's own transcript, for ``program``: none but where it is measured."""
    return codex_rows(lines, own) if program == 'codex' else set()


def codex_rows(lines: list[str], own: set[int]) -> set[int]:
    """The indices of ``lines`` (one captured frame, as drawn) that are confirmed as the seat's own transcript, given
    the indices of the program's own status and footer rows (``own``). Empty where the frame proves nothing."""
    composers = [index for index, line in enumerate(lines) if _composer(line)]
    if not composers:
        return set()
    composer = composers[-1]
    after = composer + 1
    while after < len(lines) and lines[after].strip() and lines[after].startswith(INDENT) and after not in own:
        after += 1  # the composer's own draft, wrapped or pasted onto more rows
    below = next((index for index in range(after, len(lines)) if lines[index].strip()), None)
    if below is None or (below not in own and not _status(lines[below])):
        return set()  # the bottom pane is not proved whole: something other than its status row follows the composer
    rows, open_cell = set(), False
    for index in range(composer):
        line = lines[index]
        if CHOICE_ROW.match(line):
            open_cell = False  # a list of choices' selected row: read as before, with the choices under it
            continue
        if line.startswith(BULLET) or _composer(line):
            open_cell = True  # an agent's cell, or a message the seat was given, above the proven composer
        elif not line.strip():
            continue  # a blank row inside or between cells holds no sign
        elif not line.startswith(INDENT):
            open_cell = False  # a row at column 0 that is not a cell's first row: not transcript, and it ends the cell
            continue
        if open_cell:
            rows.add(index)
    return rows
