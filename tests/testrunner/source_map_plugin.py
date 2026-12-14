"""Disposable pytest observer installed in a measurement venv only.

The test fixtures and the normal evidence plugin never import this module.
Record checkout-relative module paths, never process arguments or frame values.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import threading

import pytest


def reserve(monitor):
    for tool in (3, 4):  # Leave DEBUGGER, COVERAGE, PROFILER and OPTIMIZER alone.
        try:
            monitor.use_tool_id(tool, 'testrun source map')
        except ValueError:
            continue
        return tool
    raise pytest.UsageError('no free source map monitoring slot (3 or 4)')


def reading():
    return {'modules': set(), 'children': set(), 'unknown': set()}


def include(target, other):
    for key in other:
        target[key].update(other[key])


class Probe:
    def __init__(self, root, worker):
        self.root = str(root / 'src') + os.sep
        self.worker = worker
        self.pid = os.getpid()
        self.thread = threading.get_ident()
        self.collection = reading()
        self.outside = reading()
        self.sink = self.collection
        self.tests = {}
        self.current = None
        self.fixtures = {}
        self.tool = None

    def start(self):
        monitor = sys.monitoring
        self.tool = reserve(monitor)
        events = monitor.events
        self.mask = events.PY_START | events.PY_RESUME
        for event in (events.PY_START, events.PY_RESUME):
            monitor.register_callback(self.tool, event, self.enter)
        sys.addaudithook(self.spawn)
        monitor.set_events(self.tool, self.mask)

    def enter(self, code, offset):
        name = code.co_filename
        if not name.startswith(self.root):
            return sys.monitoring.DISABLE
        if threading.get_ident() != self.thread:
            self.sink['unknown'].add('background thread')
            self.outside['modules'].add('src/' + name[len(self.root):])
        else:
            self.sink['modules'].add('src/' + name[len(self.root):])

    def spawn(self, event, args):
        if self.tool is None or event not in ('subprocess.Popen', 'os.posix_spawn', 'os.fork',
                                              'os.forkpty', 'os.exec', 'os.spawn', 'os.system'):
            return
        executable = args[0] if args and event in ('subprocess.Popen', 'os.posix_spawn', 'os.exec') else ''
        name = os.path.basename(os.fsdecode(executable)) if isinstance(executable, (str, bytes)) else ''
        kind = 'python' if name.startswith('python') else 'qd' if name == 'qd' else 'other'
        self.sink['children'].add(kind)
        self.sink['unknown'].add('child execution')

    @contextmanager
    def capture(self, sink):
        previous, self.sink = self.sink, sink
        try:
            yield
        finally:
            self.sink = previous

    def pytest_collection_finish(self, session):
        self.sink = self.outside

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_protocol(self, item, nextitem):
        if item.nodeid in self.tests:
            raise pytest.UsageError('source map needs unique test ids')
        self.current = self.tests[item.nodeid] = {'shared': reading()}
        try:
            yield
        finally:
            self.current = None

    def credit(self, item):
        # Use the actual resolved FixtureDef, not a bare name shared by
        # unrelated scopes. A new setup replaces the previous cached instance.
        request = getattr(item, '_request', None)
        resolved = getattr(request, '_fixture_defs', None)
        if resolved is None:
            self.current['shared']['unknown'].add('fixture users unavailable')
            return
        for definition in resolved.values():
            if definition in self.fixtures:
                instance, users = self.fixtures[definition]
                include(self.current['shared'], instance)
                users[item.nodeid] = self.current['shared']

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_fixture_setup(self, fixturedef, request):
        if fixturedef.scope == 'function' or self.current is None:
            yield
            return
        instance = reading()
        self.fixtures[fixturedef] = instance, {}
        with self.capture(instance):
            yield
        include(self.current['shared'], instance)

    def pytest_fixture_post_finalizer(self, fixturedef, request):
        finished = self.fixtures.pop(fixturedef, None)
        if finished:
            # Pytest exposes only the end of fixture finalization. The
            # last user's teardown includes it, but cannot isolate it.
            for shared in finished[1].values():
                shared['unknown'].add('shared fixture finalization')

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_setup(self, item):
        with self.capture(self.current.setdefault('setup', reading())):
            yield
        self.credit(item)

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_call(self, item):
        with self.capture(self.current.setdefault('call', reading())):
            yield
        self.credit(item)

    @pytest.hookimpl(hookwrapper=True, tryfirst=True)
    def pytest_runtest_teardown(self, item, nextitem):
        with self.capture(self.current.setdefault('teardown', reading())):
            yield

    def pytest_sessionfinish(self, session, exitstatus):
        if os.getpid() != self.pid:
            return
        monitor = sys.monitoring
        if monitor.get_events(self.tool) != self.mask:
            raise pytest.UsageError('source map monitoring events changed')
        monitor.set_events(self.tool, 0)
        for event in (monitor.events.PY_START, monitor.events.PY_RESUME):
            monitor.register_callback(self.tool, event, None)
        monitor.free_tool_id(self.tool)
        tool, self.tool = self.tool, None
        folder = Path(os.environ['TESTRUN_EVIDENCE'])
        payload = {'worker': self.worker, 'tool': tool, 'tests': self.tests,
                   'collection': self.collection, 'outside': self.outside}
        with (folder / f'{self.worker}.map').open('x') as stream:
            json.dump(payload, stream, default=sorted, separators=(',', ':'))


def pytest_configure(config):
    worker = getattr(config, 'workerinput', {}).get('workerid')
    if worker is None and getattr(config.option, 'numprocesses', None):
        return  # xdist's controller runs no tests
    probe = Probe(config.rootpath, worker or 'main')
    config.pluginmanager.register(probe)
    probe.start()
