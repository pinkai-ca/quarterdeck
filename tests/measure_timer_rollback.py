"""Named rollback check for a full-history review run, entirely in the run's scratch."""

from dataclasses import replace
from io import BytesIO
from pathlib import Path
import os
import subprocess
import sys
import tarfile

from quarterdeck import post

BASE = 'd9bcdb0852aa35118d66acc1fb961ad27d6fec71'

READ = """
from pathlib import Path
import sys

src = Path.cwd() / 'src'
sys.path.insert(0, str(src))
from quarterdeck import post, post_message

assert Path(post.__file__) == src / 'quarterdeck/post.py'
assert Path(post_message.__file__) == src / 'quarterdeck/post_message.py'
assert post.Message is post_message.Message
runtime = Path(sys.argv[1])
marked, plain = sys.argv[2:]
store = post.Store(runtime)
raw = (store.dir / (marked + '.json')).read_bytes()
message = post.Message.from_json(raw.decode())
assert message.id == marked and message.to_json().encode() == raw
listed = store.canonical_inventory()
assert {m.id for m in listed} == {marked, plain} and len(listed) == 2
assert store.get(marked) == message and store.is_open(message)
assert {m.id for m in store.all()} == {marked, plain}
assert {m.id for m in store.open_for('worker')} == {marked, plain}
print('original reader listed both orders')
"""


def test_original_reader_lists_the_store_after_a_timer_post(tmp_path):
    runtime = tmp_path / 'runtime'
    store = post.Store(runtime)
    plain = store.new('order', post.SHIP, 'worker', 'Ordinary synthetic work')
    order = store.prepare('order', post.SHIP, 'worker', 'Fictional round', timer='fictional-daily-round')
    original = replace(order, timer=None).to_json().encode()
    drop = post.write_drop(runtime, order)
    assert drop.read_bytes() == original
    post.file_drops(store)
    assert not drop.exists() and (store.dir / drop.name).read_bytes() == original
    assert post.Store(runtime).get(order.id).timer == order.timer

    # Read the original sources as a unit. No import from the editable install,
    # imitation of the old classes or change to the project's checkouts.
    root = Path(__file__).resolve().parents[1]
    old = tmp_path / 'original'
    old.mkdir()
    archive = subprocess.check_output(
        ['git', '--no-replace-objects', '-C', root, 'archive', '--format=tar', BASE, 'src/quarterdeck'],
        env=dict(os.environ, GIT_NO_LAZY_FETCH='1', GIT_ALLOW_PROTOCOL=''))
    with tarfile.open(fileobj=BytesIO(archive)) as files:
        assert files.pax_headers['comment'] == BASE
        files.extractall(old, filter='data')
    output = subprocess.check_output([sys.executable, '-I', '-S', '-B', '-c', READ, runtime, order.id, plain.id],
                                     cwd=old, text=True)
    assert output.strip() == 'original reader listed both orders'
    assert (store.dir / drop.name).read_bytes() == original
    assert post.Store(runtime).get(order.id).timer == order.timer
