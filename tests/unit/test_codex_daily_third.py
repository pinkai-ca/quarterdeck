"""Generated scheduled and quiet holds, with simulated reviews, installation and fixed measurements."""
import hashlib
import json
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import post, release_qualification as fixed, ship
from quarterdeck.harness import codex_cases as cases, codex_release as release


ENTRY = release.QUIET_RELEASE
VERSION = ENTRY.tag.removeprefix('rust-v')
FIRST, SECOND, CURRENT = (letter * 64 for letter in 'abc')
OLD, MEND, INSTALLED = (letter * 40 for letter in 'def')
NOW = datetime(2032, 3, 4, 10, tzinfo=UTC)
SPENT = NOW - timedelta(hours=2)
DAY = SPENT.date().isoformat()


@dataclass(frozen=True)
class Officer:
    seat: str = 'example-officer'
    how: str = 'QD_SEAT and its session'


def digest(value):
    return hashlib.sha256(value).hexdigest()


def save(path, row):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(row, sort_keys=True) + '\n')
    path.chmod(0o600)
    return digest(path.read_bytes())


def quiet():
    return dict(format=1, case='quiet', phase='fixed-case', reason='case-unproved',
                probes=[dict(name=name, passed=True) for name in ('launch', 'door', 'paste', 'report', 'file', 'record')],
                detail=dict(verdict=dict(state=True, hold='tools-unknown'),
                            record=dict(turn_open=False, queued=0, queue_error=False, pending='unknown'),
                            record_hold='tools-unknown', left=None, first_failed='hold:tools-unknown',
                            screen_path='skipped:version',
                            version=dict(launched=VERSION, gate='reached', measured=False, rest=False)))


def campaign(root, candidate, contract):
    return root / (fixed.FIXED_PREFIX + fixed._fixed_key(release.release(candidate, contract)))


def held(candidate, contract, reserved):
    observed = {}
    for name in cases.CASES:
        if name == reserved:
            break
        value = json.dumps({'case': name, 'observation': 'ordinary-subscription-task'}, sort_keys=True).encode()
        observed[name] = dict(bytes=len(value), sha256=digest(value))
    return asdict(fixed.State(asdict(release.release(candidate, contract)), list(cases.CASES), used_date=DAY,
                              failures=1, result='held', reserved=reserved, reason='case outcome unknown',
                              measurement_contract=contract, cases=observed))


