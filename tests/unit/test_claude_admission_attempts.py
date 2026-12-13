"""The same two pin digests must have one answer at launch and at every subsequent reading."""
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from quarterdeck import provenance, seat, ship, trusted_files
from quarterdeck.door import Door
from quarterdeck.harness import admission_keys as keys, claude_admission as forms, claude_eligibility as eligibility
from quarterdeck.harness import claude_qualification as qualification, claude_qualification_usage as meter
from quarterdeck.harness.claude import ClaudeHarness

from .test_claude_qualification import AT, SESSION, jsonl, moment, native, old_rows, wrapped_root
from .test_claude_release_binding import CANDIDATE, ORDINARY, admission, published, reading


def rewrite(path, fields):
    path.chmod(0o600)
    path.write_bytes(forms.canonical(fields))
    path.chmod(0o400)


def example(tmp_path, attempt):
    runtime = tmp_path / 'runtime'
    programs = runtime / 'programs'
    programs.mkdir(parents=True, mode=0o700)
    program = programs / ('claude-' + CANDIDATE)
    program.write_bytes(b'c')
    program.chmod(0o500)
    found = admission(digest=sha256(b'c').hexdigest())
    digest, evidence = published(runtime, found, attempt)
    folder = forms.location(runtime, digest, attempt)
    pin = ship.ProgramPin(forms.PROGRAM, program, digest, admission_sha256=evidence)
    origin = SimpleNamespace(program_pins={forms.PROGRAM: pin}, runtime=runtime)
    trusted = runtime / 'trusted'
    trusted.mkdir()
    record = trusted / (SESSION + '.jsonl')
    record.write_text(jsonl([wrapped_root() | dict(version=CANDIDATE)]))
    # A previously proved launch must not substitute for a missing or damaged qualification at read time.
    launch = seat.Launched('%2', 101, moment(10), 'subscription', None, [str(program)], CANDIDATE, forms.PROGRAM,
                           program_evidence=dict(sha256=digest, prefix=None))
    (trusted / trusted_files.LAUNCHES).write_text(jsonl([provenance.launch_event(record, launch)]))
    owned = SimpleNamespace(ship=origin, harness=ClaudeHarness(pin), trusted=trusted, tmux=None, record=lambda: record,
                            lookup_record=lambda: record, launched=lambda: launch, pane=lambda: object())
    return SimpleNamespace(runtime=runtime, folder=folder, found=found, pin=pin, owned=owned, record=record)


def check(world, admitted):
    owned, record = world.owned, world.record
    selected = keys.reference(owned.ship)
    assert forms.resolve(world.runtime, *selected) == (world.found if admitted else None)
    proof = keys.launch_evidence(owned.ship, forms.PROGRAM, [str(world.pin.path)], None)
    assert proof == (owned.launched().program_evidence if admitted else None)
    snapshot = selected if admitted else ('unavailable admission', *selected)
    assert keys.snapshot(owned.ship) == keys.resolve(world.runtime, list(selected)) == snapshot
    binding = eligibility.Binding(CANDIDATE, selected[0], ORDINARY) if admitted else eligibility.UNBOUND
    assert keys.bind(owned, record) == binding
    assert keys.saved_binder(world.runtime, selected, owned.trusted)(record) == binding
    release = keys.attribution_release(world.runtime, selected, {})
    assert release.binding(forms.PROGRAM, record, {owned.trusted}) == binding
    door = Door(owned)
    door.since = AT + timedelta(seconds=10)
    assert door.confirm(native.WRAPPED, seconds=0).result == ('delivered' if admitted else 'blind')
    assert door.confirm(native.WRAPPED_NATIVE, seconds=0).result == 'delivered'


@pytest.mark.parametrize('attempt', forms.ATTEMPTS)
def test_each_complete_attempt_supplies_every_reader_without_borrowing_other_files(tmp_path, attempt):
    world = example(tmp_path, attempt)
    check(world, True)
    for other in forms.ATTEMPTS:
        if other != attempt:
            assert forms.read(world.runtime, world.pin.sha256, world.found.identity, attempt=other) is None
            assert qualification.saved_result(world.runtime, world.pin.sha256, attempt=other) is None
    usage = meter.unmeasured()
    usage['root'].update(records=1, turns=1, input_tokens=10)
    usage['spend_unmeasured'] = 0
    path = world.folder / 'result.json'
    rewrite(path, json.loads(path.read_bytes()) | dict(usage=usage))
    check(world, True)
    assert qualification.saved_result(world.runtime, world.pin.sha256, attempt=attempt).usage == usage

    unrelated = world.owned.trusted / 'unrelated.jsonl'
    unrelated.write_text(jsonl(old_rows()))
    binder = keys.saved_binder(world.runtime, keys.reference(world.owned.ship), world.owned.trusted)
    assert binder(unrelated) == eligibility.UNBOUND
    assert reading(unrelated, binder(unrelated)) == reading(unrelated, eligibility.UNBOUND)


