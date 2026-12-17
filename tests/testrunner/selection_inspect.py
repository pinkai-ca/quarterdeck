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
