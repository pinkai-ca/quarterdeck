"""Static source readers. Resolve imports, never import the target or evaluate expressions."""
from __future__ import annotations

import ast
from collections import defaultdict
from importlib.util import resolve_name

from .selection_imports import is_test, module_names


def names(expr, bindings):
    if isinstance(expr, ast.Name):
        return bindings.get(expr.id, set())
    if isinstance(expr, ast.Attribute):
        return {f'{base}.{expr.attr}' for base in names(expr.value, bindings)}
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == 'getattr' and expr.args:
        return names(expr.args[0], bindings)
    return set()


def bind(target, value, bindings):
    if isinstance(target, ast.Name):
        bindings[target.id].update(names(value, bindings))
    elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (ast.Tuple, ast.List)):
        for item, part in zip(target.elts, value.elts):
            bind(item, part, bindings)


def scope(body):
    # A local import in another function must not redirect a reader with the same alias.
    pending = list(reversed(body))
    while pending:
        node = pending.pop()
        yield node
        # Defaults, bases and decorators are evaluated in the enclosing scope.
        nested = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        pending.extend(child for child in reversed(list(ast.iter_child_nodes(node)))
                       if not nested or not isinstance(child, ast.stmt))


def readers(body, package, outer, warn):
    nodes = list(scope(body))
    bindings = defaultdict(set)
    for node in nodes:
        if isinstance(node, ast.Import):
            for item in node.names:
                root = item.name.partition('.')[0]
                bindings[item.asname or root].add(item.name if item.asname else root)
        elif isinstance(node, ast.ImportFrom):
            try:
                parent = resolve_name('.' * node.level + (node.module or ''), package)
            except ImportError:
                warn(node.lineno, 'unresolved relative import')
                continue
            for item in node.names:
                bindings[item.asname or item.name].add(f'{parent}.{item.name}')
    for key, values in outer.items():
        bindings.setdefault(key, values.copy())
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from readers(node.body, package, bindings, warn)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                bind(target, node.value, bindings)
        elif isinstance(node, ast.For) and isinstance(node.iter, (ast.List, ast.Tuple, ast.Set)):
            for value in node.iter.elts:
                bind(node.target, value, bindings)
        elif isinstance(node, ast.Call) and 'inspect.getsource' in names(node.func, bindings):
            arg = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == 'object'), None)
            targets = names(arg, bindings)
            if not targets:
                # A helper can receive a function from a parameter table. Keep the
                # possible local imports and say explicitly that this is an estimate.
                warn(node.lineno, 'unresolved inspect.getsource target, considering local imports')
                targets = set().union(*bindings.values())
            yield node.lineno, targets


def inspected(before, after, changed, blobs, *, all_readers=False):
    """Read both versions of a surviving test. Match the longest local module prefix on each side."""
    found, warnings = set(), set()
    for side, entries in (('base', before), ('tip', after)):
        modules = defaultdict(set)
        for path in entries:
            if path.endswith('.py'):
                for name in module_names(path):
                    modules[name].add(path)
        for path, (_, blob) in entries.items():
            if blob not in blobs or not is_test(path) or path not in after or not after[path][0].startswith('100'):
                continue

            def warn(line, message):
                warnings.add(f'{side} {path}:{line} {message}')

            try:
                tree = ast.parse(blobs[blob].decode('utf-8-sig'))
            except (SyntaxError, UnicodeError, ValueError, RecursionError) as error:
                warn(getattr(error, 'lineno', None) or 0, 'cannot parse possible inspect.getsource reader')
                if all_readers:
                    found.add(path)
                continue
            package = module_names(path)[0].rpartition('.')[0]
            for line, targets in readers(tree.body, package, {}, warn):
                if all_readers:
                    found.add(path)
                local = set()
                for target in targets:
                    key = target
                    while key and key not in modules:
                        key = key.rpartition('.')[0]
                    if key:
                        local.update(modules[key])
                if not local:
                    warn(line, 'inspect.getsource target outside known modules')
                if local & changed:
                    found.add(path)
    return found, warnings


# The reader stamp test checks every import of a stamped module, and no getsource reader points at it: a change to any
# file of a reader or attribution stamp set requires it by name.
STAMP_SOURCE = 'src/quarterdeck/harness/reader_stamp.py'
STAMP_TEST = 'tests/unit/test_reader_stamp.py'
STAMP_PACKAGE = 'src/quarterdeck/'
STAMP_SETS = ('MODULES', 'ATTRIBUTION')
STAMP_REASON = 'the change touches a reader or attribution stamp set'


def stamp_sets(data: bytes) -> set[str]:
    """Every file of reader_stamp's MODULES and ATTRIBUTION, read without evaluating it: each string ending in .py in
    those two assignments and in the module-level assignments they name, as repository paths. ValueError where either
    set is missing."""
    values = {}
    for node in ast.parse(data.decode('utf-8-sig')).body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        for target in targets:
            if isinstance(target, ast.Name) and node.value is not None:
                values[target.id] = node.value
    if missing := [name for name in STAMP_SETS if name not in values]:
        raise ValueError('no ' + ' or '.join(missing))
    found, seen, pending = set(), set(), list(STAMP_SETS)
    while pending:
        name = pending.pop()
        if name in seen or name not in values:
            continue
        seen.add(name)
        for node in ast.walk(values[name]):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.endswith('.py'):
                found.add(STAMP_PACKAGE + node.value)
            elif isinstance(node, ast.Name):
                pending.append(node.id)
    return found


def stamp_touched(before, after, changed, read):
    """The changed files of a stamp set on either side, sorted, and warnings; empty where the tip has no stamp test.
    read(blob) gives a blob's bytes. Where a side's sets cannot be read, every changed package file counts."""
    if STAMP_TEST not in after:
        return [], set()
    stamped, warnings = {STAMP_SOURCE}, set()
    for side, entries in (('base', before), ('tip', after)):
        if STAMP_SOURCE not in entries:
            continue
        mode, blob = entries[STAMP_SOURCE]
        try:
            if not mode.startswith('100'):
                raise ValueError('not a regular file')
            stamped |= stamp_sets(read(blob))
        except (SyntaxError, UnicodeError, ValueError, RecursionError) as error:
            warnings.add(f'{side} {STAMP_SOURCE}: stamp sets unreadable ({error.__class__.__name__}); '
                         'every changed package file counts')
            stamped |= {path for path in changed if path.startswith(STAMP_PACKAGE)}
    return sorted(changed & stamped), warnings


def stamp_line(touched, shown=5) -> str:
    names = ', '.join(touched[:shown]) + (f' and {len(touched) - shown} more' if len(touched) > shown else '')
    return f'{STAMP_TEST} required: {STAMP_REASON} ({names})'
