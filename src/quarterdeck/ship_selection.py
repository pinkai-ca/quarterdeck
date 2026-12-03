"""Resolve exact command-line ship names from the invoking copy's declarations."""

import os
import shlex
import stat
import sys
from pathlib import Path

from . import ship


def is_name(value: str | None) -> bool:
    """A bare name is case-sensitive. A slash, dot path or home path names a folder."""
    return bool(value and '/' not in value and value not in ('.', '..') and not value.startswith('~'))


def installed_ship() -> Path | None:
    prefix = Path(sys.prefix)
    if prefix.name == 'venv' and prefix.parent.name == ship.RUNTIME:
        return prefix.parent.parent


def _identity(folder: Path, unreadable: dict[Path, str], *, office_only: bool) -> tuple[str, bool] | None:
    from .ship_inventory import MALFORMED, MISSING, read_table

    declaration = folder / 'ship.toml'
    try:
        if not stat.S_ISDIR(folder.lstat().st_mode) or declaration.is_symlink():
            return None  # fleet discovery does not follow links
    except FileNotFoundError:
        return None
    except OSError as error:
        unreadable[folder] = error.strerror or type(error).__name__
        return None
    table = read_table(folder, 'ship.toml', os.getuid())
    if table == MISSING:
        return None
    if not isinstance(table, dict):
        unreadable[declaration] = 'invalid TOML or UTF-8' if table == MALFORMED else 'declaration unavailable'
        return None
    header = table.get('ship', {})
    if isinstance(header, dict):
        office = header.get('kind') == 'office'
        if office_only and not office:
            return None
        name = header.get('name', folder.name)
        if isinstance(name, str) and name and name.isprintable():
            return name, office
    unreadable[declaration] = 'invalid ship identity'
    return None


def _project_folders(project: Path, unreadable: dict[Path, str]) -> list[Path]:
    ships = project / 'ships'
    folders = [project / 'office']
    try:
        if not stat.S_ISLNK(ships.lstat().st_mode):
            folders.extend(folder for folder in ships.iterdir()
                           if ship.valid_name(folder.name) and '@' not in folder.name and folder.name not in ship.TEMPLATES)
    except FileNotFoundError:
        pass
    except OSError as error:
        unreadable[ships] = error.strerror or type(error).__name__
    return folders


def _discover() -> tuple[dict[Path, str], dict[Path, str]]:
    from . import standing
    from .ship_inventory import enclosing_checkout

    known: dict[Path, str] = {}
    unreadable: dict[Path, str] = {}
    own = installed_ship()
    if own is None:
        project = standing.checkout_dir() or enclosing_checkout()
    else:
        try:
            own = own.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            return known, {own: getattr(error, 'strerror', None) or type(error).__name__}
        is_office = False
        if (identity := _identity(own, unreadable, office_only=False)) is not None:
            known[own], is_office = identity
        if own.parent.name == 'ships' and own.name not in ship.TEMPLATES:
            project = own.parent.parent
        elif own.name == 'office' and is_office:
            project = own.parent
        else:
            project = None
    if project is not None:
        office = project / 'office'
        for folder in _project_folders(project, unreadable):
            if folder != own:  # canonical project children and the installed ship can overlap
                if (identity := _identity(folder, unreadable, office_only=folder == office)) is not None:
                    known[folder] = identity[0]
    return known, unreadable


def _executable() -> str:
    import shutil

    entry = Path(sys.argv[0])
    if entry.name != 'qd':
        return 'qd'
    if (on_path := shutil.which('qd')) and Path(on_path).resolve() == entry.resolve():
        return 'qd'
    return str(entry.absolute())


def _miss(value: str, known: dict[Path, str], verb: tuple[str, ...]) -> list[str]:
    from collections import Counter
    from difflib import SequenceMatcher

    lines = [f'no ship named {value!r}. Known ships:']
    for folder, name in sorted(known.items(), key=lambda pair: (pair[1], pair[0])):
        lines.append(f'  {name} ({folder})')
    counts = Counter(known.values())
    eligible = sorted(name for name, count in counts.items() if count == 1 and is_name(name))
    example = max(eligible, key=lambda name: SequenceMatcher(None, value, name).ratio(), default=None)
    if example is not None:
        selector = [f'--ship={example}'] if example.startswith('-') else ['--ship', example]
        lines.append(f'Name one of them, for example: {shlex.join([_executable(), *selector, *verb])}')
    else:
        if not known:
            lines.append('  none found')
        lines.append(f'Name the ship by its folder, for example: '
                     f'{shlex.join([_executable(), "--ship", "/path/to/ship", *verb])}')
    return lines


def by_name(value: str | None, *, verb: tuple[str, ...] = ('status',)) -> Path | None:
    """Return a name's unique folder, or leave explicit paths to their existing callers."""
    if not is_name(value):
        return None
    known, unreadable = _discover()
    matches = sorted(folder for folder, name in known.items() if name == value)
    if len(matches) == 1 and not unreadable:
        return matches[0]

    if unreadable:
        problems = ', '.join(f'{path} could not be read ({unreadable[path]})' for path in sorted(unreadable))
        lines = [f'cannot tell whether {value!r} names one ship only: {problems}. Name the ship by its folder:']
        folders = sorted(known, key=lambda folder: (known[folder], folder))
    elif matches:
        count = 'two' if len(matches) == 2 else str(len(matches))
        lines = [f'{count} ships are named {value!r}. Name the one you mean by its folder:']
        folders = matches
    else:
        lines = _miss(value, known, verb)
        folders = []
    if unreadable and not folders:
        lines.append('  --ship /path/to/ship')
    lines.extend('  ' + shlex.join(['--ship', str(folder)]) for folder in folders)
    raise ship.ShipError('\n'.join(lines))


def pin(argv: list[str], folder: Path) -> list[str]:
    """Carry one absolute selector, leaving the verb or terminal sentence intact."""
    leading = []
    i = 0
    while i < len(argv) and argv[i] != '--' and argv[i].startswith('-'):
        argument = argv[i]
        option, equals, _ = argument.partition('=')
        i += 1
        if option == '--ship':
            i += not equals
            continue
        leading.append(argument)
        if option in ('--to', '-t') and not equals:
            leading.append(argv[i])
            i += 1
    return ['--ship', str(folder), *leading, *argv[i:]]
