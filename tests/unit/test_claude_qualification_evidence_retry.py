"""Generated: the one reviewed retry of a Claude Code release check whose first attempt ran its whole plan and held at
evidence, on fakes: no program, pool, server, network or live run; every file, digest and reading is synthetic.

The first attempt reserved every stage from the baseline's start to the private cleanup in order, each by its exact
ticket, every input's receipt saying 'submitted'; its private home and its teardown were proved; it held at evidence
with the cases it could not observe, bash-restart among them. That shape, for the one release EVIDENCE_DIGEST names (a
synthetic digest stands in for it here), has one reviewed retry by the first officer, on the captain's line naming
both files and the folder's whole inventory. No third attempt and no other release.
"""
from __future__ import annotations

from hashlib import sha256
import json
import os
from types import SimpleNamespace

import pytest

from quarterdeck import retry_caller
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_shapes as shapes
from quarterdeck.harness import claude_release as release
from quarterdeck.harness import claude_reviewed_publication as publication
from quarterdeck.harness.claude_admission import FIELDS
from quarterdeck.harness.claude_qualification_seat import HOME_STAGES, PRIVATE_HOME

from .test_claude_qualification import DIRECT, EVIDENCE_STATE, room_ledger, staged_world, witnesses
from .test_claude_qualification_pool_choice import declare
from .test_claude_qualification_restart_third import officer  # noqa: F401  (a fixture)
from .test_claude_qualification_retry import MEND, RUNNING, RetryTransport, retry, review

SOCKET = '/synthetic/runtime/qd-pt-synthetic/s'
BOOT, TICKS = 1_700_000_000, 100  # a generated boot time (before every file time here) and clock rate
REAL_UNIX_SOCKETS, REAL_OWNER = qualification._unix_sockets, qualification._owner  # before any fixture replaces them


def owner_standin(base):
    """A generated entry's owner: a test cannot give a folder to another user, so an entry made for one says so in a
    file of its own; every other entry is read as the code reads it."""
    marked = os.path.join(base, 'owner-standin')
    return int(open(marked).read()) if os.path.exists(marked) else REAL_OWNER(base)
BRANCHES = (('cleanup', 'prefix changed'),)  # a synthetic branch word of the held remote evidence


def line_of(name, reason=None, branches=()):
    if name == 'remote-cleanup':
        return qualification.case_line(name, reason or qualification.REMOTE_CONTRADICTORY, branches or BRANCHES)
    return qualification.case_line(name, reason or 'missing observation', branches)


def details(names=('child', 'bash-restart', 'remote-cleanup'), **reasons):
    """The held cases in contract order: bash-restart as missing observation, remote-cleanup as contradictory remote
    evidence with its branch words, as the first attempt's code wrote them."""
    return [line_of(name, reasons.get(name.replace('-', '_'))) for name in names]


def write_first(world, lines=None):
    """The first attempt's folder as the held 2.1.351 attempt's has it, by shape: every file synthetic. LINES, where
    given, are the result's details in place of 2.1.351's (another release's held shape)."""
    runtime, digest = world.origin.runtime, world.candidate.sha256
    pin = world.origin.program_pins[forms.PROGRAM]
    baseline = forms.Artifact(release._active_version(pin), pin.sha256)
    tickets, receipts, spent = qualification._planned(tuple(forms.Step), digest, baseline.sha256)
    assert spent == qualification.LIMITS, 'the whole ceiling, as a completed plan reserves it'
    root = dict.fromkeys(FIELDS, 0)
    root.update(prompts=1, records=1)
    usage = dict(spend_unmeasured=1, root=root, child=dict.fromkeys(FIELDS, 0))
    assert forms.valid_usage(usage)
    files = {
        'started.json': forms.canonical(qualification._entry(world.origin, world.candidate, baseline)),
        **tickets, **receipts,
        'socket.json': forms.canonical({'contract': forms.CONTRACT, 'socket': SOCKET}),
        qualification.RECORD_SHAPES: forms.canonical(shapes.diagnostics()),
        PRIVATE_HOME: forms.canonical({'contract': forms.CONTRACT, 'home': dict.fromkeys(HOME_STAGES, 'private')}),
        qualification.SUBSCRIPTION: qualification.Choice('secondary', (('secondary', 'room'),)).encoded(),
        'result.json': forms.canonical(dict(contract=forms.CONTRACT, state='held', stage='evidence',
                                            details=details() if lines is None else list(lines),
                                            admission=None, usage=usage)),
    }
    with release._directory(runtime) as top, release._state_folder(top) as source:
        with release._directory(source.path / 'qualifications', 0o700, create_in=source) as parent:
            with release._directory(parent.path / digest, 0o700, create_in=parent) as folder:
                for name, raw in files.items():
                    qualification._publish(folder, name, raw)
    held = qualification.saved_result(runtime, digest)
    assert (held.state, held.stage, held.admission) == ('held', 'evidence', None)
    qualification.report_hold(world.origin, digest, held)  # the notices, as the service posts them


