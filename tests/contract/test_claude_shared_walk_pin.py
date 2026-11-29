"""The shared walk that the Claude reader repeats, pinned by its source."""

import hashlib
import inspect

import pytest

from quarterdeck.harness import json_record


# claude._Reader.read_snapshot repeats JsonLinesReader.read_snapshot's walk and cache, with _held, so that it can prove
# each Monitor callback turn again on every reading. A change to either shared function must be read into that copy.
PINS = {
    'json_record.JsonLinesReader.read_snapshot': (
        json_record.JsonLinesReader.read_snapshot,
        'b33f7ae4a16c390fa665bfc6b978362715baf45d0c1558dc4ade57454c8ed8ab'),
    'json_record._held': (json_record._held, '56c9f14c1e6006d1f95b20bb1e20089d2f31a51f61024af4dc296bd94458b356'),
}


def source_digest(function):
    return hashlib.sha256(inspect.getsource(function).encode('utf-8')).hexdigest()


def check_pin(name, function, expected):
    found = source_digest(function)
    assert found == expected, (
        f'{name} changed (source sha256 {found}, pinned {expected}): review claude._Reader.read_snapshot, '
        'its copy of the shared walk and cache, against the change before refreshing this pin')


@pytest.mark.parametrize('name', sorted(PINS))
def test_the_shared_walk_is_the_one_the_claude_reader_copies(name):
    function, expected = PINS[name]
    check_pin(name, function, expected)


@pytest.mark.parametrize('name', sorted(PINS))
def test_a_changed_shared_walk_names_the_copy_to_review(name):
    function, expected = PINS[name]
    changed = format(int(expected, 16) ^ 1, '064x')
    with pytest.raises(AssertionError) as failure:
        check_pin(name, function, changed)
    message = str(failure.value)
    assert message.startswith(f'{name} changed (source sha256 {expected}, pinned {changed})')
    assert 'review claude._Reader.read_snapshot' in message and 'before refreshing this pin' in message
