"""Generated: the one reviewed third attempt after a first attempt held at evidence and its reviewed retry held at the
candidate's same-version restart by the grouped unread stop, on fakes: no program, pool, server, network or live run;
every file, digest and reading is synthetic, and a synthetic digest stands in for the release's own.

The first attempt is the 2.1.358 evidence hold its reviewed retry takes. The retry, linked to it, reserved every stage
from the baseline's start to the restart in order; its five earlier inputs were submitted and the restart's was not,
and it held at that stage with the stop first and then only case lines in contract order. The third attempt is taken
on a fresh line of its own, naming both attempts' files and inventories, the stage and a strictly newer mend, by the
declared first officer alone, once, with nothing of either earlier attempt left. Every other later stop has no third
attempt, and a reviewed publication reads the same chain with the third attempt's folder in place.
"""
from __future__ import annotations

from datetime import timedelta
from hashlib import sha256
import json
from types import SimpleNamespace

import pytest

from quarterdeck import retry_caller
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_publication_evidence as evidence
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_shapes as shapes
from quarterdeck.harness import claude_qualification_usage as meter
from quarterdeck.harness import claude_release as release
from quarterdeck.harness import claude_reviewed_publication as reviewed
from quarterdeck.harness.claude_qualification_seat import HOME_STAGES, PRIVATE_HOME

from .test_claude_qualification import EVIDENCE_STATE
from .test_claude_qualification_evidence_retry import SOCKET, first_unchanged
from .test_claude_qualification_evidence_retry_358 import approve as approve_retry
from .test_claude_qualification_evidence_retry_358 import world  # noqa: F401  (a fixture)
from .test_claude_qualification_restart_third import RETRY_RUNNING, THIRD_MEND, ThirdTransport
from .test_claude_qualification_restart_third import officer  # noqa: F401  (a fixture)
from .test_claude_qualification_retry import MEND, NOW, RUNNING, review

Step = forms.Step
SECOND_SOCKET = '/synthetic/runtime/qd-pt-synthetic-retry/s'
# The retry's held lines as measured: the stop, then these cases in contract order, four of them contract exclusions.
HELD_CASES = ('remote-resume', 'remote-wake', 'reactive-compact', 'terminal-overload', 'usage-refusal',
              'bash-restart', 'remote-cleanup', 'operator-program')
EXCLUDED = ('remote-wake', 'reactive-compact', 'terminal-overload', 'usage-refusal')
INPUTS = ('01', '04', '05', '06', '07', '08')  # the six stages to the restart that reserve an input, in order


def case(name, reason=None):
    return qualification.case_line(name, reason or (forms.EXCLUDED if name in EXCLUDED else 'missing observation'))


def held_lines(names=HELD_CASES):
    return [qualification.GROUPED_UNPROVED, *(case(name) for name in names)]


def first_hashes(world):
    return dict(started=sha256(world.first['started.json']).hexdigest(),
                result=sha256(world.first['result.json']).hexdigest())


def second_folder(world):
    return world.folder / forms.RETRY_FOLDER


def write_second(world, *, lines=None, last_input=qualification.INPUT_NOT_SUBMITTED, steps=None, stage=None,
                 usage=None, links=None, home='private', admission=None, drop=(), extra=None):
    """The reviewed retry's folder as the measured one has it, by shape: every file synthetic. Each keyword changes
    one thing of that shape."""
    runtime, digest = world.origin.runtime, world.candidate.sha256
    claim = json.loads(world.first['started.json'])
    tickets, receipts, _ = qualification._planned(steps or qualification.RESTART_STEPS, digest,
                                                  claim['baseline']['sha256'], last_input=last_input)
    retry = dict(attempt=2, review=world.retry_review, mend=MEND, running=RETRY_RUNNING, first=first_hashes(world))
    files = {
        'started.json': forms.canonical(dict(claim, retry={**retry, **(links or {})})),
        **tickets, **receipts,
        'socket.json': forms.canonical({'contract': forms.CONTRACT, 'socket': SECOND_SOCKET}),
        qualification.RECORD_SHAPES: forms.canonical(shapes.diagnostics()),
        PRIVATE_HOME: forms.canonical({'contract': forms.CONTRACT, 'home': dict.fromkeys(HOME_STAGES, home)}),
        qualification.SUBSCRIPTION: qualification.Choice('secondary', (('secondary', 'room'),)).encoded(),
        'result.json': forms.canonical(dict(
            contract=forms.CONTRACT, state='held', stage=stage or Step.CANDIDATE_RESTART.value,
            details=held_lines() if lines is None else list(lines), admission=admission,
            usage=meter.unmeasured() if usage is None else usage)),
        **(extra or {}),
    }
    with release._directory(runtime) as top, release._state_folder(top) as source:
        with release._directory(source.path / 'qualifications', 0o700, create_in=source) as parent:
            with release._directory(parent.path / digest, 0o700, create_in=parent) as first:
                with release._directory(first.path / forms.RETRY_FOLDER, 0o700, create_in=first) as folder:
                    for name, raw in files.items():
                        if name not in drop:
                            qualification._publish(folder, name, raw)
    held = qualification.saved_result(runtime, digest, attempt=2)
    assert held.state == 'held'
    qualification.report_hold(world.origin, digest, held, attempt=2)  # the notices, as the retry posts them


