"""The third scheduled Codex check through its own bindings: the officer's admission, the captain's two stored reviews,
the installed copy, the mend's history in a private repository, and the command. All evidence is generated; a private
git repository stands for the framework checkout, and nothing is launched."""
import hashlib
import json
import subprocess
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from quarterdeck import cli, copy_state, install, post, release_qualification as fixed, retry_caller, ship as shipmod
from quarterdeck.harness import codex, codex_cases as cases, codex_release as release
from quarterdeck.ship import ProgramPin, ShipError


pytestmark = pytest.mark.usefixtures('synthetic_disk_room')
ENTRY = release.QUIET_RELEASE
VERSION = ENTRY.tag.removeprefix('rust-v')
SECOND_REVIEW = 'ord-20300101-0000-captain-abcd'
THIRD_REVIEW = SECOND_REVIEW.replace('ord-', 'ans-')
FIRST, SECOND, CURRENT = (letter * 64 for letter in 'abc')
NOW = datetime(2030, 1, 2, 10, tzinfo=UTC)
SPENT = NOW - timedelta(hours=2)
DAY = SPENT.date().isoformat()
OFFICER = 'deputy'
HOW = 'QD_SEAT and its session'


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def save(path, row):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(json.dumps(row, sort_keys=True) + '\n')
    path.chmod(0o600)
    return digest(path.read_bytes())


def store(runtime, message):
    path = post.Store(runtime).dir / f'{message.id}.json'
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_text(message.to_json())
    path.chmod(0o600)
    return path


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
    repo = tmp_path / 'framework'
    repo.mkdir()
    git(repo, 'init', '--quiet')
    git(repo, 'config', 'user.name', 'test')
    git(repo, 'config', 'user.email', 't@example.org')

    def commit(name):
        (repo / name).write_text(name)
        git(repo, 'add', name)
        git(repo, 'commit', '--quiet', '-m', name)
        return git(repo, 'rev-parse', 'HEAD')

    earlier = commit('earlier')
    old = commit('old')  # the copy the second check ran
    mend = commit('mend')
    installed = commit('installed')
    git(repo, 'checkout', '--quiet', '--orphan', 'other')
    git(repo, 'rm', '--quiet', '-rf', '.')
    unrelated = commit('unrelated')
    monkeypatch.setattr(install, 'source_repo', lambda origin: repo)

    runtime = tmp_path / 'runtime'
    for path in (runtime, runtime / 'programs', runtime / 'program-releases', runtime / 'post'):
        path.mkdir(mode=0o700)
    root = runtime / 'program-releases' / 'codex'
    previous_bundle = runtime / 'programs' / release.bundle_name('0.177.1', ENTRY.target, FIRST)
    origin = SimpleNamespace(
        folder=tmp_path, runtime=runtime, release_sources=('codex',), tended_by=None, program_candidates={},
        program_pins={'codex': ProgramPin('codex', previous_bundle / release.ENTRY, FIRST, previous_bundle)},
        seats={'captain': SimpleNamespace(role='captain'), OFFICER: SimpleNamespace(role='first-officer')})
    staged_name = release.bundle_name(VERSION, ENTRY.target, ENTRY.bundle_digest)  # the receipt's form, as staged reads it
    candidate = dict(tag=ENTRY.tag, version=VERSION, target=ENTRY.target, archive_sha256=ENTRY.archive_sha256,
                     path=f'runtime/programs/{staged_name}/{release.ENTRY}',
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
                    prior_state_sha256=original, failure_sha256=failure, installed=old, contract=SECOND)
    message = post.Message(SECOND_REVIEW, 'order', 'captain', OFFICER, SPENT - timedelta(hours=1),
                           release.SECOND_APPROVAL.format(**previous))
    second_path = store(runtime, message)
    proof = digest(message.to_json().encode())
    consumed = dict(**previous, review=message.id, reviewer=message.sender, reviewed_at=message.at.isoformat(),
                    review_sha256=proof, caller=dict(seat=OFFICER, how=HOW), used_date=DAY, candidate=candidate,
                    state='consumed', consumed_at=SPENT.isoformat(), qualification='held')
    name = release._authorization_name(ENTRY.tag, ENTRY.target)
    spent = root / release.RETRY_AUTHORIZATIONS / name
    spend = spent.with_name(release._retry_name(name, 3))
    spent_sha = save(spent, consumed)
    state = save(second / 'state.json', held(candidate, SECOND, 'quiet'))
    diagnostic = save(second / 'first-failure.json', quiet())
    binding = dict(previous, second_spend_sha256=spent_sha, second_review=message.id, second_review_sha256=proof,
                   second_contract=SECOND, second_state_sha256=state, second_failure_sha256=diagnostic,
                   mend=mend, installed=installed, contract=CURRENT)
    review = post.Message(THIRD_REVIEW, 'answer', 'captain', OFFICER, NOW - timedelta(hours=1),
                          release.THIRD_APPROVAL.format(**binding))
    review_path = store(runtime, review)
    copy = SimpleNamespace(checkout=False, qd=runtime / 'bin' / 'qd', warning=None, fact={'commit': installed})
    pin = SimpleNamespace(sha256=ENTRY.bundle_digest, verified=lambda: None)
    data = SimpleNamespace(origin=origin, root=root, repo=repo, earlier=earlier, old=old, mend=mend,
                           installed=installed, unrelated=unrelated, copy=copy, spent=spent, spend=spend,
                           second_path=second_path, review_path=review_path, message=message, review=review,
                           binding=binding, third=campaign(root, candidate, CURRENT) / fixed.reviewed_state_name(3),
                           calls=[])
    monkeypatch.setattr(release, '_target', lambda: ENTRY.target)
    monkeypatch.setattr(retry_caller, 'admit', lambda origin_: retry_caller.Caller(OFFICER, HOW))
    monkeypatch.setattr(copy_state, 'select', lambda folder: copy if folder == tmp_path else pytest.fail('folder'))
    monkeypatch.setattr(install, 'running_from', lambda folder: folder == copy.qd.parent)
    monkeypatch.setattr(shipmod, 'load', lambda folder: origin)
    monkeypatch.setattr(cases, 'contract', lambda: CURRENT)
    monkeypatch.setattr(release, 'staged', lambda runtime_, row: pin if row == candidate else None)

    @contextmanager
    def driver(*args):
        def measure(case, *rest):
            data.calls.append(case)
            return case.encode()
        yield None, measure

    def invoke(*args, exercise, after_teardown, **kwargs):
        assert json.loads(spend.read_text())['state'] == 'consumed'
        exercise(origin, None, None, {})
        after_teardown(True)
        return SimpleNamespace(exit_code=0, retained=None)

    monkeypatch.setattr(cases, 'driver', driver)
    monkeypatch.setattr(fixed.daily_live, 'invoke', invoke)
    monkeypatch.setattr(fixed, '_log_home', lambda *args: None)
    return data


