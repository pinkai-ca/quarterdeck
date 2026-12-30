"""``clean``, ``keep`` and ``release`` hold for the marker named by ``work/builder-site.json``.

The site in these fixtures is a local symlink, as a project links its private config. Nothing here touches a
real project site. A missing site is a standalone project. ``clean --signing`` is the only way through, and
only for a seat the site names. A marker planted after one finished removal must leave that removal recorded
and stop the next. A marker planted while services are stopped must leave scratch in place, and one planted
before a reservation is ended must refuse the command. A marker planted after scratch is measured, or after
the reservation lock is held, refuses before that deletion or write. One planted after session metadata is
dropped leaves the ownership record. One planted inside the storage discard lock, after scratch is gone,
leaves the owner, the keep note and the storage promise, and a later release with the window closed finishes.
"""
import json
import os
import signal
from contextlib import contextmanager
from pathlib import Path

import pytest

from tests.testrunner import clean, cli, gitops, layout, owned, procs

RUN = '20000101-000000-aaaa'


def commit(top, name, content):
    (top / name).write_bytes(content)
    gitops.git(top, 'add', name)
    gitops.git(top, '-c', 'user.name=fixture', '-c', 'user.email=test@example.org', 'commit', '-m', name)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    gitops.git(tmp_path, 'init', '-b', 'main')
    commit(tmp_path, '.gitignore', b'work/\n.testruns/\n__pycache__/\n')
    layout.Root(tmp_path).close()
    monkeypatch.setattr(clean.procs, 'users_of', lambda folder: ([], 0))
    return tmp_path


def worktree(project, detached=True):
    work = project / 'work' / 'fixture'
    gitops.git(project, 'worktree', 'add', *(['--detach'] if detached else ['-b', 'fixture']), str(work))
    return work


def unregistered(work):
    return ['clean', '--change', work.name, '--unregistered', gitops.resolve(work).head]


def site_text(marker: Path, seats=('signer',)) -> bytes:
    facts = {'ship_runtime': str(marker.parent / 'runtime'), 'landing_window': str(marker),
             'comparison_lock': str(marker.parent / 'compare.lock'), 'signing_seats': list(seats),
             'render_marker': str(marker.parent / 'render'), 'render_processes': ['render']}
    return (json.dumps(facts) + '\n').encode()


def link_site(project, raw: bytes) -> Path:
    """A relative symlink at the automatic site path, followed to this project's own file."""
    target = project / 'site.json'
    target.write_bytes(raw)
    link = project / 'work' / 'builder-site.json'
    link.parent.mkdir(exist_ok=True)
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(Path('..') / 'site.json')
    return target


def refuse(argv, capsys, reason):
    assert cli.main(argv, []) == 2
    err = capsys.readouterr().err
    assert reason in err
    return err


def plant(monkeypatch, action):
    """Run ``action`` at the start of the under-lock recheck, then read the window again."""
    original = clean.LandingHold.recheck

    def wrapped(self):
        action()
        return original(self)

    monkeypatch.setattr(clean.LandingHold, 'recheck', wrapped)


def register(project, work, change='fixture'):
    root = layout.Root(project)
    try:
        fd = root.child(layout.CHANGES)
        try:
            layout.write_json(fd, change + '.json', {
                'change': change, 'branch': change, 'worktree': str(work),
                'worktree_identity': list(layout.identity(work.lstat())),
                'runs': [], 'drop': None, 'retired': None})
        finally:
            os.close(fd)
    finally:
        root.close()


def recorded(project, run, change):
    root = layout.Root(project)
    try:
        fd = root.child(layout.RUNS, run)
        try:
            state = {'run': run, 'change': change, 'scratch': layout.identity(os.fstat(fd)),
                     'owner': owned.mark(fd), 'boot': procs.boot_id(), 'groups': []}
            layout.write_json(fd, 'state.json', state)
        finally:
            os.close(fd)
        results = root.child(layout.RESULTS, run)
        try:
            layout.write_json(results, 'result.json', {'run': run, 'outcome': {'status': 'passed'}})
        finally:
            os.close(results)
        return root.path / layout.RUNS / run
    finally:
        root.close()


def kept_note(project, run):
    return project / '.testruns' / layout.KEEPS / f'{run}.json'