@pytest.fixture
def pair(world):  # noqa: F811
    world.retry_review = approve_retry(world)  # the retry's own review, a real captain message
    write_second(world)
    world.second = {path.name: path.read_bytes() for path in second_folder(world).iterdir()}
    world.inventories = dict(first=qualification.inventory(world.folder, skip=forms.RETRY_FOLDER),
                             second=qualification.inventory(second_folder(world)))
    return world


def second_hashes(world):
    return dict(started=sha256(world.second['started.json']).hexdigest(),
                result=sha256(world.second['result.json']).hexdigest())


def third_line(world, *, mend=THIRD_MEND, first=None, second=None, first_files=None, files=None, stage=None,
               digest=None):
    one, two = first or first_hashes(world), second or second_hashes(world)
    return qualification.EVIDENCE_THIRD_REVIEW.format(
        digest=digest or world.candidate.sha256, first_started=one['started'], first_result=one['result'],
        first_files=first_files or world.inventories['first'], started=two['started'], result=two['result'],
        files=files or world.inventories['second'], stage=stage or Step.CANDIDATE_RESTART.value, mend=mend,
        contract=forms.CONTRACT)


def third_review(world, *, at=NOW - timedelta(hours=1), body=None, **line):
    return review(world, at=at, body=(third_line(world, **line) if body is None else body) + '\n')


def third(world, message=None, transport=None, *, mend=THIRD_MEND, **options):
    # Three distinct commits, in order: the reviewed retry ran RETRY_RUNNING, the third mend descends strictly from
    # it, and the code that runs the third attempt (RUNNING) contains that mend. Only those directed edges hold.
    options.setdefault('now', lambda: NOW)
    options.setdefault('running', lambda: RUNNING)
    options.setdefault('contains', lambda found, commit: (found, commit) == (mend, RUNNING))
    options.setdefault('descends', lambda previous, found: (previous, found) == (RETRY_RUNNING, mend))
    return qualification.retry(world.origin, world.candidate.sha256, message or third_review(world, mend=mend),
                               attempt=3, transport=(transport or ThirdTransport(world)).open,
                               sweep=lambda: world.sweep, clock=lambda: world.now, **options)


def claimed(world):
    return (world.folder / forms.THIRD_FOLDER / 'started.json').exists()


def second_unchanged(world):
    folder = second_folder(world)
    return {path.name: path.read_bytes() for path in folder.iterdir()} == world.second


def inventories_unchanged(world):
    return (qualification.inventory(world.folder, skip=(forms.RETRY_FOLDER, forms.THIRD_FOLDER))
            == world.inventories['first']
            and qualification.inventory(second_folder(world)) == world.inventories['second'])


def refused(world, words, **options):
    transport = options.pop('transport', None) or ThirdTransport(world)
    with pytest.raises(qualification.RetryRefused) as caught:
        third(world, transport=transport, **options)
    assert str(caught.value).startswith(words) and not caught.value.spent, str(caught.value)
    assert transport.opened == 0 and not claimed(world)
    assert first_unchanged(world) and second_unchanged(world)
    return caught.value


# ---- the measured shape and its one third attempt -----------------------------------------------------------------