@pytest.mark.parametrize('attempt', [2, 3])
@pytest.mark.parametrize('damage', [
    'binary', 'evidence', 'missing-result', 'missing-claim', 'missing-admission', 'held', 'partial', 'usage',
    'result-hash', 'result-contract', 'claim-contract', 'candidate', 'baseline', 'manifest', 'retry-attempt',
    'retry-type', 'retry-links', 'retry-review', 'retry-mend', 'retry-extra', 'noncanonical', 'admission-bytes',
])
def test_no_partial_or_mixed_attempt_supplies_any_reader(tmp_path, attempt, damage):
    world = example(tmp_path, attempt)
    check(world, True)
    digest = world.pin.sha256
    claim, result = world.folder / 'started.json', world.folder / 'result.json'
    evidence = world.folder / 'admission.json'
    if damage in ('binary', 'evidence'):
        key = 'sha256' if damage == 'binary' else 'admission_sha256'
        world.owned.ship.program_pins[forms.PROGRAM] = replace(world.pin, **{key: '9' * 64})
    elif damage.startswith('missing-'):
        path = {'missing-result': result, 'missing-claim': claim, 'missing-admission': evidence}[damage]
        path.rename(world.folder.parent / path.name)
        if damage == 'missing-result':
            recovered = qualification.saved_result(world.runtime, digest, attempt=attempt)
            assert recovered.admission == world.found.identity
    elif damage in ('noncanonical', 'admission-bytes'):
        path = claim if damage == 'noncanonical' else evidence
        path.chmod(0o600)
        path.write_bytes(path.read_bytes() + b' ')
        path.chmod(0o400)
    elif damage in ('held', 'partial', 'usage', 'result-hash', 'result-contract'):
        values = {'held': dict(state='held'), 'partial': dict(stage='incomplete'), 'usage': dict(usage={}),
                  'result-hash': dict(admission='a' * 64), 'result-contract': dict(contract=float(forms.CONTRACT))}
        rewrite(result, json.loads(result.read_bytes()) | values[damage])
    else:
        data = json.loads(claim.read_bytes())
        retry = data['retry']
        if damage == 'claim-contract':
            data['contract'] = float(forms.CONTRACT)
        elif damage in ('candidate', 'baseline'):
            data[damage]['sha256'] = 'a' * 64
        elif damage == 'manifest':
            data['candidate']['manifest_sha256'] = 'a' * 64
        elif damage == 'retry-links':
            retry['first' if attempt == 2 else 'second']['result'] = 'missing'
        else:
            retry.update({'retry-type': dict(attempt=float(attempt)), 'retry-attempt': dict(attempt=5 - attempt),
                          'retry-review': dict(review=''), 'retry-mend': dict(mend='bad'),
                          'retry-extra': dict(extra=True)}[damage])
        rewrite(claim, data)
    check(world, False)


@pytest.mark.parametrize('different', [False, True])
@pytest.mark.parametrize('pair', [(1, 2), (1, 3), (2, 3)])
def test_two_complete_attempts_for_an_executable_make_both_unavailable(tmp_path, pair, different):
    world = example(tmp_path, pair[0])
    other = admission(digest=world.pin.sha256, witnessed=('child',) if different else ())
    assert (other.identity != world.found.identity) == different
    published(world.runtime, other, pair[1])
    for attempt, value in zip(pair, (world.found, other), strict=True):
        world.owned.ship.program_pins[forms.PROGRAM] = replace(world.pin, admission_sha256=value.identity)
        assert forms.read(world.runtime, world.pin.sha256, value.identity, attempt=attempt) == value
        assert qualification.saved_result(world.runtime, world.pin.sha256, attempt=attempt).admission == value.identity
        check(world, False)


@pytest.mark.parametrize('attempt', [2, 3])
def test_a_held_first_result_cannot_stand_in_for_a_retry(tmp_path, attempt):
    world = example(tmp_path, attempt)
    published(world.runtime, world.found)
    first = world.folder.parent / 'result.json'
    rewrite(first, json.loads(first.read_bytes()) | dict(state='held', admission=None))
    assert qualification.saved_result(world.runtime, world.pin.sha256).state == 'held'
    check(world, True)
    (world.folder / 'result.json').unlink()
    check(world, False)