def run(data, *, clock=lambda: NOW, review=THIRD_REVIEW):
    return release.qualify_reviewed_retry(data.origin, ENTRY.tag, ENTRY.archive_sha256, review, clock=clock)


def approve(data, **changes):
    """Write the third review again, naming the changed binding exactly."""
    data.binding.update(changes)
    data.review = replace(data.review, body=release.THIRD_APPROVAL.format(**data.binding))
    store(data.origin.runtime, data.review)


def respend(data, change):
    """Change the second spend record, then approve its new bytes, so only the record's own binding can refuse it."""
    row = json.loads(data.spent.read_text())
    change(row)
    approve(data, second_spend_sha256=save(data.spent, row))


def refused(data, **options):
    before = {path: path.read_bytes() for path in data.root.rglob('*.json')}
    with pytest.raises(release.Refused):
        run(data, **options)
    assert not data.spend.exists() and not data.calls
    assert before == {path: path.read_bytes() for path in before}


def test_the_real_bindings_admit_one_third_claim(chain):
    result = run(chain)
    assert result['attempt'] == 3 and result['outcome'] == 'passed' and chain.calls == list(cases.CASES)
    assert result['caller'] == dict(seat=OFFICER, how=HOW) and result['reviewer'] == 'captain'
    assert result['review'] == THIRD_REVIEW and result['review_sha256'] == digest(chain.review_path.read_bytes())
    assert result['second_review'] == SECOND_REVIEW
    assert result['second_review_sha256'] == digest(chain.second_path.read_bytes())
    assert (result['mend'], result['installed']) == (chain.mend, chain.installed)
    assert json.loads(chain.spend.read_text())['qualification'] == 'passed'
    with pytest.raises(release.Refused):
        run(chain)


# Caller: the officer admitted now, and the officer the second spend recorded.

@pytest.mark.parametrize('caller', ['operator', 'unadmitted', 'another-officer'])
def test_only_the_officer_admitted_now_takes_the_third(chain, monkeypatch, caller):
    def admit(origin):
        if caller == 'unadmitted':
            raise ShipError('another seat')
        if caller == 'operator':
            return retry_caller.Caller(None, 'operator shell')
        chain.origin.seats['other'] = SimpleNamespace(role='first-officer')
        return retry_caller.Caller('other', HOW)

    monkeypatch.setattr(retry_caller, 'admit', admit)
    if caller == 'another-officer':  # the third review names the new officer; the second spend and its review do not
        chain.review = replace(chain.review, to='other')
        store(chain.origin.runtime, chain.review)
    refused(chain)


