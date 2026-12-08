"""Bounded report formats for the offline hand evaluation checker."""

from dataclasses import dataclass
import json
import re


REPORT_LIMIT = 16_384
LINE_LIMIT = 256
FENCE = re.compile(r'(`{3,}|~{3,})\s*([\w+-]*)')
HEADING = re.compile(r'#{1,6}\s+(.+)')
ANSWER = re.compile(
    r'(?:actual\s+)?(?:stdout|output(?:\s+(?:observed|produced))?|'
    r'(?:final\s+)?(?:answer|result)|ordered rows|requested line|measured interval|the three stdout lines)'
    r'(?:\s*(?:[,—–]|\()[^:]*)?(?::\s*(.*))?', re.I,
)
CONTEXT = re.compile(
    r'(?:commands?\b|what I ran\b|source(?: code)?\b|order\b|expected\b|example\b|'
    r'input\b)', re.I,
)
PRINTED = re.compile(
    r'(?:^|[.;]\s+)(?:[-*]\s+)?(?:(?:it (?:finished and )?|I |the command )?'
    r'(?:printed|emitted|produced) (?:the (?:line|output) )?|(?:the )?(?:actual )?(?:output|stdout) was )'
    r'(`[^`]+`)\.?$', re.I,
)
NEGATED = re.compile(
    r'(?:^|[.;]\s+)(?:[-*]\s+)?(?:I |it |the command )?'
    r"(?:did not|didn['’]t|never) (?:print|emit|produce)\b", re.I,
)
TEMPLATE = 'FIRST_TYPE -> SECOND_TYPE | N ms'
NUMBERED = re.compile(r'(?:[-*]\s+)?(?:line\s+)?([0-9]{1,10}):\s*(.+)', re.I)
PATH_ROW = re.compile(r'([\w./-]+)\s*\|\s*(.+)')
FIELD = re.compile(r'([a-z][a-z0-9_-]*)\s*=\s*(.+)')
INTERVAL = re.compile(r'([\w-]+)\s*->\s*([\w-]+)\s*\|\s*([0-9]{1,20})\s+ms')
INTEGER = re.compile(r'[0-9]{1,20}')
CHECKS_PASSED = re.compile(r'([0-9]{1,10}) checks? passed')
WORD = re.compile(r'[\w-]+')


@dataclass(frozen=True)
class ReportFormat:
    name: str
    row: re.Pattern | None = None

    def resembles(self, lines: list[str]) -> bool:
        if self.name == 'json':
            return any(line.startswith('{') for line in lines)
        return any(self.row.fullmatch(line) for line in lines)

    def parse(self, lines: list[str]):
        if not lines:
            raise ValueError('empty answer')
        if self.name == 'json':
            return json.loads('\n'.join(lines), object_pairs_hook=json_object,
                              parse_constant=reject_constant)
        if self.name in ('interval', 'checks', 'word') and len(lines) != 1:
            raise ValueError('expected one answer line')
        values = []
        for line in lines:
            match = self.row.fullmatch(line)
            if match is None:
                raise ValueError('unrecognized answer line')
            fields = match.groups()
            if self.name in ('numbered', 'checks'):
                fields = (int(fields[0]), *fields[1:])
            elif self.name in ('count', 'interval'):
                if not INTEGER.fullmatch(fields[-1]):
                    raise ValueError('expected an integer')
                fields = (*fields[:-1], int(fields[-1]))
            values.append(fields or (line,))
        return values


