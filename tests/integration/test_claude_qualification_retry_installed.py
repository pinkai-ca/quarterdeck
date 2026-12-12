"""The reviewed retry through the actually installed `qd` command, in a synthetic project.

A framework repository holds a mend commit and a later running commit, and this commit's code is installed from it
into the ship's own runtime/venv as `qd sync` would leave it. The verb then runs as a subprocess through the installed
entry point: its parser and handler, the installed-copy check, the ship's own checkout lookup and git ancestry, the
review in the ship's post store, the first attempt's files and both artifacts are all real. The declared sweep timer
does not exist, so the qualification's own guard reads 'sweep state unavailable' and the retry defers before its
claim: nothing is claimed or launched, and no program, credential or network is used.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
import shutil
import subprocess

from quarterdeck import copy_state, install, post, ship as shipmod
from quarterdeck.harness import claude_admission as forms
from quarterdeck.harness import claude_qualification as qualification
from tests.integration.test_upgrade_resources import RESOURCE_ROOTS, archive, commit, environment, git
from tests.integration.test_upgrade_resources import install as install_package
from tests.unit.test_claude_qualification import DIRECT, run, staged_world, witnesses
from tests.unit.test_claude_qualification_retry import FailingStart

ABSENT_TIMER = 'qd-retry-test-absent-sweep.timer'


def framework(base):
    """A synthetic framework checkout: the mend, a later commit that runs, and a side commit that is no ancestor."""
    repo = base / 'framework'
    archive('HEAD', repo, RESOURCE_ROOTS)
    git(repo, 'init', '-q', '-b', 'main')
    mend = commit(repo, 'the mend')
    marker = repo / 'src' / 'quarterdeck' / '__init__.py'
    marker.write_text(marker.read_text() + '\n# the running revision\n')
    running = commit(repo, 'the running revision')
    git(repo, 'checkout', '-q', '-b', 'side', mend)
    (repo / 'side.txt').write_text('a commit the running code does not contain\n')
    side = commit(repo, 'a side commit')
    git(repo, 'checkout', '-q', 'main')
    source = base / 'install-source'
    shutil.copytree(repo, source, ignore=shutil.ignore_patterns('.git'))
    return repo, source, mend, running, side


def declare(world, conf, receipts):
    folder = world.origin.folder
    declaration = ''
    for table, values in (
        ('ship', {'name': 'origin', 'workspace': str(folder)}),
        ('pools.subscription', {'provider': 'anthropic', 'config_dir': str(conf)}),
        ('programs.claude', {'path': str(world.pin.path.relative_to(folder)), 'sha256': world.pin.sha256}),
        ('release_qualification', {'sweep_timer': ABSENT_TIMER, 'captain': 'pike', 'desk': 'desk'}),
        ('release_qualification.witnesses', receipts),
        ('sessions.crew', {'title': 'Crew'}),
        ('seats.pike', {'harness': 'claude', 'session': 'crew', 'pool': ['subscription'], 'role': 'captain'}),
        ('seats.desk', {'harness': 'claude', 'session': 'crew', 'pool': ['subscription']}),
    ):
        for key, value in values.items():
            declaration = shipmod.edit(declaration, table, key, value)
    (folder / 'ship.toml').write_text(declaration)
    return shipmod.load(folder)


def installed_copy(origin, source, running):
    python = environment(origin.runtime / 'venv')
    install_package(python, source)
    fact = dict(commit=running, ref='main', at='2031-03-01T00:00:00+00:00', have_laws=True, instance='1' * 32)
    install._write_marker(origin.runtime / 'venv', fact)
    install._proof(origin, fact)
    install._save(origin.runtime, dict(format=copy_state.FORMAT, current=fact))
    selected = copy_state.select(origin.folder)
    assert selected.qd == origin.runtime / 'venv' / 'bin' / 'qd' and selected.warning is None
    return selected.qd


def approve(world, origin, mend):
    first = {name: (world.folder / name).read_bytes() for name in ('started.json', 'result.json')}
    line = qualification.RETRY_REVIEW.format(digest=world.candidate.sha256,
                                             started=sha256(first['started.json']).hexdigest(),
                                             result=sha256(first['result.json']).hexdigest(), mend=mend,
                                             contract=forms.CONTRACT)
    store = post.Store(origin.runtime)
    message = store.prepare('answer', 'pike', 'worker', line + '\n')
    message = post.Message(**{**message.__dict__, 'at': datetime.now(timezone.utc) - timedelta(minutes=5)})
    store.write(message)
    return message.id


def installed_qd(qd, origin, digest, review):
    clean = {name: value for name, value in os.environ.items()
             if not name.startswith(('QD_', 'TMUX', 'PYTHON'))}
    return subprocess.run([str(qd), '--ship', str(origin.folder), 'release-qualify-claude-retry', digest,
                           '--review', review], cwd=origin.folder, env=clean, capture_output=True, text=True,
                          timeout=180)


def test_the_installed_command_reaches_the_claim_and_stops_safely_before_it(tmp_path):
    repo, source, mend, running, side = framework(tmp_path)
    folder = repo / 'ships' / 'origin'  # a crew ship under its framework checkout, as the real one lies
    world = staged_world(folder)
    receipts = witnesses(world, forms.BY_NAME.keys() - DIRECT)
    conf = tmp_path / 'empty-sign-in'
    conf.mkdir(mode=0o700)
    first = run(world, FailingStart(world), prior=receipts)
    assert (first.state, first.stage, first.details[0]) == ('held', forms.Step.BASELINE_START, 'launch failed')
    origin = declare(world, conf, receipts)
    qd = installed_copy(origin, source, running)
    digest = world.candidate.sha256
    retried = world.folder / forms.RETRY_FOLDER
    before = {path.name: path.read_bytes() for path in world.folder.iterdir() if path.is_file()}

    # A mend the running commit does not contain: refused by the real checkout lookup and ancestry.
    done = installed_qd(qd, origin, digest, approve(world, origin, side))
    assert done.returncode == 2, (done.stdout, done.stderr)
    assert 'does not contain the reviewed mend; nothing was claimed or launched' in done.stdout

    # The approved mend: every check passes, and the sweep guard stops it before the claim.
    done = installed_qd(qd, origin, digest, approve(world, origin, mend))
    assert done.returncode == 3, (done.stdout, done.stderr)
    assert done.stdout.strip() == 'not started: sweep state unavailable; nothing was claimed'
    assert not (retried / 'started.json').exists()

    # A short id is not the review.
    done = installed_qd(qd, origin, digest, post.short_of(approve(world, origin, mend)))
    assert done.returncode == 2 and 'full message id' in done.stdout, (done.stdout, done.stderr)

    # A copy operation pending: the running code is not proved, and nothing is claimed.
    state = json.loads((origin.runtime / copy_state.RECORD).read_text())
    (origin.runtime / copy_state.RECORD).write_text(json.dumps(dict(state, pending=dict(kind='sync'))))
    done = installed_qd(qd, origin, digest, approve(world, origin, mend))
    assert done.returncode == 2 and "installed copy" in done.stdout, (done.stdout, done.stderr)

    assert {path.name: path.read_bytes() for path in world.folder.iterdir() if path.is_file()} == before
    assert not (retried / 'started.json').exists()
