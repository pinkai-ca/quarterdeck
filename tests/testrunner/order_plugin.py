"""The run's test order, loaded into the target's pytest with ``-p qd_testrun_order``.

The runner copies this file into its own run venv as ``qd_testrun_order.py``, with the catalogue it has checked
beside it as ``qd_testrun_order.json``; nothing in the target imports either. Every process that collects (each
xdist worker) puts the same collected items in the same new order, so the workers' collections still agree.

A group is one test file. Known groups come first, longest first, ties in collection order. Groups the catalogue
does not know follow, in collection order. Each group keeps its own tests in their collected order. Nothing is added,
removed or skipped: only the order changes.
"""
import json
import os

import pytest

CATALOGUE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'qd_testrun_order.json')


def group(nodeid):
    return nodeid.split('::', 1)[0]


def order(nodeids, seconds):
    """Indices of ``nodeids`` in run order, for the catalogue's seconds per group."""
    first, members = {}, {}
    for index, nodeid in enumerate(nodeids):
        name = group(nodeid)
        first.setdefault(name, len(first))
        members.setdefault(name, []).append(index)

    def key(name):
        known = seconds.get(name)
        return (1, 0.0, first[name]) if known is None else (0, -known, first[name])

    return [index for name in sorted(first, key=key) for index in members[name]]


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(session, config, items):
    with open(CATALOGUE, encoding='utf-8') as stream:
        seconds = json.load(stream)['groups']
    items[:] = [items[index] for index in order([item.nodeid for item in items], seconds)]