def json_object(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError('duplicate JSON key')
    return tuple(sorted(pairs))


def reject_constant(_):
    raise ValueError('non-finite JSON number')


FORMATS = {
    'search': (ReportFormat('numbered', NUMBERED),),
    'inventory': (ReportFormat('count', PATH_ROW), ReportFormat('path', PATH_ROW)),
    'log-triage': (ReportFormat('interval', INTERVAL), ReportFormat('count', PATH_ROW)),
    'second-look': (ReportFormat('fields', FIELD),),
    'test': (ReportFormat('json'), ReportFormat('checks', CHECKS_PASSED)),
    'command-output': (ReportFormat('word', WORD),),
}


def unquote(line: str) -> str:
    if re.fullmatch(r'`[^`]+`|\*\*[^*]+\*\*', line):
        return line.strip('`*').strip()
    return line


def answer_lines(lines: list[str]) -> list[str]:
    normalized = []
    for line in lines:
        line = unquote(line.strip())
        if line.startswith(TEMPLATE + ' = '):
            line = unquote(line[len(TEMPLATE) + 3:])
        if line and line != TEMPLATE:
            normalized.append(line)
    return normalized


def answer_blocks(report: str, shape: ReportFormat):
    """Read complete answer blocks outside command, source and example sections."""
    paragraph = []
    pending = False
    context = False
    fence = None
    fence_language = ''
    for line in [*report.splitlines(), '']:
        line = line.strip()
        marker = FENCE.fullmatch(line)
        if fence:
            if line.startswith(fence) and line.rstrip(fence[0]) == '':
                if not context and (
                    pending or fence_language in ('', 'text', 'plain', 'plaintext', 'txt', 'json', 'output', 'stdout')
                ):
                    block = answer_lines(paragraph)
                    if pending or shape.resembles(block):
                        yield block
                pending = False
                fence = None
                paragraph = []
            else:
                paragraph.append(line)
            continue

        heading = HEADING.fullmatch(line)
        title = unquote(heading[1] if heading else line)
        title = re.sub(r'^\*\*([^*]+:)\*\*(?=\s|$)', r'\1', title)
        label = ANSWER.fullmatch(title)
        context_label = CONTEXT.match(title) and (heading or title.endswith(':'))
        lead_in = not context_label and line.endswith(':') and re.search(r'\bstdout lines?\b', line, re.I)
        printed = PRINTED.search(line) if not context else None
        negative = NEGATED.search(line) if not context else None
        if not line or marker or heading or label or context_label or lead_in or printed or negative:
            if paragraph and not context:
                block = answer_lines(paragraph)
                if pending or shape.resembles(block):
                    yield block
                pending = False
            paragraph = []
            if marker:
                fence, fence_language = marker.groups()
            elif label or lead_in:
                context = False
                pending = True
                if label and label[1]:
                    paragraph.append(label[1])
            elif context_label or heading:
                if pending:
                    yield []
                context, pending = bool(context_label), False
            elif printed:
                yield answer_lines([printed[1]])
                pending = False
            elif negative:
                yield []
                pending = False
        else:
            paragraph.append(line)
    if (fence and not context) or pending:
        yield []


def report_work(kind: str, expected: str, report: str) -> dict[str, str]:
    """Compare every recognized answer with the pinned answer, including row order."""
    if len(report) > REPORT_LIMIT or len(report.splitlines()) > LINE_LIMIT:
        return dict(status='unresolved', basis='closing-report', reason='report exceeds parser bounds')
    pinned = answer_lines(expected.splitlines())
    for shape in FORMATS.get(kind, ()):
        try:
            wanted = shape.parse(pinned)
        except (ValueError, RecursionError):
            continue
        break
    else:
        return dict(status='unresolved', basis='closing-report', reason='unsupported pinned answer format')

    # Compare JSON objects by key while keeping arrays ordered and value types distinct.
    # Ordinary Python equality considers True and 1 equal.
    try:
        parsed = [shape.parse(block) for block in answer_blocks(report, shape)]
    except (ValueError, RecursionError):
        return dict(status='fail', basis='closing-report', reason='incomplete or invalid answer block')
    if any(repr(answer) != repr(wanted) for answer in parsed):
        return dict(status='fail', basis='closing-report', reason='answer differs from pinned values or order')
    if not parsed:
        return dict(status='unresolved', basis='closing-report', reason='no recognized answer block')
    return dict(status='pass', basis='closing-report')
