"""A compaction reading is kept incremental: an appended record feeds only its new lines to the kept interpretation.

The reading after appends equals a whole reading's; an append decodes only its new lines, through the compaction read
as through the readers; a history the interpretation refuses stays refused across appends, and a rewritten record is
read whole again. Synthetic histories only (tests/compaction_shapes.py).
"""
import json
from dataclasses import replace
import hashlib

import pytest

from quarterdeck.harness import claude, claude_eligibility, claude_record, codex, json_record
from tests.compaction_shapes import Native

PROGRAMS = [('claude', claude), ('codex', codex)]


@pytest.fixture(autouse=True)
def fresh_cache(monkeypatch):
    monkeypatch.setattr(json_record, '_KEEP_ROWS', False)
    json_record._snapshots.clear()
    yield
    json_record._snapshots.clear()


def comparable(reading):
    return replace(reading, prefix=None, state=None)


def history(tmp_path, program):
    native = Native(tmp_path / 'record.jsonl', program)
    native.call()
    native.result()
    native.finish()
    return native


@pytest.mark.parametrize('program,module', PROGRAMS)
def test_the_reading_after_appends_equals_a_whole_reading(tmp_path, program, module):
    native = history(tmp_path, program)
    assert module.compactions(native.path).reason is None
    for step in range(3):
        native.begin(f'Synthetic task {step}')
        module.read(native.path)  # a status reading between ticks: the entry moves on
        native.compact()
        native.call()
        native.result()
        native.finish()
        incremental = module.compactions(native.path)
    json_record._snapshots.clear()
    whole = module.compactions(native.path)
    assert incremental.reason is None and incremental.count == 3
    assert comparable(incremental) == comparable(whole)
    raw = native.path.read_bytes()
    extent = raw.index(b'\n') + 1
    assert whole.digest == hashlib.sha256(raw).hexdigest()
    assert whole.matches_prefix(extent, hashlib.sha256(raw[:extent]).hexdigest())


@pytest.mark.parametrize('program,module', PROGRAMS)
def test_an_append_decodes_only_its_new_lines(tmp_path, monkeypatch, program, module):
    native = history(tmp_path, program)
    module.read(native.path)
    module.compactions(native.path)
    before = len(native.rows)
    decoded = []
    original = json.loads
    monkeypatch.setattr(json_record.json, 'loads', lambda raw, *a, **k: decoded.append(raw) or original(raw, *a, **k))
    native.compact()
    native.begin('Synthetic later task')
    reading = module.compactions(native.path)
    assert reading.reason is None and reading.count == 1
    assert len(decoded) == len(native.rows) - before, (len(decoded), len(native.rows) - before)


def test_a_refused_history_stays_refused_across_appends_and_a_rewrite_reads_whole(tmp_path):
    native = history(tmp_path, 'claude')
    assert claude.compactions(native.path).reason is None
    native.add('system', subtype='compact_boundary', compactMetadata=dict(trigger='unknown'))  # refused
    assert claude.compactions(native.path).reason is not None
    native.finish()
    assert claude.compactions(native.path).reason is not None, 'refused rows stay in the history'
    refused = next(index for index, row in enumerate(native.rows) if row.get('compactMetadata', {}).get('trigger') == 'unknown')
    native.rows = native.rows[:refused]  # rewritten from before the refused row: the prefix no longer proves
    native.previous = native.rows[-1]['uuid']
    native.finish()
    assert claude.compactions(native.path).reason is None