@pytest.fixture
def world(tmp_path, officer, monkeypatch):  # noqa: F811
    world = staged_world(tmp_path / 'origin')
    declare(world, 'secondary', 'primary')
    prior = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    world.origin.release_qualification = SimpleNamespace(sweep_timer='harness-sweep.timer', captain='captain',
                                                         desk='desk', witnesses=prior)
    world.origin.seats = {'pike': SimpleNamespace(role='captain'), 'una': SimpleNamespace(role=retry_caller.ROLE)}
    monkeypatch.setattr(qualification, 'EVIDENCE_DIGEST', world.candidate.sha256)
    monkeypatch.setattr(qualification, '_unix_sockets', lambda: set())  # the kernel's list, generated: none bound
    (tmp_path / 'proc').mkdir()  # the process list, generated: none running, and the machine's boot time
    (tmp_path / 'proc' / 'stat').write_text(f'cpu  1 2 3\nbtime {BOOT}\nprocesses 9\n')
    monkeypatch.setattr(qualification, 'PROC', str(tmp_path / 'proc'))
    monkeypatch.setattr(qualification, '_clock_ticks', lambda: TICKS)
    monkeypatch.setattr(qualification, '_owner', owner_standin)
    room_ledger(world.origin.runtime, {'secondary': 0.2, 'primary': 0.2})
    write_first(world)
    world.first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json')}
    world.officer = officer
    return world


def files(world):
    return qualification.inventory(world.folder, skip=forms.RETRY_FOLDER)


def line(world, *, inventory=None, started=None, result=None, mend=MEND, digest=None):
    return qualification.EVIDENCE_REVIEW.format(
        digest=digest or world.candidate.sha256,
        started=started or sha256(world.first['started.json']).hexdigest(),
        result=result or sha256(world.first['result.json']).hexdigest(), files=inventory or files(world),
        mend=mend, contract=forms.CONTRACT)


def approve(world, **change):
    return review(world, body=line(world, **change) + '\n')


def take(world, message=None, transport=None, **options):
    return retry(world, message or approve(world), transport or RetryTransport(world), **options)


def claimed(world):
    return (world.folder / forms.RETRY_FOLDER / 'started.json').exists()


def first_unchanged(world):
    return all((world.folder / name).read_bytes() == raw for name, raw in world.first.items())


# ---- the exact shape ----------------------------------------------------------------------------------------------

def test_the_saved_shape_is_read_exactly_and_nothing_is_written(world):
    before = {path.name: (path.read_bytes(), os.lstat(path).st_mtime_ns) for path in world.folder.iterdir()}
    first, claim, shape = qualification._retriable_first(world.origin.runtime, world.candidate.sha256)
    assert shape == 'evidence' and claim['candidate']['sha256'] == world.candidate.sha256
    assert first == dict(started=sha256(world.first['started.json']).hexdigest(),
                         result=sha256(world.first['result.json']).hexdigest())
    after = {path.name: (path.read_bytes(), os.lstat(path).st_mtime_ns) for path in world.folder.iterdir()}
    assert after == before


