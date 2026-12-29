"""Opt-in pytest plugin copied to the run venv. One observation interval per process."""

from collections import deque
import importlib
import os
from pathlib import Path
import site
import sys
import sysconfig
import threading
from types import ModuleType

import pytest


def outside(paths, checkout, purelib, stdlib):
    for index, value in enumerate(paths):
        if index >= 256:
            return True  # an unbounded namespace cannot establish all its roots
        if not value or value in ('built-in', 'frozen') or str(value).startswith('<'):
            continue
        path = Path(value).resolve()
        if path.is_relative_to(purelib) or path.is_relative_to(checkout):
            continue
        if path.is_relative_to(stdlib) and not {'site-packages', 'dist-packages'}.intersection(path.parts):
            continue
        return True
    return False


def locations(spec):
    yield getattr(spec, 'origin', None)
    yield from getattr(spec, 'submodule_search_locations', None) or ()


def module_paths(module):
    if isinstance(module, ModuleType):
        fields = vars(module)
        yield fields.get('__file__')
        yield from locations(fields.get('__spec__'))
        yield from fields.get('__path__') or ()


def borrowed(modules, checkout, purelib, stdlib):
    """Keep bounded diagnostics even when the session already contains many borrowed modules."""
    bad = []
    for name, module in tuple(modules.items()):
        if outside(module_paths(module), checkout, purelib, stdlib):
            bad.append(name[:80])
            if len(bad) == 12:
                break
    return sorted(bad)


class Imports:
    """Observe CPython's normal load and reload without changing finders, specs, loaders or import results."""

    def __init__(self, roots):
        self.roots = roots
        self.bad = deque(maxlen=12)
        self.local = threading.local()
        self.running = 0
        self.wrappers = {}

    def check(self, spec, module=None):
        if getattr(self.local, 'checking', False):
            # Do not recurse through e.g. a namespace iterator. A blind check cannot pass.
            self.bad.append('recursive observation')
            return
        self.local.checking = True
        try:
            if outside(locations(spec), *self.roots) or outside(module_paths(module), *self.roots):
                self.bad.append(spec.name[:80])
        except Exception:
            self.bad.append('unreadable origin')
        finally:
            self.local.checking = False

    def wrap(self, original):
        def audited(spec, *args, **kwargs):
            self.running += 1
            try:
                self.check(spec)
                try:
                    module = original(spec, *args, **kwargs)
                except BaseException:
                    self.check(spec, args[0] if args else None)
                    raise
                self.check(spec, module)
                return module
            finally:
                self.running -= 1
        return audited

    def start(self):
        bootstrap = getattr(importlib, '_bootstrap', None)
        names = ('_load_unlocked', '_exec')
        if (getattr(getattr(sys, 'implementation', None), 'name', None) != 'cpython'
                or not all(callable(getattr(bootstrap, key, None)) for key in names)):
            raise RuntimeError('declared imports require CPython load and reload hooks')
        self.bootstrap = bootstrap
        try:
            for key in names:
                original = getattr(bootstrap, key)
                wrapped = self.wrap(original)
                self.wrappers[key] = original, wrapped
                setattr(bootstrap, key, wrapped)
        except BaseException:
            self.restore()
            raise

    def restore(self):
        for key, (original, _) in self.wrappers.items():
            setattr(self.bootstrap, key, original)

    def stop(self):
        try:
            intact = all(getattr(self.bootstrap, key, None) is wrapped
                         for key, (_, wrapped) in self.wrappers.items())
            if len(self.wrappers) != 2 or self.running or not intact:
                raise RuntimeError('declared import observation interrupted')
        finally:
            self.restore()
        if self.bad:
            raise RuntimeError(f'declared imports unproved, borrowed modules {list(self.bad)}')


def roots(config):
    return (Path(config.rootpath).resolve(), Path(sysconfig.get_path('purelib')).resolve(),
            Path(sysconfig.get_path('stdlib')).resolve())


def observe(config, phase):
    role = getattr(config, 'workerinput', {}).get('workerid', 'main')
    checkout, purelib, stdlib = roots(config)
    bad = borrowed(sys.modules, checkout, purelib, stdlib)
    if (bad or site.ENABLE_USER_SITE or sys.prefix == sys.base_prefix
            or not purelib.is_relative_to(Path(sys.prefix).resolve())
            or config.pluginmanager.list_plugin_distinfo()):
        raise RuntimeError(f'declared imports unproved for {role} at {phase}, borrowed modules {bad}')
    return Path(os.environ['TESTRUN_EVIDENCE']) / (role + '.origins')


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    monitor = Imports(roots(config))
    monitor.start()

    def close():
        # Config cleanup follows pytest_unconfigure. Never credit a failed, incomplete or interrupted session.
        monitor.stop()
        if getattr(config, '_qd_origin_edges', None) == 2:
            with config._qd_origin_mark.open('a', encoding='ascii') as stream:
                print('finish', file=stream)

    try:
        config.add_cleanup(close)
    except BaseException:
        monitor.restore()
        raise


def pytest_sessionstart(session):
    config = session.config
    config._qd_origin_mark = observe(config, 'start')
    with config._qd_origin_mark.open('a', encoding='ascii') as stream:
        print('start', file=stream)
    config._qd_origin_edges = 1


def pytest_sessionfinish(session, exitstatus):
    config = session.config
    if config._qd_origin_edges != 1 or observe(config, 'finish') != config._qd_origin_mark:
        raise RuntimeError('declared import observation changed session')
    config._qd_origin_edges = 2
