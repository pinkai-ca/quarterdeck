"""Additional whole-composer wraps measured on pi 0.79.0."""

from .types import _pi_wrap


MARKS = '‘’“”–—'
_WIDTHS = str.maketrans(dict.fromkeys(MARKS, 'A'))


def matches(text: str, shown: str | None, columns: int) -> bool:
    """Use measured single cells to find breaks, then compare the original characters."""
    if not shown or columns < 1 or not any(mark in text for mark in MARKS):
        return False
    lines = text.rstrip('\n').split('\n')
    if any(line.endswith(' ') for line in lines):
        return False
    painted = shown.rstrip('\n').split('\n')
    rows = [row.rstrip(' ') for row in painted]
    if any(len(raw) - len(row) > columns + 1 for raw, row in zip(painted, rows)):
        return False
    expected = []
    for line in lines:
        # The measured marks break like ASCII letters. Use that geometry only;
        # the screen still has to show the exact original punctuation.
        layout = _pi_wrap(line.translate(_WIDTHS), columns)
        if layout is None:
            return False
        start = 0
        for span in layout:
            end = start + len(span)
            expected.append(line[start:end].rstrip(' '))
            start = end
    return rows == expected
