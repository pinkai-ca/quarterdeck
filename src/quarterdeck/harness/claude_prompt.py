"""Claude Code's permission prompt as the door reads it twice: its auto-block countdown ticks between the two reads.

2.1.331 (chunk-8qrqaw7x.js, g6e; its glyph is chunk-hcc9rk10.js's "\\u26A0"): a permission prompt with a deadline
re-renders this one warning row every second, above "Do you want to proceed?". The coarse "about N minutes" form does
not tick and so never differs between two reads. Screen reading only: no record is interpreted here.
"""
import re

AUTO_BLOCK_LEAD = '⚠ Claude Code will automatically block this request in '
AUTO_BLOCK_TAIL = ', to avoid holding up an unattended session'
AUTO_BLOCK_ROW = re.compile(r'(\s*' + re.escape(AUTO_BLOCK_LEAD) + r')(\d+):([0-5]\d)(.*)')


def countdown_tick(first: str, second: str) -> bool:
    """Two reads of one screen are one frame when they differ only in the auto-block countdown of its permission
    prompt, in its measured form and place, and that countdown went down by exactly one second. The row's start,
    indent and tail (its whole measured tail, or the start of it where the row wraps) and every other row must be
    the same; a countdown gone, moved, grown or in another form refuses, as does any second change."""
    before, after = first.split('\n'), second.split('\n')
    if len(before) != len(after):
        return False
    changed = [index for index, (one, two) in enumerate(zip(before, after)) if one != two]
    if len(changed) != 1:
        return False
    rows = [AUTO_BLOCK_ROW.fullmatch(text[changed[0]]) for text in (before, after)]
    if None in rows:
        return False
    (lead, minutes, seconds, tail), (lead2, minutes2, seconds2, tail2) = (row.groups() for row in rows)
    tail = tail.rstrip()
    if (lead, tail) != (lead2, tail2.rstrip()) or not tail or not AUTO_BLOCK_TAIL.startswith(tail):
        return False
    return int(minutes) * 60 + int(seconds) - (int(minutes2) * 60 + int(seconds2)) == 1