@pytest.fixture
def chain(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    for path in (runtime, runtime / 'programs', runtime / 'program-releases'):
        path.mkdir(mode=0o700)
    root = runtime / 'program-releases' / 'codex'
    old = runtime / 'programs' / release.bundle_name('0.177.1', ENTRY.target, FIRST)
    origin = SimpleNamespace(folder=tmp_path, runtime=runtime, release_sources=('codex',), tended_by=None,
                             program_pins={'codex': ship.ProgramPin('codex', old / release.ENTRY, FIRST, old)},
                             program_candidates={})
    candidate = dict(tag=ENTRY.tag, version=VERSION, target=ENTRY.target, archive_sha256=ENTRY.archive_sha256,
                     release_identity='1' * 64, bundle_digest=ENTRY.bundle_digest,
                     signing_identity=release.signature.identity(VERSION), signing_issuer=release.signature.ISSUER)
    daily = root / 'state.json'
    daily_sha = save(daily, asdict(release.State(DAY, result='staged', qualification='held',
                                                 version=VERSION, candidate=candidate)))
    first = campaign(root, candidate, FIRST)
    second = campaign(root, candidate, SECOND)
    original = save(first / 'state.json', held(candidate, FIRST, 'launch'))
    failure = save(first / 'first-failure.json', dict(format=1, case='launch', phase='delivery', reason=ENTRY.reason))
    previous = dict(format=2, attempt=2, **asdict(ENTRY), daily_sha256=daily_sha, prior_contract=FIRST,
                    prior_state_sha256=original, failure_sha256=failure, installed=OLD, contract=SECOND)
    officer = Officer()

    def review_id(hour):
        return f'ord-{SPENT:%Y%m%d}-{hour:02d}00-example-chief-{hour:06x}'

    message = post.Message(review_id(7), 'order', 'example-chief', officer.seat,
                           SPENT - timedelta(hours=1), release.SECOND_APPROVAL.format(**previous))
    proof = digest(message.to_json().encode())
    consumed = dict(**previous, review=message.id, reviewer=message.sender, reviewed_at=message.at.isoformat(),
                    review_sha256=proof, caller=asdict(officer), used_date=DAY, candidate=candidate, state='consumed',
                    consumed_at=SPENT.isoformat(), qualification='held')
    name = release._authorization_name(ENTRY.tag, ENTRY.target)
    spent = root / release.RETRY_AUTHORIZATIONS / name
    spend = spent.with_name(release._retry_name(name, 3))
    old_spend = save(spent, consumed)
    state = save(second / 'state.json', held(candidate, SECOND, 'quiet'))
    diagnostic = save(second / 'first-failure.json', quiet())
    binding = dict(previous, second_spend_sha256=old_spend, second_review=message.id, second_review_sha256=proof,
                   second_contract=SECOND, second_state_sha256=state, second_failure_sha256=diagnostic,
                   mend=MEND, installed=INSTALLED, contract=CURRENT)
    review = replace(message, id=review_id(9), at=NOW - timedelta(hours=1),
                     body=release.THIRD_APPROVAL.format(**binding))
    pin = SimpleNamespace(sha256=ENTRY.bundle_digest, verified=lambda: None)
    third = campaign(root, candidate, CURRENT) / fixed.reviewed_state_name(3)
    data = SimpleNamespace(origin=origin, root=root, daily=daily, first=first, second=second, spent=spent,
                           spend=spend, third=third, candidate=candidate, message=message, review=review,
                           calls=[], fail=False)
    monkeypatch.setattr(release, '_target', lambda: ENTRY.target)
    monkeypatch.setattr(release, '_officer', lambda origin: officer)
    monkeypatch.setattr(release, '_second_review', lambda origin, key, seat:
                        {message.id: data.message, review.id: data.review}[key])
    monkeypatch.setattr(release, '_installed', lambda origin: INSTALLED)
    monkeypatch.setattr(release, '_contains_mend', lambda origin, old, mend, new: (old, mend, new) == (OLD, MEND, INSTALLED))
    monkeypatch.setattr(ship, 'load', lambda folder: origin)
    monkeypatch.setattr(cases, 'contract', lambda: CURRENT)
    monkeypatch.setattr(release, 'staged', lambda runtime, row: pin if row == candidate else None)

    @contextmanager
    def driver(*args):
        def measure(name, *args):
            data.calls.append(name)
            if data.fail and name == 'quiet':
                raise fixed.Held('generated hold')
            return name.encode()
        yield None, measure

    def invoke(*args, exercise, after_teardown, **kwargs):
        assert json.loads(spend.read_text())['state'] == 'consumed'
        assert json.loads(third.read_text())['result'] == 'attempting'
        try:
            exercise(origin, None, None, {})
        except fixed.Held:
            return SimpleNamespace(exit_code=1, retained=None)
        finally:
            after_teardown(True)
        return SimpleNamespace(exit_code=0, retained=None)

    monkeypatch.setattr(cases, 'driver', driver)
    monkeypatch.setattr(fixed.daily_live, 'invoke', invoke)
    monkeypatch.setattr(fixed, '_log_home', lambda *args: None)
    return data


def run(data, *, clock=lambda: NOW):
    return release.qualify_reviewed_retry(data.origin, ENTRY.tag, ENTRY.archive_sha256, data.review.id, clock=clock)


@pytest.mark.parametrize('outcome', ['passed', 'held'])
def test_one_independent_reviewed_claim_with_readback(chain, outcome):
    earlier = {p: p.read_bytes() for p in chain.root.rglob('*.json')}
    chain.fail = outcome == 'held'
    result = run(chain)
    assert result['attempt'] == 3 and result['outcome'] == outcome
    assert json.loads(chain.spend.read_text())['qualification'] == outcome
    assert json.loads(chain.third.read_text())['result'] == outcome
    receipt = fixed.retained_receipt(chain.origin, release.release(chain.candidate, CURRENT), 'codex-release')
    if chain.fail:
        assert receipt is None and chain.calls[-1] == 'quiet'
    else:
        assert chain.calls == list(cases.CASES) and set(receipt['cases']) == set(cases.CASES)
    with pytest.raises(release.Refused):
        run(chain)
    chain.spend.unlink()
    with pytest.raises(release.Refused):
        run(chain)
    assert earlier == {p: p.read_bytes() for p in earlier}


@pytest.mark.parametrize('field', ['daily', 'spent', 'first', 'second', 'diagnostic', 'first-failure'])
def test_exact_bytes_even_when_json_is_unchanged(chain, field):
    path = dict(daily=chain.daily, spent=chain.spent, first=chain.first / 'state.json',
                second=chain.second / 'state.json', diagnostic=chain.second / 'first-failure.json',
                **{'first-failure': chain.first / 'first-failure.json'})[field]
    path.write_bytes(path.read_bytes() + b' ')
    with pytest.raises(release.Refused):
        run(chain)
    assert not chain.spend.exists() and not chain.calls


@pytest.mark.parametrize('change', [
    lambda row: row.update(case='tool'), lambda row: row.update(reason='other'),
    lambda row: row['probes'].reverse(), lambda row: row['probes'][3].update(passed=1),
    lambda row: row['detail']['record'].update(queued=False), lambda row: row['detail'].update(left='queue'),
    lambda row: row['detail']['version'].update(measured=True), lambda row: row['detail'].update(screen_path='read'),
])
def test_quiet_requires_all_six_and_the_exact_version_stop(change):
    row = quiet()
    assert release._quiet_failure(row, VERSION)
    change(row)
    assert not release._quiet_failure(row, VERSION)


@pytest.mark.parametrize('point', ['before', 'after'])
def test_spend_survives_interruption_before_native_claim(chain, point, monkeypatch):
    def stop(*args, **kwargs):
        if point == 'after':
            args[4]()
        raise InterruptedError()

    monkeypatch.setattr(release, '_qualify_once', stop)
    with pytest.raises(InterruptedError):
        run(chain)
    assert not chain.third.exists() and not chain.calls
    if point == 'after':
        assert json.loads(chain.spend.read_text())['qualification'] is None
        with pytest.raises(release.Refused):
            run(chain)
    else:
        assert not chain.spend.exists()


@pytest.mark.parametrize('when', ['entry', 'spend'])
@pytest.mark.parametrize('change', ['spent', 'review', 'contract', 'staged-newer', 'declared-newer', 'prior-pass',
                                    'diagnostic', 'case', 'installation'])
def test_evidence_must_still_match_at_spend(chain, monkeypatch, when, change):
    def drift():
        if change == 'spent':
            chain.spent.unlink()
        elif change == 'review':
            chain.message = replace(chain.message, at=SPENT - timedelta(days=2))
        elif change == 'contract':
            monkeypatch.setattr(cases, 'contract', lambda: SECOND)
        elif change in ('staged-newer', 'declared-newer'):
            bundle = chain.origin.runtime / 'programs' / release.bundle_name('0.179.0', ENTRY.target, FIRST)
            if change == 'staged-newer':
                bundle.mkdir()
            else:
                chain.origin.program_candidates['codex'] = ship.ProgramPin('codex', bundle / release.ENTRY, FIRST, bundle)
        elif change == 'prior-pass':
            other = campaign(chain.root, chain.candidate, '0' * 64)
            row = held(chain.candidate, '0' * 64, None)
            save(other / 'state.json', dict(row, failures=0, result='passed', reason=None))
        elif change == 'diagnostic':
            save(chain.second / 'first-failure.json', dict(quiet(), phase='other'))
        elif change == 'case':
            row = held(chain.candidate, SECOND, 'quiet')
            del row['cases']['screen']
            save(chain.second / 'state.json', row)
        else:
            monkeypatch.setattr(release, '_installed', lambda origin: OLD)

    if when == 'entry':
        drift()
    else:
        def attempt(*args, **kwargs):
            drift()
            args[4]()
            pytest.fail('unexpected spend')
        monkeypatch.setattr(release, '_qualify_once', attempt)
    with pytest.raises(release.Refused):
        run(chain)
    assert not chain.spend.exists() and not chain.calls


def test_second_approval_stays_spent(chain):
    chain.review = chain.message
    with pytest.raises(release.Refused, match='already spent'):
        run(chain)
    assert not chain.spend.exists()


@pytest.mark.parametrize('times', [(NOW + timedelta(days=1),), (NOW, NOW + timedelta(days=1)),
                                   (NOW, NOW + timedelta(hours=15))])
def test_review_window_and_claim_day_at_both_checks(chain, times):
    with pytest.raises(release.Refused):
        run(chain, clock=iter(times).__next__)
    assert not chain.spend.exists() and not chain.calls


@pytest.mark.parametrize('defect', ['batch-day', 'claim-day', 'old-contract', 'not-consumed', 'unfinished', 'teardown'])
def test_changed_predecessors_hold_even_with_a_fresh_hash(chain, defect):
    if defect == 'batch-day':
        path = chain.daily
        change = dict(used_date=(SPENT + timedelta(days=1)).date().isoformat())
    elif defect in ('claim-day', 'teardown'):
        path = chain.second / 'state.json'
        change = dict(used_date=(SPENT + timedelta(days=1)).date().isoformat()) if defect == 'claim-day' else dict(
            teardown_pending=True)
    else:
        path = chain.spent
        change = {'old-contract': dict(contract=CURRENT), 'not-consumed': dict(state='verified'),
                  'unfinished': dict(qualification=None)}[defect]
    original = digest(path.read_bytes())
    updated = save(path, dict(json.loads(path.read_text()), **change))
    assert original in chain.review.body and updated != original
    chain.review = replace(chain.review, body=chain.review.body.replace(original, updated))
    with pytest.raises(release.Refused):
        run(chain)
    assert not chain.spend.exists() and not chain.calls
