"""Additional whole-composer wraps: curly quotes measured on Codex 0.166.0, the en dash on Codex 0.177.1."""

import re

from .types import _cells, _textwrap_piece


QUOTES = '‘’“”'
WORD = re.compile(rf'[A-Za-z]+(?:([{QUOTES}])[A-Za-z]+)?(?= |$)')


def _quoted_piece(line: str, at: int) -> int:
    """Known word width after one separator, in the two measured quote contexts."""
    if line[at:at + 1] != ' ':
        return 0
    word = WORD.match(line, at + 1)
    if not word:
        return 0
    ends_in_quote = at >= 2 and line[at - 1] in QUOTES and line[at - 2].isascii() and line[at - 2].isalpha()
    return len(word[0]) if ends_in_quote or word[1] else 0


def matches(text: str, shown: str | None, columns: int) -> bool:
    """Match literal rows with measured breaks, independently of painted padding.

    This supplements the ordinary comparison only when a measured curly quote
    boundary is necessary. Each logical line still needs its own rows and the
    editor's extra blank row after a hard line that fills its columns.
    """
    if not shown or columns < 1 or not any(quote in text for quote in QUOTES):
        return False
    lines = text.rstrip('\n').split('\n')
    if any(line.endswith(' ') for line in lines):
        return False
    rows = iter(shown.rstrip('\n').split('\n'))
    related_to_quote = False
    for index, line in enumerate(lines):
        at = 0
        for raw in rows:
            row = raw.rstrip(' ')
            filled, painted = _cells(row), _cells(raw)
            if filled is None or painted is None or painted > columns + 1 or filled > columns:
                return False
            if not line.startswith(row, at):
                return False
            at += len(row)
            if at == len(line):
                if index < len(lines) - 1 and filled == columns:
                    edge_blank = next(rows, None)
                    if edge_blank is None or edge_blank.strip(' ') or len(edge_blank) > columns + 1:
                        return False
                break
            if not row:
                return False
            next_char = line[at]
            if next_char != ' ':
                following = _cells(next_char)
                if following is None or filled + following <= columns:
                    return False
                continue
            end = at
            while end < len(line) and line[end] == ' ':
                end += 1
            spaces = end - at
            known = _textwrap_piece(line, end)
            if not known or filled + spaces + known <= columns:
                piece = _quoted_piece(line, at) if spaces == 1 else 0
                if not piece or filled + 1 + piece <= columns:
                    return False
                related_to_quote = True
            at = end
        else:
            return False
    return related_to_quote and next(rows, None) is None


EN_DASH = '\u2013'
STAND_IN = '|'  # one cell and class BA in the established table, as unicode-linebreak 0.1.5 classes U+2013


def en_dash_matches(text: str, shown: str | None, columns: int) -> bool:
    """Codex 0.177.1's whole composer where a row breaks directly after an en dash.

    Measured twice on 0.177.1 at 316 text columns (the same frame, two pastes): a row ended
    directly after U+2013 between two digits, with no space, because the next piece did not fit.
    unicode-linebreak 0.1.5 gives U+2013 the class BA, which allows a break after it; the established table
    has no class for it, so the ordinary comparison refuses that break. Here each en dash stands in as '|',
    the established table's one-cell BA, and the ordinary first-fit comparison runs unchanged. That is
    one-to-one only where neither side holds a '|' already, so either side holding one refuses. No other
    character gains a class, and the shared table that other programs read is untouched.
    """
    if not shown or type(columns) is not int or columns < 1 or EN_DASH not in text:
        return False
    if STAND_IN in text or STAND_IN in shown:
        return False
    from .codex import EditorBox
    return EditorBox(text.replace(EN_DASH, STAND_IN), textwrap_ascii=True).matches(
        shown.replace(EN_DASH, STAND_IN), columns)