def candidate_boundary(native, trigger, anchor='synthetic-summary', *, form='witnessed'):
    # The interactive saved forms with synthetic values.
    kept = [row['uuid'] for row in native.rows[-2:]]
    native.compact()
    row = native.rows[-1]
    row.update(content='Conversation compacted', level='info', userType='external', entrypoint='cli',
               cwd='/synthetic/workspace', version='2.1.331', gitBranch='main', slug='synthetic-slug',
               dataFlowOn=True, compactMetadata={
                   'trigger': trigger, 'preTokens': 100, 'postTokens': 10,
                   'cumulativeDroppedTokens': 90, 'durationMs': 20,
                   'preservedSegment': dict(headUuid=kept[0], anchorUuid=anchor, tailUuid=kept[-1]),
                   'preservedMessages': dict(anchorUuid=anchor, uuids=kept, allUuids=kept),
                   'preCompactOrganizations': ['synthetic-org'],
                   'preCompactOrganizationsCoverStart': True,
               })
    if form in ('is-meta', 'is-meta-cover-only', 'is-meta-precomputed-cover', 'is-meta-artifacts'):
        row['isMeta'] = False
    if form in ('precomputed', 'is-meta', 'is-meta-artifacts'):
        metadata = row['compactMetadata']
        del metadata['preCompactOrganizationsCoverStart']
        metadata['preCompactDiscoveredTools'] = ['SyntheticTool']
        if form == 'precomputed':
            metadata['precomputed'] = True
    if form == 'is-meta-artifacts':  # measured: a list of dictionaries, whose values the reader never reads
        row['compactMetadata']['preCompactArtifactReadVersions'] = [{'synthetic': 1}, {'synthetic': 2}, {}]
    if form in ('precomputed-cover', 'is-meta-precomputed-cover', 'is-meta-precomputed-tools'):
        row['compactMetadata']['precomputed'] = True
    if form == 'is-meta-precomputed-tools':  # measured: isMeta, cover start, precomputed and discovered tools at once
        row['isMeta'] = False
        row['compactMetadata']['preCompactDiscoveredTools'] = ['SyntheticTool']  # the former negative's own list
    return row


@pytest.mark.parametrize('trigger,form,cover_start', [
    ('manual', 'witnessed', True),
    ('auto', 'witnessed', True),
    ('auto', 'precomputed', False),
    ('auto', 'precomputed', True),
    ('auto', 'is-meta', False),
    ('auto', 'is-meta', True),
    ('auto', 'is-meta-cover-only', True),
    ('auto', 'is-meta-precomputed-cover', True),
    ('auto', 'precomputed-cover', True),
    ('auto', 'is-meta-precomputed-tools', True),
    ('auto', 'is-meta-artifacts', False),
    ('auto', 'is-meta-artifacts', True),
])
@pytest.mark.parametrize('compatibility', [False, True], ids=['streaming', 'full'])
def test_interactive_candidate_boundary_counts_once_and_preserves_the_turn(
        tmp_path, monkeypatch, trigger, form, cover_start, compatibility):
    native = history(tmp_path, 'claude')
    before = claude.compactions(native.path)
    row = candidate_boundary(native, trigger, form=form)
    if cover_start:
        row['compactMetadata']['preCompactOrganizationsCoverStart'] = True
    native.add('user', isCompactSummary=True, message=dict(role='user', content='Synthetic summary'))
    native.rows[-1]['uuid'] = 'synthetic-summary'
    if compatibility:
        monkeypatch.setattr(claude_record, 'ROW_BYTES', 1024)
        native.rows.append(dict(type='file-history-snapshot', message=dict(content='x' * 1024)))
    native.flush()

    after = claude.compactions(native.path)
    assert after.reason is None and after.count == 1
    assert after.state.projection_usage.compatibility is compatibility
    assert after.matches_prefix(before.extent, before.digest)
    assert after.conversation == before.conversation
    assert after.complete and after.turn == before.turn and after.frontier != before.frontier
    assert [item.text for item in claude.inputs(native.path)] == ['Synthetic task']


@pytest.mark.parametrize('variant', ['full', 'replacement', 'headless', 'missing-cover',
                                    'wrong-anchor', 'wrong-token-type', 'wrong-parent', 'missing-version'])