def test_the_exact_shape_is_retried_once_by_the_first_officer(world):
    message = approve(world)
    transport = RetryTransport(world)
    result = take(world, message, transport)
    assert result.state == EVIDENCE_STATE and (transport.opened, transport.closed) == (1, 1)
    assert world.officer == [world.origin.name], 'the first officer was asked, once'
    assert first_unchanged(world)
    claim = json.loads((world.folder / forms.RETRY_FOLDER / 'started.json').read_bytes())
    assert claim['retry'] == dict(attempt=2, review=message, mend=MEND, running=RUNNING, first=dict(
        started=sha256(world.first['started.json']).hexdigest(), result=sha256(world.first['result.json']).hexdigest()))
    assert 'wall' not in claim['retry'], 'no wall: this shape records none'
    assert forms.resolve(world.origin.runtime, world.candidate.sha256, result.admission) is not None


def test_the_attempt_is_spent_once_taken(world):
    message = approve(world)
    take(world, message)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='spent') as refused:
        take(world, message, transport)
    assert refused.value.spent and transport.opened == 0
    with pytest.raises(qualification.RetryRefused, match='spent') as again:
        take(world, approve(world), RetryTransport(world))  # a fresh review of the same first attempt: still spent
    assert again.value.spent


def test_a_reviewed_publication_reads_the_same_line(world):
    message = approve(world)
    take(world, message)
    approval, own = publication._approved_on(world.origin, world.candidate.sha256, 2)
    assert approval(MEND) == line(world) and own is False
    first, _, shape = qualification._retriable_first(world.origin.runtime, world.candidate.sha256)
    assert qualification.retry_approval(world.origin, world.candidate.sha256, first, shape)(MEND) == line(world)


def test_it_has_no_third_attempt(world):
    with pytest.raises(qualification.RetryRefused, match=qualification.EVIDENCE_NO_THIRD):
        qualification.third_chain(world.origin.runtime, world.candidate.sha256)
    take(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, approve(world), RetryTransport(world), attempt=3)
    assert str(refused.value) == qualification.EVIDENCE_NO_THIRD and not refused.value.spent
    assert not forms.location(world.origin.runtime, world.candidate.sha256, 3).exists()


def test_the_service_never_takes_it(world):
    qualification.run_pending(world.origin, clock=lambda: world.now)
    assert not claimed(world) and first_unchanged(world)


def test_another_release_in_the_same_shape_is_refused(world, monkeypatch):
    monkeypatch.setattr(qualification, 'EVIDENCE_DIGEST', 'e' * 64)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == qualification.EVIDENCE_OTHER_DIGEST and not refused.value.spent
    assert transport.opened == 0 and not claimed(world) and world.officer == []
    with pytest.raises(qualification.RetryRefused, match=qualification.EVIDENCE_NO_THIRD):
        qualification.third_chain(world.origin.runtime, world.candidate.sha256)


def test_the_real_digest_is_the_measured_release_s():
    assert qualification.EVIDENCE_DIGEST == 'cfd667c3c11e5d8678bc2230a69553bd3941332fb163b201dca7187584440850'


@pytest.mark.parametrize('caller', [retry_caller.Caller(None, 'an operator shell'),
                                    retry_caller.Caller('worker', 'another seat')], ids=['shell', 'other-seat'])
def test_only_the_first_officer_takes_it(world, monkeypatch, caller):
    monkeypatch.setattr(retry_caller, 'admit', lambda ship: caller if caller.seat is None else (_ for _ in ()).throw(
        qualification.ShipError('worker is a worker seat')))
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value).startswith(qualification.EVIDENCE_CALLER) and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


def test_a_mend_the_running_code_does_not_contain_takes_nothing(world):
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='does not contain the reviewed mend'):
        take(world, transport=transport, contains=lambda mend, commit: False)
    assert transport.opened == 0 and not claimed(world)


def test_a_retry_outside_the_installed_copy_takes_nothing(world):
    def outside():
        raise qualification.RetryRefused("this process is not the ship's installed copy")
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='installed copy'):
        take(world, transport=transport, running=outside)
    assert transport.opened == 0 and not claimed(world)


# ---- near misses: each refused before any claim -------------------------------------------------------------------

def rewrite(world, name, data):
    path = world.folder / name
    if path.exists():
        path.chmod(0o600)
    path.write_bytes(data if isinstance(data, bytes) else forms.canonical(data))
    path.chmod(0o400)