def test_a_missing_site_does_not_consult_a_decoy_marker(project, capsys):
    work = worktree(project)
    decoy = project / 'landing.window'
    decoy.write_text('open\n')
    assert cli.main(unregistered(work), []) == 0
    assert not work.exists() and decoy.read_text() == 'open\n'
    assert 'landing window' not in capsys.readouterr().err


def test_a_closed_window_still_cleans(project, capsys):
    work = worktree(project)
    link_site(project, site_text(project / 'landing.window'))
    assert cli.main(unregistered(work), []) == 0
    assert not work.exists()
    assert 'landing window' not in capsys.readouterr().err


@pytest.mark.parametrize('raw,reason', [
    (None, 'landing site cannot be read'),
    (b'{', 'landing site cannot be read'),
    (b'{}', 'must name every site fact'),
])
def test_a_present_but_unusable_site_refuses_and_removes_nothing(project, capsys, raw, reason):
    work = worktree(project)
    if raw is None:
        link = project / 'work' / 'builder-site.json'
        link.parent.mkdir(exist_ok=True)
        link.symlink_to(Path('..') / 'missing-site.json')
    else:
        link_site(project, raw)
    refuse(unregistered(work), capsys, reason)
    assert work.is_dir() and work in gitops.worktrees(project)


def test_an_unreadable_site_refuses(project, capsys):
    work = worktree(project)
    target = link_site(project, site_text(project / 'landing.window'))
    target.chmod(0)
    try:
        refuse(unregistered(work), capsys, f'{project / "work" / "builder-site.json"}: landing site cannot be read')
        assert work.is_dir()
    finally:
        target.chmod(0o644)


def test_an_unreadable_marker_refuses(project, capsys):
    work = worktree(project)
    sealed = project / 'sealed'
    sealed.mkdir()
    marker = sealed / 'landing.window'
    marker.write_text('open\n')
    link_site(project, site_text(marker))
    sealed.chmod(0)
    try:
        refuse(unregistered(work), capsys, f'{marker}: landing window cannot be read')
        assert work.is_dir()
    finally:
        sealed.chmod(0o700)


def test_a_marker_at_entry_refuses_clean_and_names_it(project, capsys):
    work = worktree(project)
    marker = project / 'landing.window'
    marker.write_text('open\n')
    link_site(project, site_text(marker))
    refuse(unregistered(work), capsys, f'{marker}: a landing window is open')
    assert work.is_dir() and work in gitops.worktrees(project)
    assert not list((project / '.testruns' / 'retirements').glob('worktree-*.json'))


def test_a_marker_appearing_under_the_lock_removes_nothing(project, monkeypatch, capsys):
    work = worktree(project)
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    plant(monkeypatch, lambda: marker.write_text('open\n'))
    refuse(unregistered(work), capsys, f'{marker}: a landing window is open')
    assert work.is_dir() and work in gitops.worktrees(project)


def test_a_site_that_appears_under_the_lock_removes_nothing(project, monkeypatch, capsys):
    work = worktree(project)
    plant(monkeypatch, lambda: link_site(project, site_text(project / 'landing.window')))
    refuse(unregistered(work), capsys, 'landing site changed since entry')
    assert work.is_dir()


def test_a_site_changed_under_the_lock_removes_nothing(project, monkeypatch, capsys):
    work = worktree(project)
    target = link_site(project, site_text(project / 'landing.window'))
    plant(monkeypatch, lambda: target.write_bytes(target.read_bytes().replace(b'signer', b'otherx')))
    refuse(unregistered(work), capsys, f'{project / "work" / "builder-site.json"}: landing site changed since entry')
    assert work.is_dir() and target.read_bytes().count(b'otherx') == 1