@pytest.mark.parametrize('how', ['QD_SEAT and its session', 'its session, with QD_SEAT unset'])
def test_either_recorded_session_of_the_same_officer_is_accepted(chain, how):
    respend(chain, lambda row: row['caller'].update(how=how))
    assert run(chain)['outcome'] == 'passed'


SPEND_CHANGES = {
    'caller-seat': lambda row: row['caller'].update(seat='other'),
    'caller-how': lambda row: row['caller'].update(how='generated'),
    'caller-extra': lambda row: row['caller'].update(pane='%1'),
    'caller-missing': lambda row: row['caller'].pop('how'),
    'format-float': lambda row: row.update(format=2.0),
    'attempt-float': lambda row: row.update(attempt=2.0),
    'extra-field': lambda row: row.update(note='generated'),
    'review-third': lambda row: row.update(review=THIRD_REVIEW),
    'review-sha': lambda row: row.update(review_sha256='0' * 64),
    'reviewer': lambda row: row.update(reviewer='other'),
    'reviewed-at': lambda row: row.update(reviewed_at=(SPENT - timedelta(hours=3)).isoformat()),
    'consumed-naive': lambda row: row.update(consumed_at=SPENT.replace(tzinfo=None).isoformat()),
    'consumed-before-review': lambda row: row.update(consumed_at=(SPENT - timedelta(minutes=90)).isoformat()),
    'consumed-after-third': lambda row: row.update(consumed_at=(NOW - timedelta(minutes=30)).isoformat()),
    'used-date': lambda row: row.update(used_date='2030-01-01'),
    'candidate': lambda row: row['candidate'].update(release_identity='2' * 64),
    'second-is-first': lambda row: row.update(contract=FIRST),
    'qualification': lambda row: row.update(qualification='passed'),
    'state': lambda row: row.update(state='verified'),
}


@pytest.mark.parametrize('change', SPEND_CHANGES)
def test_the_second_spend_binds_even_when_the_third_review_names_its_new_bytes(chain, change):
    respend(chain, SPEND_CHANGES[change])
    refused(chain)


# Approval: both reviews read from the store, each from a declared captain to this officer.

@pytest.mark.parametrize('change', [
    dict(sender='other'), dict(to='other'), dict(kind='report'), dict(kind='order'),
    dict(at=(NOW - timedelta(hours=1)).replace(tzinfo=None)), dict(at=NOW - timedelta(hours=24, seconds=1)),
    dict(at=NOW + timedelta(seconds=1)), dict(at=SPENT - timedelta(seconds=1)),
])
def test_only_a_recent_captain_review_to_this_officer_after_the_second_spend(chain, change):
    chain.review = replace(chain.review, **change)
    store(chain.origin.runtime, chain.review)
    refused(chain)


@pytest.mark.parametrize('field', ['attempt 3', 'archive=', 'bundle=', 'daily=', 'first=', 'fixed=', 'failure=',
                                   'reason=', 'spent=', 'review=', 'proof=', 'second=', 'held=', 'diagnostic=',
                                   'quiet=', 'mend=', 'installed=', 'contract=', 'extra'])
def test_the_third_approval_is_one_exact_line(chain, field):
    body = chain.review.body
    assert body.count(field) == (0 if field == 'extra' else 1)
    body = body + '\nextra' if field == 'extra' else body.replace(field, field + '0')
    chain.review = replace(chain.review, body=body)
    store(chain.origin.runtime, chain.review)
    refused(chain)


def test_one_final_newline_is_the_same_approval(chain):
    chain.review = replace(chain.review, body=chain.review.body + '\n')
    store(chain.origin.runtime, chain.review)
    assert run(chain)['outcome'] == 'passed'


@pytest.mark.parametrize('change', ['captain-role', 'second-missing', 'second-body', 'second-to', 'third-missing'])
def test_the_stored_reviews_and_a_declared_captain_are_read_again(chain, change):
    if change == 'captain-role':
        chain.origin.seats['captain'].role = 'worker'
    elif change == 'second-missing':
        chain.second_path.unlink()
    elif change == 'third-missing':
        chain.review_path.unlink()
    else:  # a rewritten original, still in the store under its id
        field = dict(body=chain.message.body + ' extra') if change == 'second-body' else dict(to='other')
        store(chain.origin.runtime, replace(chain.message, **field))
    refused(chain)


# Entry: only the measured quiet release, with its 0.178.0 readings counted, and only after exactly one spend.

