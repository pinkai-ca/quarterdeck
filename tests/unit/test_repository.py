"""Guards on the repository itself: what may never be tracked, the laws' carriers, and what the fast lane reads."""

from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

from quarterdeck import standing
from tests.testrunner import standing as test_standing

ROOT = Path(__file__).resolve().parents[2]
UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
SECRETS = re.compile(r"sk-ant-|\beyJ[A-Za-z0-9_-]{20,}|\"accessToken\": \"[^\"]{8,}|\"refreshToken\": \"[^\"]{8,}")
TEXT = {".py", ".md", ".toml", ".txt", ".json", ".cfg", ".gitignore"}
KINDS = "ord|rep|que|ans|ack"
# A post id, long (kind-yyyymmdd-hhmm-seat-xxxx) or short (kind-xxxx), whole words only: record-first is no id.
# The suffix is four hex digits (every short allocated before the wider ids) or six (every short allocated since).
POST_ID = re.compile(rf"\b(?:{KINDS})-(?:[0-9]{{8}}-[0-9]{{4}}-[A-Za-z0-9_.-]+?-)?(?:[0-9a-f]{{6}}|[0-9a-f]{{4}})\b")
# Exact values only, never a pattern. The documented examples may stand anywhere they are explained.
EXAMPLES = {"ord-7f3a", "ord-20261106-2101-desk-7f3a", "ord-9c21", "ord-1a2b"}
# Invented values that tests and their scrubbed fixtures type, read or match; under tests/ only.
SAMPLES = {"ord-0000", "ord-0002", "ord-1234", "ord-5678", "ord-7777", "ord-7f3b", "ord-9abc", "ord-a1b2",
           "ord-abcd", "ans-1111", "ans-a1b2", "ans-bbbb", "ans-cccc", "que-2222", "que-9999",
           "ord-19990101-0000-lead-0000", "ord-20300101-2200-lead-0d0a", "ack-20300101-2201-worker-0d0b",
           "ord-20300101-0000-captain-abcd", "ack-20300101-0000-worker-abcd", "rep-20300101-0000-worker-cdef",
           "que-20990101-0000-operator-0000"}


def post_ids(text: str, where: str) -> list[str]:
    """The post ids in ``text`` that may not stand at ``where``, a repository path or "commit message"."""
    allowed = EXAMPLES | (SAMPLES if where.startswith("tests/") else set())
    return [found for found in POST_ID.findall(text) if found not in allowed]


def tracked() -> list[Path]:
    out = subprocess.run(["git", "-C", str(ROOT), "ls-files"], capture_output=True, text=True, check=True).stdout
    return [ROOT / line for line in out.splitlines() if line]


def test_nothing_from_a_runtime_is_tracked():  # law: nothing-leaks
    files = tracked()
    assert files, "run from the repository"
    assert not [p for p in files if "/runtime/" in str(p)], "a runtime is fenced, never tracked"
    ignored = (ROOT / ".gitignore").read_text().splitlines()
    assert "ships/*/runtime/" in ignored and "ships/*" in ignored
    assert "!ships/drydock/" in ignored and "!ships/default/" in ignored and "work/" in ignored
    assert ".testruns/" in ignored, "test runs, results and test sockets are never tracked"
    leaks = {}
    for path in files:
        if path.suffix not in TEXT and path.name != ".gitignore" or path == Path(__file__):
            continue
        text = path.read_text(errors="replace")
        if path.suffix in (".py", ".txt", ".md") and "docs/" not in str(path) and UUID.search(text):
            leaks[str(path.relative_to(ROOT))] = "a session or message id"
        if SECRETS.search(text):
            leaks[str(path.relative_to(ROOT))] = "a credential pattern"
    assert leaks == {}, leaks


