"""Local timer labels. Neither a drop nor a stored message depends on this metadata."""

from dataclasses import replace
import hashlib
import json

from . import durable, post_dir
from .post_message import timer_unit
from .ship import ShipError


def eligible(message):
    return (message.sender == 'ship' and message.kind == 'order' and isinstance(message.to, str)
            and '@' not in message.to and post_dir._plain_name(message.id))


def _proof(message, unit):
    return dict(message=message.id, unit=unit, sha256=hashlib.sha256(message.to_json().encode()).hexdigest())


def _read(path, message):
    try:
        data = json.loads(post_dir.read_bytes(path, limit=2048))
        if isinstance(data, dict) and timer_unit(data.get('unit')) and data == _proof(message, data['unit']):
            return data['unit']
    except (OSError, ShipError, ValueError, RecursionError):
        pass  # Missing or unusable evidence never delays an ordinary order.
    return None


def _pending(runtime, message, info):
    # The file is renamed into the drop after staging. A cut before that rename
    # cannot tag a later writer's file, even if the same message is resubmitted.
    return runtime / 'post/timer-drops' / f'{message.id}.{info.st_dev}.{info.st_ino}.{info.st_mtime_ns}.json'


def stage(runtime, path, message, text):
    if not eligible(message) or path.parent.name != 'ship' or not timer_unit(message.timer):
        raise ShipError('a timer must name the unit posting a local ship order')
    folder = runtime / 'post/timer-drops'
    post_dir.ensure_directory(folder)
    pending = folder / post_dir.temporary_name(path.name)
    durable.replace_file(pending, text)
    info = post_dir.metadata(pending)
    if info is None:
        raise ShipError('timer order disappeared before publication')
    mark = _pending(runtime, message, info)
    durable.replace_file(mark, json.dumps(_proof(message, message.timer)) + '\n')
    post_dir.rename(pending, path)  # first point at which any service can see the drop


def filed(runtime, message):
    return runtime / 'post/timers' / f'{message.id}.json'


def publish(runtime, message, text):
    """Under post admission, after checking the destination and before publishing the message."""
    drop = runtime / 'post/drop/ship' / f'{message.id}.json'
    info = post_dir.metadata(drop)
    if info is None:
        return
    source = _pending(runtime, message, info)
    if _read(source, message) is None or text != message.to_json():
        return
    # No overwrite. A cut after the rename leaves the filed mark and the
    # original drop. Its next filing finds no pending mark and proceeds.
    destination = filed(runtime, message)
    if not post_dir.exists(destination):
        post_dir.rename(source, destination)


def view(runtime, message):
    """Only the exact local order can use its label. No inventory of labels is needed."""
    if eligible(message):
        unit = _read(filed(runtime, message), message)
        if unit is not None:
            return replace(message, timer=unit)
    return message


def copy_visible(runtime, target_post, message):
    """A party's own view receives the label only alongside a complete visible order."""
    shown = view(runtime, message)
    if shown.timer is not None:
        path = target_post / 'timers' / f'{message.id}.json'
        post_dir.ensure_directory(path.parent)
        durable.replace_file(path, json.dumps(_proof(message, shown.timer)) + '\n')
