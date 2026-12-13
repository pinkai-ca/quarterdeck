"""Generated ordinal binding and receipts for the reviewed retry chain."""

from contextlib import nullcontext
from dataclasses import asdict, replace
from datetime import timedelta
import hashlib
import json

import pytest

from quarterdeck import release_qualification as qualification
from quarterdeck.harness import codex_cases, codex_release as codex
from .test_codex_qualification_retry import (  # noqa: F401 (fixtures)
    RETRY_AT, REVIEW, authorized, digest, disposable, first_attempt, fixed_state, origin, root, unchanged, write_json,
)
from .test_codex_release import TAG, stand_in_log_frame  # noqa: F401 (the stand-in cosign's frame)


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')


def run(origin, authorized, review=REVIEW, clock=lambda: RETRY_AT):
    return codex.qualify_reviewed_retry(origin.ship, TAG, authorized.digest, review, clock=clock)


def held(name, *_):
    if name == 'screen':
        raise qualification.Held('generated hold')
    return name.encode()


@pytest.fixture
def second(origin, authorized, first_attempt, monkeypatch):
    monkeypatch.setattr(codex_cases, 'driver', lambda *a: nullcontext((None, held)))
    outcome = run(origin, authorized)
    assert outcome['qualification'] == 'held'
    state = fixed_state(origin, first_attempt.release)
    spend = first_attempt.spend
    assert json.loads(state.read_bytes())['reserved'] == 'screen'
    return dict(spend=spend, state=state, prior={spend: spend.read_bytes(), state: state.read_bytes()})


def reviewed(origin, previous, ordinal, label=None):
    previous_auth = json.loads(previous['spend'].read_bytes())
    previous_state = json.loads(previous['state'].read_bytes())
    review = dict(format=1, **{key: previous_auth[key] for key in ('tag', 'target', 'archive_sha256', 'bundle_digest')},
                  attempt=ordinal, prior_authorization_sha256=digest(previous['spend']),
                  prior_state_sha256=digest(previous['state']), prior_contract=previous_state['measurement_contract'],
                  contract=codex_cases.contract())
    label = label or f'generated-{ordinal}'
    write_json(root(origin) / codex.RETRY_REVIEWS / f'{label}.json', review)
    return label


def attempt(origin, first, ordinal):
    spend = first.spend.with_name(f'{first.spend.stem}-attempt-{ordinal}.json')
    release = replace(first.release, contract=codex_cases.contract())
    state = fixed_state(origin, release).with_name(qualification.reviewed_state_name(ordinal))
    return dict(spend=spend, state=state)


def second_unchanged(first_attempt, second):
    unchanged(first_attempt)
    assert all(path.read_bytes() == text for path, text in second['prior'].items())


def test_same_day_same_contract_successors_keep_both_predecessors_and_publish_a_canonical_pass(
        origin, authorized, first_attempt, second, disposable, monkeypatch):
    third = attempt(origin, first_attempt, 3)
    third_review = reviewed(origin, second, 3)
    assert run(origin, authorized, third_review)['qualification'] == 'held'
    assert json.loads(third['state'].read_bytes())['used_date'] == RETRY_AT.date().isoformat()
    for _ in range(2):  # another invocation and a third invocation of this ordinal
        with pytest.raises(codex.Refused, match='already spent'):
            run(origin, authorized, third_review)
    with pytest.raises(codex.Refused, match='already spent'):
        run(origin, authorized, reviewed(origin, second, 3, 'alternative-review'))
    third_before = {path: path.read_bytes() for path in third.values()}
    fourth = attempt(origin, first_attempt, 4)

    def pass_case(name, copied, *_):
        spent = json.loads(fourth['spend'].read_bytes())
        assert spent['state'] == 'consumed' and spent['qualification'] is None
        assert spent['prior_authorization_sha256'] == digest(third['spend'])
        assert spent['prior_state_sha256'] == digest(third['state'])
        assert copied.program_pins['codex'].sha256 == first_attempt.release.bundle_digest
        return name.encode()

    monkeypatch.setattr(codex_cases, 'driver', lambda *a: nullcontext((None, pass_case)))
    assert run(origin, authorized, reviewed(origin, third, 4))['qualification'] == 'passed'
    receipt = qualification.retained_receipt(origin.ship, first_attempt.release, 'codex-release')
    assert set(receipt['cases']) == set(codex_cases.CASES)
    assert qualification.retained_receipt(origin.ship, replace(first_attempt.release, manifest_digest='e' * 64),
                                          'codex-release') is None
    assert qualification.retained_receipt(origin.ship, replace(first_attempt.release, contract='e' * 64),
                                          'codex-release') is None
    with pytest.raises(codex.Refused, match='prior attempt already passed'):
        run(origin, authorized, reviewed(origin, fourth, 5))
    second_unchanged(first_attempt, second)
    assert all(path.read_bytes() == data for path, data in third_before.items())
    assert len(disposable) == 4 and not authorized.publisher.seen


