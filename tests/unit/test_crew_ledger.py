"""qd ledger --crews: an office's narrow read of its project's crew ledgers. Every ship is a throwaway folder."""

import hashlib
import json
import shutil
import sqlite3
from datetime import timedelta
from pathlib import Path

import pytest

from quarterdeck import cli, crew_ledger, post, ship as shipmod
from quarterdeck.harness.base import Tokens, ToolCall, Turn
from quarterdeck.harness.limits import Usage, Window
from quarterdeck.ledger import Ledger

pytestmark = pytest.mark.usefixtures('synthetic_disk_room')

ROOT = Path(__file__).resolve().parents[2]
TICK = 0.1

OFFICE = '''[ship]
kind = "office"
code = "checkout"
[pools.example]
provider = "synthetic"
[sessions.office]
human = true
[seats.desk]
session = "office"
role = "desk"
harness = "fake"
pool = "example"
[seats.counsel]
session = "office"
role = "counsel"
harness = "fake"
pool = "example"
up = false
'''

# Seeded into a crew so that a test can show none of it leaves through --crews (Pike's point 2, La'an's point 3).
SEEDED_POOLS = '''
[pools.seededkey]
provider = "fake"
kind = "key"
api_key = "keys:seeded-key-name"
budget = "77 USD/month"

[pools.seededlocal]
provider = "synthetic-endpoint"
kind = "endpoint"
endpoint = "http://127.0.0.1:9/seeded-endpoint"
'''
SEEDED = ('seededkey', 'seeded-key-name', '77 USD', 'seededlocal', 'seeded-endpoint', 'seeded-window',
          'seeded sign-in error', 'seeded-native-record', 'seeded unreadable', 'synthetic-endpoint')
DESK_SUBJECT = 'Add a dark theme to the settings page'
COUNSEL_SUBJECT = 'Counsel matter not for any crew view'


def crew(project: Path, name: str, **head) -> Path:
    folder = project / 'ships' / name
    shutil.copytree(ROOT / 'ships' / 'drydock', folder)
    file = folder / 'ship.toml'
    text = shipmod.edit(file.read_text(), 'ship', 'tick', TICK)
    text = shipmod.edit(text, 'ship', 'name', name)
    for key, value in head.items():
        text = shipmod.edit(text, 'ship', key, value)
    file.write_text(text)
    return folder


def order_in(crew_folder: Path, office: Path, sender: str, to: str, subject: str):
    """An order as it reaches the crew: the same file in both stores (law post-is-files)."""
    message = post.Store(crew_folder / 'runtime').new('order', sender, to, f'synthetic: {subject}', subject=subject)
    stored = next((crew_folder / 'runtime' / 'post' / 'store').glob(f'{message.id}.*'))
    target = office / 'runtime' / 'post' / 'store'
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(stored, target / stored.name)
    return message


def book_of(folder: Path, store_runtime: Path, turns) -> Path:
    path = folder / 'runtime' / 'ledger.sqlite'
    store = post.Store(store_runtime)
    with Ledger(path) as book:
        for seat, record, items in turns:
            book.ingest(seat, 'fake', folder / 'runtime' / record, items, store)
        book.attributions.replay(store, folder / 'runtime')
    return path


def turn(index, at, seconds=12, tokens=(10, 20, 0, 3, 1)):
    return Turn(index, at, at + timedelta(seconds=seconds), 'input', 'reply', 'model', Tokens(*tokens),
                (ToolCall('lookup', None, None),), None)


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    monkeypatch.setattr(crew_ledger, 'inside_jail', lambda: False)  # a test runner may itself run in a namespace
    for name in ('QD_SHIP', 'QD_SEAT', 'QD_TMUX_SOCKET', 'QD_DEFAULT_SHIP', 'QD_ACTOR'):
        monkeypatch.delenv(name, raising=False)
    project = tmp_path / 'project'
    office = project / 'office'
    office.mkdir(parents=True)
    (office / 'ship.toml').write_text(OFFICE)
    alpha = crew(project, 'alpha')
    beta = crew(project, 'beta', tended_by='alpha')
    other = crew(tmp_path / 'other', 'gamma')
    desk_order = order_in(alpha, office, 'desk', 'captain', DESK_SUBJECT)
    counsel_order = order_in(alpha, office, 'counsel', 'worker-1', COUNSEL_SUBJECT)
    book_of(alpha, alpha / 'runtime', [('captain', 'captain.jsonl', [turn(0, desk_order.at)]),
                                       ('worker-1', 'worker.jsonl', [turn(0, counsel_order.at, 30, (5, 5, 5, 5, 5))])])
    book_of(beta, beta / 'runtime', [])
    return dict(project=project, office=office, alpha=alpha, beta=beta, other=other, desk_order=desk_order,
                counsel_order=counsel_order)