def test_distinct_or_malformed_candidate_auto_boundary_leaves_the_count_unknown(tmp_path, variant):
    native = history(tmp_path, 'claude')
    native.rows[-1]['version'] = '2.1.331'
    native.flush()
    assert claude.compactions(native.path).count == 0
    row = candidate_boundary(native, 'auto')
    metadata = row['compactMetadata']
    if variant in ('full', 'replacement'):
        del metadata['preservedSegment'], metadata['preservedMessages']
    if variant == 'headless':
        metadata['runningTurnPrompt'] = {}
    if variant == 'missing-cover':
        del metadata['preCompactOrganizationsCoverStart']
    if variant == 'wrong-anchor':
        metadata['preservedSegment']['anchorUuid'] = row['uuid']
    if variant == 'wrong-token-type':
        metadata['postTokens'] = True
    if variant == 'wrong-parent':
        row['parentUuid'] = row['logicalParentUuid']
    if variant == 'missing-version':
        del row['version']
    if variant == 'replacement':
        metadata['precomputed'] = True
    native.flush()

    reading = claude.compactions(native.path)
    assert reading.count is None and reading.reason is not None
    native.begin('Synthetic later task')
    native.finish()
    assert claude.compactions(native.path).count is None


@pytest.mark.parametrize('form,row_changes,metadata_changes', [
    ('precomputed', {}, dict(precomputed=False)),
    ('precomputed', {}, dict(precomputed=1)),
    ('precomputed', {}, dict(unmeasured=True)),
    ('precomputed', {}, dict(preCompactDiscoveredTools=[])),
    ('precomputed', {}, dict(preCompactDiscoveredTools='SyntheticTool')),
    ('precomputed', {}, dict(preCompactDiscoveredTools=['SyntheticTool', None])),
    ('precomputed', dict(isMeta=False), {}),
    ('is-meta', dict(isMeta=True), {}),
    ('is-meta', dict(isMeta=0), {}),
    ('is-meta', dict(unmeasured=True), {}),
    ('is-meta', {}, dict(preCompactOrganizations=[])),
    ('is-meta', {}, dict(preCompactDiscoveredTools=[None])),
    # The precomputed form with no discovered tools (measured with its cover start set).
    ('precomputed-cover', {}, dict(precomputed=False)),
    ('precomputed-cover', {}, dict(precomputed=1)),
    ('precomputed-cover', {}, dict(preCompactOrganizationsCoverStart=None)),
    ('precomputed-cover', dict(isMeta=True), {}),
    ('precomputed-cover', {}, dict(unmeasured=True)),
    ('precomputed-cover', {}, dict(postTokens=True)),
    ('precomputed-cover', {}, dict(cumulativeDroppedTokens=0)),
    ('precomputed-cover', {}, dict(preservedSegment=dict(headUuid='x', anchorUuid='other', tailUuid='y'))),
    ('is-meta-precomputed-cover', {}, dict(precomputed=1)),
    ('is-meta-precomputed-cover', {}, dict(unmeasured=True)),
    # The isMeta form with the artifact read versions: a list of dictionaries only.
    ('is-meta-artifacts', {}, dict(preCompactArtifactReadVersions={'synthetic': 1})),
    ('is-meta-artifacts', {}, dict(preCompactArtifactReadVersions=[])),
    ('is-meta-artifacts', {}, dict(preCompactArtifactReadVersions=[{}, 'synthetic'])),
    ('is-meta-artifacts', {}, dict(preCompactArtifactReadVersions=None)),
    ('is-meta-artifacts', {}, dict(unmeasured=True)),
    ('is-meta-artifacts', dict(isMeta=True), {}),
    ('is-meta-artifacts', {}, dict(preCompactDiscoveredTools=None)),
    ('witnessed', {}, dict(preCompactArtifactReadVersions=[{}])),  # only the isMeta form carries them
])
def test_unmeasured_variants_of_the_new_auto_boundaries_leave_the_count_unknown(
        tmp_path, form, row_changes, metadata_changes):
    native = history(tmp_path, 'claude')
    row = candidate_boundary(native, 'auto', form=form)
    row.update(row_changes)
    row['compactMetadata'].update(metadata_changes)
    native.flush()

    reading = claude.compactions(native.path)
    assert reading.count is None and reading.reason is not None