@pytest.mark.parametrize('change', ['reason', 'counted', 'rest', 'forked', 'gap'])
def test_only_the_measured_quiet_entry_reaches_a_third(chain, monkeypatch, change):
    if change == 'reason':
        monkeypatch.setattr(release, 'AUTHORIZED', (replace(ENTRY, reason='task-unconfirmed'),))
    elif change == 'counted':
        monkeypatch.setattr(codex, 'COUNTED_VERSIONS', codex.COUNTED_VERSIONS - {VERSION})
    elif change == 'rest':
        monkeypatch.setattr(codex.CodexHarness, 'background_rest_versions',
                            codex.CodexHarness.background_rest_versions - {VERSION})
    else:
        stem = chain.spent.name.removesuffix('.json')
        name = f'{stem}-attempt-03.json' if change == 'forked' else f'{stem}-attempt-4.json'
        save(chain.spent.with_name(name), {'state': 'consumed'})
    refused(chain)


def test_a_spent_third_is_final(chain):
    save(chain.spend, {'state': 'consumed'})
    before = chain.spend.read_bytes()
    with pytest.raises(release.Refused):
        run(chain)
    assert chain.spend.read_bytes() == before and not chain.calls


# Mend: a new commit after the copy the second check ran, present in the installed copy, read from git itself.

@pytest.mark.parametrize('case', ['equal', 'older', 'unrelated', 'unknown', 'installed-older', 'installed-unrelated',
                                  'no-repository', 'git-timeout', 'uppercase'])
def test_the_mend_descends_from_the_spent_copy_and_reaches_the_installed_one(chain, monkeypatch, case):
    if case in ('equal', 'older', 'unrelated', 'unknown'):
        mends = dict(equal=chain.old, older=chain.earlier, unrelated=chain.unrelated, unknown='f' * 40)
        approve(chain, mend=mends[case])
    elif case.startswith('installed-'):
        commit = chain.old if case == 'installed-older' else chain.unrelated
        chain.copy.fact['commit'] = commit
        approve(chain, installed=commit)
    elif case == 'no-repository':
        monkeypatch.setattr(install, 'source_repo', lambda origin: chain.repo.parent / 'no-repository-here')
    elif case == 'git-timeout':
        def slow(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], kwargs.get('timeout'))
        monkeypatch.setattr(subprocess, 'run', slow)
    else:
        chain.review = replace(chain.review, body=chain.review.body.replace(chain.mend, chain.mend.upper()))
        store(chain.origin.runtime, chain.review)
    refused(chain)


def test_the_mend_itself_may_be_the_installed_copy(chain):
    chain.copy.fact['commit'] = chain.mend
    approve(chain, installed=chain.mend)
    result = run(chain)
    assert result['outcome'] == 'passed' and result['mend'] == result['installed'] == chain.mend


# Command: the officer alone takes the third through the release command; every other proof keeps the operator check.

@pytest.mark.parametrize('seat', [OFFICER, 'other', None])
def test_only_the_officer_takes_the_third_through_the_command(chain, monkeypatch, seat):
    monkeypatch.setattr(cli, 'load_ship', lambda args: chain.origin)
    monkeypatch.setattr(retry_caller, 'operator_only', lambda *a: pytest.fail('operator route'))
    invoked = []

    def admit(origin):
        invoked.append(origin)
        if seat == 'other':
            raise ShipError('another seat')
        return retry_caller.Caller(seat, HOW)

    monkeypatch.setattr(retry_caller, 'admit', admit)
    qualify = release.qualify_reviewed_retry
    monkeypatch.setattr(release, 'qualify_reviewed_retry', lambda *a: qualify(*a, clock=lambda: NOW))
    args = cli.build_parser().parse_args(['release-qualify-authorized', 'codex', ENTRY.tag, ENTRY.archive_sha256,
                                          '--retry-proof', THIRD_REVIEW])
    result = cli.cmd_release_qualify_authorized(args)
    if seat == OFFICER:
        assert result.startswith('qualification passed') and chain.calls == list(cases.CASES)
        assert json.loads(chain.spend.read_text())['attempt'] == 3 and invoked == [chain.origin, chain.origin]
    else:
        assert args.exit_code == 2 and result.startswith('refused:') and invoked == [chain.origin]
        assert not chain.spend.exists() and not chain.calls


@pytest.mark.parametrize('proof', ['short', 'report', 'missing'])
def test_any_other_proof_keeps_the_operator_check(chain, monkeypatch, proof):
    monkeypatch.setattr(cli, 'load_ship', lambda args: chain.origin)

    def operator(origin, reason):
        raise ShipError('operator only')

    monkeypatch.setattr(retry_caller, 'operator_only', operator)
    review = dict(short=chain.review.short, report=THIRD_REVIEW.replace('ans-', 'rep-'), missing=None)[proof]
    args = SimpleNamespace(program='codex', tag=ENTRY.tag, archive_sha256=ENTRY.archive_sha256, retry_proof=review)
    with pytest.raises(ShipError, match='operator only'):
        cli.cmd_release_qualify_authorized(args)
    assert not chain.spend.exists() and not chain.calls