def run(capsys, folder, *args, json_out=True, ok=True):
    code = cli.main(['--ship', str(folder), *(['--json'] if json_out else []), *args])
    captured = capsys.readouterr()
    if ok:
        assert code == 0, captured.err
        return json.loads(captured.out) if json_out else captured.out
    assert code != 0
    return captured.err


def as_desk(monkeypatch, office, seat='desk'):
    monkeypatch.setenv('QD_SHIP', str(office))
    monkeypatch.setenv('QD_SEAT', seat)


def crews_of(data):
    return {item['crew']: item for item in data['crews']}


@pytest.mark.parametrize('by', ['order', 'seat'])
def test_a_desk_reads_each_crew_row_for_row_as_the_crews_own_ledger_reads(fleet, capsys, monkeypatch, by):
    as_desk(monkeypatch, fleet['office'])
    data = run(capsys, fleet['office'], 'ledger', '--crews', *(['--by', by] if by != 'order' else []))
    assert data['kind'] == 'crews' and data['by'] == by
    found = crews_of(data)
    assert set(found) == {'alpha', 'beta'}, 'the second project is never listed; a tended crew is'
    monkeypatch.delenv('QD_SEAT')
    monkeypatch.delenv('QD_SHIP')
    for name in ('alpha', 'beta'):
        own = run(capsys, fleet[name], 'ledger', '--by', by)['rows']
        rows = found[name]['rows']
        assert [{k: r[k] for k in crew_ledger.ROW_FIELDS} for r in rows] == \
               [{k: r[k] for k in crew_ledger.ROW_FIELDS} for r in own]
        assert all(set(r) <= set(crew_ledger.ROW_FIELDS) | {'subject'} for r in rows)
    alpha = found['alpha']
    assert alpha['available'] is True and alpha['last_accounting'] is None and alpha['running_read'] is False
    assert alpha['gaps'] == dict(unknown_pool_turns=0, unknown_pool_outside=0, unreadable_records=0, unread_spans=0,
                                 stream_row_limits=0)
    if by == 'order':
        labelled = {r['key']: r.get('subject') for r in alpha['rows']}
        assert labelled[fleet['desk_order'].id] == DESK_SUBJECT
        assert labelled[fleet['counsel_order'].id] is None, 'an order between two other seats shows its id alone'
        assert set(alpha['attribution']) == set(crew_ledger.ATTRIBUTION_COUNTED)
    text = run(capsys, fleet['office'], 'ledger', '--crews', '--by', by, json_out=False)
    assert 'Last accounting time unavailable (the ledger records none)' in text
    assert 'whether the crew is running is not read' in text
    assert 'Accounting pending' not in text
    assert COUNSEL_SUBJECT not in text and COUNSEL_SUBJECT not in json.dumps(data)
    if by == 'order':
        assert f"{fleet['desk_order'].id}: {DESK_SUBJECT}" in text


def test_the_operator_shell_reads_too_and_labels_the_desks_orders_alone(fleet, capsys):
    data = run(capsys, fleet['office'], 'ledger', '--crews')
    labelled = {r['key']: r.get('subject') for r in crews_of(data)['alpha']['rows']}
    assert labelled[fleet['desk_order'].id] == DESK_SUBJECT
    assert labelled[fleet['counsel_order'].id] is None


def test_crew_selects_one_crew_by_its_fleet_address(fleet, capsys, monkeypatch):
    as_desk(monkeypatch, fleet['office'])
    data = run(capsys, fleet['office'], 'ledger', '--crews', '--crew', 'beta')
    assert [item['crew'] for item in data['crews']] == ['beta']


