"""Observe the real planning child in the restart test. The frame stream stays private to the driver."""

from pathlib import Path
import sys

from quarterdeck.accounting_slices import worker
from quarterdeck.harness import reader_stamp
from quarterdeck.harness.fake import FakeHarness
from quarterdeck.ledger import Ledger


def prior_keys():
    """A different synthetic reader identity for the initial job only, in both processes."""
    keys = reader_stamp.readers()
    keys['fake'] = [keys['fake'][0], '0' * 64]
    return keys


def observe(log):
    read, ingest, inputs = FakeHarness.read, Ledger.ingest, FakeHarness.attribution_inputs

    def reading(self, record):
        print('read', record, file=log, flush=True)
        return read(self, record)

    def ingesting(self, seat, pool, record, turns, *args, **kwargs):
        print('ingest', len(turns), record, file=log, flush=True)
        return ingest(self, seat, pool, record, turns, *args, **kwargs)

    def replaying(self, record):
        print('inputs', record, file=log, flush=True)
        return inputs(self, record)

    FakeHarness.read, Ledger.ingest, FakeHarness.attribution_inputs = reading, ingesting, replaying


if __name__ == '__main__':
    if sys.argv[2] == 'prior':
        keys = prior_keys()
        reader_stamp.readers = lambda root=None: keys
    with Path(sys.argv[1]).open('x') as log:
        observe(log)
        worker()
