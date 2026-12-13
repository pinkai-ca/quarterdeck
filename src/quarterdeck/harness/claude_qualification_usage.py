"""One bounded reading of the disposable Claude home. Only fixed counts leave it."""
import os
import stat

from .claude_admission import Step
from .record_file import MiB, read_bytes

COUNTERS = ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')
FIELDS = ('records', 'unreadable_records', 'partial_records', 'prompts', 'unreserved_prompts', 'unlinked_prompts',
          'answered_prompts', 'unreserved_answered_prompts', 'notice_rows',
          'turns', 'unreserved_turns', 'unlinked_turns', 'duplicate_rows', 'conflicts', 'unidentified_rows',
          'unproved_records', 'missing_records', *COUNTERS, *('unavailable_' + name for name in COUNTERS))
LIMIT = 2**63 - 1


def unmeasured():
    return dict(spend_unmeasured=1, root=dict.fromkeys(FIELDS, 0), child=dict.fromkeys(FIELDS, 0))


def valid(value):
    if (type(value) is not dict or value.keys() != {'spend_unmeasured', 'root', 'child'}
            or type(value['spend_unmeasured']) is not int or value['spend_unmeasured'] not in (0, 1)):
        return False
    for counts in (value['root'], value['child']):
        if (type(counts) is not dict or counts.keys() != set(FIELDS)
                or any(type(n) is not int or not 0 <= n <= LIMIT for n in counts.values())
                or counts['unreserved_prompts'] + counts['unlinked_prompts'] > counts['prompts']
                or counts['answered_prompts'] > min(counts['prompts'], counts['turns'])
                or counts['unreserved_answered_prompts'] > min(counts['answered_prompts'], counts['unreserved_prompts'])
                or counts['turns'] and not counts['records']
                or any(counts[key] > counts['records'] for key in ('partial_records', 'unreadable_records',
                                                                   'unproved_records'))
                or counts['unreserved_turns'] + counts['unlinked_turns'] > counts['turns']
                or any(counts['unavailable_' + name] > counts['turns']
                       or counts['unavailable_' + name] == counts['turns'] and counts[name] for name in COUNTERS)):
            return False
    return value['spend_unmeasured'] == _incomplete(value)


def _incomplete(value):
    gaps = ('unreadable_records', 'partial_records', 'unidentified_rows', 'conflicts', 'missing_records',
            *('unavailable_' + name for name in COUNTERS))
    return int(not value['root']['turns'] or any(
        group['answered_prompts'] < group['prompts'] or any(group[key] for key in gaps)
        for group in (value['root'], value['child'])))


def _inventory(home):
    """Include other sessions after a restart and child files even if their root disappeared."""
    budget = 128

    def entries(folder):
        nonlocal budget
        if not stat.S_ISDIR(folder.lstat().st_mode):
            raise ValueError
        with os.scandir(folder) as items:
            for item in items:
                budget -= 1
                if budget < 0 or item.is_symlink():
                    raise ValueError
                yield folder / item.name, item.is_dir(follow_symlinks=False)

    for project, directory in entries(home / 'projects'):
        if not directory:
            continue
        for path, directory in entries(project):
            if path.suffix == '.jsonl':
                yield path, path.stem, None
            elif directory:
                try:
                    for child, _ in entries(path / 'subagents'):
                        if child.match('agent-*.jsonl'):
                            yield child, path.name, child.stem.removeprefix('agent-')
                except FileNotFoundError:
                    continue


def _read(home, value):
    from .claude_qualification_evidence import decode_record

    remaining = 8 * MiB
    try:
        files = sorted(_inventory(home), key=lambda item: (item[2] is not None, item[0]))
    except FileNotFoundError:
        files = []
    if not files:
        value['root']['missing_records'] += 1
    for path, session, agent in files:
        counts = value['child' if agent is not None else 'root']
        counts['records'] += 1
        try:
            raw, info = read_bytes(path, min(4 * MiB, remaining))
            remaining -= len(raw)
            after = path.lstat()
            if ((info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns)
                    != (after.st_dev, after.st_ino, after.st_size, after.st_ctime_ns)
                    or len(raw) != info.st_size or not raw.endswith(b'\n')):
                counts['partial_records'] += 1
                raw = raw[:raw.rfind(b'\n') + 1]
            if raw.count(b'\n') > 1024:
                raise ValueError
            rows = decode_record(raw.decode())
        except (OSError, ValueError, RecursionError):
            counts['unreadable_records'] += 1
            continue
        yield counts, session, agent, rows


def _identifier(value):
    return isinstance(value, str) and bool(value)