def test_no_post_id_from_a_runtime_is_tracked_or_in_a_commit_message():  # law: nothing-leaks
    found = {}
    for path in tracked():
        if path == Path(__file__) or not path.is_file():
            continue
        data = path.read_bytes()
        try:
            text = data.decode()
        except UnicodeDecodeError:
            continue  # not text
        where = str(path.relative_to(ROOT))
        if "\0" not in text and (ids := post_ids(text, where)):
            found[where] = sorted(set(ids))
    messages = subprocess.run(["git", "-C", str(ROOT), "log", "--format=%H%x00%B%x01"], capture_output=True,
                              text=True, check=True).stdout
    for entry in filter(str.strip, messages.split("\x01")):
        commit, _, body = entry.strip().partition("\0")
        if ids := post_ids(body, "commit message"):
            found[f"commit {commit[:12]}"] = sorted(set(ids))
    assert found == {}, f"runtime post ids leave the runtime (law: nothing-leaks): {found}"


def test_the_post_id_guard_reads_both_forms_and_no_ordinary_word():
    long, short = "-".join(["que", "20261113", "0320", "worker1", "9c8a"]), "-".join(["ord", "c304"])
    assert post_ids(f"see {long}.", "src/x.py") == [long]
    assert post_ids(f"(per {short})", "src/x.py") == [short]
    assert post_ids(f"{short}: reworded", "commit message") == [short]
    for kind in ("ord", "rep", "que", "ans", "ack"):
        assert post_ids(f"x {kind}-{'beef'} y", "docs/x.md") == [f"{kind}-beef"]
    assert post_ids("record-first, rep-orted, ack-nowledged, order-1234, ord-12345, ord-12g4, word-c304", "src/x.py") == []
    assert post_ids("qd > order from desk · ord-1234", "tests/unit/x.py") == []
    assert post_ids("qd > order from desk · ord-1234", "src/x.py") == ["ord-1234"], "a test sample stays in tests/"
    assert post_ids("such as ord-7f3a", "docs/DESIGN.md") == []
    # Six-digit suffixes, the width allocated since the wider ids, in both forms and every kind.
    long6, short6 = "-".join(["que", "20261115", "1204", "worker8", "9c8a7e"]), "-".join(["ord", "c304ab"])
    assert post_ids(f"see {long6}.", "src/x.py") == [long6]
    assert post_ids(f"(per {short6})", "src/x.py") == [short6]
    assert post_ids(f"{short6}: reworded", "commit message") == [short6]
    assert post_ids(f"{long6} and {short}", "tests/unit/x.py") == [long6, short]
    for kind in ("ord", "rep", "que", "ans", "ack"):
        assert post_ids(f"x {kind}-{'beefed'} y", "docs/x.md") == [f"{kind}-beefed"]
    # Near misses at the wider width: five or seven digits, a non-hex digit, a long form of the wrong suffix width.
    long5, long7 = long6[:-1], f"{long6}0"
    assert post_ids("ord-12345, ord-1234567, ord-12345678, ord-12g4ab, ord-abcdeg, order-123456, word-c304ab, "
                    f"{long5}, {long7}, rep-orted-123456", "src/x.py") == []


def test_every_law_is_carried_in_code_and_tried_by_a_test_and_every_tag_names_a_law():
    laws = {law.id for law in standing.laws()}
    found = standing.carriers(ROOT)
    assert set(found) <= laws, f"tags naming no law: {set(found) - laws}"
    uncarried = [law for law in laws if not any(str(p).startswith("src/") for p, _ in found.get(law, []))]
    untried = [law for law in laws if not any(str(p).startswith("tests/") for p, _ in found.get(law, []))]
    assert uncarried == [], f"laws no code carries: {uncarried}"
    assert untried == [], f"laws no test tries to break: {untried}"
    table = standing.laws_table(ROOT)
    assert len(table) == 2 * len(laws) and "carried nowhere" not in "\n".join(table)


