"""The reviewed retry's operator verb, through the real parser and handler: each outcome has an honest exit code.

The installed copy and its ancestry are proved through the installed command itself in
tests/integration/test_claude_qualification_retry_installed.py; here they are given, so that every terminal and
non-terminal outcome of the one retry can be reached on fakes, with no program, credential or network.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace

import pytest

from quarterdeck import cli
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from quarterdeck.harness import claude_qualification_seat as collector

from tests.integration.test_claude_qualification_retry_installed import approve, declare
from tests.unit.test_claude_qualification import DIRECT, staged_world, witnesses, run
from tests.unit.test_claude_qualification_retry import FailingStart, RetryTransport

MEND = '1' * 40


@pytest.fixture
def setup(tmp_path, monkeypatch):
    world = staged_world(tmp_path / 'origin')
    receipts = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    run(world, FailingStart(world), prior=receipts)
    conf = tmp_path / 'sign-in'
    conf.mkdir(mode=0o700)
    origin = declare(world, conf, receipts)
    monkeypatch.setattr(qualification, '_running_commit', lambda ship: '2' * 40)
    monkeypatch.setattr(qualification, '_contains', lambda ship: lambda mend, commit: mend == MEND)
    monkeypatch.setattr(qualification, 'observe_sweep', lambda timer, clock: qualification.Sweep(False, None))
    for name in [name for name in os.environ if name.startswith('QD_')]:
        monkeypatch.delenv(name)
    transport = SimpleNamespace(kind=RetryTransport)
    monkeypatch.setattr(collector, 'open_collector',
                        lambda ship, candidate, executable, attempt=1: transport.kind(world).open(candidate, executable))
    return world, origin, transport


def verb(origin, digest, review, capsys):
    code = cli.main(['--ship', str(origin.folder), 'release-qualify-claude-retry', digest, '--review', review])
    return code, capsys.readouterr().out.strip()


def test_a_retry_that_ends_as_evidence_succeeds_and_a_second_is_refused_as_claimed(setup, capsys):
    world, origin, _ = setup
    digest = world.candidate.sha256
    code, said = verb(origin, digest, approve(world, origin, MEND), capsys)
    assert code == 0 and said.startswith('the reviewed retry ended qualified as evidence'), said
    code, said = verb(origin, digest, approve(world, origin, MEND), capsys)
    assert code == 2 and said.endswith('the retry is already claimed, and both attempts are kept'), said


def test_a_held_retry_fails_and_is_spent(setup, capsys):
    world, origin, transport = setup
    transport.kind = lambda world: FailingStart(SimpleNamespace(**{**vars(world),
                                                                   'folder': world.folder / forms.RETRY_FOLDER}))
    code, said = verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    assert code == 1 and said.startswith('the reviewed retry held at baseline start'), said


def test_a_claim_whose_result_cannot_be_saved_never_reads_as_success(setup, capsys, monkeypatch):
    world, origin, _ = setup

    def cut(*args, **kwargs):
        raise OSError('storage failed after the claim, before any result or evidence')

    monkeypatch.setattr(qualification, '_measure', cut)
    code, said = verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    assert code == 1 and 'claimed and its result is not known' in said, said
    monkeypatch.undo()
    monkeypatch.setattr(qualification, '_running_commit', lambda ship: '2' * 40)
    monkeypatch.setattr(qualification, '_contains', lambda ship: lambda mend, commit: True)
    code, said = verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    assert code == 2 and 'already claimed' in said, said  # the next run settles it, and never attempts again
    settled = qualification.saved_result(origin.runtime, world.candidate.sha256, attempt=2)
    assert (settled.state, settled.details[0]) == ('held', 'qualification interrupted')


def test_an_overlapping_entry_is_not_started_and_says_nothing_was_claimed(setup, capsys):
    import fcntl
    world, origin, _ = setup
    lock = os.open(world.folder.parent / 'attempt.lock', os.O_RDWR)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        code, said = verb(origin, world.candidate.sha256, approve(world, origin, MEND), capsys)
    finally:
        os.close(lock)
    assert code == 3 and said == 'not started: qualification already running; nothing was claimed', said


def test_a_refused_review_claims_nothing(setup, capsys):
    world, origin, _ = setup
    code, said = verb(origin, world.candidate.sha256, approve(world, origin, '3' * 40), capsys)
    assert code == 2 and said.endswith('nothing was claimed or launched'), said
    assert not (world.folder / forms.RETRY_FOLDER / 'started.json').exists()