def test_the_line_is_its_own_and_the_stage_is_the_measured_one():
    assert qualification.EVIDENCE_THIRD_STAGE == Step.CANDIDATE_RESTART
    assert qualification.RESTART_STEPS[-1] == Step.CANDIDATE_RESTART and len(qualification.RESTART_STEPS) == 9
    heads = [form.split(':', 1)[0] for form in (qualification.EVIDENCE_THIRD_REVIEW, qualification.RESTART_THIRD_REVIEW,
                                                qualification.THIRD_REVIEW, qualification.EVIDENCE_358_REVIEW)]
    assert len(set(heads)) == 4, 'no other approval line begins as this one does'
    order = [item.name for item in forms.CASES]
    assert sorted(HELD_CASES, key=order.index) == list(HELD_CASES)


def test_the_history_is_read_exactly_and_nothing_is_written(pair):
    before = {path: path.read_bytes() for path in (*pair.folder.iterdir(), *second_folder(pair).iterdir())
              if path.is_file()}
    first, claim, second, shape, files = qualification.third_chain(pair.origin.runtime, pair.candidate.sha256)
    assert shape == 'evidence-restart' and claim == json.loads(pair.first['started.json'])
    assert (first, second, files) == (first_hashes(pair), second_hashes(pair), pair.inventories)
    names = sorted(path.name for path in second_folder(pair).iterdir() if path.name[:2].isdigit())
    assert names == sorted([f'{index:02d}.json' for index in range(9)] + [f'{index}.input.json' for index in INPUTS])
    receipts = {name[:2]: json.loads((second_folder(pair) / f'{name}.input.json').read_bytes())['input']
                for name in INPUTS}
    assert receipts == {**dict.fromkeys(INPUTS[:-1], qualification.INPUT_SUBMITTED),
                        '08': qualification.INPUT_NOT_SUBMITTED}
    assert {path: path.read_bytes() for path in before} == before
    assert not (pair.folder / forms.THIRD_FOLDER).exists()


def test_one_third_attempt_runs_once_by_the_first_officer(pair):
    message = third_review(pair)
    transport = ThirdTransport(pair)
    result = third(pair, message, transport)
    assert result.state == EVIDENCE_STATE and (transport.opened, transport.closed) == (1, 1)
    assert pair.officer == [pair.origin.name], 'the first officer was asked, once'
    claim = json.loads((pair.folder / forms.THIRD_FOLDER / 'started.json').read_bytes())
    assert forms._retry(claim['retry'], 3)
    assert claim['retry'] == dict(attempt=3, review=message, mend=THIRD_MEND, running=RUNNING,
                                  first=first_hashes(pair), second=second_hashes(pair))
    assert first_unchanged(pair) and second_unchanged(pair) and inventories_unchanged(pair)
    with pytest.raises(qualification.RetryRefused, match='spent') as again:
        third(pair, third_review(pair))
    assert again.value.spent


def test_a_deferred_entry_leaves_the_third_folder_and_the_next_reads_the_same_first(pair):
    """A first entry deferred at the sweep, after the third attempt's own folder was made and before its claim: the
    next entry reads the first attempt the same with that folder beside the retry's, and takes the attempt once."""
    pair.sweep = qualification.Sweep(True, None)
    result = third(pair)
    assert result.state == 'deferred' and not claimed(pair)
    assert (pair.folder / forms.THIRD_FOLDER).is_dir()
    assert qualification.third_chain(pair.origin.runtime, pair.candidate.sha256)[4] == pair.inventories
    pair.sweep = qualification.Sweep(False, None)
    assert third(pair).state == EVIDENCE_STATE and claimed(pair)


def test_the_service_never_takes_it(pair):
    qualification.run_pending(pair.origin, clock=lambda: pair.now)
    assert not (pair.folder / forms.THIRD_FOLDER).exists()


@pytest.mark.parametrize('caller', [retry_caller.Caller(None, 'an operator shell'),
                                    retry_caller.Caller('worker', 'another seat')], ids=['shell', 'other-seat'])
def test_only_the_first_officer_takes_it(pair, monkeypatch, caller):
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: caller if caller.seat is None else (_ for _ in ()).throw(
        qualification.ShipError('worker is a worker seat')))
    refused(pair, qualification.EVIDENCE_THIRD_CALLER)


