"""unicode-linebreak 0.1.5's line breaking, as Codex 0.177.1 pins the crate, for the door's composer comparison.

The data is the crate's own: codex_linebreak_0177_source carries its tables.rs and shared.rs byte for byte, and both
digests are checked before either is read. The constants, the class order, the trie and the pair table are all read
from those texts. The walk is a close port of the crate's lib.rs: break_property (the trie lookup, with its u16
arithmetic) and linebreaks (the pair-table walk with its zero-width-joiner rule). Positions here count characters
where the crate counts bytes. On top of it, textwrap 0.16.2's word boundaries as Codex's default options use them: the
crate's opportunities, less those directly after '-' or a soft hyphen, which textwrap leaves to its HyphenSplitter,
and that splitter's own points after a '-' between two alphanumerics.

A digest that does not match, or a text that does not parse as expected, leaves the table unavailable (None), and
every comparison that needs it holds.
"""

import ast
from functools import lru_cache
import hashlib
import re

from . import codex_linebreak_0177_source as source

SOFT_HYPHEN = '­'
_U16 = 0xFFFF


class _Table:
    def __init__(self, constants, classes, high_start, index, data, pairs):
        self.constants, self.classes = constants, classes
        self.high_start, self.index, self.data, self.pairs = high_start, index, data, pairs
        self.xx = classes.index('Unknown')
        self.zwj = classes.index('ZeroWidthJoiner')

    def property(self, codepoint: int) -> int:
        """break_property, as lib.rs computes it."""
        c = self.constants
        if codepoint < c['BMP_LIMIT']:
            position = (self.index[codepoint >> c['BMP_SHIFT']] + (codepoint & (c['BMP_DATA_BLOCK_LENGTH'] - 1))) & _U16
        elif codepoint < self.high_start:
            bmp_index_length = c['BMP_LIMIT'] >> c['BMP_SHIFT']
            omitted = c['BMP_LIMIT'] >> c['SHIFT_1']
            i1 = codepoint >> c['SHIFT_1']
            i2 = (self.index[i1 + bmp_index_length - omitted]
                  + ((codepoint >> c['SHIFT_2']) & (c['INDEX_2_BLOCK_LENGTH'] - 1))) & _U16
            i3_block = self.index[i2]
            i3_position = (codepoint >> c['SHIFT_3']) & (c['INDEX_3_BLOCK_LENGTH'] - 1)
            if i3_block & 0x8000:
                raise ValueError('18-bit trie index')  # unexpected in the crate too (its debug_assert)
            data_block = self.index[(i3_block + i3_position) & _U16]
            position = (data_block + (codepoint & (c['SMALL_DATA_BLOCK_LENGTH'] - 1))) & _U16
        else:
            return self.xx
        return self.data[position]

    def opportunities(self, text: str) -> list[tuple[int, bool]]:
        """linebreaks: (character position, mandatory) for each break opportunity, the end of the text included."""
        c = self.constants
        allowed, mandatory = c['ALLOWED_BREAK_BIT'], c['MANDATORY_BREAK_BIT']
        state, after_zwj = c['sot'], False
        found = []
        classes = [self.property(ord(char)) for char in text] + [c['eot']]
        for at, kind in enumerate(classes):
            value = self.pairs[state][kind]
            is_mandatory = bool(value & mandatory)
            if value & allowed and (not after_zwj or is_mandatory):
                found.append((at, is_mandatory))
            state, after_zwj = value & ~(allowed | mandatory), kind == self.zwj
        return found


_CONSTANT = re.compile(r'^const (\w+): u(?:8|32) = ([^;]+);$', re.MULTILINE)
_ENUM = re.compile(r'pub enum BreakClass \{([^}]*)\}')
_ALIASES = re.compile(r'use BreakClass::\{([^}]*)\};')


def _value(expression: str, known: dict) -> int:
    """A constant's expression: integers, names already read, +, - and <<, nothing else."""
    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant) and type(node.value) is int:
            return node.value
        if isinstance(node, ast.Name) and node.id in known:
            return known[node.id]
        if isinstance(node, ast.BinOp) and type(node.op) in (ast.Add, ast.Sub, ast.LShift):
            left, right = walk(node.left), walk(node.right)
            return {ast.Add: left + right, ast.Sub: left - right, ast.LShift: left << right}[type(node.op)]
        raise ValueError(f'unexpected constant form: {expression}')
    return walk(ast.parse(expression, mode='eval'))


def _array(text: str, name: str) -> str:
    found = re.search(rf"static {name}: [^=]+= \[(.*?)\];", text, re.DOTALL)
    if found is None:
        raise ValueError(f'{name} not found')
    return found[1]


@lru_cache(maxsize=1)
def table() -> _Table | None:
    """The crate's table, read once; None where a digest or the texts' form is not as expected."""
    tables, shared = source.TABLES_RS, source.SHARED_RS
    if (hashlib.sha256(tables.encode()).hexdigest() != source.TABLES_SHA256
            or hashlib.sha256(shared.encode()).hexdigest() != source.SHARED_SHA256):
        return None
    try:
        constants = {}
        for name, expression in _CONSTANT.findall(shared):
            constants[name] = _value(expression.strip(), constants)
        classes = [word.strip().rstrip(',') for word in _ENUM.search(shared)[1].split('\n')
                   if word.strip() and not word.strip().startswith('//')]
        aliases = {}
        for pair in _ALIASES.search(shared)[1].replace('\n', ' ').split(','):
            if pair.strip():
                full, short = (part.strip() for part in pair.split(' as '))
                aliases[short] = classes.index(full)
        high = re.search(r'const BREAK_PROP_TRIE_HIGH_START: u32 = (\d+);', tables)
        index = [int(item) for item in _array(tables, 'BREAK_PROP_TRIE_INDEX').split(',') if item.strip()]
        data = [aliases[item.strip()] for item in _array(tables, 'BREAK_PROP_TRIE_DATA').split(',') if item.strip()]
        pairs = [[int(item) for item in row.split(',') if item.strip()]
                 for row in re.findall(r'\[([\d,\s]+)\]', _array(tables, 'PAIR_TABLE'))]
        if (high is None or len(classes) != constants['eot'] or len(pairs) < constants['sot'] + 1
                or any(len(row) != len(classes) + 1 for row in pairs)):
            return None
        return _Table(constants, classes, int(high[1]), index, data, pairs)
    except (AttributeError, KeyError, IndexError, TypeError, ValueError):
        return None


def class_name(char: str) -> str | None:
    """The crate's class for one character, by its enum name; None where the table is unavailable."""
    found = table()
    return None if found is None else found.classes[found.property(ord(char))]


def word_starts(line: str) -> list[int] | None:
    """Where textwrap 0.16.2 may start a new row inside one logical line, with Codex's default word separator and
    HyphenSplitter, by character position, the line's end included; None where the table is unavailable, or a '-' that
    the splitter judges stands beside a character this module does not judge (anything but ASCII)."""
    found = table()
    if found is None:
        return None
    starts = {at for at, _ in found.opportunities(line)
              if at == len(line) or line[at - 1:at] not in ('-', SOFT_HYPHEN)}
    for at, char in enumerate(line):
        if char != '-' or at == 0 or at + 1 >= len(line):
            continue
        before, after = line[at - 1], line[at + 1]
        if not (before.isascii() and after.isascii()):
            return None
        if before.isalnum() and after.isalnum():
            starts.add(at + 1)
    return sorted(starts | {len(line)})
