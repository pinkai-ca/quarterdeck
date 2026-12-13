"""Claude Code's permission prompt as the door reads it twice: its auto-block countdown ticks between the two reads.

2.1.331 (chunk-8qrqaw7x.js, g6e; its glyph is chunk-hcc9rk10.js's "\\u26A0"): a permission prompt with a deadline
re-renders this one warning row every second, above "Do you want to proceed?". The coarse "about N minutes" form does
not tick and so never differs between two reads. Screen reading only: no record is interpreted here.
"""
import re

AUTO_BLOCK_LEAD = '⚠ Claude Code will automatically block this request in '
AUTO_BLOCK_TAIL = ', to avoid holding up an unattended session'
AUTO_BLOCK_ROW = re.compile(r'( *)(' + re.escape(AUTO_BLOCK_LEAD) + r')(\d+):([0-5]\d)(.*)')
QUESTION = 'Do you want to proceed?'
FIRST_CHOICE = re.compile(r' *(?:[❯>] )? *1\. .+')


def _measured_place(rows, at, indent, tail):
    """The countdown row at AT sits where 2.1.331 draws it: its whole warning on the row, bare or followed by the
    spaces that pad it towards the pane's width in some captured frames, or the warning's start there and exactly its
    rest, at the same indent, on the next row; then one blank row, or the two that every captured 2.1.331 frame shows
    there, the question at the same indent, bare or padded with spaces as captured, and the first choice. Returns
    whether that holds."""
    if tail.rstrip(' ') == AUTO_BLOCK_TAIL:
        after = at + 1
    elif tail and AUTO_BLOCK_TAIL.startswith(tail.rstrip()) and tail.rstrip() != AUTO_BLOCK_TAIL:
        rest = AUTO_BLOCK_TAIL[len(tail.rstrip()):].strip()
        if at + 1 >= len(rows) or not rest or rows[at + 1] != indent + rest:
            return False
        after = at + 2
    else:
        return False
    blanks = 0
    while blanks < 2 and after + blanks < len(rows) and rows[after + blanks] == '':
        blanks += 1
    question = after + blanks
    return (blanks > 0 and question + 1 < len(rows) and rows[question].rstrip(' ') == indent + QUESTION
            and FIRST_CHOICE.fullmatch(rows[question + 1]) is not None)


def countdown_tick(first: str, second: str) -> bool:
    """Two reads of the measured permission prompt are one frame when they differ only in the value of its
    auto-block countdown, at its measured place above the question and choices, and that value went down by exactly
    one second. Every other character of both reads is compared exactly as read, the trailing padding of the
    countdown row and of the question row included, which must be the same in both; a countdown gone, moved, grown,
    wrapped otherwise or in another form refuses, as does any second change."""
    before, after = first.split('\n'), second.split('\n')
    if len(before) != len(after):
        return False
    changed = [index for index, (one, two) in enumerate(zip(before, after)) if one != two]
    if len(changed) != 1:
        return False
    at = changed[0]
    rows = [AUTO_BLOCK_ROW.fullmatch(text[at]) for text in (before, after)]
    if None in rows:
        return False
    (indent, lead, minutes, seconds, tail), (indent2, lead2, minutes2, seconds2, tail2) = (row.groups() for row in rows)
    if (indent, lead, tail) != (indent2, lead2, tail2) or not _measured_place(before, at, indent, tail):
        return False
    return int(minutes) * 60 + int(seconds) - (int(minutes2) * 60 + int(seconds2)) == 1