def test_the_preflight_names_what_the_line_binds_and_holds_on_remains(pair, monkeypatch):
    digest = pair.candidate.sha256
    assert qualification.evidence_third_preflight(pair.origin.runtime, digest) == (
        f"no remains of either attempt found; digest {digest} first {first_hashes(pair)['started']} "
        f"{first_hashes(pair)['result']} files {pair.inventories['first']} second {second_hashes(pair)['started']} "
        f"{second_hashes(pair)['result']} files {pair.inventories['second']} stage {Step.CANDIDATE_RESTART.value}")
    monkeypatch.setattr(qualification, '_unix_sockets', lambda: {SECOND_SOCKET})
    assert qualification.evidence_third_preflight(pair.origin.runtime, digest) == (
        f'held: {qualification.EVIDENCE_REMAINS}')
    assert not (pair.folder / forms.THIRD_FOLDER).exists()


# ---- the reviewed publication reads the same chain with the third attempt in place --------------------------------

def test_a_reviewed_publication_of_the_third_reads_both_histories_unchanged(pair, monkeypatch):
    message = third_review(pair)
    result = third(pair, message)
    assert result.state == EVIDENCE_STATE
    runtime, digest = pair.origin.runtime, pair.candidate.sha256
    approval, own_mend = reviewed._approved_on(pair.origin, digest, 3)
    assert own_mend and approval(THIRD_MEND) == third_line(pair)
    first, _, second, shape, files = qualification.third_chain(runtime, digest)
    assert (shape, first, second, files) == ('evidence-restart', first_hashes(pair), second_hashes(pair),
                                             pair.inventories)
    at = NOW - timedelta(minutes=30)
    monkeypatch.setattr(reviewed, '_invocation', lambda *args: (at, at))
    started, saved = reviewed.verify_locked(pair.origin, digest, result.admission, attempt=3, review=message)
    raws = {name: (pair.folder / forms.THIRD_FOLDER / name).read_bytes() for name in ('started.json', 'result.json')}
    assert (started, saved) == (sha256(raws['started.json']).hexdigest(), sha256(raws['result.json']).hexdigest())
    # Every link of the chain, by the earlier attempts' actual bytes, as the common publication compares them.
    pin = pair.origin.program_pins[forms.PROGRAM]
    baseline = forms.Artifact(release._active_version(pin), pin.sha256)
    request = SimpleNamespace(digest=digest, admission_digest=result.admission, attempt=3, review=message)
    linked = evidence._claims(pair.origin, request, pair.candidate, baseline)
    canonical = tuple(sha256(forms.canonical(qualification._saved_metadata(
        pair.folder / forms.THIRD_FOLDER / name))).hexdigest() for name in ('started.json', 'result.json'))
    assert linked == canonical
    assert first_unchanged(pair) and second_unchanged(pair) and inventories_unchanged(pair)
    # The retry's own route reads the first attempt as it always did: the third attempt's folder is not its shape.
    with pytest.raises(qualification.RetryRefused) as earlier:
        qualification._evidence_attempt(runtime, digest)
    assert str(earlier.value) == qualification.FIRST_NOT_RETRIABLE
    other = third_review(pair, mend='5' * 40)  # the same records, another mend than the attempt claimed
    with pytest.raises(reviewed.Refused, match='another mend'):
        reviewed.verify_locked(pair.origin, digest, result.admission, attempt=3, review=other)


def test_a_publication_after_a_byte_of_the_retry_moved_is_refused(pair, monkeypatch):
    message = third_review(pair)
    result = third(pair, message)
    at = NOW - timedelta(minutes=30)
    monkeypatch.setattr(reviewed, '_invocation', lambda *args: (at, at))
    folder = second_folder(pair)
    folder.chmod(0o700)
    (folder / 'hold-desk.json').chmod(0o600)
    (folder / 'hold-desk.json').write_bytes(b'{}\n')
    with pytest.raises(reviewed.Refused):
        reviewed.verify_locked(pair.origin, pair.candidate.sha256, result.admission, attempt=3, review=message)


# ---- the approval: fresh, its own, exactly these ------------------------------------------------------------------