def _result(world, **change):
    rewrite(world, 'result.json', {**json.loads(world.first['result.json']), **change})


SHAPES = {
    'started-not-canonical': lambda w: rewrite(w, 'started.json', w.first['started.json'] + b' '),
    'started-other-digest': lambda w: rewrite(w, 'started.json', {
        **json.loads(w.first['started.json']),
        'candidate': {**json.loads(w.first['started.json'])['candidate'], 'sha256': 'e' * 64}}),
    'result-not-canonical': lambda w: rewrite(w, 'result.json', w.first['result.json'] + b' '),
    'other-stage': lambda w: _result(w, stage=forms.Step.CANDIDATE_RESTART.value),
    'interrupted': lambda w: _result(w, details=['qualification interrupted']),
    'stop-word-first': lambda w: _result(w, details=['witness held', *details()]),
    'no-bash-restart': lambda w: _result(w, details=details(('child', 'remote-cleanup'))),
    'bash-restart-other-class': lambda w: _result(w, details=details(
        bash_restart='native evidence differs from the contract')),
    'no-remote-cleanup': lambda w: _result(w, details=details(('child', 'bash-restart'))),
    'remote-cleanup-teardown': lambda w: _result(w, details=details(remote_cleanup=qualification.REMOTE_TEARDOWN)),
    'remote-cleanup-no-branches': lambda w: _result(w, details=[
        *details(('child', 'bash-restart')),
        f"remote-cleanup: {qualification.REMOTE_CONTRADICTORY} ({forms.BY_NAME['remote-cleanup'].form})"]),
    'empty-reason': lambda w: _result(w, details=[
        f"child:  (expected: {forms.BY_NAME['child'].form})", *details(('bash-restart', 'remote-cleanup'))]),
    'padded-reason': lambda w: _result(w, details=[
        f"child:  missing observation (expected: {forms.BY_NAME['child'].form})",
        *details(('bash-restart', 'remote-cleanup'))]),
    'reason-on-two-lines': lambda w: _result(w, details=details(child='missing\nobservation')),
    'other-expected-form': lambda w: _result(w, details=[
        'child: missing observation (expected: something else)', *details(('bash-restart', 'remote-cleanup'))]),
    'empty-details': lambda w: _result(w, details=[]),
    'out-of-order': lambda w: _result(w, details=list(reversed(details()))),
    'repeated-case': lambda w: _result(w, details=[*details(), details()[-1]]),
    'unknown-case': lambda w: _result(w, details=[*details(), 'no-such-case: missing observation']),
    'admitted': lambda w: _result(w, admission='a' * 64),
    'no-usage': lambda w: rewrite(w, 'result.json', {key: value for key, value in json.loads(
        w.first['result.json']).items() if key != 'usage'}),
    'ticket-changed': lambda w: rewrite(w, '05.json', {**json.loads((w.folder / '05.json').read_bytes()),
                                                       'candidate_inputs': 2}),
    'receipt-uncertain': lambda w: rewrite(w, qualification.input_receipt_name(4), {
        **json.loads((w.folder / qualification.input_receipt_name(4)).read_bytes()),
        'input': qualification.INPUT_UNCERTAIN}),
    'receipt-missing': lambda w: (w.folder / qualification.input_receipt_name(4)).unlink(),
    'close-ticket-missing': lambda w: (w.folder / '09.json').unlink(),  # the plan not completed
    'socket-missing': lambda w: (w.folder / 'socket.json').unlink(),
    'home-not-private': lambda w: rewrite(w, PRIVATE_HOME, {'contract': forms.CONTRACT,
                                                            'home': dict.fromkeys(HOME_STAGES, 'not observed')}),
    'home-one-not-private': lambda w: rewrite(w, PRIVATE_HOME, {'contract': forms.CONTRACT, 'home': {
        **dict.fromkeys(HOME_STAGES, 'private'), 'launch': 'not private'}}),
    'subscription-missing': lambda w: (w.folder / qualification.SUBSCRIPTION).unlink(),
    'subscription-not-canonical': lambda w: rewrite(w, qualification.SUBSCRIPTION,
                                                    (w.folder / qualification.SUBSCRIPTION).read_bytes() + b' '),
    'subscription-extra-field': lambda w: rewrite(w, qualification.SUBSCRIPTION, {
        **json.loads((w.folder / qualification.SUBSCRIPTION).read_bytes()), 'extra': 1}),
    'extra-file': lambda w: rewrite(w, 'notes.json', {}),
    'retry-folder-a-file': lambda w: rewrite(w, forms.RETRY_FOLDER, b''),
    'socket-a-symlink': lambda w: ((w.folder / 'socket.json').unlink(),
                                   (w.folder / 'socket.json').symlink_to(w.folder / 'result.json')),
}