def test_nothing_excluded_reaches_the_view_though_the_crews_own_ledger_holds_it(fleet, capsys, monkeypatch):
    alpha = fleet['alpha']
    declaration = alpha / 'ship.toml'
    declaration.write_text(declaration.read_text() + SEEDED_POOLS)
    path = alpha / 'runtime' / 'ledger.sqlite'
    at = fleet['desk_order'].at
    with Ledger(path) as book:
        book.record_usage('fake', Usage((Window('seeded-window', .5, at + timedelta(days=1)),), at))
        book.record_usage('seededkey', Usage((), at + timedelta(minutes=1), 'seeded sign-in error'))
        book.mark_record(alpha / 'runtime' / 'seeded-native-record.jsonl', 'captain', 'fake', 'seeded unreadable')
    whole = (run(capsys, alpha, 'ledger', json_out=False) + run(capsys, alpha, 'ledger', '--by', 'order', json_out=False))
    assert all(item in whole for item in ('seededkey', 'seeded-endpoint', 'seeded unreadable', 'seeded-native-record')), \
        "the seed is real: the crew's own full ledger prints it"
    as_desk(monkeypatch, fleet['office'])
    for by in ('order', 'seat'):
        shown = (json.dumps(run(capsys, fleet['office'], 'ledger', '--crews', '--by', by))
                 + run(capsys, fleet['office'], 'ledger', '--crews', '--by', by, json_out=False))
        for item in (*SEEDED, str(alpha / 'runtime'), '.jsonl'):
            assert item not in shown, item
        assert crews_of(run(capsys, fleet['office'], 'ledger', '--crews', '--by', by))[
            'alpha']['gaps']['unreadable_records'] == 1
        assert 'gaps: 1 unreadable records' in shown


@pytest.mark.parametrize('env, ship_key, args, words', [
    (('captain', 'alpha'), 'office', (), 'captain is a seat of another ship'),
    (('desk', 'alpha'), 'office', (), 'desk is a seat of another ship'),
    (('desk', 'alpha'), 'alpha', (), "a project's office; alpha is not one"),
    (('counsel', 'office'), 'office', (), 'counsel is a counsel seat'),
    (('nobody', 'office'), 'office', (), 'nobody is no declared seat of the office'),
    (('desk', 'office'), 'office', ('--by', 'pool'), 'a rollup by pool names pools'),
    (('desk', 'office'), 'office', ('--crew', '../other/ships/gamma'), 'names no crew of this project'),
    (('desk', 'office'), 'office', ('--crew', '..'), 'names no crew of this project'),
    (('desk', 'office'), 'office', ('--crew', 'gamma'), 'gamma names no crew of this project'),
    (('desk', 'office'), 'office', ('--crew', 'alpha@project'), 'names no crew of this project'),
    (('desk', 'office'), 'office', ('--crew', 'office'), 'office names no crew of this project'),
    (('desk', 'office'), 'office', ('--tools',), 'takes only --by, --crew and --json'),
])
def test_refusals_name_their_reason(fleet, capsys, monkeypatch, env, ship_key, args, words):
    seat, home = env
    monkeypatch.setenv('QD_SEAT', seat)
    monkeypatch.setenv('QD_SHIP', str(fleet[home]))
    err = run(capsys, fleet[ship_key], 'ledger', '--crews', *args, ok=False)
    assert words in err


@pytest.mark.parametrize('value', ['alpha', ''])
def test_crew_without_crews_is_refused_even_when_empty(fleet, capsys, value):
    err = run(capsys, fleet['office'], 'ledger', '--crew', value, ok=False)
    assert 'is read with --crews' in err
    err = run(capsys, fleet['alpha'], 'ledger', '--crew', value, ok=False)
    assert 'is read with --crews' in err, 'never the ordinary local ledger'


def test_an_empty_crew_with_crews_names_no_crew(fleet, capsys):
    err = run(capsys, fleet['office'], 'ledger', '--crews', '--crew', '', ok=False)
    assert 'an empty --crew names no crew of this project' in err


@pytest.mark.parametrize('value, pending', [(1, True), (0, False), (2, None), ('yes', None), (1.5, None),
                                            (-1, None)])
def test_only_the_literal_pending_flag_says_accounting_pending(fleet, capsys, value, pending):
    path = fleet['beta'] / 'runtime' / 'ledger.sqlite'
    with Ledger(path) as book:
        book.begin_catchup('synthetic epoch')
    db = sqlite3.connect(path)
    db.execute('UPDATE accounting_progress SET pending=? WHERE singleton=1', (value,))
    db.commit()
    db.close()
    item = crews_of(run(capsys, fleet['office'], 'ledger', '--crews', '--crew', 'beta'))['beta']
    assert item['accounting_pending'] is pending
    text = run(capsys, fleet['office'], 'ledger', '--crews', '--crew', 'beta', json_out=False)
    assert ('Accounting pending' in text) is (pending is True)


