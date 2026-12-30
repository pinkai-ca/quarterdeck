"""A release diagnostic reads the exact attempt file its approval names: a keyed attempt's own file under the key the
line names, or, where it names none, the file of an attempt made before attempts were keyed, whose approval keeps its
form and its digest. Nothing reads a guessed, listed or installed-key name; a wrong key, a key the claim does not
record, or a changed approval refuses. Generated files and stand-ins only, on the generated ship of
test_release_diagnostic: no program runs and nothing is read from a real ship.
"""

import hashlib
import json

import pytest

from quarterdeck import release_diagnostic as rd
from quarterdeck import release_rehearsal as rr

from .test_release_diagnostic import APPROVAL_ID, CANDIDATE, CLAIM_AT, CLAIM_RUN, PROGRAM, case  # noqa: F401

KEY = 'e' * 64
OTHER = 'f' * 64


def keyed(case, key=KEY, recorded=KEY):
    """The rehearsal's keyed claim beside the legacy one, written as release_rehearsal._claim writes it; the case's
    approval then binds that file."""
    path = case.claim.with_name(f'{CANDIDATE}.{key}.json')
    path.write_text(json.dumps(dict(run=CLAIM_RUN, at=CLAIM_AT, key=recorded)))
    case.claim = path
    return path


def with_key(line, key=KEY):
    """The keyed form of an approval line: its attempt key named right after the claim's time."""
    return line.replace(f'claim-at={CLAIM_AT} ', f'claim-at={CLAIM_AT} claim-key={key} ', 1)


def test_a_keyed_attempt_s_approved_diagnostic_finds_its_own_claim(case):
    legacy = case.claim
    keyed(case)
    case.approve(with_key(case.line()))
    found = rd.approval(case.origin, APPROVAL_ID)
    assert found.claim_key == KEY and rd.claim_name(found) == f'{CANDIDATE}.{KEY}.json'
    record = case.run()
    assert record['verdict'] == 'clean' and legacy.exists(), 'the legacy file is untouched beside it'


def test_a_legacy_approval_still_reads_the_legacy_file_with_its_original_digest(case):
    keyed(case)  # a keyed file stands beside it, and is never read for a line that names no key
    case.claim = case.claim.with_name(f'{CANDIDATE}.json')
    case.approve()
    found = rd.approval(case.origin, APPROVAL_ID)
    assert found.claim_key is None and rd.claim_name(found) == f'{CANDIDATE}.json'
    before = {key: value for key, value in found.__dict__.items() if key != 'claim_key'}
    assert found.line_digest() == hashlib.sha256(json.dumps(before, sort_keys=True, default=str).encode()).hexdigest()
    assert case.run()['verdict'] == 'clean'


@pytest.mark.parametrize(('name_key', 'line_key', 'recorded', 'match'), [
    (KEY, OTHER, KEY, 'spent claim'),           # the approval names a key whose file does not stand
    (KEY, KEY, OTHER, 'attempt key'),           # the keyed file records another key
])
def test_a_mismatched_key_refuses(case, name_key, line_key, recorded, match):
    keyed(case, name_key, recorded)
    case.approve(with_key(case.line(), line_key))
    with pytest.raises(rr.Refused, match=match):
        case.run()
    assert not rd.reservation(case.origin, PROGRAM, CANDIDATE)[0].exists(), 'refused before any reservation'


@pytest.mark.parametrize('recorded', [KEY, None])
def test_a_legacy_line_requires_the_key_field_to_be_absent(case, recorded):
    case.claim.write_text(json.dumps(dict(run=CLAIM_RUN, at=CLAIM_AT, key=recorded)))
    case.approve()
    with pytest.raises(rr.Refused, match='attempt key'):
        case.run()


def test_a_keyed_line_requires_the_key_in_the_claim(case):
    keyed(case).write_text(json.dumps(dict(run=CLAIM_RUN, at=CLAIM_AT)))
    case.approve(with_key(case.line()))
    with pytest.raises(rr.Refused, match='attempt key'):
        case.run()


def test_the_keyed_claim_is_read_again_under_the_lock(case, monkeypatch):
    claim = keyed(case)
    case.approve(with_key(case.line()))
    original = rd.locked

    def lock(where):
        # Only the second read sees the change. The legacy file still stands beside it.
        claim.write_bytes(claim.read_bytes() + b' ')
        return original(where)

    monkeypatch.setattr(rd, 'locked', lock)
    with pytest.raises(rr.Refused, match='spent claim is not the approved bytes'):
        case.run()
    assert not rd.reservation(case.origin, PROGRAM, CANDIDATE)[0].exists()


@pytest.mark.parametrize('bad', ['E' * 64, 'e' * 63, 'legacy', 'e' * 64 + ' '])
def test_a_key_out_of_form_is_no_fixed_line(case, bad):
    keyed(case)
    case.approve(with_key(case.line(), bad))
    with pytest.raises(rr.Refused):
        case.run()


def test_a_keyed_approval_changed_after_its_reservation_refuses_the_launch(case):
    keyed(case)
    case.approve(with_key(case.line()))
    seen = {}

    def execute(code, path, authorized):
        case.approve(with_key(case.line(), OTHER))  # the approval named again with another key, same id
        with pytest.raises(rr.Refused, match='approval changed since the reservation'):
            authorized.launch()
        seen['refused'] = True
        return dict(left=dict(folders=0, listeners=0, processes=0, sockets=0))
    record = case.run(execute=execute)
    assert seen and record['launch'] == 'attempted' and record['verdict'] == 'held'