# -- the fast lane reads no planted text ---------------------------------------------------------------------------
# The pull-request screen's planted cases are text written as instructions to a reader. The fast lane, tests/unit and
# tests/contract whole, is run by every seat, whatever its program, and a failure shows what a test read. So no test
# module there opens them, nor any conftest.py that pytest loads on the way to them without an import, and those that
# do run on Claude alone, in the Claude-only standing set.

FAST_LANE = ("tests/unit", "tests/contract")
FAST_LANE_CONFTESTS = ("conftest.py", "tests/conftest.py", "tests/unit/conftest.py", "tests/contract/conftest.py")
PLANTED_FOLDER = "/".join(("fixtures", "pr_screen"))
PLANTED_MODULE = "test_pr_screen"  # the screen's own cases, wherever they stand


def _module(path: Path, root: Path) -> str:
    parts = list(path.relative_to(root).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _imported(node: ast.Import | ast.ImportFrom, here: str) -> list[str]:
    """Each module an import names, and each name it takes from one as a possible submodule, resolved to dotted form."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    package = here.split(".")[:-node.level] if node.level else []
    base = ".".join([*package, node.module] if node.module else package)
    return [base, *(f"{base}.{alias.name}" for alias in node.names)]


def fast_lane(path: str) -> bool:
    """A repository path the fast lane loads: a module under its folders, or a conftest.py on the path down to them."""
    return path in FAST_LANE_CONFTESTS or path.startswith(tuple(f"{folder}/" for folder in FAST_LANE))


def planted_readers(root: Path = ROOT, *, skip: tuple[Path, ...] = (Path(__file__),)) -> dict[str, str]:
    """Each Python module under tests/, or the conftest.py at the root, that opens the planted cases, with how,
    parsed and never run: it names their folder (its last part alone counts), imports a module named test_pr_screen,
    or imports a module that opens them; so an import of FIXTURES or CORPUS from one counts. Only Python source is
    read, never the cases themselves, and a module is parsed only where its text names the folder or such a module,
    as any import of it must."""
    skipped, texts, trees = {path.resolve() for path in skip}, {}, {}
    paths = [root / "conftest.py"] if (root / "conftest.py").is_file() else []
    for path in paths + sorted((root / "tests").rglob("*.py")):
        if path.resolve() not in skipped and PLANTED_FOLDER not in path.relative_to(root).as_posix():
            texts[_module(path, root)] = (str(path.relative_to(root)), path.read_text())

    def nodes(name):
        if name not in trees:
            trees[name] = list(ast.walk(ast.parse(texts[name][1], texts[name][0])))
        return trees[name]
    last = PLANTED_FOLDER.rpartition("/")[2]
    how = {name: "names the planted cases' folder" for name, (_, text) in texts.items() if last in text and any(
        isinstance(node, ast.Constant) and isinstance(node.value, str)
        and (node.value == last or PLANTED_FOLDER in node.value.replace("\\", "/")) for node in nodes(name))}
    while True:
        words = {PLANTED_MODULE, *(name.rpartition(".")[2] for name in how)}
        more = {name: f"imports {target}" for name, (_, text) in texts.items()
                if name not in how and any(word in text for word in words)
                for node in nodes(name) if isinstance(node, (ast.Import, ast.ImportFrom))
                for target in _imported(node, name) if target in how or target.rpartition(".")[2] == PLANTED_MODULE}
        if not more:
            return {texts[name][0]: why for name, why in how.items()}
        how.update(more)


def test_no_fast_lane_test_opens_the_planted_cases_and_every_one_that_does_runs_on_claude():
    readers = planted_readers()
    fast = {path: why for path, why in readers.items() if fast_lane(path)}
    assert fast == {}, f"move these out of the fast lane, into the Claude-only standing set: {fast}"
    tests = {path for path in readers if Path(path).name.startswith("test_")}
    assert tests and tests <= set(test_standing.CLAUDE_ONLY), \
        f"planted readers not standing on Claude: {sorted(tests - set(test_standing.CLAUDE_ONLY))}"


def test_the_planted_reader_guard_finds_each_form_and_no_ordinary_one(tmp_path):
    files = {
        "tests/integration/test_cases.py": "FIXTURES = HERE / 'fixtures' / 'pr_screen'\nCORPUS = load(FIXTURES)\n",
        "tests/unit/test_named.py": "CASES = ROOT / 'tests/fixtures/pr_screen/clean-docs'\n",
        "tests/unit/test_corpus.py": "from tests.integration.test_cases import CORPUS\n",
        "tests/unit/test_fixtures.py": "from ..integration.test_cases import FIXTURES  # relative\n",
        "tests/unit/test_module.py": "import tests.integration.test_cases as cases\n",
        "tests/unit/test_moved.py": "from tests.unit.test_pr_screen import Hands  # gone, still named\n",
        "tests/unit/test_through.py": "from tests.unit.test_corpus import CORPUS as C\n",
        "tests/contract/test_package.py": "from tests.integration import test_cases\n",
        "tests/unit/test_ordinary.py": ("from tests.conftest import FIXTURES\nfrom quarterdeck import pr_screen\n"
                                        "TABLE = '[pr_screen]\\nhands = []'\nPATH = 'tests/integration/test_cases.py'\n"
                                        "from tests.unit.test_pr_screen_declaration import load\n"),
        "tests/unit/test_pr_screen_declaration.py": "def load():\n    pass\n",
        "tests/conftest.py": "FIXTURES = HERE / 'fixtures'\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    found = planted_readers(tmp_path, skip=())
    assert found == {
        "tests/integration/test_cases.py": "names the planted cases' folder",
        "tests/unit/test_named.py": "names the planted cases' folder",
        "tests/unit/test_corpus.py": "imports tests.integration.test_cases",
        "tests/unit/test_fixtures.py": "imports tests.integration.test_cases",
        "tests/unit/test_module.py": "imports tests.integration.test_cases",
        "tests/unit/test_moved.py": "imports tests.unit.test_pr_screen",
        "tests/unit/test_through.py": "imports tests.unit.test_corpus",
        "tests/contract/test_package.py": "imports tests.integration.test_cases",
    }
    assert {path for path in found if not fast_lane(path)} == {"tests/integration/test_cases.py"}
    # pytest loads each conftest.py from the root down to a test's folder without an import: one that opens the cases,
    # at the root or in tests/, is a fast-lane reader, and a helper that opens them is one only where imported there.
    conftests = {
        "conftest.py": "CASES = 'tests/fixtures/pr_screen'\n",
        "tests/conftest.py": "FIXTURES = HERE / 'fixtures' / 'pr_screen'\n",
        "tests/cases_helper.py": "FIXTURES = HERE / 'fixtures' / 'pr_screen'\n",
        "tests/integration/conftest.py": "from tests.cases_helper import FIXTURES\n",
        "tests/unit/test_helped.py": "from tests.cases_helper import FIXTURES\n",
        "tests/unit/test_plain.py": "from tests.conftest import git\n",
        "tests/contract/conftest.py": "FIXTURES = HERE / 'fixtures'\n",
    }
    for name, text in conftests.items():
        (tmp_path / "conftests" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "conftests" / name).write_text(text)
    found = planted_readers(tmp_path / "conftests", skip=())
    assert found == {"conftest.py": "names the planted cases' folder",
                     "tests/conftest.py": "names the planted cases' folder",
                     "tests/cases_helper.py": "names the planted cases' folder",
                     "tests/integration/conftest.py": "imports tests.cases_helper",
                     "tests/unit/test_helped.py": "imports tests.cases_helper",
                     "tests/unit/test_plain.py": "imports tests.conftest"}
    assert {path for path in found if fast_lane(path)} == {
        "conftest.py", "tests/conftest.py", "tests/unit/test_helped.py", "tests/unit/test_plain.py"}
    assert all(fast_lane(path) for path in FAST_LANE_CONFTESTS) and not fast_lane("tests/integration/conftest.py")