@pytest.mark.parametrize('changed', ['skipped', 'forked', 'authorization', 'fixed-state', 'missing', 'teardown',
                                     'changed-at-consume', 'bundle-at-consume'])
def test_successor_refuses_an_unproved_predecessor_or_artifact(
        origin, authorized, first_attempt, second, disposable, monkeypatch, changed):
    third = attempt(origin, first_attempt, 3)
    label = reviewed(origin, second, 4 if changed == 'skipped' else 3)
    if changed == 'forked':
        write_json(third['spend'].with_name(third['spend'].name.replace('-3.json', '-03.json')), {})
    elif changed == 'authorization':
        second['spend'].write_bytes(second['spend'].read_bytes() + b' ')
    elif changed == 'fixed-state':
        second['state'].write_bytes(second['state'].read_bytes() + b' ')
    elif changed == 'missing':
        second['state'].unlink()
    elif changed == 'teardown':
        write_json(second['state'], {**json.loads(second['state'].read_bytes()), 'teardown_pending': True})
        label = reviewed(origin, second, 3)
    elif changed.endswith('-at-consume'):
        require = codex_cases.require_discovered

        def change_after_preflight(ship, release, pin):
            require(ship, release, pin)
            if changed == 'changed-at-consume':
                second['state'].write_bytes(second['state'].read_bytes() + b' ')
            else:
                pin.path.chmod(0o700)
                pin.path.write_bytes(pin.path.read_bytes() + b' ')

        monkeypatch.setattr(codex_cases, 'require_discovered', change_after_preflight)
    with pytest.raises((codex.Refused, codex.Held) if changed == 'bundle-at-consume' else codex.Refused):
        run(origin, authorized, label)
    assert not third['spend'].exists() and not third['state'].exists()
    assert len(disposable) == 2 and not authorized.publisher.seen
    unchanged(first_attempt)


@pytest.mark.parametrize('at_consume', [False, True])
def test_cutoff_refuses_at_the_boundary_before_spend(
        origin, authorized, first_attempt, second, disposable, at_consume):
    third = attempt(origin, first_attempt, 3)
    label = reviewed(origin, second, 3)
    cutoff = codex.RETRY_CUTOFF
    moments = iter([cutoff - timedelta(microseconds=1)] * 2 + [cutoff] if at_consume else [cutoff])
    with pytest.raises(codex.Refused, match='authorization window has ended'):
        run(origin, authorized, label, clock=lambda: next(moments))
    assert not third['spend'].exists() and not third['state'].exists()
    assert len(disposable) == 2
    second_unchanged(first_attempt, second)


