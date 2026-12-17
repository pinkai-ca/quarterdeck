# Contributing to Quarterdeck

For whoever changes Quarterdeck itself, person or agent. An agent that arrives to set Quarterdeck up or to use it reads [AGENTS.md](AGENTS.md) instead. [The parts of Quarterdeck](docs/PARTS.md) defines the words used here.

## Read first

- [Design decisions](docs/DECISIONS.md)
- [The laws](docs/LAWS.md)
- [The design](docs/DESIGN.md), sections [2](docs/DESIGN.md#2-the-parts), [11](docs/design/orders-and-laws.md#11-the-laws-second-draft), [13](docs/MODULES.md#repository-layout) and [15](docs/design/working.md#15-working-on-the-framework-from-a-ship)

## Set up

Work in a worktree under `work/`, which the repository ignores, never in the main checkout.

```sh
git worktree add work/<branch> -b <branch>  # in the main checkout
```

Only to run `qd` from the worktree:

```sh
python3 -m venv --system-site-packages .venv
.venv/bin/pip install -e .
```

## Run the tests

`tests/testrun.py` runs the tests of a change. The tool tests the worktree's committed HEAD, in one of three selections:

```sh
python3 -I tests/testrun.py run                       # fast: unit, contract and standing files, 16 workers
python3 -I tests/testrun.py run --whole               # whole: every test, 8 workers
python3 -I tests/testrun.py run tests/unit/test_x.py  # named targets and standing files, 8 workers
python3 -I tests/testrun.py select --base main --tip HEAD --list files.txt --out work/preview
python3 -I tests/testrun.py retire <run-id>           # clear up after one run that crashed
python3 -I tests/testrun.py clean --change <branch>   # after the branch is merged, or --drop --reason TEXT
```

- Use [`select`](docs/design/working.md#running-tests) to review a proposed or completed run. Supply one whole test file or node per line in `files.txt`, relative to the repository root. Include the standing files actually selected. Include the whole source readers in `inspected.txt` for the chosen range and check `inspected-omitted.txt` separately. Read the complete sorted `omitted.txt` and the coverage warnings in `summary.json`. This comparison runs no tests and changes no selection.
- For a separate [execution comparison](docs/design/working.md#compare-executed-source-modules), `map preview` shows measured dependencies and gaps from a previously checked pair. Ordinary runs never load the observer. Neither comparison lane can sign a change.
- The tool downloads nothing: the ordinary `python3`, the first on the PATH, must already provide pytest and pytest-xdist, in its system site-packages or your user site, and pip and setuptools in its system site-packages. Without pytest the run is refused: `the ordinary python3 provides no pytest`.
- The checkout's path may be of any length. The suite keeps its sockets outside the project, in a folder that only your user can open: `/tmp/qd-<user id>-<hash of the project's path>`. The folder stays between runs, and a run removes it, empty, once its project is gone.
- The fast selection is the default for the person or agent who builds a change. A fast run signs nothing: the whole suite is the only run that signs a change. A project with neither folder runs every test instead, and says why.
- Fast and named runs include the [standing test files](tests/testrunner/standing.py) found in the target and tests that inspect changed source with `inspect.getsource`. A node in one of those files selects the entire file. Directory selections already cover the standing files inside them. Review the expanded selection and add any other tests that exercise the change.
- A change that touches the integration tests, or code that they exercise, also runs those test files by name, or the whole suite, before the change is handed up.
- Every run names its selection in its first line, in its report and in its result file.
- A machine has four slots of eight workers each, so no more than 32 test workers run at once: a fast run takes two slots, and a whole or named run takes one. `--wait <seconds>` waits that long for free slots; without `--wait`, the tool refuses at once when the slots are busy.
- The tool caps every test process at 8 GiB of address space. `--timeout`, 3600 seconds by default, bounds pytest alone, from pytest's start. The setup before pytest has a bound of its own, 600 seconds, and a run whose setup outlasts that bound ends with `time limit of setup`.
- A run's working files live in memory: the run's checkout, its virtual environment and pytest's temporary folders. They sit in a folder the project owns, under the first of `TMPDIR`, `/dev/shm` and `/tmp` that is in memory and has room, and the tool removes them when the run ends.
- The run's result stays on the drive, under `.testruns/results/<run-id>/`: `result.json`, `report.md` and one file of output for each failing test.
- The tool keeps the working files on the drive instead, under `.testruns/`, and prints `testrun: working files on disk: <reason>`, when none of those folders is in memory, writable and allowed to run programs, or when the one that is lacks room: 4 GiB for the run and 8 GiB to spare, and 4 GiB more for each run that still holds a reservation there, whether it is still running, crashed and not yet retired (`retire <run-id>`), or kept (`release <run-id>`). The tool refuses the run if it cannot set up the memory folder or cannot read a reservation. For an unreadable reservation, the refusal also says how to clear it.
- `retire` takes the exact id of one run, as in `.testruns/results/<run-id>/`. It refuses if the result directory is missing. It sends no signal to any process, and holds while that run's processes are alive. The run's result, report and failure output stay as they were.

A worktree older than the tool is run from the main checkout:

```sh
python3 -I tests/testrun.py run --target work/<branch>
```

A change from outside the crew is run jailed, by main's copy of the tool, never by the change's own:

```sh
python3 -I tests/testrun.py run --jail --target work/<branch>
```

The jail is bubblewrap with no network, a cleared environment and only the run's own files, `/usr` and a short list of `/etc` inside. The result and the report say that the run was jailed, and by which commit of the tool.

While you build, run pytest directly, under the same bounds:

```sh
env -u TMUX -u TMUX_PANE -u QD_TMUX_SOCKET OPENBLAS_NUM_THREADS=1 TMPDIR=/tmp timeout --kill-after=15s 1200s python3 -m pytest --basetemp=/tmp/<new-folder> -n 2
```

- `/tmp` must be in memory: `stat -f -c %T /tmp` prints `tmpfs`. Where `/tmp` is on a drive, name a folder that is in memory, for `TMPDIR` and for `--basetemp`.
- Without `--basetemp`, pytest keeps its working files in memory where a folder has 4 GiB free, and otherwise on the drive outside the checkout, under the first of `TMPDIR`, `/tmp` and `/var/tmp` that is on a drive. It prints `pytest: working files on disk: <reason>` and names the folder in its header (`pytest working files:`). Where no such folder is writable, it stops before any test runs: set `TMPDIR` to a writable folder on a drive outside the checkout.
- Give each run a new `--basetemp` folder, and remove that one folder by its exact path when the run has ended.
- The suite makes private tmux servers of its own and never touches yours. The three `-u` keep a shell that is inside tmux, or inside a ship, from pointing the suite at a live server.

## Rules

- A law (`standing-orders/laws.md`) is a guarantee the code enforces. Tag the line that enforces the law, and the test that tries to break the law, `# law: <id>`. `qd laws` lists both. A test fails on a law with no carrier or a tag naming no law.
- Nothing from a runtime enters this repository: no seat ids, records, credentials or usage. Fixtures are scrubbed before saving.
- Every `qd` verb prints a proof line: what was done and how it was confirmed. A refusal names the reason and what would lift the refusal.
- A reading says what it could not see, and a figure built on unmeasured turns carries a trailing `+`.
- A reading never writes: `qd status`, `qd watch` and `qd ledger` open the Ledger read-only, and the service alone writes it.
- A seat runs its program without a sandbox or approval prompts, unless the ship file says `sandbox = true`. A seat on an endpoint pool, trusted less, is sandboxed unless the ship says `sandbox = false`.
- The ship file names a seat's harness; the harness's program is found on the PATH, and `qd check` proves the installed version live. Nothing pins a program by path or by hash.
- Native provider facts belong in each adapter, and pool declarations use company identifiers. A native record's provider and model identifiers stay as source evidence.
- A commit message says what changed, in plain words, with no attribution trailer: several models work on this code by default, and the history records what changed, not who typed.

## Layout

- `src/quarterdeck/`: the framework, standard library only, Python 3.12 or later. One module per part, plus the pieces that grew beside them: [docs/MODULES.md](docs/MODULES.md).
- `standing-orders/`: the laws and the generic cards. A ship may replace any generic card.
- `ships/`: six tracked ships. Every other ship is its own repository.
- `tests/`: `unit` is pure logic, `integration` runs a private tmux server and the fake harness, and `contract` runs each adapter against recorded fixtures. Nothing in the suite spends tokens.

## How a change lands

See [The crew that builds Quarterdeck](docs/CREW.md#how-a-change-lands) for the crew’s review, signing and landing process. Outside contributors open a pull request on GitHub.