@pytest.mark.parametrize('form', ['witnessed', 'precomputed', 'is-meta', 'is-meta-cover-only'])
@pytest.mark.parametrize('metadata_changes', [
    dict(preCompactOrganizationsCoverStart=False),
    dict(preCompactOrganizationsCoverStart=1),
    dict(preCompactOrganizationsCoverStart='true'),
    dict(preCompactOrganizationsCoverStart=None),
    dict(preCompactOrganizationsCoverStart=True, unmeasured=True),
], ids=['false', 'integer', 'string', 'null', 'extra-field'])
def test_unmeasured_coverage_metadata_leaves_the_count_unknown(tmp_path, form, metadata_changes):
    native = history(tmp_path, 'claude')
    row = candidate_boundary(native, 'auto', form=form)
    row['compactMetadata'].update(metadata_changes)
    native.flush()

    reading = claude.compactions(native.path)
    assert reading.count is None and reading.reason == (
        'native compaction history refused at system compact_boundary row: unknown automatic compaction boundary '
        f"({'organisations cover start' if 'unmeasured' not in metadata_changes else 'metadata fields'})")


@pytest.mark.parametrize('version', [None, '2.1.317', '2.1.325'])
def test_legacy_automatic_boundaries_keep_the_existing_metadata_contract(tmp_path, version):
    native = history(tmp_path, 'claude')
    native.compact()
    if version is not None:
        native.rows[-1]['version'] = version
        native.flush()
    reading = claude.compactions(native.path)
    assert reading.reason is None and reading.count == 1


@pytest.mark.parametrize('form', ['precomputed-cover', 'is-meta-precomputed-cover'])
def test_the_precomputed_form_without_discovered_tools_needs_its_cover_start(tmp_path, form):
    native = history(tmp_path, 'claude')
    row = candidate_boundary(native, 'auto', form=form)
    del row['compactMetadata']['preCompactOrganizationsCoverStart']
    native.flush()
    reading = claude.compactions(native.path)
    assert reading.count is None and reading.reason is not None


# -- the covered form with precomputed and discovered tools at once (literal 2.1.331) ----------------------------------

COVERED_TOOLS = 'is-meta-precomputed-tools'
REFUSED = 'native compaction history refused at system compact_boundary row: unknown automatic compaction boundary ({})'


def summarised(native):
    """The boundary's summary row, at the anchor candidate_boundary names; later rows follow it."""
    native.add('user', isCompactSummary=True, message=dict(role='user', content='Synthetic summary'))
    native.rows[-1]['uuid'] = native.previous = 'synthetic-summary'
    native.flush()


def boundary_history(tmp_path, form=COVERED_TOOLS, version='2.1.331', tools=None):
    native = history(tmp_path, 'claude')
    row = candidate_boundary(native, 'auto', form=form)
    row['version'] = version
    if tools is not None:
        row['compactMetadata']['preCompactDiscoveredTools'] = tools
    summarised(native)
    return native, row


TOOLS = [['SyntheticTool'], ['SyntheticTool', 'SyntheticOtherTool']]


@pytest.mark.parametrize('tools', TOOLS, ids=['one-tool', 'two-tools'])
def test_the_covered_form_with_tools_counts_cold_and_its_warm_append_matches_a_cold_read(tmp_path, tools):
    native, _ = boundary_history(tmp_path, tools=tools)
    cold = claude.compactions(native.path)  # the first reading of the record, the boundary already in it
    assert cold.reason is None and cold.count == 1

    json_record._snapshots.clear()
    native = history(tmp_path / 'warm', 'claude')
    before = claude.compactions(native.path)
    assert before.reason is None and before.count == 0
    candidate_boundary(native, 'auto', form=COVERED_TOOLS)['compactMetadata']['preCompactDiscoveredTools'] = tools
    summarised(native)
    warm = claude.compactions(native.path)  # the append, read on the kept interpretation
    assert warm.reason is None and warm.count == 1
    assert warm.matches_prefix(before.extent, before.digest)
    native.begin('Synthetic later task')
    native.finish()
    later = claude.compactions(native.path)
    json_record._snapshots.clear()
    whole = claude.compactions(native.path)
    assert later.reason is None and later.count == 1
    assert comparable(later) == comparable(whole)


