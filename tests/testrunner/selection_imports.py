"""Static local imports in two trees. No module loading, execution or pytest collection."""
from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass, field
from importlib.util import resolve_name
from pathlib import PurePosixPath


def is_test(path: str) -> bool:
    name = path.rsplit('/', 1)[-1]
    return path.startswith('tests/') and name.endswith('.py') and (name.startswith('test_') or name.endswith('_test.py'))


def module_names(path: str) -> tuple[str, ...]:
    name = path.removeprefix('src/')[:-3].replace('/', '.').removesuffix('.__init__')
    if name == 'tests.testrunner' or name.startswith('tests.testrunner.'):
        return name, name.removeprefix('tests.')
    return (name,)


@dataclass(frozen=True)
class Reference:
    line: int
    name: str
    children: tuple[str, ...] = ()
    kind: str = 'import'
    package: str | None = '__package__'


@dataclass
class Source:
    references: list[Reference] = field(default_factory=list)
    strings: set[str] = field(default_factory=set)
    warnings: list[tuple[int, str]] = field(default_factory=list)
    failed: bool = False


def literal(node: ast.AST | None) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def dynamic(call: ast.Call, source: Source) -> None:
    keywords = {arg.arg: arg.value for arg in call.keywords}
    arg = call.args[0] if call.args else keywords.get('name')
    package = call.args[1] if len(call.args) > 1 else keywords.get('package')
    anchor = '__package__' if isinstance(package, ast.Name) and package.id == '__package__' else literal(package)
    name = literal(arg)
    if name:
        source.references.append(Reference(call.lineno, name, kind='dynamic import', package=anchor))
    elif isinstance(arg, ast.JoinedStr) and arg.values and (prefix := literal(arg.values[0])):
        source.references.append(Reference(call.lineno, prefix, kind='dynamic prefix', package=anchor))
    else:
        source.warnings.append((call.lineno, 'unbounded dynamic import'))


def parse(blob: bytes) -> Source:
    """Keep compact facts per blob. Relative names resolve separately on each side of a rename."""
    source = Source()
    try:
        tree = ast.parse(blob.decode('utf-8-sig'))
    except (SyntaxError, UnicodeError, ValueError, RecursionError) as error:
        source.failed = True
        source.warnings.append((getattr(error, 'lineno', None) or 0, f'parse failure ({type(error).__name__})'))
        return source

    calls = {'import_module', '__import__'}
    candidates = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            source.references.extend(Reference(node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = '.' * node.level + (node.module or '')
            source.references.append(Reference(node.lineno, name, tuple(a.name for a in node.names)))
            if node.module == 'importlib':
                calls.update(a.asname for a in node.names if a.name == 'import_module' and a.asname)
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                candidates.append(node)
            elif isinstance(node.func, ast.Attribute) and node.func.attr in ('import_module', '__import__'):
                dynamic(node, source)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == 'pytest_plugins' for t in targets):
                values = node.value.elts if isinstance(node.value, (ast.Tuple, ast.List, ast.Set)) else [node.value]
                for value in values:
                    if plugin := literal(value):
                        source.references.append(Reference(node.lineno, plugin, kind='pytest plugin'))
                    else:
                        source.warnings.append((node.lineno, 'unresolved pytest_plugins expression'))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if len(value) <= 200 and (value.endswith('.py') or value.startswith(('quarterdeck.', 'tests.', 'testrunner.'))):
                source.strings.add(value)
    for node in candidates:
        if node.func.id in calls:
            dynamic(node, source)
    return source


class Graph:
    """Reverse edges shared by base and tip. Removed imports can still identify affected tests."""

    def __init__(self, changed: set[str]):
        self.changed = changed
        self.users = defaultdict(set)
        self.warnings = set()
        self.failed = set()
        self.labels = {p: p for p in changed}
        for path in sorted(changed):
            for name in module_names(path):
                if '.' in name:
                    self.labels[name] = path

    def add(self, side: str, files: dict[str, Source]) -> None:
        modules = defaultdict(set)
        packages = set()
        for path in files:
            for name in module_names(path):
                modules[name].add(path)
                while '.' in name:
                    name = name.rpartition('.')[0]
                    packages.add(name)

        for path, source in files.items():
            if source.failed:
                self.failed.add(path)
            for line, warning in source.warnings:
                self.warnings.add(f'{side} {path}:{line} {warning}')
            for value in source.strings & self.labels.keys():
                self.users[self.labels[value]].add(path)
            if is_test(path):
                for directory in PurePosixPath(path).parents:
                    fixture = str(directory / 'conftest.py')
                    if fixture in files:
                        self.users[fixture].add(path)
            for ref in source.references:
                self.link(side, path, ref, modules, packages)

    def link(self, side, path, ref, modules, packages):
        where = f'{side} {path}:{ref.line}'
        if ref.kind.startswith('dynamic'):
            self.warnings.add(f'{where} {ref.kind} {ref.name!r}')
        if '*' in ref.children:
            self.warnings.add(f'{where} star import from {ref.name!r}')
        names = {ref.name}
        if ref.name.startswith('.'):
            anchors = {ref.package}
            if ref.package == '__package__':
                anchors = {n if path.endswith('/__init__.py') else n.rpartition('.')[0] for n in module_names(path)}
            try:
                names = {resolve_name(ref.name, anchor) for anchor in anchors}
            except ImportError:
                self.warnings.add(f'{where} unresolved relative import {ref.name!r}')
                return

        for name in names:
            if ref.kind == 'dynamic prefix':
                # Include every possible local match for a literal prefix. A
                # computed name without a prefix has no edge.
                prefix = name + '.' if not ref.name.strip('.') else name
                matches = {key for key in modules if key.startswith(prefix)}
                if not matches:
                    self.warnings.add(f'{where} unresolved dynamic prefix {name!r}')
            else:
                matches = {name}
                matches.update(f'{name}.{child}' for child in ref.children if f'{name}.{child}' in modules)
                root = name.partition('.')[0]
                local = (root in ('quarterdeck', 'tests', 'testrunner') or root in packages or root in modules
                         or ref.name.startswith('.') or ref.kind == 'pytest plugin')
                if local and name not in modules and name not in packages:
                    self.warnings.add(f'{where} unresolved {ref.kind} {name!r}')
            for key in matches:
                while key:
                    paths = modules.get(key, ())
                    if len(paths) > 1:
                        self.warnings.add(f'{where} ambiguous local module {key!r}')
                    for dependency in paths:
                        self.users[dependency].add(path)
                    key = key.rpartition('.')[0]

    def selection(self, tests: set[str]) -> set[str]:
        seen = set(self.changed)
        todo = list(seen)
        while todo:
            for user in self.users.get(todo.pop(), ()):
                if user not in seen:
                    seen.add(user)
                    todo.append(user)
        selected = seen & tests
        failed = self.failed & self.changed
        if failed and (not selected or any(path.startswith('src/') for path in failed)):
            self.warnings.add('parse failure on a changed file, falling back to all tip tests')
            return tests.copy()
        return selected
