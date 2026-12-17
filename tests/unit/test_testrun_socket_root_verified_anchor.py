"""An inherited socket parent in another project's short root is recognised only when that root verifies strictly.

A nested pytest in an independent clone (the test tool's CI layout) is handed its outer run's anchor in the root derived
from the tool's project, not from the clone. conftest.short_folder_parent keeps such a parent only where
socket_roots.verified_anchor reads, without creating or changing anything, that it lies under the s or r anchor of a
root of this user: private 0700 root and anchor, every folder its own plain directory reached without a link, and the
root's own bounded private project record deriving that very name.
"""
import json
import os
from pathlib import Path

import pytest

from tests.testrunner import socket_roots
from tests.testrunner.layout import RUN_SOCKETS, SOCKETS


@pytest.fixture
def system_tmp(tmp_path, monkeypatch):
    where = tmp_path / 'system-tmp'
    where.mkdir(mode=0o700)
    monkeypatch.setattr(socket_roots, 'SYSTEM_TMP', where)
    return where


def other_root(system_tmp, name='other-project'):
    """A root derived, as the tool derives its own, from a project that is not this checkout."""
    anchor = socket_roots.ensure(system_tmp.parent / name, RUN_SOCKETS)
    return anchor.parent


def short_folder(anchor):
    folder = anchor / 'yl_p2ijv'
    folder.mkdir(mode=0o700)
    return folder


def test_a_short_folder_under_another_verified_root_is_recognised(system_tmp):
    root = other_root(system_tmp)
    socket_roots.ensure(system_tmp.parent / 'other-project', SOCKETS)
    for name in (RUN_SOCKETS, SOCKETS):
        assert socket_roots.verified_anchor(root / name), name
        assert socket_roots.verified_anchor(short_folder(root / name)), name


def test_only_the_s_and_r_anchors_count(system_tmp):
    root = other_root(system_tmp)
    (root / 'x').mkdir(mode=0o700)
    assert not socket_roots.verified_anchor(root)
    assert not socket_roots.verified_anchor(root / 'x')
    assert not socket_roots.verified_anchor(system_tmp)


def test_a_parent_outside_the_socket_parent_or_climbing_out_is_not_recognised(system_tmp, tmp_path):
    root = other_root(system_tmp)
    outside = tmp_path / 'elsewhere' / root.name / RUN_SOCKETS
    outside.mkdir(parents=True, mode=0o700)
    assert not socket_roots.verified_anchor(outside)
    assert not socket_roots.verified_anchor(root / RUN_SOCKETS / '..' / RUN_SOCKETS)
    assert not socket_roots.verified_anchor(Path(os.path.relpath(root / RUN_SOCKETS)))


def test_a_root_named_for_another_user_is_not_recognised(system_tmp):
    root = other_root(system_tmp)
    renamed = system_tmp / root.name.replace(f'qd-{os.getuid()}-', f'qd-{os.getuid() + 1}-')
    root.rename(renamed)
    assert not socket_roots.verified_anchor(renamed / RUN_SOCKETS)


def test_a_root_without_its_own_project_record_is_not_recognised(system_tmp):
    root = other_root(system_tmp)
    (root / socket_roots.PROJECT).unlink()
    assert not socket_roots.verified_anchor(root / RUN_SOCKETS)


def test_a_record_that_derives_another_root_is_not_recognised(system_tmp):
    first = other_root(system_tmp, 'first-project')
    second = other_root(system_tmp, 'second-project')
    (second / socket_roots.PROJECT).unlink()
    (second / socket_roots.PROJECT).write_bytes((first / socket_roots.PROJECT).read_bytes())
    (second / socket_roots.PROJECT).chmod(0o600)
    assert socket_roots.verified_anchor(first / RUN_SOCKETS)
    assert not socket_roots.verified_anchor(second / RUN_SOCKETS)


@pytest.mark.parametrize('change', ['unreadable', 'other layout', 'not private', 'oversized', 'a link'])
def test_a_record_that_is_not_bounded_and_private_is_not_recognised(system_tmp, change):
    root = other_root(system_tmp)
    record = root / socket_roots.PROJECT
    if change == 'unreadable':
        record.write_text('{not json')
    elif change == 'other layout':
        record.write_text(json.dumps(dict(json.loads(record.read_text()), layout='other')))
    elif change == 'not private':
        record.chmod(0o644)
    elif change == 'oversized':
        data = json.loads(record.read_text())
        record.write_text(json.dumps(dict(data, pad='x' * 70000)))
    else:
        real = root.parent / 'record-elsewhere.json'
        real.write_bytes(record.read_bytes())
        real.chmod(0o600)
        record.unlink()
        record.symlink_to(real)
    assert not socket_roots.verified_anchor(root / RUN_SOCKETS)


@pytest.mark.parametrize('where,mode', [('root', 0o750), ('root', 0o711), ('anchor', 0o755), ('folder', 0o770)])
def test_a_folder_that_is_not_private_enough_is_not_recognised(system_tmp, where, mode):
    root = other_root(system_tmp)
    folder = short_folder(root / RUN_SOCKETS)
    target = {'root': root, 'anchor': root / RUN_SOCKETS, 'folder': folder}[where]
    target.chmod(mode)
    try:
        assert not socket_roots.verified_anchor(folder)
    finally:
        target.chmod(0o700)


@pytest.mark.parametrize('link', ['socket parent', 'root', 'anchor', 'folder'])
def test_a_link_anywhere_in_the_chain_is_not_recognised(system_tmp, monkeypatch, link):
    root = other_root(system_tmp)
    folder = short_folder(root / RUN_SOCKETS)
    if link == 'socket parent':
        alias = system_tmp.parent / 'tmp-alias'
        alias.symlink_to(system_tmp)
        monkeypatch.setattr(socket_roots, 'SYSTEM_TMP', alias)
        assert not socket_roots.verified_anchor(alias / root.name / RUN_SOCKETS / folder.name)
        return
    if link == 'root':
        real = system_tmp.parent / 'root-elsewhere'
        root.rename(real)
        root.symlink_to(real)
    elif link == 'anchor':
        real = root / 'anchor-elsewhere'
        (root / RUN_SOCKETS).rename(real)
        (root / RUN_SOCKETS).symlink_to(real)
    else:
        real = root / RUN_SOCKETS / 'folder-elsewhere'
        folder.rename(real)
        folder.symlink_to(real)
    assert not socket_roots.verified_anchor(folder)


def test_nothing_is_created_or_changed(system_tmp):
    missing = socket_roots.path(system_tmp.parent / 'never-made')
    assert not socket_roots.verified_anchor(missing / RUN_SOCKETS / 'yl_p2ijv')
    assert not missing.exists()
    root = other_root(system_tmp)
    (root / SOCKETS).mkdir(mode=0o700)
    before = sorted((str(path.relative_to(system_tmp)), path.lstat().st_mode, path.lstat().st_mtime_ns)
                    for path in system_tmp.rglob('*'))
    assert socket_roots.verified_anchor(root / SOCKETS)
    assert not socket_roots.verified_anchor(root / SOCKETS / 'absent')
    after = sorted((str(path.relative_to(system_tmp)), path.lstat().st_mode, path.lstat().st_mtime_ns)
                   for path in system_tmp.rglob('*'))
    assert after == before