def test_a_book_without_a_progress_row_implies_nothing(fleet, capsys):
    item = crews_of(run(capsys, fleet['office'], 'ledger', '--crews', '--crew', 'beta'))['beta']
    assert item['accounting_pending'] is None
    assert 'Accounting pending' not in run(capsys, fleet['office'], 'ledger', '--crews', '--crew', 'beta',
                                           json_out=False)


def test_a_null_row_key_gets_no_subject_and_renders(fleet):
    from quarterdeck.ledger import Row
    office = shipmod.load(fleet['office'])
    assert crew_ledger._order_of(None) is None
    assert crew_ledger._subjects(office, {'desk'}, [None, fleet['desk_order'].id]) == {
        fleet['desk_order'].id: DESK_SUBJECT}
    row = crew_ledger._row(Row(None, 1, 0, 0, 0, 0, None, 0, 0, 0.0, None, 0), None)
    assert row['key'] is None
    lines = crew_ledger.render(dict(by='order', crews=[dict(
        crew='beta', available=True, reason=None, last_accounting=None, running_read=False, accounting_pending=None,
        newest_turn_end=None, newest_turn_end_unavailable='no turn has ended',
        gaps=dict(unknown_pool_turns=0, unreadable_records=0, unread_spans=0, stream_row_limits=0), rows=[row])]))
    assert any(line.startswith('[no key]') for line in lines)


def test_a_jailed_desk_is_refused_in_words_that_name_the_coming_view(fleet, capsys, monkeypatch):
    as_desk(monkeypatch, fleet['office'])
    monkeypatch.setattr(crew_ledger, 'inside_jail', lambda: True)
    err = run(capsys, fleet['office'], 'ledger', '--crews', ok=False)
    assert "a jailed desk is shown no crew's ledger until the office's ledger view lands" in err
    assert 'no ledger yet' not in err


def test_a_crew_ships_tended_route_still_refuses_a_desk():
    text = (ROOT / 'tests' / 'unit' / 'test_tended_access.py').read_text()
    assert "('desk', ('status',), 'a desk seat')" in text
    from quarterdeck import tended_access
    assert 'desk' not in tended_access.READ_ROLES


def test_links_are_reported_and_not_read(fleet, capsys, tmp_path):
    other = fleet['other']
    book_of(other, other / 'runtime', [])
    beta = fleet['beta']
    shutil.rmtree(beta / 'runtime')
    (beta / 'runtime').symlink_to(other / 'runtime')
    data = crews_of(run(capsys, fleet['office'], 'ledger', '--crews'))
    assert data['beta']['available'] is False and data['beta']['reason'] == crew_ledger.LINKED
    (beta / 'runtime').unlink()
    (beta / 'runtime').mkdir()
    (beta / 'runtime' / 'ledger.sqlite').symlink_to(other / 'runtime' / 'ledger.sqlite')
    assert crews_of(run(capsys, fleet['office'], 'ledger', '--crews'))['beta']['reason'] == crew_ledger.LINKED
    (beta / 'runtime' / 'ledger.sqlite').unlink()
    hard = beta / 'runtime' / 'ledger.sqlite'
    hard.hardlink_to(other / 'runtime' / 'ledger.sqlite')
    assert crews_of(run(capsys, fleet['office'], 'ledger', '--crews'))['beta']['reason'] == crew_ledger.LINKED
    hard.unlink()
    book_of(beta, beta / 'runtime', [])
    (beta / 'runtime' / 'ledger.sqlite-journal').symlink_to(tmp_path / 'elsewhere')
    assert crews_of(run(capsys, fleet['office'], 'ledger', '--crews'))['beta']['reason'] == crew_ledger.LINKED
    assert crews_of(run(capsys, fleet['office'], 'ledger', '--crews'))['alpha']['available'] is True