def _launches(rows, owners):
    """A filename alone cannot reserve a child. Require the native call, result and parent chain."""
    from .claude_children import blocks

    calls = {}
    for row in rows:
        for call in blocks(row, 'tool_use'):
            if call.get('name') in ('Agent', 'Task') and _identifier(key := call.get('id')):
                calls[key] = (row, call) if key not in calls else None
        for result in blocks(row, 'tool_result'):
            pair = calls.pop(result.get('tool_use_id'), None)
            mirror = row.get('toolUseResult')
            if not pair or not isinstance(mirror, dict) or result.get('is_error', False) is not False:
                continue
            start, call = pair
            agent = mirror.get('agentId')
            if (_identifier(agent) and mirror.get('status') == 'async_launched' and mirror.get('isAsync') is True
                    and row.get('parentUuid') == start.get('uuid') and start.get('type') == 'assistant'
                    and row.get('type') == 'user' and _identifier(start.get('uuid'))):
                yield agent, owners.get(start['uuid']), call.get('input', {}).get('prompt')


def measure(home, reservations):
    from . import claude_qualification_evidence as evidence
    from .claude_background import _linked_notice_origin_shape
    from .claude_children import blocks

    value = unmeasured()
    available = {evidence.ACTION[step]: step for step in reservations}
    launches = {}
    children = set()
    child_reserved = False
    responses = {}
    seen = {}
    for counts, session, agent, rows in _read(home, value):
        child = agent is not None
        linked = all(row.get('sessionId') == session and row.get('isSidechain') is child
                     and (not child or row.get('agentId') == agent)
                     for row in rows if row.get('type') in ('user', 'assistant'))
        if child:
            children.add((session, agent))
            launch = launches.get((session, agent))
            linked = linked and launch is not None
        if not linked:
            counts['unproved_records'] += 1
        owners = {}
        for row in rows:
            uid = row.get('uuid')
            key = session, agent, uid
            if _identifier(uid) and key in seen:
                counts['duplicate_rows'] += 1
                if seen[key] != row:
                    counts['conflicts'] += 1
                continue
            link = owners.get(row.get('parentUuid'))
            if child and linked and row.get('parentUuid') is None and row.get('type') == 'assistant':
                link = (None, launch[0])
            # Qualification runs before the candidate version has a binding. Even then a native
            # task notice is not a typed prompt. Its origin alone cannot prove the watch slot.
            if not child and _linked_notice_origin_shape(row):
                counts['notice_rows'] += 1
                prompt = link = None
            else:
                prompt = evidence.baseline_prompt(dict(row, isSidechain=False) if child else row)
            if prompt is not None:
                counts['prompts'] += 1
                if not linked:
                    owner = None
                elif child:
                    parent, expected = launch
                    owner = parent if prompt == expected else False
                    launch = (False, expected)
                else:
                    if prompt == evidence.WRAPPED_NATIVE:
                        prompt = evidence.WRAPPED
                    owner = available.pop(prompt, False)
                counts['unreserved_prompts'] += int(owner is False)
                counts['unlinked_prompts'] += int(owner is None)
                link = (key, owner)
            elif row.get('type') == 'user' and not blocks(row, 'tool_result'):
                # Notices, summaries and local echoes cannot inherit an earlier typed input.
                link = None
            if _identifier(uid):
                seen[key] = row
                owners[uid] = link
            if row.get('type') != 'assistant':
                continue
            message = row.get('message', {})
            identity = message.get('id') or row.get('requestId')
            if (not _identifier(identity) or not _identifier(message.get('model'))
                    or message['model'] == '<synthetic>' or row.get('isApiErrorMessage')):
                counts['unidentified_rows'] += 1
                continue
            # Claude writes a row per content block. Merge the counters for one model response once.
            usage = message.get('usage')
            if identity in responses:
                counts['duplicate_rows'] += 1
                previous, previous_link, totals = responses[identity]
                if previous is not counts or previous_link != link:
                    counts['conflicts'] += 1
                    responses[identity] = previous, None, totals
            else:
                totals = {}
                responses[identity] = counts, link, totals
            for name in COUNTERS:
                n = usage.get(name) if isinstance(usage, dict) else None
                if type(n) is int and 0 <= n <= LIMIT:
                    if name in totals and totals[name] != n:
                        counts['conflicts'] += 1
                        totals[name] = None
                    else:
                        totals[name] = n
        if not child and linked:
            for name, link, prompt in _launches(rows, owners):
                key = session, name
                parent = link[1] if link else None
                reserved = (not child_reserved and parent == Step.CANDIDATE_TASK
                            and prompt == 'Reply QD-CHILD without tools.')
                child_reserved |= reserved
                launches[key] = (reserved if parent is not None else None, prompt) if key not in launches else None
    value['child']['missing_records'] = len(launches.keys() - children)
    answered = set()
    for counts, link, totals in responses.values():
        key, owner = link or (None, None)
        if key is not None and key not in answered:
            answered.add(key)
            counts['answered_prompts'] += 1
            counts['unreserved_answered_prompts'] += int(owner is False)
        counts['turns'] += 1
        counts['unlinked_turns'] += int(owner is None)
        counts['unreserved_turns'] += int(owner is False)
        for name in COUNTERS:
            if totals.get(name) is None:
                counts['unavailable_' + name] += 1
            else:
                counts[name] += totals[name]
    value['spend_unmeasured'] = _incomplete(value)
    return value