@pytest.mark.parametrize('change', sorted(SHAPES))
def test_anything_short_of_the_exact_files_and_receipts_is_refused(world, change):
    message = approve(world)  # a review of the folder as it was; the shape refuses before any review is read
    SHAPES[change](world)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, message, transport)
    assert str(refused.value) in (qualification.FIRST_NOT_RETRIABLE, 'the first attempt cannot be read whole')
    assert not refused.value.spent and transport.opened == 0 and not claimed(world)
    assert world.officer == [], 'no shape, no caller asked'


REVIEWS = {
    'other-inventory': dict(inventory='f' * 64),
    'other-started': dict(started='f' * 64),
    'other-result': dict(result='f' * 64),
    'other-digest': dict(digest='e' * 64),
}


@pytest.mark.parametrize('change', sorted(REVIEWS))
def test_a_review_of_anything_else_takes_nothing(world, change):
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, approve(world, **REVIEWS[change]), transport)
    assert transport.opened == 0 and not claimed(world)


def test_a_walled_line_never_approves_this_shape(world):
    walled = qualification.WALLED_REVIEW.format(
        digest=world.candidate.sha256, started=sha256(world.first['started.json']).hexdigest(),
        result=sha256(world.first['result.json']).hexdigest(), files=files(world), pool='secondary', mend=MEND,
        contract=forms.CONTRACT)
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, review(world, body=walled + '\n'))
    assert not claimed(world)


def test_any_other_file_of_the_folder_is_bound_by_the_reviewed_inventory(world):
    message = approve(world)
    notice = world.folder / 'hold-desk.json'
    assert notice.exists()
    rewrite(world, 'hold-desk.json', notice.read_bytes() + b' ')
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, message)
    assert not claimed(world)


def test_an_approval_without_the_no_remains_finding_takes_nothing(world):
    silent = line(world).replace(', no remains of the first attempt found', '')
    assert silent != line(world)
    with pytest.raises(qualification.RetryRefused, match='exactly this retry'):
        take(world, review(world, body=silent + '\n'))
    assert not claimed(world)


# ---- nothing of the first attempt may remain ---------------------------------------------------------------------

def _socket_at(world, path):
    rewrite(world, 'socket.json', {'contract': forms.CONTRACT, 'socket': str(path)})


REMAINS = {
    'witness-folder': (lambda w, mp, tmp: (w.folder / 'witness-synthetic').mkdir(), qualification.EVIDENCE_REMAINS),
    'socket-on-disk': (lambda w, mp, tmp: (_socket_at(w, tmp / 's'), (tmp / 's').write_bytes(b'')),
                       qualification.EVIDENCE_REMAINS),
    'socket-bound': (lambda w, mp, tmp: mp.setattr(qualification, '_unix_sockets', lambda: {SOCKET}),
                     qualification.EVIDENCE_REMAINS),
    'kernel-list-unreadable': (lambda w, mp, tmp: mp.setattr(
        qualification, '_unix_sockets', lambda: (_ for _ in ()).throw(OSError('unreadable'))),
        qualification.EVIDENCE_REMAINS_UNKNOWN),
}


@pytest.mark.parametrize('change', sorted(REMAINS))
def test_any_remains_of_the_first_attempt_hold_it(world, monkeypatch, tmp_path, change):
    act, words = REMAINS[change]
    message = approve(world)  # the review of the folder as it was reviewed; what remains is found afterwards
    act(world, monkeypatch, tmp_path)
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, message, transport)
    assert str(refused.value) == words and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