def test_each_unavailable_crew_gets_its_own_fixed_words_and_the_others_still_read(fleet, capsys, monkeypatch):
    project = fleet['project']
    never = crew(project, 'never')
    malformed = crew(project, 'malformed')
    (malformed / 'runtime').mkdir()
    (malformed / 'runtime' / 'ledger.sqlite').write_bytes(b'not a database at all, but long enough to be read' * 40)
    busy = crew(project, 'busy')
    path = book_of(busy, busy / 'runtime', [])
    unreadable = project / 'ships' / 'broken'
    unreadable.mkdir()
    (unreadable / 'ship.toml').write_text('[ship]\nname = "broken"\n[seats.x]\nrole = 7\n')
    pending = crew(project, 'pending')
    with Ledger(book_of(pending, pending / 'runtime', [])) as book:
        book.begin_catchup('synthetic epoch')
    monkeypatch.setattr(crew_ledger, 'READ_TIMEOUT', 0.05)
    holder = sqlite3.connect(path)
    try:
        holder.execute('BEGIN EXCLUSIVE')
        data = run(capsys, fleet['office'], 'ledger', '--crews')
        text = run(capsys, fleet['office'], 'ledger', '--crews', json_out=False)
    finally:
        holder.rollback()
        holder.close()
    found = crews_of(data)
    assert found['never']['reason'] == crew_ledger.MISSING and 'rows' not in found['never']
    assert found['malformed']['reason'] == crew_ledger.MALFORMED
    assert found['busy']['reason'] == crew_ledger.BUSY
    assert found['broken']['reason'] == crew_ledger.UNREADABLE_DECLARATION
    assert found['pending']['available'] is True and found['pending']['accounting_pending'] is True
    assert found['alpha']['available'] is True and found['alpha']['accounting_pending'] is not True
    assert 'crew pending · Last accounting time unavailable' in text
    assert text.count('Accounting pending') == 1
    for name in ('never', 'malformed', 'busy', 'broken'):
        assert f"crew {name} · {found[name]['reason']}" in text
    assert str(project) not in text and 'sqlite3' not in text and 'file is not a database' not in text


def _set_ends(path: Path, ends):
    db = sqlite3.connect(path)
    db.execute('DELETE FROM turns')
    for index, ended in enumerate(ends):
        # The counts the ledger's writer always records (its tool count is len(turn.tools)); only the end varies.
        db.execute("INSERT INTO turns (record, turn, seat, pool, order_id, started, ended, read_cached, read_uncached,"
                   " cache_written, written, tool_calls, tool_failures, write_bytes) VALUES (?,?,?,?,?,?,?,0,0,0,0,0,0,0)",
                   ('synthetic.jsonl', index, 'captain', 'fake', '', '2026-12-13T09:00:00-07:00', ended))
    db.commit()
    db.close()


@pytest.mark.parametrize('ends, newest, why', [
    ([], None, 'no turn has ended'),
    ([None], None, 'no turn has ended'),
    (['2026-12-13T10:00:00-07:00', '2026-12-13T16:30:00+00:00', None], '2026-12-13T10:00:00-07:00', None),
    (['2026-12-13T16:30:00+00:00', '2026-12-13T09:59:59-07:00'], '2026-12-13T09:59:59-07:00', None),
    (['2026-12-13T10:00:00-07:00', 'not a time'], None, "a turn's end is not a time with an offset"),
    (['2026-12-13T10:00:00-07:00', '2026-12-13T18:00:00'], None, "a turn's end is not a time with an offset"),
])
def test_newest_turn_end_is_an_instant_and_never_an_accounting_time(fleet, capsys, ends, newest, why):
    _set_ends(fleet['beta'] / 'runtime' / 'ledger.sqlite', ends)
    item = crews_of(run(capsys, fleet['office'], 'ledger', '--crews', '--crew', 'beta'))['beta']
    assert item['newest_turn_end'] == newest and item['newest_turn_end_unavailable'] == why
    assert item['last_accounting'] is None
    text = run(capsys, fleet['office'], 'ledger', '--crews', '--crew', 'beta', json_out=False)
    if newest:
        assert f'Newest turn ended at {newest}: the end of a turn, not an accounting time' in text
    else:
        assert f'Newest turn end unavailable: {why}' in text
    assert 'Last accounting time unavailable (the ledger records none)' in text


def _digest(*folders):
    found = {}
    for folder in folders:
        for item in sorted(folder.rglob('*')):
            info = item.lstat()
            found[str(item)] = (info.st_mode, info.st_size, info.st_mtime_ns,
                                hashlib.sha256(item.read_bytes()).hexdigest() if item.is_file() and not item.is_symlink()
                                else None)
    return found


def test_reading_writes_nothing_in_any_crew_or_the_office_store(fleet, capsys, monkeypatch):
    folders = (fleet['alpha'], fleet['beta'], fleet['other'], fleet['office'] / 'runtime' / 'post' / 'store')
    before = _digest(*folders)
    as_desk(monkeypatch, fleet['office'])
    for args in ((), ('--by', 'seat'), ('--crew', 'alpha')):
        run(capsys, fleet['office'], 'ledger', '--crews', *args)
        run(capsys, fleet['office'], 'ledger', '--crews', *args, json_out=False)
    assert _digest(*folders) == before