@pytest.mark.parametrize('row_changes,metadata_changes,check', [
    # The cover start: absent, or anything but true.
    ({}, dict(preCompactOrganizationsCoverStart=None), 'organisations cover start'),
    ({}, dict(preCompactOrganizationsCoverStart=False), 'organisations cover start'),
    ({}, dict(preCompactOrganizationsCoverStart=1), 'organisations cover start'),
    ({}, dict(preCompactOrganizationsCoverStart='true'), 'organisations cover start'),
    ({}, dict(preCompactOrganizationsCoverStart=...), 'metadata fields'),
    # precomputed: anything but true.
    ({}, dict(precomputed=False), 'metadata fields'),
    ({}, dict(precomputed=1), 'metadata fields'),
    ({}, dict(precomputed='true'), 'metadata fields'),
    ({}, dict(precomputed=None), 'metadata fields'),
    # isMeta: anything but false.
    (dict(isMeta=True), {}, 'row fields'),
    (dict(isMeta=0), {}, 'row fields'),
    (dict(isMeta=None), {}, 'row fields'),
    (dict(isMeta='false'), {}, 'row fields'),
    # The discovered tools: a nonempty list of strings only.
    ({}, dict(preCompactDiscoveredTools=[]), 'discovered tools'),
    ({}, dict(preCompactDiscoveredTools='SyntheticTool'), 'discovered tools'),
    ({}, dict(preCompactDiscoveredTools=['SyntheticTool', None]), 'discovered tools'),
    ({}, dict(preCompactDiscoveredTools=[1]), 'discovered tools'),
    ({}, dict(preCompactDiscoveredTools=None), 'discovered tools'),
    ({}, dict(preCompactDiscoveredTools={'SyntheticTool': True}), 'discovered tools'),
    # No artifact read versions beside precomputed and the tools, and no other field.
    ({}, dict(preCompactArtifactReadVersions=[{'synthetic': 1}]), 'metadata fields'),
    ({}, dict(unmeasured=True), 'metadata fields'),
    (dict(unmeasured=True), {}, 'row fields'),
    # Every existing value, identity, link and token check stays.
    (dict(content='Synthetic other'), {}, 'fixed row values'),
    (dict(parentUuid='synthetic-parent'), {}, 'fixed row values'),
    (dict(timestamp='synthetic'), {}, 'row time'),
    (dict(slug=''), {}, 'row identity fields'),
    ({}, dict(postTokens=True), 'token counts'),
    ({}, dict(preTokens=-1), 'token counts'),
    ({}, dict(cumulativeDroppedTokens=0), 'token counts'),
    ({}, dict(preCompactOrganizations=[]), 'organisations'),
    ({}, dict(preservedMessages=dict(anchorUuid='synthetic-summary', uuids=[])), 'preserved messages shape'),
    ({}, dict(preservedSegment=dict(headUuid='x', anchorUuid='synthetic-summary', tailUuid='y')),
     'preserved messages links'),
    ({}, dict(preservedSegment=dict(headUuid='x', anchorUuid='other', tailUuid='y')), 'preserved messages links'),
    # Other writers: a later release was never measured.
    (dict(version='2.1.332'), {}, 'program version'),
    (dict(version='2.1.333'), {}, 'program version'),
    (dict(version='2.1.351'), {}, 'program version'),
])
def test_near_misses_of_the_covered_form_with_tools_stay_refused_at_their_own_check(
        tmp_path, row_changes, metadata_changes, check):
    native = history(tmp_path, 'claude')
    row = candidate_boundary(native, 'auto', form=COVERED_TOOLS)
    row.update(row_changes)
    metadata = row['compactMetadata']
    for field, value in metadata_changes.items():
        if value is ...:
            del metadata[field]
        else:
            metadata[field] = value
    native.flush()

    reading = claude.compactions(native.path)
    assert reading.count is None and reading.reason == REFUSED.format(check)
    native.begin('Synthetic later task')
    native.finish()
    assert claude.compactions(native.path).count is None