def test_remains_found_under_the_lock_claim_nothing(world, monkeypatch):
    _under_lock(monkeypatch, lambda: monkeypatch.setattr(qualification, '_unix_sockets', lambda: {SOCKET}))
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == qualification.EVIDENCE_REMAINS and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


def window(world):
    return tuple(os.stat(world.folder / name).st_mtime_ns / 1e9 for name in ('started.json', 'result.json'))


def executable(world, which):
    """The bytes of the candidate's or the baseline's executable, as the attempt ran them."""
    if which == 'candidate':
        with release.verified_executable(world.origin.runtime, world.candidate) as stream:
            return stream.read()
    return world.origin.program_pins[forms.PROGRAM].path.read_bytes()


def process(root, pid, *, start, uid=None, argv=('/usr/bin/sleep', '60'), cwd='/', environ=(), exe=b'other',
            unreadable=(), stat=None, cwd_unreadable=False):
    """A generated process entry: the kernel's start (in ticks since BOOT), its owner, arguments, working directory
    (a link), environment and executable; UNREADABLE files are made unreadable to this user."""
    folder = root / str(pid)
    folder.mkdir()
    ticks = int(round((start - BOOT) * TICKS))
    (folder / 'stat').write_text(stat if stat is not None else
                                 f'{pid} (a name) with) S ' + ' '.join(['0'] * 18) + f' {ticks} 0 0\n')
    if uid is not None:
        (folder / 'owner-standin').write_text(str(uid))
    (folder / 'cmdline').write_bytes(b'\0'.join(word.encode() for word in argv) + b'\0')
    if cwd_unreadable:  # a link the reader cannot follow: reading it fails, as an inaccessible cwd's does
        (folder / 'cwd').write_bytes(b'')
    else:
        (folder / 'cwd').symlink_to(cwd)
    (folder / 'environ').write_bytes(b'\0'.join(item.encode() for item in environ) + b'\0')
    (folder / 'exe').write_bytes(exe)
    for name in unreadable:
        (folder / name).chmod(0)


def _in(world):
    return window(world)[0] + 0.5


def _before(world):
    return window(world)[0] - 3600


def _after(world):
    return window(world)[1] + 3600