def test_the_retry_s_own_review_never_stands_for_the_third(pair):
    refused(pair, qualification.EVIDENCE_THIRD_REUSED, message=pair.retry_review)


def test_the_retry_s_approval_line_or_its_links_never_approve_the_third(pair):
    """The retry's own line, freshly sent; the restart third's line and the baseline third's line over the same
    records: none is this attempt's approval."""
    retry_line = approve_retry(pair)
    refused(pair, 'the review is not exactly one approval', message=retry_line)
    restart = qualification.RESTART_THIRD_REVIEW.format(
        digest=pair.candidate.sha256, first_started=first_hashes(pair)['started'],
        first_result=first_hashes(pair)['result'], started=second_hashes(pair)['started'],
        result=second_hashes(pair)['result'], files=pair.inventories['second'], mend=THIRD_MEND,
        contract=forms.CONTRACT)
    refused(pair, 'the review is not exactly one approval', message=third_review(pair, body=restart))
    baseline = qualification.THIRD_REVIEW.format(
        digest=pair.candidate.sha256, started=second_hashes(pair)['started'], result=second_hashes(pair)['result'],
        mend=THIRD_MEND, contract=forms.CONTRACT)
    refused(pair, 'the review is not exactly one approval', message=third_review(pair, body=baseline))


REVIEWS = {
    'first-inventory': dict(first_files='f' * 64),
    'second-inventory': dict(files='f' * 64),
    'inventories-swapped': 'swap',
    'first-started': dict(first=dict(started='f' * 64, result=None)),
    'second-result': dict(second=dict(started=None, result='f' * 64)),
    'files-swapped': dict(first='second', second='first'),
    'other-stage': dict(stage='evidence'),
    'other-digest': dict(digest='e' * 64),
}


@pytest.mark.parametrize('change', sorted(REVIEWS))
def test_a_review_of_anything_else_takes_nothing(pair, change):
    spec = REVIEWS[change]
    if spec == 'swap':
        spec = dict(first_files=pair.inventories['second'], files=pair.inventories['first'])
    elif change == 'files-swapped':
        spec = dict(first=second_hashes(pair), second=first_hashes(pair))
    else:
        for key in ('first', 'second'):
            if key in spec:
                base = first_hashes(pair) if key == 'first' else second_hashes(pair)
                spec = {**spec, key: {name: value or base[name] for name, value in spec[key].items()}}
    refused(pair, 'the review is not exactly one approval', message=third_review(pair, **spec))


@pytest.mark.parametrize('when', ['stale', 'ahead'])
def test_a_review_that_is_not_fresh_takes_nothing(pair, when):
    at = NOW - timedelta(hours=qualification.REVIEW_HOURS, minutes=1) if when == 'stale' else NOW + timedelta(minutes=5)
    refused(pair, 'the review is not from the last', message=third_review(pair, at=at))


def test_a_review_gone_stale_at_the_claim_takes_nothing(pair, monkeypatch):
    """Fresh at the start and under the lock, stale at the claim itself: nothing is claimed."""
    late = []
    real = qualification._blocked

    def blocked(sweep, clock):  # read just before the claim's own checks
        late.append(True)
        return real(sweep, clock)

    monkeypatch.setattr(qualification, '_blocked', blocked)
    later = NOW + timedelta(hours=qualification.REVIEW_HOURS)
    refused(pair, 'the review is not from the last', now=lambda: later if late else NOW)


@pytest.mark.parametrize('relation', ['equal', 'older-or-unrelated', 'uncertain'])
def test_a_mend_not_strictly_newer_than_the_retry_s_code_takes_nothing(pair, relation):
    def descends(previous, found):
        if relation == 'uncertain':
            raise OSError('history cannot be read')
        return False

    mend = RETRY_RUNNING if relation == 'equal' else THIRD_MEND
    options = dict(descends=descends) if relation != 'equal' else {}
    refused(pair, qualification.MEND_NOT_NEWER, message=third_review(pair, mend=mend), mend=mend, **options)


def test_running_code_without_the_mend_takes_nothing(pair):
    refused(pair, 'the running code does not contain the reviewed mend', contains=lambda found, commit: False)