@pytest.mark.parametrize('row_field,metadata_field,form', [
    ('isMeta', None, 'precomputed'),  # precomputed and the tools, with its cover start
    (None, 'precomputed', 'is-meta'),  # isMeta and the tools, with its cover start
    (None, 'preCompactDiscoveredTools', 'is-meta-precomputed-cover'),  # isMeta and precomputed with no tools
])
def test_removing_one_field_still_selects_the_admitted_form_it_leaves(tmp_path, row_field, metadata_field, form):
    native = history(tmp_path, 'claude')
    row = candidate_boundary(native, 'auto', form=COVERED_TOOLS)
    if row_field:
        del row[row_field]
    if metadata_field:
        del row['compactMetadata'][metadata_field]
    expected = candidate_boundary(history(tmp_path / 'expected', 'claude'), 'auto', form=form)
    expected['compactMetadata']['preCompactOrganizationsCoverStart'] = True
    assert row.keys() == expected.keys() and row['compactMetadata'].keys() == expected['compactMetadata'].keys()
    summarised(native)

    reading = claude.compactions(native.path)
    assert reading.reason is None and reading.count == 1


def test_the_legacy_contract_before_the_checked_release_is_unchanged(tmp_path):
    native = history(tmp_path, 'claude')
    row = candidate_boundary(native, 'auto', form=COVERED_TOOLS)
    row['version'] = '2.1.330'  # an automatic boundary before 2.1.331 counts as ever, with no form check
    summarised(native)
    reading = claude.compactions(native.path)
    assert reading.reason is None and reading.count == 1


MAPPED = '2.1.340'


def mapped(gates=frozenset({'reactive-compact'})):
    """A binding that reads a different literal writer as 2.1.331 for the reactive compaction."""
    return claude_eligibility.Binding(MAPPED, 'c' * 64, gates)


@pytest.mark.parametrize('form', ['witnessed', 'precomputed', 'is-meta', 'is-meta-cover-only',
                                  'precomputed-cover', 'is-meta-precomputed-cover', 'is-meta-artifacts'])
def test_a_writer_a_binding_maps_refuses_the_new_form_and_keeps_the_admitted_ones(tmp_path, form):
    native, row = boundary_history(tmp_path / 'new', version=MAPPED)
    assert claude.compactions(native.path).reason == REFUSED.format('program version')  # unbound: never measured
    assert claude.compactions(native.path, mapped()).reason == REFUSED.format('metadata fields')
    assert claude._auto_boundary_check(row, row['compactMetadata'], binding=mapped()) == 'metadata fields'

    old, _ = boundary_history(tmp_path / 'old', form, MAPPED)
    assert claude.compactions(old.path).reason == REFUSED.format('program version')
    reading = claude.compactions(old.path, mapped())
    assert reading.reason is None and reading.count == 1

    literal, _ = boundary_history(tmp_path / 'literal')  # the literal writer reads it under any binding
    for binding in (claude_eligibility.UNBOUND, mapped()):
        reading = claude.compactions(literal.path, binding)
        assert reading.reason is None and reading.count == 1


def test_the_qualification_and_the_unversioned_shape_do_not_take_the_new_form(tmp_path):
    native, row = boundary_history(tmp_path)
    metadata = row['compactMetadata']
    assert claude._auto_boundary_check(row, metadata) is None
    assert not claude.reactive_auto_boundary_shape(row, metadata)
    assert not claude.reactive_auto_boundary_shape(row, metadata, qualification=True)
    admitted = candidate_boundary(history(tmp_path / 'admitted', 'claude'), 'auto', form='is-meta-precomputed-cover')
    assert claude.reactive_auto_boundary_shape(admitted, admitted['compactMetadata'])