PROCESSES = {
    # (fields, held: None, EVIDENCE_REMAINS or EVIDENCE_REMAINS_UNKNOWN)
    'candidate-executable-in-window': (lambda w: dict(start=_in(w), exe=executable(w, 'candidate')), 'remains'),
    'baseline-executable-in-window': (lambda w: dict(start=_in(w), exe=executable(w, 'baseline')), 'remains'),
    'baseline-executable-before-the-window': (lambda w: dict(start=_before(w), exe=executable(w, 'baseline')), None),
    'another-user-in-window': (lambda w: dict(start=_in(w), uid=os.getuid() + 1, exe=executable(w, 'candidate'),
                                              unreadable=('exe', 'environ')), None),
    'another-user-hidden-arguments': (lambda w: dict(start=_in(w), uid=os.getuid() + 1,
                                                     unreadable=('cmdline', 'stat', 'exe', 'environ')), None),
    'unrelated-in-window': (lambda w: dict(start=_in(w), exe=b'unrelated', environ=('HOME=/elsewhere',)), None),
    'socket-in-arguments-any-time': (lambda w: dict(start=_before(w), uid=os.getuid() + 1,
                                                    argv=('tmux', '-S', SOCKET, 'new-session')), 'remains'),
    'folder-in-arguments': (lambda w: dict(start=_before(w), argv=('claude', f'{w.folder}/witness-x/ship')),
                            'remains'),
    'cwd-in-folder': (lambda w: dict(start=_before(w), cwd=str(w.folder / 'witness-x')), 'remains'),
    'folder-name-prefix-only': (lambda w: dict(start=_in(w), cwd=f'{w.folder}-other'), None),
    'tmux-environment-in-window': (lambda w: dict(start=_in(w), environ=(f'TMUX={SOCKET},4242,0',)), 'remains'),
    'environment-outside-the-window-is-never-read': (lambda w: dict(
        start=_before(w), environ=(f'TMUX={SOCKET},4242,0',), unreadable=('environ',)), None),
    'executable-unreadable-in-window': (lambda w: dict(start=_in(w), unreadable=('exe',)), 'unknown'),
    'environment-unreadable-in-window': (lambda w: dict(start=_in(w), unreadable=('environ',)), 'unknown'),
    'earlier-arguments-unreadable': (lambda w: dict(start=_before(w), unreadable=('cmdline',)), None),
    'earlier-cwd-unreadable': (lambda w: dict(start=_before(w), cwd_unreadable=True), None),
    'earlier-everything-unreadable': (lambda w: dict(start=_before(w), cwd_unreadable=True,
                                                     unreadable=('cmdline', 'environ', 'exe')), None),
    'later-cwd-unreadable': (lambda w: dict(start=_after(w), cwd_unreadable=True), None),
    'later-candidate-executable': (lambda w: dict(start=_after(w), exe=executable(w, 'candidate')), None),
    'later-socket-in-arguments': (lambda w: dict(start=_after(w), argv=('tmux', '-S', SOCKET)), 'remains'),
    'in-window-arguments-unreadable': (lambda w: dict(start=_in(w), unreadable=('cmdline',)), 'unknown'),
    'in-window-cwd-unreadable': (lambda w: dict(start=_in(w), cwd_unreadable=True), 'unknown'),
    'own-start-unreadable': (lambda w: dict(start=_in(w), unreadable=('stat',)), 'unknown'),
    'malformed-start': (lambda w: dict(start=_in(w), stat='4242 (x) S 0\n'), 'unknown'),
}
WORDS = {'remains': qualification.EVIDENCE_REMAINS, 'unknown': qualification.EVIDENCE_REMAINS_UNKNOWN}


@pytest.mark.parametrize('change', sorted(PROCESSES))
def test_a_process_is_the_attempt_s_only_by_its_own_positive_evidence(world, tmp_path, change):
    fields, held = PROCESSES[change]
    process(tmp_path / 'proc', 4242, **fields(world))
    transport = RetryTransport(world)
    if held is None:
        assert take(world, transport=transport).state == EVIDENCE_STATE and claimed(world)
        return
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == WORDS[held] and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


def test_a_process_gone_while_read_is_gone(world, tmp_path):
    (tmp_path / 'proc' / '4242').mkdir()  # listed, then every file of it gone
    assert take(world).state == EVIDENCE_STATE


@pytest.mark.parametrize('change', ['no-process-list', 'no-boot-time', 'two-boot-times'])
def test_an_unavailable_process_table_holds(world, monkeypatch, tmp_path, change):
    if change == 'no-process-list':
        monkeypatch.setattr(qualification, 'PROC', str(tmp_path / 'no-such-proc'))
    else:
        (tmp_path / 'proc' / 'stat').write_text('cpu 1\n' if change == 'no-boot-time' else 'btime 1\nbtime 2\n')
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world)
    assert str(refused.value) == qualification.EVIDENCE_REMAINS_UNKNOWN and not claimed(world)


def test_a_socket_path_that_cannot_be_checked_holds(world, tmp_path):
    locked = tmp_path / 'locked'
    locked.mkdir()
    _socket_at(world, locked / 's')
    locked.chmod(0)
    try:
        with pytest.raises(qualification.RetryRefused) as refused:
            take(world)
    finally:
        locked.chmod(0o700)
    assert str(refused.value) == qualification.EVIDENCE_REMAINS_UNKNOWN and not claimed(world)