def test_a_mend_newer_at_the_start_and_not_under_the_lock_takes_nothing(pair):
    calls = []

    def descends(previous, found):
        calls.append((previous, found))
        return len(calls) == 1 and (previous, found) == (RETRY_RUNNING, THIRD_MEND)

    refused(pair, qualification.MEND_NOT_NEWER, descends=descends)
    assert len(calls) == 2


# ---- any other retry, or any other first attempt, has no third attempt --------------------------------------------

def _swapped_lines():
    lines = held_lines()
    lines[1], lines[2] = lines[2], lines[1]
    return lines


SECONDS = {
    'final-receipt-uncertain': dict(last_input=qualification.INPUT_UNCERTAIN),
    'final-receipt-submitted': dict(last_input=qualification.INPUT_SUBMITTED),
    'final-receipt-absent': dict(drop=('08.input.json',)),
    'an-earlier-receipt-absent': dict(drop=('07.input.json',)),
    'a-ticket-beyond-the-restart': dict(steps=tuple(Step)[:10]),
    'stopped-before-the-restart': dict(steps=qualification.RESTART_STEPS[:-1]),
    'another-stage': dict(stage='evidence'),
    'another-first-line': dict(lines=['witness held', *held_lines()[1:]]),
    'the-restart-launch-words-first': dict(lines=[*qualification.RESTART_DETAILS, *held_lines()[1:]]),
    'no-stop-line': dict(lines=held_lines()[1:]),
    'no-bash-restart-line': dict(lines=held_lines(tuple(name for name in HELD_CASES if name != 'bash-restart'))),
    'lines-out-of-order': dict(lines=_swapped_lines()),
    'a-repeated-line': dict(lines=[*held_lines(), held_lines()[-1]]),
    'a-stop-word-after': dict(lines=[*held_lines(), qualification.RESTART_UNCLOSED]),
    'admitted': dict(admission='a' * 64),
    'home-not-private': dict(home='not observed'),
    'linked-to-other-first-files': dict(links=dict(first=dict(started='f' * 64, result='f' * 64))),
    'a-wall-in-its-links': dict(links=dict(wall=dict(files='f' * 64, pool='secondary', window='seven_day',
                                                     before='x', after='y'))),
    'an-extra-file': dict(extra={'late.json': b'{}\n'}),
}


@pytest.mark.parametrize('change', sorted(SECONDS))
def test_any_other_retry_has_no_third_attempt(world, change):  # noqa: F811
    world.retry_review = approve_retry(world)
    write_second(world, **SECONDS[change])
    world.second = {path.name: path.read_bytes() for path in second_folder(world).iterdir()}
    world.inventories = dict(first=qualification.inventory(world.folder, skip=forms.RETRY_FOLDER),
                             second=qualification.inventory(second_folder(world)))
    error = refused(world, qualification.EVIDENCE_NO_THIRD)
    assert str(error) == qualification.EVIDENCE_NO_THIRD and world.officer == []


def test_a_retry_whose_result_cannot_be_read_whole_takes_nothing(world):  # noqa: F811
    world.retry_review = approve_retry(world)
    write_second(world, usage={})  # not a valid usage: the result is not read whole
    world.second = {path.name: path.read_bytes() for path in second_folder(world).iterdir()}
    world.inventories = dict(first='0' * 64, second='0' * 64)
    refused(world, 'the reviewed retry cannot be read whole')


@pytest.mark.parametrize('entry', ['witness-root', 'folder'])
def test_a_retry_folder_holding_a_folder_has_no_third_attempt(pair, entry):
    folder = second_folder(pair)
    folder.chmod(0o700)
    (folder / ('witness-synthetic' if entry == 'witness-root' else 'inner')).mkdir()
    pair.second = {path.name: path.read_bytes() for path in folder.iterdir() if path.is_file()}
    with pytest.raises(qualification.RetryRefused) as caught:
        third(pair)
    assert str(caught.value) == qualification.EVIDENCE_NO_THIRD and not caught.value.spent and not claimed(pair)


def test_no_retry_has_no_third_attempt(world):  # noqa: F811
    world.second, world.inventories = {}, dict(first='0' * 64, second='0' * 64)
    with pytest.raises(qualification.RetryRefused) as caught:
        qualification.third_chain(world.origin.runtime, world.candidate.sha256)
    assert str(caught.value) == qualification.EVIDENCE_NO_THIRD