def test_spent_successor_interrupted_before_claim_never_becomes_its_own_predecessor(
        origin, authorized, first_attempt, second, disposable, monkeypatch):
    third = attempt(origin, first_attempt, 3)
    label = reviewed(origin, second, 3)
    original = codex._record

    def interrupted(folder, name, value):
        original(folder, name, value)
        if name == third['spend'].name:
            raise KeyboardInterrupt

    monkeypatch.setattr(codex, '_record', interrupted)
    with pytest.raises(KeyboardInterrupt):
        run(origin, authorized, label)
    assert json.loads(third['spend'].read_bytes())['state'] == 'consumed'
    assert not third['state'].exists()
    with pytest.raises(codex.Refused, match='already spent'):
        run(origin, authorized, label)
    # Even a newly reviewed ordinal cannot substitute for that incomplete outcome.
    review = json.loads((root(origin) / codex.RETRY_REVIEWS / f'{label}.json').read_bytes())
    write_json(root(origin) / codex.RETRY_REVIEWS / 'following.json',
               {**review, 'attempt': 4, 'prior_authorization_sha256': digest(third['spend'])})
    with pytest.raises(codex.Refused, match='no proved held outcome'):
        run(origin, authorized, 'following')
    assert len(disposable) == 2
    second_unchanged(first_attempt, second)


def test_pass_survives_an_interrupted_outcome_write_and_blocks_a_changed_contract(
        origin, authorized, first_attempt, second, disposable, monkeypatch):
    third = attempt(origin, first_attempt, 3)
    original = codex._record

    def interrupted(folder, name, value):
        if name == third['spend'].name and value['qualification'] == 'passed':
            raise KeyboardInterrupt
        original(folder, name, value)

    monkeypatch.setattr(codex, '_record', interrupted)
    monkeypatch.setattr(codex_cases, 'driver', lambda *a: nullcontext((None, lambda name, *_: name.encode())))
    with pytest.raises(KeyboardInterrupt):
        run(origin, authorized, reviewed(origin, second, 3))
    assert json.loads(third['spend'].read_bytes())['qualification'] is None
    assert qualification.retained_receipt(origin.ship, first_attempt.release, 'codex-release')
    changed_contract = hashlib.sha256(b'another generated qualification contract').hexdigest()
    monkeypatch.setattr(codex_cases, 'contract', lambda: changed_contract)
    assert qualification.retained_receipt(origin.ship, first_attempt.release, 'codex-release') is None
    with pytest.raises(codex.Refused, match='prior attempt already passed'):
        run(origin, authorized, reviewed(origin, third, 4))
    assert not attempt(origin, first_attempt, 4)['spend'].exists() and len(disposable) == 3
    second_unchanged(first_attempt, second)


def test_ordinary_pass_of_exact_artifact_on_another_contract_blocks_a_reviewed_successor(
        origin, authorized, first_attempt, second, disposable):
    historical = replace(first_attempt.release, contract=hashlib.sha256(b'historical generated contract').hexdigest())
    path = fixed_state(origin, historical)
    path.parent.mkdir(mode=0o700)
    cases = {name: dict(sha256=hashlib.sha256(name.encode()).hexdigest(), bytes=len(name))
             for name in codex_cases.CASES}
    state = qualification.State(asdict(historical), list(codex_cases.CASES), result='passed', cases=cases,
                                measurement_contract=historical.contract, used_date=RETRY_AT.date().isoformat())
    write_json(path, asdict(state))
    before = path.read_bytes()
    with pytest.raises(codex.Refused, match='prior attempt already passed'):
        run(origin, authorized, reviewed(origin, second, 3))
    assert len(disposable) == 2 and path.read_bytes() == before
    second_unchanged(first_attempt, second)


def test_missing_latest_spend_cannot_reuse_its_fixed_ordinal_on_another_contract(
        origin, authorized, first_attempt, second, disposable, monkeypatch):
    third = attempt(origin, first_attempt, 3)
    assert run(origin, authorized, reviewed(origin, second, 3))['qualification'] == 'held'
    old_state = third['state'].read_bytes()
    third['spend'].unlink()
    changed_contract = hashlib.sha256(b'changed generated contract').hexdigest()
    monkeypatch.setattr(codex_cases, 'contract', lambda: changed_contract)
    with pytest.raises(codex.Refused, match='missing its spent authorization'):
        run(origin, authorized, reviewed(origin, second, 3, 'reused-ordinal'))
    assert not attempt(origin, first_attempt, 3)['state'].exists()
    assert third['state'].read_bytes() == old_state and len(disposable) == 3
    second_unchanged(first_attempt, second)
