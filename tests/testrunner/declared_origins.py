"""Standalone pytest plugin, copied into the run venv. Audit each Python process at both session edges."""

import os
from pathlib import Path
import site
import sys
import sysconfig


def borrowed(modules, checkout, purelib, stdlib):
    """Check files and namespace roots. Distribution directories can sit below the standard library."""
    bad = set()
    resolved = {}
    for name, module in tuple(modules.items()):
        if module is None:
            continue
        fields = vars(module) if isinstance(module, type(sys)) else {}
        spec = fields.get('__spec__')
        paths = [fields.get('__file__'), getattr(spec, 'origin', None), *(fields.get('__path__') or ())]
        for value in paths:
            if not value or value in ('built-in', 'frozen') or str(value).startswith('<'):
                continue
            if value not in resolved:
                resolved[value] = Path(value).resolve()
            path = resolved[value]
            if path.is_relative_to(purelib) or path.is_relative_to(checkout):
                continue
            if path.is_relative_to(stdlib) and not {'site-packages', 'dist-packages'}.intersection(path.parts):
                continue
            bad.add(name)
    return sorted(bad)


def observe(config, phase):
    role = getattr(config, 'workerinput', {}).get('workerid', 'main')
    purelib = Path(sysconfig.get_path('purelib')).resolve()
    root = Path(config.rootpath).resolve()
    bad = borrowed(sys.modules, root, purelib, Path(sysconfig.get_path('stdlib')).resolve())
    if (bad or site.ENABLE_USER_SITE or sys.prefix == sys.base_prefix
            or not purelib.is_relative_to(Path(sys.prefix).resolve())
            or config.pluginmanager.list_plugin_distinfo()):
        raise RuntimeError(f'declared imports unproved for {role} at {phase}, borrowed modules {bad[:12]}')
    mark = Path(os.environ['TESTRUN_EVIDENCE']) / (role + '.origins')
    with mark.open('a', encoding='ascii') as stream:
        print(phase, file=stream)


def pytest_sessionstart(session):
    observe(session.config, 'start')


def pytest_sessionfinish(session, exitstatus):
    observe(session.config, 'finish')
