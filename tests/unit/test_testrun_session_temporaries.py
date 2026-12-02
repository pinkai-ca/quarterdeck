"""A half-written atomic sibling is never read as a session record."""

import errno
import os
import subprocess
from types import SimpleNamespace

import pytest

from tests.testrunner import layout, owned, servers, sessions


RUN = '20261202-073500-cafe'
RECORD = 'u-fixture.json'
TEMPORARY = '.u-fixture.json.123.a1b2c3d4.tmp'


@pytest.fixture
def registry(tmp_path):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    root = layout.Root(tmp_path)
    try:
        directory = root.child(layout.RESULTS, RUN, 'sessions')
        try:
            layout.write_json(directory, RECORD, {'name': 'u-fixture', 'anchor': layout.RUN_SOCKETS,
                                                 'identity': [1, 2, os.getuid()], 'owner': 'fixture'})
        finally:
            os.close(directory)
        yield root, root.path / layout.RESULTS / RUN / 'sessions'
    finally:
        root.close()


def test_server_birth_ignores_a_half_written_session_temporary(registry):
    root, records = registry
    sibling = records / TEMPORARY
    sibling.write_bytes(b'{"format":')
    record_before = (records / RECORD).read_bytes()
    server = SimpleNamespace(path=root.path / layout.RUN_SOCKETS / 'unregistered' / 'socket')

    servers.record(server, registry=str(records), run=RUN)

    assert sibling.read_bytes() == b'{"format":'
    assert (records / RECORD).read_bytes() == record_before


def test_session_retirement_counts_only_committed_records(registry):
    root, records = registry
    sibling = records / TEMPORARY
    sibling.write_bytes(b'{"format":')

    result = sessions.retire(root, RUN)

    assert result['outcome'] == 'complete'
    assert result['entries'] == [{'path': str(root.path / layout.RUN_SOCKETS / 'u-fixture'),
                                  'outcome': 'complete'}]
    assert sibling.read_bytes() == b'{"format":'


def test_discard_does_not_remove_a_session_temporary(registry):
    root, records = registry
    sibling = records / TEMPORARY
    sibling.write_bytes(b'{"format":')

    with pytest.raises(OSError) as blocked:
        sessions.discard_records(root, RUN, owned.Budget())

    assert blocked.value.errno == errno.ENOTEMPTY
    assert sibling.read_bytes() == b'{"format":'


@pytest.mark.parametrize('name', ['.u-fixture.json.0123.a1b2c3d4.tmp', '.u-fixture.json.123.A1b2c3d4.tmp',
                                  '.u-fixture.json.123.a1b2c3d.tmp', '.u-fixture.txt.123.a1b2c3d4.tmp'])
def test_other_files_are_not_treated_as_session_temporaries(registry, name):
    root, records = registry
    other = records / name
    other.write_bytes(b'{"format":')
    server = SimpleNamespace(path=root.path / layout.RUN_SOCKETS / 'unregistered' / 'socket')

    with pytest.raises(layout.Refused, match='malformed JSON'):
        servers.record(server, registry=str(records), run=RUN)

    assert other.read_bytes() == b'{"format":'
