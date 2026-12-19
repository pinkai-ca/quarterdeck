"""Additional whole-composer wraps: curly quotes measured on Codex 0.166.0, and Codex 0.177.1 on its pinned line-break table."""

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


def table_matches(text: str, shown: str | None, columns: int) -> bool:
    """Codex 0.177.1's whole composer, compared first fit on its pinned line-break table.

    Codex 0.177.1 wraps its composer over textwrap 0.16.2's word boundaries, which come from unicode-linebreak 0.1.5
    (codex_linebreak_0177, the crate's own table, checked by digest). Measured twice: a row ended directly after
    U+2013 between two digits, class BA there, because the next piece did not fit. The established class table that
    other programs' comparisons read has no class for it, so the ordinary comparison refused. Here each logical line
    is compared as the ordinary first-fit comparison compares it, and the editor's extra row after a hard line that
    fills its columns stays, but every word boundary is the table's. Widths stay with _cells: a line holding any
    character whose width it cannot prove holds, as does a table that is unavailable.
    """
    from .codex_linebreak_0177 import word_starts
    if not shown or type(columns) is not int or columns < 1:
        return False
    lines = text.rstrip('\n').split('\n')
    if any(line.endswith(' ') or any(_cells(char) is None for char in line) for line in lines):
        return False
    starts = [word_starts(line) for line in lines]
    if any(found is None for found in starts):
        return False
    rows = shown.rstrip('\n').split('\n')
    at = 0
    for index, (line, breaks) in enumerate(zip(lines, starts)):
        begin = at
        while at < len(rows):
            at += 1
            if _line_matches(line, rows[begin:at], columns, breaks):
                break
            if not rows[at - 1].strip(' '):
                return False
        else:
            return False
        if index < len(lines) - 1 and _cells(rows[at - 1].rstrip(' ')) == columns:
            if at >= len(rows) or rows[at].strip(' '):
                return False
            at += 1  # the editor's one extra row after a hard line that fills its columns
    return at == len(rows)


def _line_matches(line: str, painted: list[str], columns: int, breaks: list[int]) -> bool:
    """One logical line against its rows: the ordinary first-fit rules (types._box_matches, textwrap path, no slack),
    with the table's word boundaries."""
    if any(len(row) - len(row.rstrip(' ')) > columns + 1 for row in painted):
        return False  # more than a pane's padding is not a supported layout
    rows = [row.rstrip(' ') for row in painted]
    pos = 0
    for index, row in enumerate(rows):
        if not line.startswith(row, pos):
            return False
        pos += len(row)
        if index == len(rows) - 1:
            return pos == len(line)
        width = _cells(row)
        if width is None or width > columns:
            return False
        following = _cells(line[pos:pos + 1])
        if following and width + following > columns and line[pos:pos + 1] != ' ':
            continue  # a full row breaks at any character
        spaces = len(line) - pos - len(line[pos:].lstrip(' '))
        start = pos + spaces
        if start not in breaks:
            return False
        end = next(stop for stop in breaks if stop > start) if start < len(line) else start
        piece = _cells(line[start:end].rstrip(' '))
        if piece and width + spaces + piece > columns:
            pos = start  # the separating spaces hang off the rendered row
            continue
        return False
    return False