def test_abandoned_scratch_is_left_when_the_marker_appears_under_the_lock(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    register(project, work)
    scratch = recorded(project, RUN, 'fixture')
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    plant(monkeypatch, lambda: marker.write_text('open\n'))
    refuse(['clean', '--change', 'fixture'], capsys, f'{marker}: a landing window is open')
    assert scratch.is_dir() and work.is_dir()
    assert gitops.git(project, 'rev-parse', '--verify', 'refs/heads/fixture')


def test_a_marker_after_worktree_removal_leaves_the_branch_and_the_journal(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    register(project, work)
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    original = gitops.git

    def git(cwd, *args, **kwargs):
        result = original(cwd, *args, **kwargs)
        if args[:2] == ('worktree', 'remove'):
            marker.write_text('open\n')
        return result

    monkeypatch.setattr(gitops, 'git', git)
    refuse(['clean', '--change', 'fixture'], capsys, f'{marker}: a landing window is open')
    assert not work.exists()
    assert original(project, 'rev-parse', '--verify', 'refs/heads/fixture').strip()
    record = json.loads((project / '.testruns' / 'changes' / 'fixture.json').read_text())
    assert record['retired'] is None
    journal = json.loads((project / '.testruns' / 'changes' / 'fixture.clean.json').read_text())
    assert [item['what'].split(' ', 1)[0] for item in journal['done']] == ['worktree']


def test_keep_and_release_refuse_a_marker_at_entry(project, capsys):
    scratch = recorded(project, RUN, 'fixture')
    assert cli.main(['keep', RUN, '--reason', 'synthetic'], []) == 0
    marker = project / 'landing.window'
    marker.write_text('open\n')
    link_site(project, site_text(marker))
    refuse(['release', RUN], capsys, f'{marker}: a landing window is open')
    assert scratch.is_dir() and kept_note(project, RUN).is_file()
    other = recorded(project, '20000101-000000-bbbb', 'fixture')
    refuse(['keep', '20000101-000000-bbbb', '--reason', 'synthetic'], capsys, f'{marker}: a landing window is open')
    assert other.is_dir() and not kept_note(project, '20000101-000000-bbbb').exists()


def test_keep_and_release_leave_scratch_when_the_marker_appears_under_the_lock(project, monkeypatch, capsys):
    scratch = recorded(project, RUN, 'fixture')
    assert cli.main(['keep', RUN, '--reason', 'synthetic'], []) == 0
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    plant(monkeypatch, lambda: marker.write_text('open\n'))
    refuse(['release', RUN], capsys, f'{marker}: a landing window is open')
    assert scratch.is_dir() and kept_note(project, RUN).is_file()
    marker.unlink()
    other = '20000101-000000-bbbb'
    other_scratch = recorded(project, other, 'fixture')
    refuse(['keep', other, '--reason', 'synthetic'], capsys, f'{marker}: a landing window is open')
    assert other_scratch.is_dir() and not kept_note(project, other).exists()


@pytest.mark.parametrize('open_window', [False, True])
def test_a_named_signing_seat_may_clean(project, monkeypatch, capsys, open_window):
    work = worktree(project)
    marker = project / 'landing.window'
    if open_window:
        marker.write_text('open\n')
    link_site(project, site_text(marker))
    monkeypatch.setenv('QD_SEAT', 'signer')
    assert cli.main([*unregistered(work), '--signing'], []) == 0
    assert not work.exists()
    assert 'landing window' not in capsys.readouterr().err


def test_signing_refuses_when_the_marker_changes_under_the_lock(project, monkeypatch, capsys):
    work = worktree(project)
    marker = project / 'landing.window'
    marker.write_text('open\n')
    link_site(project, site_text(marker))
    monkeypatch.setenv('QD_SEAT', 'signer')
    plant(monkeypatch, marker.unlink)
    refuse([*unregistered(work), '--signing'], capsys, f'{marker}: landing window changed since entry')
    assert work.is_dir()


@pytest.mark.parametrize('seat', [None, 'stranger'])
def test_signing_refuses_an_unconfigured_seat_with_the_window_closed(project, monkeypatch, capsys, seat):
    work = worktree(project)
    link_site(project, site_text(project / 'landing.window'))
    if seat is None:
        monkeypatch.delenv('QD_SEAT', raising=False)
    else:
        monkeypatch.setenv('QD_SEAT', seat)
    refuse([*unregistered(work), '--signing'], capsys, 'clean --signing is only for a seat named by the landing site')
    assert work.is_dir()


def test_signing_refuses_a_standalone_project_with_the_window_closed(project, monkeypatch, capsys):
    work = worktree(project)
    monkeypatch.setenv('QD_SEAT', 'signer')
    refuse([*unregistered(work), '--signing'], capsys,
           f'{project / "work" / "builder-site.json"}: clean --signing needs the landing site')
    assert work.is_dir()


@pytest.mark.parametrize('argv', [
    ['keep', RUN, '--reason', 'synthetic', '--signing'],
    ['release', RUN, '--signing'],
    ['retire', RUN, '--signing'],
])
def test_keep_release_and_retire_reject_the_signing_flag(project, argv):
    with pytest.raises(SystemExit) as raised:
        cli.main(argv, [])
    assert raised.value.code == 2


def test_retire_is_not_held_by_an_open_window(project, capsys):
    scratch = recorded(project, RUN, 'fixture')
    marker = project / 'landing.window'
    marker.write_text('open\n')
    link_site(project, site_text(marker))
    assert cli.main(['retire', RUN], []) == 0
    assert not scratch.exists()
    assert 'landing window' not in capsys.readouterr().err


def registration(project):
    return json.loads((project / '.testruns' / 'changes' / 'fixture.json').read_text())


def test_a_marker_before_the_drop_is_not_recorded(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    commit(work, 'note.txt', b'note\n')
    register(project, work)
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    original = gitops.ok

    def opened(cwd, *args):
        if args[:2] == ('merge-base', '--is-ancestor'):
            marker.write_text('open\n')
        return original(cwd, *args)

    monkeypatch.setattr(gitops, 'ok', opened)
    refuse(['clean', '--change', 'fixture', '--drop', '--reason', 'synthetic'], capsys,
           f'{marker}: a landing window is open')
    assert work.is_dir()
    assert gitops.git(project, 'rev-parse', '--verify', 'refs/heads/fixture').strip()
    record = registration(project)
    assert record['drop'] is None and record['retired'] is None
    assert not (project / '.testruns' / 'changes' / 'fixture.clean.json').exists()


def test_a_marker_before_the_unregistered_journal_writes_nothing(project, monkeypatch, capsys):
    work = worktree(project)
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    original = clean.unregistered_plan

    def planned(*args, **kwargs):
        plan = original(*args, **kwargs)
        marker.write_text('open\n')
        return plan

    monkeypatch.setattr(clean, 'unregistered_plan', planned)
    refuse(unregistered(work), capsys, f'{marker}: a landing window is open')
    assert work.is_dir() and work in gitops.worktrees(project)
    assert not list((project / '.testruns' / 'retirements').glob('worktree-*.json'))


def test_a_named_seat_may_clean_a_registered_change_during_a_window(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    register(project, work)
    marker = project / 'landing.window'
    marker.write_text('open\n')
    link_site(project, site_text(marker))
    monkeypatch.setenv('QD_SEAT', 'signer')
    assert cli.main(['clean', '--change', 'fixture', '--signing'], []) == 0
    assert not work.exists()
    assert gitops.git(project, 'rev-parse', '--verify', '-q', 'refs/heads/fixture', check=False).strip() == ''
    record = registration(project)
    assert record['retired']['merged'] is True and record['retired']['dropped'] is False
    assert 'landing window' not in capsys.readouterr().err


def test_a_named_seat_without_signing_refuses_a_registered_clean(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    register(project, work)
    marker = project / 'landing.window'
    marker.write_text('open\n')
    link_site(project, site_text(marker))
    monkeypatch.setenv('QD_SEAT', 'signer')
    refuse(['clean', '--change', 'fixture'], capsys, f'{marker}: a landing window is open')
    assert work.is_dir()
    assert gitops.git(project, 'rev-parse', '--verify', 'refs/heads/fixture').strip()
    record = registration(project)
    assert record['drop'] is None and record['retired'] is None


def test_a_relative_landing_window_refuses(project, capsys):
    work = worktree(project)
    facts = json.loads(site_text(project / 'landing.window'))
    facts['landing_window'] = 'landing.window'
    link_site(project, (json.dumps(facts) + '\n').encode())
    refuse(unregistered(work), capsys, 'landing window must be an absolute path')
    assert work.is_dir()


def test_a_landing_window_containing_a_nul_refuses(project, capsys):
    work = worktree(project)
    facts = json.loads(site_text(project / 'landing.window'))
    facts['landing_window'] = str(project / 'landing.window') + '\0'
    link_site(project, (json.dumps(facts) + '\n').encode())
    refuse(unregistered(work), capsys, 'landing window must be an absolute path')
    assert work.is_dir()


def test_a_fifo_site_refuses_without_waiting(project, capsys):
    work = worktree(project)
    os.mkfifo(project / 'site.json')
    link = project / 'work' / 'builder-site.json'
    link.parent.mkdir(exist_ok=True)
    link.symlink_to(Path('..') / 'site.json')

    def alarm(signum, frame):
        raise TimeoutError('opening the landing site blocked')

    previous = signal.signal(signal.SIGALRM, alarm)
    signal.setitimer(signal.ITIMER_REAL, 10)
    try:
        refuse(unregistered(work), capsys, f'{link}: landing site cannot be read')
        assert work.is_dir()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def test_a_site_read_error_refuses(project, monkeypatch, capsys):
    work = worktree(project)
    link_site(project, site_text(project / 'landing.window'))
    followed = os.stat(project / 'work' / 'builder-site.json')
    original = clean.os.read
    reached = False

    def fail(fd, size):
        nonlocal reached
        info = os.fstat(fd)
        if info.st_dev == followed.st_dev and info.st_ino == followed.st_ino:
            reached = True
            raise OSError(5, 'Input/output error')
        return original(fd, size)

    monkeypatch.setattr(clean.os, 'read', fail)
    refuse(unregistered(work), capsys,
           f'{project / "work" / "builder-site.json"}: landing site cannot be read (Input/output error)')
    assert reached
    assert work.is_dir()


def test_release_leaves_scratch_when_the_marker_appears_after_the_result(project, monkeypatch, capsys):
    scratch = recorded(project, RUN, 'fixture')
    assert cli.main(['keep', RUN, '--reason', 'synthetic'], []) == 0
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    original = clean.finish_abandoned

    def finished(*args, **kwargs):
        original(*args, **kwargs)
        marker.write_text('open\n')

    monkeypatch.setattr(clean, 'finish_abandoned', finished)
    refuse(['release', RUN], capsys, f'{marker}: a landing window is open')
    assert scratch.is_dir() and kept_note(project, RUN).is_file()
    assert (project / '.testruns' / 'results' / RUN / 'result.json').is_file()


def test_recovery_leaves_scratch_when_the_marker_appears_after_the_result(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    register(project, work)
    scratch = recorded(project, RUN, 'fixture')
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    original = clean.finish_abandoned

    def finished(*args, **kwargs):
        original(*args, **kwargs)
        marker.write_text('open\n')

    monkeypatch.setattr(clean, 'finish_abandoned', finished)
    refuse(['clean', '--change', 'fixture'], capsys, f'{marker}: a landing window is open')
    assert scratch.is_dir() and work.is_dir()
    assert (project / '.testruns' / 'results' / RUN / 'result.json').is_file()
    assert gitops.git(project, 'rev-parse', '--verify', 'refs/heads/fixture').strip()


def _stop_opens(monkeypatch, marker):
    """The synthetic service shutdown plants the marker, then does the real stop."""
    original = clean.services.stop

    def stopped(folder, scratch_path):
        marker.write_text('open\n')
        return original(folder, scratch_path)

    monkeypatch.setattr(clean.services, 'stop', stopped)


def test_release_leaves_scratch_when_services_stop_opens_the_window(project, monkeypatch, capsys):
    scratch = recorded(project, RUN, 'fixture')
    assert cli.main(['keep', RUN, '--reason', 'synthetic'], []) == 0
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    _stop_opens(monkeypatch, marker)
    err = refuse(['release', RUN], capsys, f'{marker}: a landing window is open')
    assert 'testrun: refused:' in err and 'release held' not in err
    assert scratch.is_dir() and kept_note(project, RUN).is_file()
    assert (project / '.testruns' / 'results' / RUN / 'ownership.json').is_file()


def test_recovery_leaves_scratch_when_services_stop_opens_the_window(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    register(project, work)
    scratch = recorded(project, RUN, 'fixture')
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    _stop_opens(monkeypatch, marker)
    err = refuse(['clean', '--change', 'fixture'], capsys, f'{marker}: a landing window is open')
    assert 'testrun: refused:' in err and 'release held' not in err
    assert scratch.is_dir() and work.is_dir()
    assert (project / '.testruns' / 'results' / RUN / 'ownership.json').is_file()
    assert gitops.git(project, 'rev-parse', '--verify', 'refs/heads/fixture').strip()


def test_a_marker_before_reservation_release_propagates(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    register(project, work)
    root = layout.Root(project)
    try:
        changes = root.child(layout.CHANGES)
        try:
            data = layout.read_json(changes, 'fixture.json', project / '.testruns' / 'changes' / 'fixture.json')
            data['retired'] = {'at': '2000-01-01T00:00:00+0000', 'merged': True, 'dropped': False, 'removed': []}
            layout.write_json(changes, 'fixture.json', data)
        finally:
            os.close(changes)
        results = root.child(layout.RESULTS, RUN)
        try:
            layout.write_json(results, 'result.json', {'run': RUN, 'outcome': {'status': 'passed'}})
            layout.write_json(results, 'storage.json', {
                'run': RUN, 'base': '/tmp', 'kind': 'tmpfs', 'root': 'synthetic', 'identity': [1, 2, 3]})
        finally:
            os.close(results)
    finally:
        root.close()
    marker = project / 'landing.window'
    link_site(project, site_text(marker))

    def missing(*args, **kwargs):
        raise FileNotFoundError

    def ending(*args, **kwargs):
        marker.write_text('open\n')
        return 'run finished'

    monkeypatch.setattr(clean.storage, 'child', missing)
    monkeypatch.setattr(clean, 'reservation_ending', ending)
    code = cli.main(['clean', '--change', 'fixture'], [])
    captured = capsys.readouterr()
    assert code == 2
    assert f'{marker}: a landing window is open' in captured.err
    assert 'testrun: refused:' in captured.err
    assert 'reservation held' not in captured.err and 'reservation held' not in captured.out
    assert 'already retired' not in captured.out
    assert not (project / '.testruns' / 'results' / RUN / 'reservation-ended.json').exists()
    assert (project / '.testruns' / 'results' / RUN / 'storage.json').is_file()
    assert work.is_dir()


def test_release_leaves_scratch_when_the_measure_walk_opens_the_window(project, monkeypatch, capsys):
    scratch = recorded(project, RUN, 'fixture')
    assert cli.main(['keep', RUN, '--reason', 'synthetic'], []) == 0
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    original = owned._retire_walk

    def walked(*args, **kwargs):
        original(*args, **kwargs)
        if kwargs.get('remove') is False:
            marker.write_text('open\n')

    monkeypatch.setattr(owned, '_retire_walk', walked)
    err = refuse(['release', RUN], capsys, f'{marker}: a landing window is open')
    assert 'testrun: refused:' in err and 'release held' not in err
    assert scratch.is_dir() and (scratch / 'state.json').is_file()
    assert kept_note(project, RUN).is_file()
    assert (project / '.testruns' / 'results' / RUN / 'ownership.json').is_file()


def test_a_marker_inside_the_reservation_lock_propagates(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    register(project, work)
    root = layout.Root(project)
    try:
        changes = root.child(layout.CHANGES)
        try:
            data = layout.read_json(changes, 'fixture.json', project / '.testruns' / 'changes' / 'fixture.json')
            data['retired'] = {'at': '2000-01-01T00:00:00+0000', 'merged': True, 'dropped': False, 'removed': []}
            layout.write_json(changes, 'fixture.json', data)
        finally:
            os.close(changes)
        results = root.child(layout.RESULTS, RUN)
        try:
            layout.write_json(results, 'result.json', {'run': RUN, 'outcome': {'status': 'passed'}})
            layout.write_json(results, 'storage.json', {
                'run': RUN, 'base': '/tmp', 'kind': 'tmpfs', 'root': 'synthetic', 'identity': [1, 2, 3]})
        finally:
            os.close(results)
    finally:
        root.close()
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    original = clean.storage.reservation_lock

    @contextmanager
    def locked(*args, **kwargs):
        with original(*args, **kwargs):
            marker.write_text('open\n')
            yield

    def missing(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(clean.storage, 'child', missing)
    monkeypatch.setattr(clean, 'reservation_ending', lambda *args, **kwargs: 'run finished')
    monkeypatch.setattr(clean.storage, 'reservation_lock', locked)
    code = cli.main(['clean', '--change', 'fixture'], [])
    captured = capsys.readouterr()
    assert code == 2
    assert f'{marker}: a landing window is open' in captured.err
    assert 'testrun: refused:' in captured.err
    assert 'reservation held' not in captured.err and 'reservation held' not in captured.out
    assert 'already retired' not in captured.out
    assert not (project / '.testruns' / 'results' / RUN / 'reservation-ended.json').exists()
    assert (project / '.testruns' / 'results' / RUN / 'storage.json').is_file()
    assert work.is_dir()


def test_release_keeps_ownership_when_session_records_open_the_window(project, monkeypatch, capsys):
    scratch = recorded(project, RUN, 'fixture')
    assert cli.main(['keep', RUN, '--reason', 'synthetic'], []) == 0
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    original = clean.sessions.discard_records

    def dropped(*args, **kwargs):
        original(*args, **kwargs)
        marker.write_text('open\n')

    monkeypatch.setattr(clean.sessions, 'discard_records', dropped)
    err = refuse(['release', RUN], capsys, f'{marker}: a landing window is open')
    assert 'testrun: refused:' in err and 'release held' not in err
    assert not scratch.exists()
    assert kept_note(project, RUN).is_file()
    assert (project / '.testruns' / 'results' / RUN / 'ownership.json').is_file()


def test_release_keeps_ownership_when_the_discard_lock_opens_the_window(project, monkeypatch, capsys):
    scratch = recorded(project, RUN, 'fixture')
    assert cli.main(['keep', RUN, '--reason', 'synthetic'], []) == 0
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    results = project / '.testruns' / 'results' / RUN
    first = (results / 'result.json').read_bytes()
    promise = {'run': RUN, 'base': str(project / 'absent-memory'), 'kind': 'tmpfs', 'root': 'synthetic',
               'identity': [1, 2, 3], 'boot': 'synthetic-earlier-boot'}
    original = clean.storage.reservation_lock

    @contextmanager
    def locked(*args, **kwargs):
        with original(*args, **kwargs):
            fd = os.open(results, layout.DIRECTORY)
            try:
                layout.write_json(fd, 'storage.json', promise)
                stored = layout.read_json(fd, 'storage.json', results / 'storage.json')
                layout.write_json(fd, 'reservation-ended.json', {'storage': stored, 'reason': 'run finished'})
            finally:
                os.close(fd)
            marker.write_text('open\n')
            yield

    monkeypatch.setattr(clean.storage, 'reservation_lock', locked)
    err = refuse(['release', RUN], capsys, f'{marker}: a landing window is open')
    assert 'testrun: refused:' in err and 'release held' not in err and 'already retired' not in err
    assert not scratch.exists()
    assert kept_note(project, RUN).is_file()
    assert (results / 'ownership.json').is_file()
    assert (results / 'storage.json').is_file()
    assert (results / 'reservation-ended.json').is_file()
    assert (results / 'result.json').read_bytes() == first

    monkeypatch.setattr(clean.storage, 'reservation_lock', original)
    marker.unlink()
    code = cli.main(['release', RUN], [])
    captured = capsys.readouterr()
    assert code == 0, captured.out + captured.err
    assert (results / 'result.json').read_bytes() == first
    assert not scratch.exists() and not kept_note(project, RUN).exists()
    assert {path.name for path in results.iterdir()} == {'result.json'}


def test_a_marker_before_the_empty_journal_writes_nothing(project, monkeypatch, capsys):
    work = worktree(project, detached=False)
    register(project, work)
    marker = project / 'landing.window'
    link_site(project, site_text(marker))
    original = clean.eligible

    def planned(*args, **kwargs):
        plan = original(*args, **kwargs)
        marker.write_text('open\n')
        return plan

    monkeypatch.setattr(clean, 'eligible', planned)
    refuse(['clean', '--change', 'fixture'], capsys, f'{marker}: a landing window is open')
    assert not (project / '.testruns' / 'changes' / 'fixture.clean.json').exists()
    assert work.is_dir()
    assert gitops.git(project, 'rev-parse', '--verify', 'refs/heads/fixture').strip()
