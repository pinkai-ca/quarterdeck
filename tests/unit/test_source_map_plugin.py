"""Drive the disposable observer with fake hook calls only. No active monitor or child."""
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.testrunner import source_map_plugin as plugin


class Monitor:
    def __init__(self, available):
        self.available = available
        self.requested = []

    def use_tool_id(self, tool, name):
        self.requested.append(tool)
        if tool != self.available:
            raise ValueError


def test_reservation_stays_off_the_profiling_slot():
    monitor = Monitor(4)
    assert plugin.reserve(monitor) == 4
    assert monitor.requested == [3, 4]
    busy = Monitor(None)
    with pytest.raises(pytest.UsageError, match='no free'):
        plugin.reserve(busy)
    assert busy.requested == [3, 4]


def touch(probe, path):
    probe.enter(SimpleNamespace(co_filename='/checkout/src/' + path), 0)


def finish(hook):
    with pytest.raises(StopIteration):
        next(hook)


def exercise(probe, name, fixture, module=None):
    item = SimpleNamespace(nodeid=name, _request=SimpleNamespace(_fixture_defs={'shared': fixture}))
    protocol = probe.pytest_runtest_protocol(item, None)
    next(protocol)
    setup = probe.pytest_runtest_setup(item)
    next(setup)
    if module:
        hook = probe.pytest_fixture_setup(fixture, None)
        next(hook)
        touch(probe, module)
        finish(hook)
    touch(probe, 'setup.py')
    finish(setup)
    call = probe.pytest_runtest_call(item)
    next(call)
    touch(probe, 'body.py')
    probe.spawn('subprocess.Popen', ('/bin/python3', ['argument']))
    finish(call)
    teardown = probe.pytest_runtest_teardown(item, None)
    next(teardown)
    touch(probe, 'cleanup.py')
    finish(teardown)
    finish(protocol)
    return probe.tests[name]


def test_phase_boundaries_cached_fixture_users_and_collection_are_separate():
    probe = plugin.Probe(Path('/checkout'), 'gw1')
    probe.tool = 3  # fake active state, no registration
    touch(probe, 'collected.py')
    probe.pytest_collection_finish(None)
    touch(probe, 'late.py')
    fixture = type('Shared', (), {'scope': 'session'})()
    first = exercise(probe, 'a', fixture, 'common.py')
    second = exercise(probe, 'b', fixture)
    assert first == second
    assert second['setup']['modules'] == {'src/setup.py'}
    assert second['call']['modules'] == {'src/body.py'}
    assert second['teardown']['modules'] == {'src/cleanup.py'}
    assert second['shared']['modules'] == {'src/common.py'}
    assert second['call']['children'] == {'python'}
    assert second['call']['unknown'] == {'child execution'}
    assert probe.collection['modules'] == {'src/collected.py'}
    assert probe.outside['modules'] == {'src/late.py'}
    probe.pytest_fixture_post_finalizer(fixture, None)
    assert 'shared fixture finalization' in first['shared']['unknown']
    third = exercise(probe, 'c', fixture, 'replacement.py')
    assert third['shared']['modules'] == {'src/replacement.py'}
    assert not third['shared']['unknown']


def test_ambiguous_thread_activity_and_children_are_unknown():
    probe = plugin.Probe(Path('/checkout'), 'gw0')
    probe.thread = -1
    probe.tool = 4
    touch(probe, 'background.py')
    probe.spawn('subprocess.Popen', ('qd',))
    probe.spawn('os.fork', ())
    assert probe.collection['unknown'] == {'background thread', 'child execution'}
    assert probe.collection['children'] == {'qd', 'other'}
    assert not probe.collection['modules']
    assert probe.outside['modules'] == {'src/background.py'}