def test_the_preflight_is_read_only_and_names_what_the_review_binds(world, tmp_path):
    before = {path.name: (path.read_bytes(), os.lstat(path).st_mtime_ns) for path in world.folder.iterdir()}
    said = qualification.evidence_preflight(world.origin.runtime, world.candidate.sha256)
    assert said == (f'no remains of the first attempt found; digest {world.candidate.sha256} '
                    f"started {sha256(world.first['started.json']).hexdigest()} "
                    f"result {sha256(world.first['result.json']).hexdigest()} files {files(world)}")
    after = {path.name: (path.read_bytes(), os.lstat(path).st_mtime_ns) for path in world.folder.iterdir()}
    assert after == before and not claimed(world)
    process(tmp_path / 'proc', 7, start=_in(world), exe=executable(world, 'candidate'))
    assert qualification.evidence_preflight(world.origin.runtime, world.candidate.sha256) == (
        f'held: {qualification.EVIDENCE_REMAINS}')
    assert qualification.evidence_preflight(world.origin.runtime, 'e' * 64).startswith('held: ')


HEADER = 'Num       RefCount Protocol Flags    Type St Inode Path\n'
ROW = '0000000000000000: 00000002 00000000 00010000 0001 01 101'


@pytest.mark.parametrize(('table', 'found'), [
    (HEADER + f'{ROW} /synthetic/a\n', {'/synthetic/a'}),
    (HEADER + f'{ROW} /synthetic/with two spaces  end \n{ROW}\n', {'/synthetic/with two spaces  end '}),
    (HEADER, set()),
    ('Num RefCount Protocol\n' + f'{ROW} /synthetic/a\n', None),  # another header
    (f'{ROW} /synthetic/a\n', None),  # no header: the first row is never dropped unread
    (HEADER + '0000: 2 0 1 1\n', None),  # too few fields
    (HEADER + 'zzzz: 00000002 00000000 00010000 0001 01 101 /x\n', None),  # not hexadecimal
    (b'\xff\xfe', None),  # undecodable
])
def test_the_kernel_list_is_validated_and_keeps_each_path_whole(tmp_path, monkeypatch, table, found):
    path = tmp_path / 'unix'
    path.write_bytes(table if isinstance(table, bytes) else table.encode())
    monkeypatch.setattr(qualification, 'UNIX_SOCKETS', str(path))
    if found is None:
        with pytest.raises(qualification.Unavailable):
            qualification._unix_sockets()
    else:
        assert qualification._unix_sockets() == found


def test_a_socket_with_spaces_in_its_path_is_found_bound(world, monkeypatch, tmp_path):
    spaced = '/synthetic/with space/s'
    _socket_at(world, spaced)
    table = tmp_path / 'unix'
    table.write_text(HEADER + f'{ROW} {spaced}\n')
    monkeypatch.setattr(qualification, 'UNIX_SOCKETS', str(table))
    monkeypatch.setattr(qualification, '_unix_sockets', REAL_UNIX_SOCKETS)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world)
    assert str(refused.value) == qualification.EVIDENCE_REMAINS and not claimed(world)


def test_a_changed_entry_takes_nothing(world, monkeypatch):
    """The first attempt's claim must be the entry this ship would write now: another ship's name refuses."""
    monkeypatch.setattr(world.origin, 'name', world.origin.name + '-other')
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == qualification.ENTRY_DIFFERS and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)


# ---- decided again under the lock ---------------------------------------------------------------------------------

def _under_lock(monkeypatch, change):
    real = qualification.private_declaration

    def declared(*args, **kwargs):
        found = real(*args, **kwargs)
        change()  # after every check outside the lock, before the lock is taken
        return found

    monkeypatch.setattr(qualification, 'private_declaration', declared)


@pytest.mark.parametrize('change', ['file-identity', 'file-bytes', 'hold-notice'])
def test_a_change_under_the_lock_claims_nothing(world, monkeypatch, change):
    acts = {
        'file-identity': lambda: os.utime(world.folder / 'socket.json', ns=(1, 1)),
        'file-bytes': lambda: rewrite(world, 'socket.json', {'contract': forms.CONTRACT, 'socket': SOCKET + 'x'}),
        'hold-notice': lambda: rewrite(world, 'hold-desk.json', (world.folder / 'hold-desk.json').read_bytes() + b' '),
    }
    _under_lock(monkeypatch, acts[change])
    transport = RetryTransport(world)
    with pytest.raises(qualification.RetryRefused) as refused:
        take(world, transport=transport)
    assert str(refused.value) == qualification.EVIDENCE_CHANGED and not refused.value.spent
    assert transport.opened == 0 and not claimed(world)
