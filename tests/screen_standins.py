"""Stand-in hands for the pull-request screen's tests (pr_screen): no live hand, no model and no planted text.

They hold no planted case and no corpus, so a fast test may use them without reading planted text.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from quarterdeck import post, pr_screen


class Hands:
    """Stand-in hands: each instruction runs ``behaviour`` on the piece's folder; every call is recorded."""

    def __init__(self, runtime: Path, root: Path, behaviour, idle=True):
        self.runtime, self.root, self.behaviour, self.idle_answer = runtime, root, behaviour, idle
        self.calls, self.orders = [], {}

    def folder(self, name):
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def idle(self, name):
        return self.idle_answer

    def records(self, name):
        return sorted((self.root.parent / 'homes' / name).glob('*.jsonl'))

    def home(self, name):
        path = self.root.parent / 'homes' / name
        path.mkdir(parents=True, exist_ok=True)
        return path

    def kept_in_home(self, name, records):
        return [str(Path(record).relative_to(self.home(name))) for record in records]

    def fresh(self, name):
        # Started for a piece under the hold; started again after it, once the hold is released and the piece gone.
        held = pr_screen.held(self.runtime, name)
        self.calls.append(('fresh', name) if held else ('fresh after', name))
        if held:  # the screening launch: a process of its own, ended by the hand's down as qd's down ends it
            self.launched = getattr(self, 'launched', {})
            self.launched[name] = launch_process()

    def launch_record(self, name):
        """The record this launch writes, named before it exists, with the launch's pid and start."""
        process = self.launched[name]
        return dict(record=str(self.home(name) / 'screening.jsonl'),
                    launch=[process.pid, pr_screen_start(process.pid)])

    def down(self, name):
        assert pr_screen.held(self.runtime, name), 'the hand goes down before the hold is released'
        self.calls.append(('down', name))
        end_launch(getattr(self, 'launched', {}).pop(name, None))

    def instruct(self, name, body):
        message_id = f'ans-screen-{len(self.orders) + 1:03d}'
        self.orders[message_id] = (name, body)
        folder = self.folder(name) / re.search(r'in the folder (screen-[0-9a-f]+) ', body).group(1)
        self.behaviour(self, name, message_id, folder)
        self.calls.append(('instruct', name))
        return message_id

    def drop(self, name, message: dict):
        folder = post.drop_dir(self.runtime, name)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{message['id']}.json").write_text(json.dumps(message))


def pr_screen_start(pid):
    return Path(f'/proc/{pid}/stat').read_text().rpartition(')')[2].split()[19]


def launch_process():
    """A stand-in hand launch: a short-lived process of the test's own."""
    import subprocess
    return subprocess.Popen(['sleep', '120'])


def end_launch(process):
    if process is not None:
        process.kill()
        process.wait()
