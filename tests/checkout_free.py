"""A folder that a test itself proves has no Quarterdeck checkout at or above it.

A test that runs qd "outside a checkout" must not assume its tmp_path is outside one: a run kept on disk puts
tmp_path under the project's own .testruns, inside the real checkout. The proof is the product's own rule,
ship_inventory.project_anchor, asked from the folder with no source checkout named and no installed copy: it must
find nothing. Where tmp_path fails the proof, a new folder in a system temporary folder is tried, and removed at
the end. Where no folder passes, the test fails and names each place tried and the checkout above it; it never skips.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

import pytest

from quarterdeck import ship_inventory, standing

# The places tried after tmp_path, in order: on disk first, so the suite's shared-memory census is never touched.
SYSTEM_TEMPORARY = (Path('/var/tmp'), Path('/tmp'))


@contextmanager
def _asked_from(folder: Path, monkeypatch):
    """Ask the product's rule from ``folder``, with no source checkout named and no installed copy's venv."""
    with monkeypatch.context() as patch:
        patch.setattr(standing, 'checkout_dir', lambda: None)
        patch.setattr(sys, 'prefix', str(folder))  # never a ship's runtime/venv
        patch.chdir(folder)
        yield


def checkout_above(folder: Path, monkeypatch) -> Path | None:
    """The checkout at or above ``folder`` by project_anchor's own rule, or None."""
    with _asked_from(folder, monkeypatch):
        return ship_inventory.project_anchor(allow_standalone=True)


@pytest.fixture
def checkout_free(tmp_path, monkeypatch):
    """A folder with no checkout at or above it, proved by the product's rule before the test uses it."""
    tried = []
    holder = checkout_above(tmp_path, monkeypatch)
    if holder is None:
        yield tmp_path
        return
    tried.append(f'{tmp_path} (a checkout at {holder})')
    for base in SYSTEM_TEMPORARY:
        if not base.is_dir() or not os.access(base, os.W_OK | os.X_OK):
            tried.append(f'{base} (not a writable folder)')
            continue
        holder = checkout_above(base, monkeypatch)
        if holder is not None:
            tried.append(f'{base} (a checkout at {holder})')
            continue
        folder = Path(tempfile.mkdtemp(prefix='qd-no-checkout-', dir=base)).resolve()
        try:
            holder = checkout_above(folder, monkeypatch)
            assert holder is None, f'{folder}: a checkout at {holder} appeared above the folder made for this test'
            yield folder
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        return
    pytest.fail('no folder free of a Quarterdeck checkout for this test; tried: ' + '; '.join(tried))