def test_a_first_attempt_of_another_release_has_no_third_attempt(pair, monkeypatch):
    """An evidence hold of the 2.1.351 shape under a digest no evidence entry names: no reviewed retry, so no third
    either, whatever its retry holds."""
    from .test_claude_qualification_evidence_retry import details

    monkeypatch.setattr(qualification, 'EVIDENCE_358_DIGEST', 'f' * 64)  # the 2.1.351 entry's digest stays another
    path = pair.folder / 'result.json'
    path.chmod(0o600)
    path.write_bytes(forms.canonical({**json.loads(path.read_bytes()), 'details': details()}))
    path.chmod(0o400)
    pair.first['result.json'] = path.read_bytes()
    with pytest.raises(qualification.RetryRefused) as earlier:
        qualification._evidence_attempt(pair.origin.runtime, pair.candidate.sha256)
    assert str(earlier.value) == qualification.EVIDENCE_OTHER_DIGEST
    refused(pair, qualification.EVIDENCE_NO_THIRD)


def test_a_first_attempt_that_is_not_its_shape_has_no_third_attempt(pair):
    """A changed first attempt (its held lines) is not the evidence shape: the existing refusal, as before."""
    path = pair.folder / 'result.json'
    held = json.loads(path.read_bytes())
    path.chmod(0o600)
    path.write_bytes(forms.canonical({**held, 'details': held['details'][1:]}))
    path.chmod(0o400)
    pair.first['result.json'] = path.read_bytes()
    with pytest.raises(qualification.RetryRefused) as caught:
        third(pair)
    assert str(caught.value) == qualification.FIRST_NOT_BASELINE and not caught.value.spent and not claimed(pair)


# ---- no remains, the entry and the lock -----------------------------------------------------------------------------

@pytest.mark.parametrize('bound', ['first-socket', 'second-socket'])
def test_any_remains_of_either_attempt_hold_it(pair, monkeypatch, bound):
    monkeypatch.setattr(qualification, '_unix_sockets', lambda: {SOCKET if bound == 'first-socket' else SECOND_SOCKET})
    refused(pair, qualification.EVIDENCE_REMAINS)


@pytest.mark.parametrize('bound', ['first-socket', 'second-socket'])
def test_remains_found_at_the_claim_itself_hold_it(pair, monkeypatch, bound):
    real = qualification._blocked

    def blocked(sweep, clock):  # just before the claim's own checks: the socket is bound by then
        monkeypatch.setattr(qualification, '_unix_sockets',
                            lambda: {SOCKET if bound == 'first-socket' else SECOND_SOCKET})
        return real(sweep, clock)

    monkeypatch.setattr(qualification, '_blocked', blocked)
    refused(pair, qualification.EVIDENCE_REMAINS)


def test_a_changed_entry_takes_nothing(pair, monkeypatch):
    monkeypatch.setattr(pair.origin, 'name', pair.origin.name + '-other')
    refused(pair, qualification.ENTRY_DIFFERS)


@pytest.mark.parametrize('which', ['first', 'second'])
def test_a_change_under_the_lock_claims_nothing(pair, monkeypatch, which):
    real = qualification.private_declaration
    folder = pair.folder if which == 'first' else second_folder(pair)

    def declared(*args, **kwargs):
        found = real(*args, **kwargs)
        path = folder / 'socket.json'
        path.chmod(0o600)
        path.write_bytes(forms.canonical({'contract': forms.CONTRACT, 'socket': '/synthetic/changed/s'}))
        path.chmod(0o400)
        return found

    monkeypatch.setattr(qualification, 'private_declaration', declared)
    transport = ThirdTransport(pair)
    with pytest.raises(qualification.RetryRefused) as caught:
        third(pair, transport=transport)
    assert str(caught.value) == qualification.EVIDENCE_THIRD_CHANGED and not caught.value.spent
    assert transport.opened == 0 and not claimed(pair)


def test_the_inventory_still_reads_one_skipped_name_as_before(pair):
    assert qualification.inventory(pair.folder, skip=forms.RETRY_FOLDER) == qualification.inventory(
        pair.folder, skip=(forms.RETRY_FOLDER,))
    with pytest.raises(ValueError):
        qualification.inventory(pair.folder)  # the retry's folder named nowhere: never skipped