def test_ordinary_ledger_forms_are_unchanged(fleet, capsys):
    data = run(capsys, fleet['alpha'], 'ledger', '--by', 'order')
    assert data['kind'] == 'rollup' and 'crews' not in data
    assert run(capsys, fleet['alpha'], 'ledger')['kind'] == 'pools'


def test_a_crew_whose_files_cannot_be_inspected_is_unavailable_and_the_others_are_still_shown(fleet, capsys,
                                                                                              monkeypatch):
    real = crew_ledger._no_link

    def refused(path, **options):
        if fleet['beta'] in path.parents or path == fleet['beta']:
            raise PermissionError('synthetic: permission denied')
        return real(path, **options)
    monkeypatch.setattr(crew_ledger, '_no_link', refused)
    crews = crews_of(run(capsys, fleet['office'], 'ledger', '--crews'))
    assert crews['beta']['available'] is False and crews['beta']['reason'] == crew_ledger.METADATA_UNREADABLE
    assert 'rows' not in crews['beta'] and crews['alpha']['available'] is True and crews['alpha']['rows']
    text = run(capsys, fleet['office'], 'ledger', '--crews', json_out=False)
    assert f'crew beta · {crew_ledger.METADATA_UNREADABLE}' in text and 'crew alpha · ' in text
    assert 'synthetic: permission denied' not in text


@pytest.mark.parametrize('by, looked_up', [('seat', False), ('order', True)])
def test_subjects_are_looked_up_only_for_an_order_rollup(fleet, capsys, monkeypatch, by, looked_up):
    calls = []
    real = crew_ledger._subjects

    def counted(*args):
        calls.append(args)
        return real(*args)
    monkeypatch.setattr(crew_ledger, '_subjects', counted)
    data = run(capsys, fleet['office'], 'ledger', '--crews', '--by', by)
    assert bool(calls) is looked_up
    if by == 'seat':
        assert all('subject' not in row for item in data['crews'] for row in item.get('rows', []))


def test_a_folder_among_the_ships_that_declares_another_kind_is_no_crew(fleet, capsys):
    annex = fleet['project'] / 'ships' / 'annex'
    annex.mkdir()
    (annex / 'ship.toml').write_text(OFFICE.replace('[ship]\n', '[ship]\nname = "annex"\n', 1))
    assert set(crews_of(run(capsys, fleet['office'], 'ledger', '--crews'))) == {'alpha', 'beta'}
    refused = run(capsys, fleet['office'], 'ledger', '--crews', '--crew', 'annex', ok=False)
    assert crew_ledger.NO_CREW.format(name='annex') in refused


@pytest.mark.parametrize('by', ['order', 'seat'])
def test_a_tool_count_the_rollup_sums_to_null_is_unknown_in_the_table_and_never_zero(fleet, capsys, by):
    """The schema lets a turn hold no tool count, and SUM over such turns alone is null in Ledger.rollup's own output.
    Its written bytes come out as 0 there (r[11] or 0), and the view keeps both exactly as the rollup gives them."""
    db = sqlite3.connect(fleet['beta'] / 'runtime' / 'ledger.sqlite')
    db.execute("INSERT INTO turns (record, turn, seat, pool, order_id, started, ended) VALUES (?,?,?,?,?,?,?)",
               ('synthetic.jsonl', 0, 'captain', 'fake', '', '2026-12-13T09:00:00-07:00', '2026-12-13T09:00:05-07:00'))
    db.commit()
    db.close()
    with Ledger.reading(fleet['beta'] / 'runtime' / 'ledger.sqlite') as book:
        rolled, = book.rollup(by)
    assert rolled.tool_calls is None and rolled.write_bytes == 0  # the rollup's own output, unchanged
    row, = crews_of(run(capsys, fleet['office'], 'ledger', '--crews', '--by', by))['beta']['rows']
    assert row['tool_calls'] is None and row['write_bytes'] == 0
    text = run(capsys, fleet['office'], 'ledger', '--crews', '--by', by, json_out=False)
    beta = text[text.index('crew beta'):].splitlines()
    header = next(index for index, line in enumerate(beta) if line.startswith(by) and 'tools' in line)
    cells = beta[header + 1].split()
    assert cells.count('unknown') == 1 and cells[-1] == '0.0', beta[header + 1]  # the tools column alone
    assert 'crew alpha · ' in text
