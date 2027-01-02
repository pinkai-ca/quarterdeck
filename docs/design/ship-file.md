# Quarterdeck design: The ship file

A page of [the design](../DESIGN.md).

## 4. The ship file

`ship.toml` is the ship's only configuration. It declares sessions, seats, workspaces and ways of paying for each program. Loading it validates the declaration without running a program or reading an account. Nothing undeclared runs.

### Program executables

Claude Code, Codex, Grok Build and OpenCode 1 support optional program pins. Copy the release's executable into `runtime/programs/` beside `ship.toml`. The directory must belong to the ship's user and have mode `0700`. The copy must be an owned regular file with mode `0500`. Compute its SHA-256 with `sha256sum` and use all 64 hexadecimal digits in the declaration.

```toml
[programs.claude]
path = "runtime/programs/claude-release"
sha256 = "<64 hexadecimal digits>"
```

Quarterdeck verifies the copy before each launch and refuses a missing or changed pin. With the table omitted, Claude Code uses the executable on PATH. `qd doctor` reports the declared copy and `qd check claude` runs it in temporary seats. To adopt a new release, stage another copy under a different filename, update the path and digest together in `ship.toml`, then run `qd check claude`. When a seat is ready, `qd restart <seat>` starts the selected copy with its saved conversation.

A path with another directory level names a bundle. The first directory below `runtime/programs/` is the bundle root. Its tree consists of owned directories in mode `0700` and regular files in mode `0500` for executables or `0400` for data. Use `quarterdeck.program_bundle.bundle_digest(bundle_root, relative_entry_path)` for the declaration digest. It binds the entry path and all directory and file names, modes and contents. Stage a bundle under a new root for each release. Executables resolve their companions from their staged layout. Bare command lookup uses the entry point's directory before the host PATH, with the ship's own `qd` still first for a seat.

```toml
[programs.opencode]
path = "runtime/programs/opencode-1.19.6/bin/opencode"
sha256 = "<64 hexadecimal digits from bundle_digest>"
```

Launch, resume, version probes and native checks use the verified entry point. The OpenCode updater is disabled for launch and version probes. A disposable or tended ship stages the complete verified tree and uses its own copy. A jailed launch mounts its verified bundle or single executable read-only at the declared location.

Codex is pinned as its package bundle, with `bin/codex` as the entry and its companions beside it in the same verified tree. The bundle root is named `codex-<version>-<target>-<digest>`, and the version a release look compares with comes from that name. To pin the standalone release already in use, copy it with `quarterdeck.harness.codex_release.stage_installed(runtime, source)`. The source is a directory such as `~/.codex/packages/standalone/releases/0.166.0-x86_64-unknown-linux-musl`, holding exactly `bin/codex` and `bin/codex-code-mode-host`. The copy reads the source and never writes it, runs nothing, and returns the path and digest for the declaration. Once `[programs.codex]` is declared, every managed launch and version probe of Codex uses that copy, never the standalone `current` link. A version probe runs it with an empty environment. A missing or changed bundle holds the launch.

```toml
[programs.codex]
path = "runtime/programs/codex-0.166.0-x86_64-unknown-linux-musl-<digest>/bin/codex"
sha256 = "<the same 64 hexadecimal digits>"
```

### Publisher release staging

A ship can opt in to staging releases from Claude Code's native `latest` channel,
the OpenCode 1 publisher and openai/codex's signed releases.

```toml
[ship]
release_sources = ["claude"]
```

The list accepts `claude`, `opencode` and `codex` once each. An omitted or empty list leaves
discovery off. Claude uses the versioned active pin, for example
`runtime/programs/claude-2.1.317`, to decide which releases are newer. The
service of an untended ship can look once per UTC date, at or after 16:00 UTC.
It records the date before making a request. Restoring an older saved state
can allow one extra release look that day. Disabled sources start no new work.

The ship reads `runtime/program-releases/claude/state.json` for this source.
After a successful staging or deduplication, `pending` identifies one candidate
by `version`, `platform`, `path`, `sha256`, `size`, `manifest_sha256`,
`origin` and `signing_fingerprint`. The path is relative to the ship and has
the form `runtime/programs/claude-<version>-<platform>-<sha256>/claude`.
Qualification takes the exact path and digest together from a state whose
`result` is `staged`, `duplicate` or `unchanged`. A held state may still
carry the last verified candidate. A later staging can update the pending
pointer while earlier release directories retain their bytes. Persistent
attempt results and origins are in this private runtime folder. Repeated
failures and verification holds appear in status. A publisher `latest` below
the active pin appears as one informational rollback notice in status while
that is the latest known version. Equality produces no notice.

OpenCode records the publisher release and platform, archive manifest digest,
bundle digest, and verified entry path in its own private discovery state.
The manifest digest binds the release tag and the asset's name, URL, publisher
digest and size. Discovery reuses the same fully verified bundle across days.
A failed look still leaves the previous candidate available after full
verification. Interrupted discovery cleans only its recorded staging tree.
The OpenCode 1 adapter qualifies a declared candidate on a keyless loopback
route using the private disposable preparation path. It records the day,
runs adapter preflight, then reserves each case before execution. It issues eligibility only after all required results
match the exact candidate, reader contract, and route and the copy is cleaned
up. An interrupted case remains reserved for review. A startup record can be
read up to 4 MiB. Each case can supply at most 256 KiB of evidence, of which
the receipt keeps the length and digest.

**Dormant OpenCode source comparison.** The separate `opencode_digest`
adapter has no registry entry, transport, scheduler, live verifier or default
writer. Its checks use generated data. Nothing in a ship file enables it.

One daily look reads the npm `opencode-ai` latest version and its exact
metadata, the exact `opencode-linux-x64` package and the exact
`anomalyco/opencode` GitHub release tag. Only stable 1.x on Linux x86-64
is in scope. The wrapper is metadata only. Its optional dependency must
match both versions. The native package declares Linux and x64, no bin or
scripts, the GitHub Actions publisher and only the thdxr maintainer. Its
two files together must be between one quarter and four times the installed
executable size. The adapter checks registry integrity with SHA-512, the
registry shasum and one to four signatures. Every signature must verify
against the pinned registry key and exact package, version and integrity.
Registry signatures prove integrity only. The release asset needs its
host SHA-256 and size, plus verified attestation when offered. Once the
installed or a verified release has that proof, later versions must keep it.

The daily look records a first sight even if it rejects the wrapper. Only
a correctly named latest document without a deprecation field can advance
the highest version seen. A nonempty deprecation string on that package
alerts security and the desk when the version matches the verified default
or a previously established platform identity. A sighting alone leaves
withdrawal unproved. The existing watch limits when rollback is possible.

The proposed archive layouts are provisional. The adapter compares the
GitHub `opencode` entry with npm `package/bin/opencode` byte for byte.
It keeps only a synced, rehashed, read-only executable bundle under
`programs`. A different file at the same destination is never replaced.
The prior bundle stays available. A discrepancy holds the handoff and
alerts security and the desk.

The generated handoff rereads exact proofs before testing each of two
distinct keyless loopback routes and again before publication. Each route
needs its own complete rehearsal and fixed case receipts, positive queue,
limit and refusal observations, and cleanup. The current code, contract,
route, prior and candidate must still agree. The hour starts at the original
look, with a two-hour outer bound for extended testing. The first look
and verified identity survive a change of date. The durable reservation
before transfer prevents a second attempt after a cut or failed proof.
A later discovery still checks the recorded identity. Generated results
cannot qualify a live release or authorize a move.

**Staged OpenCode route evidence.** With explicit `StagedRoutes` ports,
the same dormant daily worker takes a separate path after comparing the
archives. It ends at evidence collection. Both the generic fixed qualifier
and the disposable launcher still refuse a discovered candidate combined
with a named pool. A manual qualification cannot supply staged evidence.

The worker binds the original first sight and authorized UTC look, stable
publisher metadata, verified proofs, executable and bundle, prior pin and
generation, installed instance, commit, tree, package hash and current
contracts. It checks two declared keyless loopback pools with different
listener ports and a single declared OpenCode model on each. It verifies
the exact sources and local scope around each measurement and retained
reading. The normal hour applies, including
after a restart or a change of date. Verification is due by minute 10,
both rehearsals with cleanup and reports by 30, both fixed results by 50,
independent checking by 58 and the final exact comparison by 60.

Each tag reread compares the tag name, release ID, HTML URL and every
asset's name, size and digest, including repeated entries. Asset order,
download counts and update times can change. The selected download URL,
release status and attestation checks still apply. The npm wrapper hash
and native package metadata must match, with one exception. The registry
may add verified signatures within the four-signature limit. Every
original signature must remain with its original multiplicity or more,
including when a deferred look resumes. A count alone cannot establish this.

Under `runtime/program-releases/opencode/staged-<bundle>`, the worker
saves the binding, then each claim before work and its outcome after
independent confirmation. Each claim needs all ordinary cases, separate
positive queue, limit and refusal observations, and confirmed cleanup.
The daily journal retains the exact file hashes after checking all four
claims. Readback requires the completed daily record, those files and the
independent evidence. Interrupted or conflicting work stays spent, even
under a new contract. Neither path publishes a default or authorizes a move.

Only generated fixtures provide these ports. A real installation verifier,
bounded native measurements, independent positive evidence and teardown
verification, report delivery and the native move-and-return witness still
need live proof. The ordinary tests for an empty queue and absence of a
limit or refusal cannot prove those positive observations.

**Temporary source outages before a pair is established.** An unspent
candidate may use the next scheduled UTC day only when the previous daily
outcome records a confirmed outage. The source ledger must agree on the
exact endpoint, origin, version, look and cause. Qualifying causes are
connection failures, timeouts or TLS transport failures while opening a
request, HTTP 408, HTTP 429 and HTTP 5xx. A certificate verification failure,
404, redirect, incomplete or malformed data, failed verification or missing
evidence keeps the candidate held. This applies even when the other source
had a confirmed outage. Once both platform identities are established,
a wrapper outage cannot authorize another attempt.

The final daily write records the deferral and the verified partial source
identities together. An interrupted look grants nothing. The next daily
reservation consumes the opportunity before any requests. That look
rechecks both sources against the saved identities, the strongest proof,
the current default and outstanding publication and restoration duties.
A changed identity raises an alarm. A newer release supersedes the old
opportunity permanently. Another deferral requires fresh evidence under
the same conditions. The watch never starts discovery.

The candidate retains its first-seen time. The adapter's `missed_targets()`
reading lists every deferred look with its original one-hour target and
cause, even after success. Only the new scheduled look supplies the budget
for an eligible attempt. A later pass gives no credit to an earlier day.

A publication receipt binds the exact prior, new pin, generation, key and
original UTC publication time. Lost replies use read-only receipt lookup.
The caller supplies the durable journal and hourly entries during the next
24 hours. Recovery records missed slots and reads only the watched version.
A changed native integrity or shasum, asset SHA-256 or size, or release id
is a mutation. New deprecation, a draft or prerelease transition, or loss
of the asset from a complete release proves withdrawal. A 404 requires a
second 404 from the same native npm or GitHub tag endpoint at least 60 seconds
later in the same hour measured from publication. The watch saves the
endpoint and first observation and returns. A later entry can confirm it
without sleeping in the service. Transfers, checks and alarms run outside
the shared journal lock. A 410 alone, incomplete replies and rate limits
leave the result uncertain. Failures back off by origin.

A proved change or withdrawal requests restoration only while the exact
published generation remains current. A regression in the daily latest
version alerts both recipients and requests restoration only inside the
watch. A later generation keeps its selection. Each recipient acknowledges
a separate stable key. Unresolved restoration and alert obligations survive
the end of the watch.

Codex runs one batch per due UTC day, under the same daily claim and first-day
deferral: discovery and qualification together, in the service's background,
never on its pass. It needs a declared `[programs.codex]` pin, whose version is
the one a release must exceed, and a declared verifier:

```toml
[release_verifier]
cosign = "runtime/programs/cosign-v3.1.4"
cosign_sha256 = "<SHA-256 of that cosign executable>"
trusted_root = "runtime/programs/sigstore-trusted-root.json"
trusted_root_sha256 = "<SHA-256 of that Sigstore trusted_root.json>"
```

Both files lie directly in `runtime/programs`: cosign as an owned executable in
mode `0500`, the trust root as an owned file in mode `0400`. Without them the
batch holds before any request. Whoever provisions cosign verifies its own
release first: sigstore/cosign signs it keyless as
`keyless@projectsigstore.iam.gserviceaccount.com`, with issuer
`https://accounts.google.com`. That is cosign's documented release identity,
not a GitHub workflow identity, and a verification that requires a workflow
identity fails. Refreshing the trust root, as when Sigstore rotates a key and
the batch holds with `verifier`, is a reviewed change: the new root is fetched
and verified by the ship's security seat as the first one was, and only then
declared. The batch records its day in `runtime/program-releases/codex/state.json` before any request. A
batch that stops holds with `release attempt interrupted`, and a restart does
not claim that day again. The batch takes the release that GitHub lists as
openai/codex's latest stable `rust-v<version>`. A release at or below the pin
is reported, never installed. The batch downloads the package archive
`codex-package-<target>.tar.zst` and its `.sigstore` bundle, verifies both
([Codex release provenance](harnesses.md#codex-release-provenance)), and
unpacks the archive into a new private tree. It publishes the tree once as
`runtime/programs/codex-<version>-<target>-<digest>`, with every folder
read-only (`0500`), as the Claude bundles beside it are. The saved `candidate`
keeps the archive's SHA-256, the signing identity and log entry, the verifier
and trust root digests and the installed tree's bundle digest apart. On a later
day, the same listed archive and bundle reuse the verified tree after a full
verification.

The same batch then qualifies that exact candidate once in a disposable ship,
on the [Codex case contract](harnesses.md#codex-release-qualification). The
disposable alone declares the candidate as its `[programs.codex]` pin, and the
origin's file is not changed. An attempt is recorded by artifact digest and
contract, at most one a day. A case it stopped in stays reserved for review.
A passed receipt proves the exact candidate for an explicitly chosen throwaway
launch. The declared pin stays in use until a reviewed declaration changes it.
Before choosing a new default, run
`qd release-default-check codex BUNDLE_SHA256` on the proposed installed
bundle. Require exit zero for that exact digest with the intended seats and
models declared. This [read-only check](harnesses.md#codex-release-qualification)
neither starts a program nor changes the declaration.

The operator entry uses a reviewed, one-use authorization. The code names each
initial authorization by its exact official tag, target and published archive SHA-256.
The sole initial entry is `rust-v0.180.0` on `x86_64-unknown-linux-musl` with archive
`dcc97abc0a36f577c9705f9906e3fdfb041561389dacf1e1ed18e3f09f0128a1`.
Both the entry and the disposable setup contribute to the fixed contract. The operator
uses that contract through the ordinary one-use claim. The entry for `rust-v0.177.1` on `x86_64-unknown-linux-musl`
was spent on 12 December 2026, and its row was then removed, so a lost runtime
record can never allow a second take. Only initial entries permit downloads.
From an operator shell, `qd release-qualify-authorized codex TAG ARCHIVE_SHA256`
takes the same lock as the daily batch and reads that tag's release by name,
never the latest listing. It downloads, verifies, unpacks and publishes through the same
path and keeps the same receipt in
`runtime/program-releases/codex/authorized/<tag>-<target>.json`. The fixed
qualification then runs once on the current day. The authorization is spent
in that record, synchronized, when the attempt is due and before its claim is
written, so before the native attempt. A stop after that leaves it spent, and a
second use is refused. A failure before it, or no attempt due, leaves it
unspent. The daily claim, its state and its schedule are not touched. The
qualification receipt is the same one, keyed by the artifact and the contract,
and the declared pin stays in use.

A Claude Code release check has one attempt per staged digest, at most one
reviewed retry and at most one reviewed third attempt. From an operator shell, `qd release-qualify-claude-retry DIGEST
--review MESSAGE` takes it, and the service never does. It runs only from the
ship's own installed copy, recorded as good with no copy operation pending, and
only when the command's own process is that copy. The mend is looked up in the
ship's own framework checkout. MESSAGE is the full id of the captain's own
message in the post store, from a captain seat of this ship. It must be from the
last 24 hours and never dated ahead, both when the command starts and again at
its claim. Its whole body is exactly one line, with at most one final newline,
of this form:

    claude release retry approved: digest DIGEST attempt 2 started STARTED result RESULT mend COMMIT contract N

Here STARTED and RESULT are the SHA-256 of the first attempt's `started.json` and
`result.json`, COMMIT is the mend the running code must contain, and N is the
current contract. Only a first attempt that held at its zero-input baseline
launch (`launch failed`, nothing reserved) is retried, on the same pending
release and baseline pin it claimed. Both are verified again before the claim.
One other first attempt is retried, the same way: one that held at the
candidate's same-version restart launch (`launch failed`, then
`launch check: arguments`, with no admission) after reserving every stage from
the baseline's start to that restart in order. Each of those nine reservations
must match the one this code writes for the claimed candidate and baseline, byte
for byte: one baseline input, five candidate inputs and one child. Each of the
six inputs must have its receipt bound to its own reservation and saying
`submitted`, and nothing else may be numbered in the folder. For that shape
everything is decided again under the attempt lock before the claim: the first
attempt's files, the pending release, the baseline pin, the review and the
running mend. That retry has a reviewed third attempt only in the one shape below. Either retry counts its
own fresh ceiling against its own reservations and never the first attempt's.
The retry's claim, scratch, evidence, result and holds are its own, in the
digest's `retry-2/` folder. The first attempt's folder is never written. The
claim is consumed under the attempt lock, held to its terminal result, before
any launch. A cut or overlapping retry therefore never gives a third attempt:
a cut one settles as `qualification interrupted`. Status names both attempts.
The command exits 0 only for the retry's own evidence. It exits 1 for a held
retry, or a claimed one whose result is not known; 2 for a refusal, which says
whether the retry was already claimed; and 3 when it did not start, with nothing
claimed.

The reviewed third attempt is taken the same way, by naming it:
`qd release-qualify-claude-retry DIGEST --review MESSAGE --attempt 3`. Without
`--attempt 3` the command takes the retry exactly as before, and once the retry
is spent it says so. The third attempt is offered only after the retry held at
exactly its three reservations: the baseline's start, its one input and the
candidate's resume, so one baseline input and no candidate input, each compared
by its exact bytes. The retry must also have been attempt 2 of the first
attempt's own candidate and baseline. The review is again the captain's own
message from the last 24 hours, and its whole body is exactly this one line:

    claude release retry approved: digest DIGEST attempt 3 started STARTED result RESULT mend COMMIT contract N

Here STARTED and RESULT are the SHA-256 of the retry's own `started.json` and
`result.json` in `retry-2/`, and COMMIT is the new mend the running code must
contain. Under the attempt lock, before its claim, the command checks again the
first attempt, the retry's files, the review's age, the pending release's receipt
(the digest of its signed manifest with it) and the baseline pin, and that the
running code is still the reviewed commit and contains the mend. Its claim,
scratch, evidence, result and holds are its own, in the digest's `retry-3/`
folder, and are consumed before any launch, with the same budget as the earlier
attempts and the lock held to the terminal result. Neither earlier attempt's
folder is written. Status names all three attempts. A fourth attempt is never
offered, and the service never takes the third.

One other third attempt is offered, the same way and with `--attempt 3`: after a
first attempt held at its same-version restart launch, as above, and its
reviewed retry held at evidence (`held`, stage `evidence`, no admission),
neither admitted. The retry must have reached every stage in order, each of its
ten reservations matching the one this code writes for the claimed candidate and
baseline byte for byte and each of its six inputs' receipts bound to its own
reservation and saying `submitted`, with nothing else numbered. It must be
attempt 2 of the first attempt's own candidate, baseline and ship, link the first
attempt's exact `started.json` and `result.json`, and carry a valid usage. Both
of its claims must be their own canonical bytes, with no field twice, and its
`started.json` must be the first attempt's own entry with the retry's links. The
first attempt's `started.json` must be, byte for byte, the entry this ship would
write now for the pending release and baseline, its name included. Only
the ship's declared first officer, proved running in its own seat, takes it:
an operator shell and every other seat are refused, whether the command or a
direct call enters it. The review's whole body is exactly this one line:

    claude release third attempt approved after restart: digest DIGEST first FSTARTED FRESULT second STARTED RESULT files INVENTORY mend COMMIT contract N

FSTARTED and FRESULT are the SHA-256 of the first attempt's files, STARTED and
RESULT the retry's, COMMIT the reviewed change, containing every fix the attempt
needs (the private home among them), that the running installed code must
contain, and INVENTORY the digest of the retry's whole folder. That folder must
hold only regular files, each within its bound (8 MiB) and all of them within
32 MiB, read in parts; a link, a folder or any other entry refuses. INVENTORY is the SHA-256 of the canonical JSON of the sorted list
of `[name, SHA-256 of its raw bytes]`, one pair per file. By hand, from inside
`retry-2/`:

    python3 -c 'import hashlib,json,os; p=sorted([n,hashlib.sha256(open(n,"rb").read()).hexdigest()] for n in os.listdir(".")); print(hashlib.sha256((json.dumps(p,sort_keys=True,separators=(",",":"))+"\n").encode("ascii")).hexdigest())'

Under the attempt lock, before its claim, everything is decided again:
- both attempts' exact files and the inventory;
- the pending release's whole receipt and the baseline pin;
- the review, read again as a fresh approval of exactly these;
- that the running code still contains the mend;
- that the first attempt's entry is still this ship's.

Once the artifacts are verified again and the sweep is read, the review's age
and the first attempt's entry are checked once more, at the claim itself.

The claim keeps contract N's own shape, naming the two earlier attempts by their
`started.json` and `result.json` alone. Its spend, its budget (eight paid turns,
the child's included), its folder and its settlement are those of every third
attempt. A publication of its evidence reads the same chain. It requires the
same approval line, with the inventory recomputed and the mend the claim
recorded.

Every attempt, the service's own and each reviewed one, runs on one Claude
subscription chosen from the origin's ledger. It reads every compatible
subscription (one with a sign-in folder, never a key) in declaration order, in
one read of the book, before the claim and again under the attempt lock just
before it. A subscription is spent by the walls and refusals a running seat's
move at a limit reads, under its model scope. It is unknown when its book holds
no current, complete reading of an allowance that applies to it, when a refusal
or a spent or unread model group cannot be placed for it, or when its stored
timing is invalid. A model group read fresh with room walls no model and leaves
nothing unknown. Any unknown subscription refuses the attempt, even where
another has room (`a Claude subscription's allowance is unknown`). All spent
refuses it too (`every Claude subscription is spent`). Neither claims anything,
and the service's next pass tries again. Otherwise the first with room is taken.
It is recorded after the claim, before any launch, as the attempt's
`subscription.json`: the pool and, for each subscription in order, `room`,
`spent` or `unknown`. The private seat runs on that one choice, handed to it in
memory, and refuses to start when the record is missing or differs. A changed
file never switches its subscription.

One more reviewed retry, for one release only (the digest is named in code), is
taken only by the declared first officer: a first attempt whose baseline held at
a spent subscription. Its folder holds exactly the claim, the result (`held` at
`baseline input`, first detail `baseline evidence unproved`, no admission,
nothing answered), the baseline's start and input tickets and the input's
`submitted` receipt (each the exact bytes this code writes, so no candidate
stage), the socket, the shapes reading, the private home and at most the hold
notices. The review's whole body is exactly this one line:

    claude release retry approved after a spent subscription: digest DIGEST attempt 2 started STARTED result RESULT files INVENTORY pool POOL mend COMMIT contract N

INVENTORY is the first attempt's folder by the recipe above, the retry's own
folder left out. POOL is the subscription its declaration chose, the first
compatible one. The code proves the wall itself from the ledger's retained
weekly readings of POOL: one ungrouped weekly window read spent at or before the
claim's file time and again at or after the result's, at most an hour apart,
every reading of it between them spent, all with one reset after both. Those
readings are kept for one day. The proof is recorded in the retry's claim
(`retry.wall`), so a reviewed publication reads it there after they expire.
Under the attempt lock everything is decided again: the files, their
inventory and identities, the release, the pin, the review, the mend, the entry,
the wall and the subscription. It has no third attempt.

Four more reviewed retries, each for one release only (each digest is named in
code), are taken only by the declared first officer: a first attempt that ran
its whole plan and held at evidence (`held`, stage `evidence`, no admission).
Every stage from the baseline's start to the private cleanup was reserved in
order, each by its exact ticket, and every input's receipt says `submitted`.
Its folder holds exactly the claim, the result with a valid usage, the plan's
numbered files, the socket, the shapes reading, the private home (every stage
`private`) and the subscription, and at most the hold notices; no witness root.
Each release reads its own held lines alone. 2.1.351's are distinct cases in
contract order with `bash-restart` as missing observation and exactly one
`remote-cleanup` contradictory remote hold with its branch words. 2.1.352's
are exactly the missing-observation lines of `root-turn`, `queue-settlement`,
`busy-watch`, `bash-timed`, `background-stop`, `child`, `own-watch` and
`bash-restart`, in that order, and nothing else; 2.1.353's are exactly the same
eight lines, read by an entry of its own. 2.1.358's are exactly the seven lines of
`root-turn`, `queue-settlement`, `busy-watch`, `bash-timed`, `child`, `own-watch`
and `bash-restart`, in that order, with no `background-stop` or search line and
nothing else. No entry takes another's lines. The first attempt's files cannot prove that its program ended,
so the code checks it independently: no witness root, the recorded socket absent from
disk and from the kernel's list, and no process of the attempt's own
(`evidence_preflight` runs the same check without claiming anything). The
review's whole body is exactly one line, for 2.1.351:

    claude release retry approved after evidence, no remains of the first attempt found: digest DIGEST attempt 2 started STARTED result RESULT files INVENTORY mend COMMIT contract N

and for 2.1.352 and for 2.1.353, each in the same words with its own digest,
which also name the baseline the first attempt ran and its eight cases:

    claude release retry approved after evidence, missing observation of root-turn queue-settlement busy-watch bash-timed background-stop child own-watch bash-restart, no remains of the first attempt found: digest DIGEST baseline BASELINE attempt 2 started STARTED result RESULT files INVENTORY mend COMMIT contract N

and for 2.1.358, in the same words with its own digest and its seven cases:

    claude release retry approved after evidence, missing observation of root-turn queue-settlement busy-watch bash-timed child own-watch bash-restart, no remains of the first attempt found: digest DIGEST baseline BASELINE attempt 2 started STARTED result RESULT files INVENTORY mend COMMIT contract N

Under the attempt lock everything is decided again, the no-remains check
included, and once more at the claim. None has a third attempt but the one
measured shape that follows.

One third attempt follows such a retry, the same way and with `--attempt 3`,
when the retry held at one measured later stop: the candidate's same-version
restart, by the grouped unread stop, before its last input. The first attempt
must be one of the evidence holds above, read exactly as its retry reads it.
The retry must be attempt 2 of the first attempt's own entry, linked to its
exact `started.json` and `result.json`, with no wall, and both of its files must
be their own canonical bytes. It reserved every stage from the baseline's start
to that restart in order, each by its exact ticket (`00.json` to `08.json`). The
receipts of its five earlier inputs say `submitted` and the restart's says
`not submitted`, each by its exact bytes; an uncertain or absent receipt
refuses. Its result is `held` at `candidate same-version restart`, with no
admission and a valid usage. Its first line is `bash-restart: grouped restart
unread proof incomplete`, followed only by case lines, distinct and in contract
order, with `bash-restart`'s missing observation among them. Its folder holds
exactly the claim, the result, those numbered files, the socket, the shapes
reading, the private home (every stage `private`) and the subscription, and at
most the hold notices: no witness root and no folder. Any other later stop
has no third attempt. The code checks independently that nothing of either
earlier attempt is left, each by its own socket, folder and window
(`evidence_third_preflight` runs the same checks and prints the values the line
binds, without claiming anything). Only the declared first officer takes it.
The review is never the retry's own message, and its whole body is exactly this
one line:

    claude release third attempt approved after evidence and a restart hold, no remains of either attempt found: digest DIGEST first FSTARTED FRESULT files FINVENTORY second STARTED RESULT files INVENTORY stage candidate same-version restart mend COMMIT contract N

FSTARTED and FRESULT are the SHA-256 of the first attempt's files, and
FINVENTORY its folder's inventory by the recipe above, with `retry-2/` and
`retry-3/` left out as folders. STARTED, RESULT and INVENTORY are the retry's,
the inventory of its whole folder. COMMIT is the new mend: the running
installed code must contain it, and it must descend strictly from the commit the
retry's claim records as running. Under the attempt lock everything is decided
again: both attempts' files, inventories and identities, the no-remains check
of each, the pending release, the baseline pin, the review and the mend, and the
first attempt's entry. At the claim itself the review's age, the entry and both
no-remains checks are checked once more. The claim, budget, folder and
settlement are those of every third attempt. A publication of its evidence
reads the same chain, with the third attempt's folder in place. It requires the
same approval line, with both inventories recomputed and the mend the claim
recorded.

One fourth attempt follows, the same way and with `--attempt 4`, for one
measured history alone: Claude Code 2.1.358 (its public release's digest)
beside its 2.1.331 baseline, whose first attempt held at evidence, whose
reviewed retry held at the same-version restart by the grouped unread stop as
above, and whose reviewed third attempt, of exactly that chain, held at that
same stop in that same shape: the same folder contents, tickets `00.json` to
`08.json`, the five earlier inputs `submitted` and the restart's `not
submitted`, and a claim linking the first attempt's and the retry's files. That
stop was the reader's: it read a finished Agent notice as queued, which the
landed reader correction settles on both measured orders. The running code must
contain each of its commits. The invocation record must show the retry and the
third attempt each asked exactly once, on the review its own claim records, and
each closed by one outcome line of its own, held. Nothing of any of the three
attempts may be left, each checked independently (`evidence_fourth_preflight`
runs the same checks and prints the values the line binds, without claiming
anything). Only the declared first officer takes it. The review is never an
earlier attempt's own, and its whole body is exactly this one line:

    claude release fourth attempt approved after evidence and two restart holds, on the grouped unread proof the landed reader corrects, no remains of any attempt found: digest DIGEST first FSTARTED FRESULT files FINVENTORY second SSTARTED SRESULT files SINVENTORY third TSTARTED TRESULT files TINVENTORY stage candidate same-version restart correction C1 C2 C3 mend COMMIT contract N

FINVENTORY leaves `retry-2/`, `retry-3/` and `retry-4/` out as folders;
SINVENTORY and TINVENTORY are the retry's and the third attempt's whole
folders. C1 to C3 are the correction's commits, in that order. COMMIT must
descend strictly from the commit the third attempt's claim records as running.
Under the attempt lock everything is decided again, and at the claim the review's
age, the entry, the invocation record and all three no-remains checks once
more. Its claim, in `retry-4`, links all three attempts' files, and it is spent
once made: an interruption leaves it spent, and no fifth attempt is offered. The
budget, the contract, its exclusions and required observations, the usage and
the publication decision are unchanged. Every other digest, baseline or history
has no fourth attempt. A publication of its evidence reads the same history,
with the fourth attempt's folder in place, the same approval line and the mend
the claim recorded.

Each invocation of either attempt is recorded in
`runtime/program-releases/claude/retry-callers.jsonl`, with its caller, its
process (id and start), digest, attempt and review, before it acts; if that line
cannot be written, nothing is taken. After the act its outcome line is written.
When that fails, the command still gives its own answer, exit code or exception,
with one warning, and once its process has ended the status line shows one alert,
with no content. Only that invocation's own outcome line, or a settlement of it,
clears the alert; another invocation of the same attempt clears nothing. From an
operator shell or a systems seat of this ship, in its own session,
`qd release-settle-claude-retry DIGEST --attempt N --review MESSAGE --pid PID
--start START --found FOUND` records the settlement. Use `--no-start` in place
of `--start` for a line written before starts were kept. FOUND is `unclaimed`,
`held` or `evidence`. Under the attempt lock, the command reads the earlier
attempts whole and then the attempt's own folder. That folder must be empty or
absent, or hold this invocation's own claim (its candidate, attempt and review)
with a whole terminal result, readable tickets and, for evidence, its admission.
FOUND must be what that shows. Exactly one ended invocation must match the whole
identity. Anything else stays open. One `settled` line is appended and nothing
is rewritten. A settled invocation is still not a recorded success for the
reviewed publication.

### Reviewed Codex checks after a scheduled hold

After review and installation, the First Officer can run
`qd release-qualify-authorized codex TAG ARCHIVE_SHA256 --retry-proof FULL_MESSAGE_ID`
from the officer's own session for the scheduled `rust-v0.178.0` hold on
`x86_64-unknown-linux-musl`. The command requires the running installed copy.
It refuses an operator shell and an initial download. Each review covers one attempt. While
this entry is installed, daily discovery continues and skips automatic
qualification of this exact artifact even across a change of contract.
Newer releases follow the ordinary daily process.

The captain posts a local order or answer directly to that officer. The
entire body is one line in this format, with a final newline allowed.
Replace each uppercase value with its exact value. All digests are lowercase
SHA-256 and COMMIT is the full installed commit.

```
Approve Codex attempt 2 TAG TARGET archive=ARCHIVE bundle=BUNDLE daily=DAILY prior=PRIOR fixed=FIXED failure=FAILURE reason=delivery-unconfirmed installed=COMMIT contract=CONTRACT
```

TAG, TARGET, ARCHIVE and BUNDLE name the exact reviewed entry.
Under `runtime/program-releases/codex/`, DAILY hashes the original daily
`state.json`. PRIOR is the original fixed campaign's measurement contract.
FIXED and FAILURE hash that campaign's `state.json` and `first-failure.json`
respectively. Hash each file's exact bytes. Keep these values private.
CONTRACT is the new installed `harness.codex_cases.contract()`.

The daily record and original campaign must agree on the original day and
artifact. The first check must have stopped in `launch` with one delivery
failure, no completed cases and completed teardown. The next daily claim
replaces the daily record before discovery, so this opportunity ends then
even if discovery fails or finds the same artifact.

The review must be at most 24 hours old and never future dated. The command
checks the officer, review, installation, artifact and original evidence
again before writing and synchronizing `authorized-retries/<tag>-<target>.json`
under the release lock. This records the caller, review and binding.
A stop after this spend consumes the opportunity, even before the new
claim. The new fixed campaign uses the new contract and its own claim
date. The command leaves the daily record and first campaign intact.

#### One third check after the measured quiet hold

For this exact package only, the same officer can use the same command
with a new direct captain order or answer after the second spend. It must
name the installed change that reads the measured quiet form. Use this
entire line, with the same optional final newline and 24-hour window.

```
Approve Codex attempt 3 TAG TARGET archive=ARCHIVE bundle=BUNDLE daily=DAILY first=PRIOR fixed=FIXED failure=FAILURE reason=delivery-unconfirmed spent=SPENT review=REVIEW proof=PROOF second=SECOND held=HELD diagnostic=DIAGNOSTIC quiet=tools-unknown/skipped-version mend=MEND installed=COMMIT contract=CONTRACT
```

The first campaign and daily hashes are the same ones approved for the
second check. SPENT hashes the exact consumed second authorization file.
REVIEW is its original full message id and PROOF is the SHA-256 of that
message in the post's canonical JSON encoding, including the final newline.
SECOND is the second measurement contract. HELD and DIAGNOSTIC hash its
fixed state and first failure files. MEND is the full commit of the reader
change after the second installation. The new installed COMMIT must contain
MEND. All three measurement contracts must differ.

The second claim must show successful launch, startup record and screen
observations, then a hold at quiet with teardown complete. All six probes
passed, the turn ended and the queue was empty. The record left tools
unknown and the version gate skipped the screen. The command verifies
both campaigns and the original review again before spending. A changed
daily claim, a newer declared or saved package, another claim or pass for
this bundle, or missing evidence blocks the check. This does no new lookup
at the publisher.

The third authorization is spent in
`authorized-retries/<tag>-<target>-attempt-3.json` before the new fixed
claim. Its campaign stores `reviewed-attempt-3.json` under the new contract.
Both earlier campaigns stay intact. An interruption after spend, a failed
check or a successful check all leave this opportunity spent. There is no
fourth check or automatic retry.

### Earlier Codex retries after an operator authorization

For a reviewed successor to an operator-authorized attempt, use
`qd release-qualify-authorized codex TAG ARCHIVE_SHA256 --retry-proof REVIEW`
from an operator shell. It reads the staged, verified bundle saved by the
first authorization. The reviewed window ends at 2026-12-12 15:00 UTC.
The command checks it again immediately before spending the new authorization
under the daily batch's release lock.

Place the reviewed binding in `retry-reviews/REVIEW.json` under the ship's
`runtime/program-releases/codex/`. The file must be an owned regular file
with mode 0600 and its directory must have mode 0700. Give it these fields.

- `format` is 1, `attempt` is the preceding spent ordinal plus one, and
  `tag`, `target`, `archive_sha256` and
  `bundle_digest` identify the exact first authorization and bundle.
- `prior_authorization_sha256` is the SHA-256 of the preceding spent
  record's exact bytes. Attempt 1 is
  `authorized/<tag>-<target>.json`, attempt 2 is
  `authorized-retries/<tag>-<target>.json`, and attempt N from 3 onward is
  `authorized-retries/<tag>-<target>-attempt-N.json`. Read back the spent
  state, held outcome and exact candidate.
- `prior_contract` is the preceding campaign's contract, and
  `prior_state_sha256` is the SHA-256 of its exact state bytes. Its directory
  name starts with
  `fixed-qualification-` followed by the SHA-256 of the UTF-8 string
  `<bundle_digest>:<prior_contract>`. Attempts 1 and 2 keep `state.json`
  in their original directories. Later attempts use
  `reviewed-attempt-N.json` in their own contract's directory. Read back a
  held result and completed teardown. Attempt 1 also needs one failure,
  the held `launch` reservation and an empty case map.
- `contract` is the value of `harness.codex_cases.contract()` from the
  installed framework that will run the retry. From ordinal 3 onward the
  new attempt has its own state even when the predecessor ran on the
  same contract and UTC day.

The retry rechecks the chain, the bundle and the window before it writes
and synchronizes the next spend. A stop after the spend leaves that
ordinal spent. A successor requires a proved held outcome and completed
teardown. A complete pass ends the chain across contracts, even if the
process stopped before recording that outcome in its authorization.
Read back the spend and its fixed state to confirm the outcome. The
ordinary receipt reader requires the exact artifact and current contract
and accepts a complete passing state from its reviewed attempts.

A staged Claude Code release can be qualified in a disposable ship through the
[Claude Code case contract](harnesses.md#claude-code-release-qualification).
The optional `[release_qualification]` table enables the disposable native
witness. Omit it to keep qualification idle. Set `sweep_timer` to the old
systemd user timer and `captain` and `desk` to two distinct declared
recipients. A good publisher receipt must already be staged. Existing
declarations leave this pass off.

Optional `[release_qualification.witnesses]` entries map a contract case
to the SHA-256 of a reviewed native witness receipt. Place the canonical
receipt in `runtime/program-releases/claude/witnesses/<sha256>.json`, in a
directory with mode 0700 and as an owned regular file with mode 0400. The
receipt binds the contract revision, artifact digest and version, case,
form and private evidence digest. Changing the declaration cannot grant a
second real attempt for a claimed artifact.

Claude qualification publishes evidence. The separate publication step
checks eligibility and the staged bytes, then places a verified copy at
`runtime/programs/claude-VERSION`. A nested path would select a bundle
digest. An existing file must already match. A tended ship, a separate
Claude candidate declaration or an uncommitted declaration holds the edit.

When automatic compaction is the only remaining block, run
`qd claude-compaction-trial seat NAME` to select one Claude crew worker.
The command verifies and stages the flat pin and commits the worker name,
executable and admission digests, attempt and a fresh generation in
`[claude_worker_compaction_trial]`. Only that worker takes the candidate
on its next launch. Selection expires when the default changes. A later
staged release needs its own selection.

The compaction count stays unknown until a measured automatic boundary
appears in that launch's own record after any resume prefix. Status lists
the remaining limitations. Publication checks the proof again under its
locks and keeps the measured range in the claim. The original admission
stays unchanged. A later launch must independently prove the published
executable and its own record before the reader can use the extra gate.

Use `qd claude-compaction-trial return` to restore the default for the
worker's next launch. After publication the worker already uses the new
default, so the command verifies that choice and leaves the publication
commit available for rollback.

Publication commits only `ship.toml`, setting `path`, `sha256` and
`admission_sha256` together. It reloads the file, checks the executable,
admission and effective pin on each Claude route, and tells the desk.
Each seat takes the change at its next rotation, fresh start or relaunch.
Rollback takes the full publication commit, reverts the isolated edit
while it is still current, reloads and verifies the previous declaration
and tells the desk. A failed step holds visibly. Neither operation moves
a running seat.

Staging and eligibility leave active selection to the ship declaration. A tended ship adopts its tender's tested pin at
`qd sync --tended` (`tended_pins`): only a pin with the tender's own full check mark for its exact SHA-256, with a
carried record of that check beside it, the declaration written last. `tended_pins.admitted` is where admission and
rollout read the evidence for a ship's active pin. The optional `admission_sha256` in
`[programs.claude]` selects normalized evidence for that pin's executable
SHA-256. The executable must have exactly one complete admission across
its first attempt and two possible reviewed retries. Missing, invalid or
ambiguous evidence supplies no forms and has its own cache identity.
Evidence lives apart from staged executables. The pin declaration continues to accept a direct child of `runtime/programs`.
Qualification uses only the temporary seat. The publisher job performs
discovery only.

### Move and return on a verified release pair

Codex supports a manual move of one crew seat on an OpenAI subscription
with a named model and effort. Keep the installed 0.166.0 bundle in
`[programs.codex]` and declare the verified 0.177.1 bundle separately in
`[programs.codex.candidate]`. Once the pair proof is retained, use
`qd release-move SEAT candidate PROOF` and
`qd release-move SEAT stable PROOF` from the operator shell. The candidate
selection survives relaunches of that seat until it returns. Other seats
use stable. The return frees the candidate for another explicitly named
seat.

A seat's pane reaches its program through launch stages on one process:
the shell tmux runs the launch script with, the start gate, which waits
for its 'go', the `env` the gate execs, and a key launcher where a key
pays. Each stage is an exec, so a start can return while the pane still
runs a stage. Which files those are is the launch's own fact. Before its
'go', the start records them, as device and inode only, bound to that
launch. It waits briefly for the pane process to be its known shell or
gate; before that it is still its server's fork, or the session's own
shell, and neither is ever taken. The gate is the exact interpreter word
the launch script names; the shell and `env` are resolved as their lookups
resolve them, by that process's PATH and working directory read then. A script's stage is
its direct interpreter. A route that cannot be read whole is not
recorded, and any earlier route is removed first. For the destination
launch that the move has just started itself, and only for its one proof,
the service waits up to 30 seconds for the program's exec. Each look reads
the process's executable once, by device and inode, against the pin and
that recorded route. A reading of the pin needs no record. Any other
executable is refused at once with its path: so is an ended process, a
changed launch, a stage past the bound, or, without a record, anything
before the program. The pin is then proved by `samefile`, and the process
start, the launch on file and the pane are checked again. Every other
check of a running seat reads once and never waits.

The Codex pair uses the completed fixed `codex-release` qualification for
the exact publisher-verified candidate. Its installed baseline release
entry names the stable bundle digest as both `manifest_digest` and
`bundle_digest`, with campaign `installed-baseline`, matching platform,
publisher, subscription route and current fixed contract. The native
witness qualifies the baseline and proves both directions independently of
the candidate's ordinary qualification.

Use a single disposable conversation on the same provider route and
named model and effort as the intended seat. Start it on stable and
finish an ordinary turn. At each leg, observe the quiescent source and
the resumed destination before new input. Check the actual executable
and process against the launch and verify the process has the named
rollout open for writing. Preserve the session ID, rollout path, device,
inode and SHA-256 of its complete bytes across the leg. After each
resume, complete one distinct bounded order with one recorded delivery,
one acceptance, a closing report and matching attribution. Re-read
the previous byte prefix and verify the turn extended the same rollout.
The candidate turn's final observation is the source for the return.

The Codex proof uses the shared `pairs/PROOF.json` and
`witnesses/ID/` layout under `runtime/program-releases/codex/`. Each leg
contains `evidence.before` and `evidence.after`. Each observation has
`launch` (pane, PID as `pid`, process start as `start`, timestamp as
`at`, version, artifact binding, resume ID or null), `target` (session
`id` and absolute `record` path), `history` (SHA-256 `digest`, one-element
byte count `span`, device and inode as `file`) and `selection` (model
and effort). The independently observed `process` includes `pid`, `start`,
the executable's `artifact` binding and the writable descriptor's device
and inode as `writer`. Each side's `continued-turn` case contains `before`,
`after`, the re-read `prefix` history, and the same order ID as `order`,
`delivered`, `closed` and `attributed`, with `acceptances` equal to one.
Use the current Codex `witness_contract()` in the shared receipt scope.
The move itself repeats the quiet and strict-resume checks and compares
the actual owned rollout and selectors at each transition. It holds if
the current seat cannot prove them.

#### OpenCode release waves

Declare the candidate as a separate artifact with its own path and digest.

```toml
[programs.opencode.candidate]
path = "runtime/programs/opencode-1.19.6/bin/opencode"
sha256 = "<the candidate bundle digest>"
```

Independent starts keep each seat's last proved selection. Unmoved seats use
the stable declaration during the wave. Both artifacts stay available while
the wave or any seat refers to them. The stable declaration's ordinary tended
pin sync leaves a declared pair to its own wave.

The OpenCode qualification contract binds the fixed case source, reader and
attribution stamps, exact case list, and input limits. It permits one bounded
ordinary local task per disposable attempt. The queue, limit and refusal
observations here describe that task. Admission also requires positive queue,
limit and refusal evidence on each artifact for the supported local route.
Fixed qualification selects either declared artifact by its SHA-256
digest and uses its retained publisher receipt. Discovery keeps earlier
receipts when it stages a newer artifact. The adapter can look up an older
exact publisher version on the same daily schedule and retain its receipt
without changing the latest candidate. The fixed campaign records its
attempts by artifact digest, so changing the campaign name cannot repeat
an attempt. Qualification runs supplied by a test callback use a
separate receipt location and cannot authorize a move.

The service reads an owned, bounded completion receipt and the referenced
native evidence for both directions and the applicable positive cases. Each
piece binds the same witness, exact pair, release and verifier contracts,
and provider route. Matching digests allow the adapter to inspect the
evidence. The adapter must prove the recorded observations before the
service can accept `qd release-move SEAT candidate PROOF --canary`. OpenCode
admission stays held pending its measured native verifier. The canary moves forward, returns to `stable`, then
moves forward again. The latter two requests each name the previous leg's
delivered, closed and attributed order with `--after`. After the third launch,
repeat the candidate command with `--canary --after ORDER` to confirm the final
turn without moving the seat. Other seats wait for all three proved turns. A human seat also needs the existing twenty-minute
quiet proof and a fresh check of its empty composer and owned conversation.

The service records intent before retirement and checks the same release,
pool, process, record and quiet observations again immediately before
stopping. The destination's bundle, version and resume are checked before
retirement and after launch. A return requires native evidence for its exact
destination and the seat's own history. A preparation keeps the original
launch eligible for delivery while its identity remains proved. Recovery
clears a preparation after confirming the original launch still runs.
An interrupted move can continue after a proved retirement if no start was
attempted, or settle an already observed exact resume. Ambiguous evidence
holds the wave for review and an unproved launch does not accept delivery.
The status line names the held seat and the boundary that needs a human.
After review, the operator can record a reason with
`qd release-unfreeze PROGRAM PROOF REASON`. The saved move stays held for
settlement and recovery preserves the review. Use
`qd release-settle SEAT PROOF MOVE SIDE REASON` with the exact request shown
in detailed status and the previously proved source side. Existing lifecycle
holds apply. An exact source launch can stay up. If the seat is proved down,
the command uses the ordinary resume path on that side. Changed native history
requires a new review with `qd release-settle SEAT PROOF MOVE SIDE REASON --fresh`.
The seat must be proved down. The ordinary fresh start carries open messages
on the proved release and retains the old record. Recovery can confirm a
reviewed launch. Each additional attempt requires a distinct review. If a
settlement replaces a canary launch, the next leg requires a proved turn on
the recorded replacement launch. An ordinary relaunch can supply that
replacement when it proves the same artifact, owned conversation and retained
history. The order must have been delivered and answered on the replacement
launch. When continuation is lost, use
`qd release-restart-canary SEAT PROOF REASON` to start the measurement sequence
again on the proved current side. The review keeps the previous evidence.
On the candidate side the next request needs a new order before the return.
On the stable side the sequence starts with the move to the candidate.

A wave snapshots the seats proved up on the program when it starts. It is
ready to close once its canary is proved and live seats that resume have moved
to the candidate. Seats that start or return before closure count too.
Hands and seats with a retained screening record start fresh. They take
the candidate at their next eligible fresh start after the canary only when
their pool is covered by the pair's fixed qualification and native witness.
An uncovered route stays on the former release and prevents closure.
After closure, the saved approval stands for the exact promoted artifact and
declared pool route. It can come from the closure record or from the explicit
route qualification. Later changes to the framework's qualification and
witness contracts apply to new admissions. A missing or changed route
approval holds the fresh start and status names the seat, pool and remedy.
The normal launch verifies the complete promoted artifact before starting it.

Use `qd release-qualify-route SEAT POOL PROOF` for a new exact route with or
without the former artifact declared. The fixed disposable check proves the
promoted artifact on that route and stages that artifact alone. The first
request that takes the claim starts the one recorded attempt for the artifact
digest, current contract and
pool route. Repeat a busy request after the claim finishes to read its result.
A failed or unresolved attempt remains spent on the same scope. A running
seat keeps its ordinary delivery and shutdown paths.
Readiness accepts a proved candidate launch or an idle old launch whose
next start will use the candidate. An old hand finishes its current order
and receives the next order in a fresh candidate context. Detailed status
names each seat still blocking readiness and the proof it needs. A reviewed departure, recorded with
`qd release-depart PROGRAM SEAT PROOF REASON` while the participant is down
or off the program, stays in the record when it returns.
Status asks for a declaration edit when the wave is ready. Set the proved candidate as
stable and put the former stable in the candidate entry, retaining both exact
paths and digests in one edit. The service observes the promotion and records
closure. An independent start while the wave is open uses the seat's saved
selection or the wave's original stable side. If either artifact leaves the
declaration before closure, the open wave and its seats stay held until both
exact artifacts are declared again.
The operator can also record a supersession with
`qd release-supersede PROGRAM PROOF REASON` once its outstanding move is
settled and all saved selections agree with the wave's common release. The
wave stays open for returns while selections differ. A closed wave is evidence
only. Starts use the loaded declaration. A seat with a conversation on the
other managed artifact cannot resume it across the change without a proved
move, including a seat that stayed down through promotion. While both exact
artifacts are still declared after promotion, `qd release-catch-up SEAT PROOF`
can continue that conversation on the promoted release once. For a down seat
the service verifies its retained launch, owned conversation and final history
before starting it directly on the promoted artifact. A repeat reads back the
completed catch-up. If a catch-up start failed, review the exact request with
`qd release-settle SEAT PROOF MOVE stable REASON`. The service proves
retirement at any unresolved stage. Plain settlement also requires proof
from the start journal, the retained join and record storage that the
candidate neither joined nor wrote to the original conversation. A separate
catch-up request can then continue the unchanged work. If that proof is
unavailable, add `--fresh` to retain the original record and explicitly
start a fresh conversation on the promoted release once retirement is
proved. Recovery observes a completed start and leaves any new attempt to
an explicit request.
Wait for the recorded closure before editing the declaration again for a
rollback or a new candidate. A new
wave starts from the declared stable release and archives the preceding wave
and its proof references. The same pair may start again after a supersession.
When the preceding wave completed that pair, its recorded closure identifies
why the pair cannot start again.

### Public order titles and grade reasons

```toml
[ship]
public_title_withheld_terms = ["Coordinator", "Mara Vale"]
```

This optional list accepts printable words or phrases on a single line. Write
an entry of several words as one string. An omitted or empty list adds no terms
to the existing screens.

An order's subject is not shown in the public status if it contains one of these entries as a whole word or phrase, whatever the case and the spacing. The seat's line then says only that the seat is working or waiting, and the order keeps its subject inside the ship.
A grade's public reason is also withheld if it contains one of these entries as a whole word or phrase.

### Example ship

The example declares a captain, an engineer and Maeve as desk:

```toml
[ship]
name = "enterprise"
operator = "Admiral"                 # what this ship calls its human
workspace = "~/dev/quarterdeck"      # the default working directory of every seat
tick = 1.0                           # the service's wait after each pass, in seconds: the default
carry_bytes = 100000                 # policy bound for first message and each index page, UTF-8 bytes
# stalled_turn = 900                 # seconds a person's seat's open turn may go without a step, watch off, before it is named
# push_reminder = "reviewer"         # optional: the seat ordered to read the hosted runs after pushes of main

[pools.claude-primary]
provider = "anthropic"
config_dir = "~/.claude"

[pools.claude-secondary]
provider = "anthropic"
config_dir = "~/.config/claude-second"

[pools.codex]
provider = "openai"
home = "~/.codex"

[pools.google]
provider = "google"
config_dir = "~/.config/agy"

[pools.anthropic-api]
provider = "anthropic"
api_key = "keys:anthropic"            # a name in ~/.config/quarterdeck/keys.toml, never the key
budget = "200 USD/month"             # optional: a wall when spent

[pools.local]
provider = "local"
endpoint = "http://127.0.0.1:8000/v1"  # a model served on this machine: no credential, no quota; a seat on it is jailed
# output = 8192                     # optional response-token allowance, separate from the context window
# start_gate = "runtime/model-wait.json"
# start_gate_card = 0

[sessions.bridge]
title = "Ship's Bridge"

[sessions.office]
title = "Admiral's Office"
human = true                         # Into a session the human owns it types only when a message waits there, no watch is armed and the box is empty.

[sessions.crew]
title = "Crew"

[seats.captain]
session = "bridge"
role = "captain"
persona = "Captain"
harness = "claude"
pool = "claude-secondary"
model = "claude-opus-5-5"
effort = "max"

[seats.engineer]
session = "bridge"
role = "engineering"
persona = "Engineer"
harness = "codex"
pool = "codex"
model = "gpt-6-astra"
effort = "xhigh"

[seats.desk]
session = "office"
role = "desk"
persona = "Maeve"
harness = "claude"
pool = ["claude-secondary", "claude-primary"]   # starts on the first; at a wall tries later choices, then earlier ones
model = "claude-opus-5-5"
effort = "max"
cwd = "~/dev"                        # a seat may override the workspace
remote_control = true

[seats.worker-1]
session = "crew"
role = "worker"
harness = "codex"
pool = "codex"
model = "gpt-6-astra"
effort = "high"
up = false                           # declared, brought up on demand
fresh = "after-order"                # a clean context for every order

[seats.worker-1.settings]            # the program's own keys, passed verbatim at launch
model_auto_compact_token_limit = 200000

[seats.worker-2]
session = "crew"
role = "worker"
harness = "opencode"
pool = "local"
model = "qwen3.8-27b"
up = false
sandbox = true                       # what a seat on an endpoint pool gets anyway; written to say so, or false to lift it
```

### Seats, sessions and pools

`qd up` starts the service and every seat marked up, resuming seats with records. `qd up <seat>` also starts a declared seat marked down. A seat uses the ship workspace unless it declares `cwd`; its persona is display, defaulting to its seat name. [Seats](seats.md) describes launch, controls and subscription moves.

A harness is the terminal program; a provider is the company or declared endpoint operator; a pool is one payment/access choice. A model's brand does not identify its endpoint operator. Seats name harnesses and ordered pools. Pools point to credentials rather than containing them: a subscription's directory, a key's name in the key file, or an OpenAI-compatible endpoint with an optional key. Endpoint pools have no subscription quota wall. Their seats are jailed unless `sandbox = false`; any seat can request `sandbox = true`. [Harnesses](harnesses.md) owns compatibility and jail behavior.

Every API key lives in one file, `~/.config/quarterdeck/keys.toml`, under the home of the account that runs qd, whatever `$HOME` or `XDG_CONFIG_HOME` a process holds. It is outside every repository and should be private to that account (folder 0700, file 0600); `qd doctor` says so if other accounts can read it. It has one line per key, `<name> = "<key>"`, where a name is up to 40 lowercase letters, digits and hyphens, such as `anthropic`, `openai`, `xai`, `google` or `openrouter`. Adding or changing a key is editing that file, and takes effect at the seat's next launch. qd never creates or writes it. A file that is not valid TOML is refused in one line that names the file and shows nothing of its content.

A pool paid by a key, a key pool or an endpoint with `api_key`, names its key as `api_key = "keys:<name>"`. Nothing else is accepted there: the ship file refuses to load another form, in a line that names the pool and never what was written. A seat on such a pool works as a seat on a subscription does: it launches, restarts, starts fresh, moves at a limit, is accounted in the ledger and is jailed exactly as it would be on a subscription. A key's limit is its declared `budget`, or the provider refusing its work where that form has been measured. A key that is missing or refused keeps that one seat down, says why, and makes its pool no destination for a move. A seat lists a key after its subscriptions to fall back to it: `pool = ["claude", "anthropic-api"]`. At a limit every subscription it lists is tried before any key, wherever the key stands in the list, and it moves to the key only when every one of them is proved spent for its model; until then it waits at its wall and the status line says why. A launch that chooses its own pool takes such a key under the same rule, reading the saved subscription too; a key listed before every subscription is the seat's first choice, and a person's choice for the next launch still wins. Once idle it moves back to the first earlier subscription with room, keeping its conversation, so a key pays only while the subscriptions are spent. `qd setup` offers this as a choice (`key_fallback.<program>`, a key's name or `none`). `budget` is a recurring limit such as `200 USD/month`, or a one-off prepaid credit, `50 USD from 2026-11-21 until 2026-12-15`: spend counts from the first date, and the pool is walled once the amount is spent or the last date has passed. Pools that name one key share its spend, and `qd status` and `qd ledger pools` show what each key has spent and what is left. Where a program states no cost on a key, as Claude Code does, or states zero, as OpenCode and pi do, a turn is priced at the pool's own `price` if it declares one, else, for Claude Code on an Anthropic key and for OpenCode and pi on `api.anthropic.com`, at Anthropic's list as carried in `harness/key_prices.py`; a model with neither counts as unpriced. A provider's refusal for spend or rate walls the pool for an hour or five minutes, in the forms measured on Claude Code and Codex; on Grok Build, OpenCode and pi the limit is the budget alone. `qd status` says whether each pool's key is present, missing or refused, and `qd doctor` also proves it by one call that spends nothing.

A key reaches its program through a launcher that reads the file itself, on no process's command line: [Harnesses](harnesses.md) says how each program takes it. A key is limited by what its provider lets it spend and is never printed; nothing is built to keep a seat from reading its own key. A program that dies at once on a key has its last words left unquoted, since they may hold part of the key. Antigravity and Muse take no key.

Canonical provider identifiers are `anthropic`, `openai`, `google`, `xai`, `meta`, `zai` and `openrouter`. Known company spellings normalize without case, including `z.ai`/`z-ai`, `x.ai`, `open-ai` and `open-router`; other explicit endpoint operators retain their trimmed spelling. `synthetic` identifies the fake program. Native harnesses accept their company's subscription or key; open harnesses accept compatible endpoint pools and refuse a key without an endpoint. Validation and preflight refuse incompatible choices before replacing a running pane.

Native harness names remain provider input aliases. Doctor names the company-spelling edit. A downgrade to a reader that requires native spellings needs those spellings restored and validated before installing it. Pool names, credentials and historical ownership stay the same. Public readings separate `provider_id`/`provider_name`, `harness`, executable `program` and paying `pool`; open harnesses have no native provider. Native model IDs and usage groups retain their source meanings.

A human session is where the person types. Its seats receive messages through their own inbox watch; the [door](door.md) defines the narrowly permitted waking line. `remote_control = true` enables remote access only on a harness that supports it; otherwise up refuses. It holds on a real ship alone: a test seat (a temporary seat, a seat of a disposable ship such as a drill or daily live copy, or of a ship inside another ship's runtime) starts with its link withheld, and a command line that would still carry it is refused. The only exception is an agreed test. The origin's desk or captain sends an order to `ship`. After trimming surrounding whitespace, the whole body must be the single line `remote-test name=<name> program=<program> seat=<seat>`, with `<name>` matching `[a-z0-9][a-z0-9-]{0,62}`. One daily live invocation claims the order once by its full ID for the specified seat on its own throwaway ship and closes the test when the invocation ends (`remote_test.py`). `settings` are the program's own launch overrides, with no edits to the operator's configuration.

An omitted human-session title is its capital-first key (`office` becomes `Office`). An omitted nonhuman title is the ship name followed by the capital-first session key. Explicit titles win. A derived nonhuman title refuses `.` or `:` in the ship name. The existing exact-title session guard checks `QD_SHIP`: a different owner refuses with its folder, and an unproved owner remains unknown. Changing derived titles on an existing ship requires bringing it down before sync.

To give each new seat window in a session a fixed size, add `window_size = "318x71"`
under its session heading, for example `[sessions.crew]`. Write columns then rows,
each from 1 to 10000 in decimal, separated by a lowercase `x` with no spaces or
leading zeros. The setting works with either an explicit or a derived session title.

`qd up` sets the new window to that size before its program starts, even in an
existing session with an attached client. The window stays in tmux manual sizing
mode as clients attach or resize. A smaller terminal shows a viewport onto the
window and a larger terminal shows margins. Existing windows and session and
server defaults stay as they were. Without the setting, a new window takes the
size of the window being viewed when a client is attached. Otherwise tmux sizes
it as usual, with a 120×30 default for new nonhuman sessions on the ship's own server.

### Service and ship selection

One plain service process belongs to whoever ran `qd up`, outlives that shell and is restarted by up when dead. It renders inboxes, delivers messages, records attempts, applies deferred controls, moves seats at limits, writes its heartbeat and samples the machine. A ship may run it under a user unit; the framework installs none.

`ship.tick` is the wait after each service pass: 1 second by default, or a finite number from 0.05 to 5 inclusive. Each pass reloads the declaration; invalid edits retain the last valid ship and tick. Every duty and heartbeat still runs once per pass. The stale heartbeat bound remains 10 seconds. No environment variable overrides tick.

`ship.push_reminder` optionally names a declared seat. Twenty minutes after the framework checkout's `refs/remotes/origin/main` last moved, the service files that seat one order to read the hosted runs on the pushed tips ([post](post.md) describes it). Without the key the reminder is off and nothing is read or written. A name that is no declared seat is refused when the ship file is loaded.

`ship.tended_by` optionally names the canonical fleet folder that tends a ship under the project's `ships/`. The name is a direct non-template sibling folder or `office` for a real `kind = "office"` declaration at the project root.

`ship.commissioner`, in a ship raised from the `design-forum` template, names in qualified form (`seat@ship`) the one seat whose orders the forum takes. `qd raise` writes it, as a declared seat of the tender, and binds it in the proposal; the framework neither routes nor refuses by it. The forum's lead card reads it and compares it with a commission's sender before forwarding.

Loading checks the line alone, including its form, self-reference and the template names other than `office`. A malformed tender or a key from a newer release cannot stop a tended ship. The relationship is proved where it is added or used. The tender must have a real, usable canonical declaration in the same project, with no link or alias. Disposable ships must both be bound by the same verified owned scratch. `qd raise`, `ship.set_value` and `ship.create` refuse an unproved relationship before they write or commit. An edit that leaves an existing `tended_by` unchanged does not prove it again.

A tended ship may declare `at_rest = true` under `[ship]`. This boolean defaults to false and true requires `tended_by`. The service reading changes from down to at rest only for a proved relationship. A live service keeps its actual health. No unit state or missing heartbeat sets the declaration. The tender keeps the stopped ship in detailed status and omits it from line alerts. Its doctor passes the service check at rest, so `qd sync --tended` sees no service failure. Copy checks, startup diagnostics and other doctor failures still apply. This setting changes no start, stop or sync action.

Systems notices prefer a local systems seat that is up. Otherwise they go by fleet post to the proved tender's declared systems seats and wait there if the tender is down. Private status names an unproved tender and shows the fleet post destination and transport state. The tender's detailed `qd status` lists each direct tended ship's published alerts and service health. The tmux status line omits a peer alert when the same wording appears in a local alert. A stopped service and unavailable evidence have distinct readings.

Fleet discovery derives direct tended ships from current declarations under `ships/`, proves each relationship and leaves out the ones it cannot prove. It validates declaration fields without resolving peer workspace or seat-home paths, loading further relationships or writing to peers. `qd ls` shows the declared tender name in usable declaration rows, whether or not the relationship can be proved now. `qd raise` writes the chosen tender into the proposed declaration and includes the explicit choice in the command that answers that exact proposal.

The relationship also gives the tender's crew seats a narrow route into the tended ship's own copy and service (`tended_access`): reads for the crew; restart, fresh, stop, submit, press, type and set-aside for systems seats; and `set` of a named seat's live program settings (model, effort, service_tier) for systems seats, and for the desk only with `--on-operator-word`, each proved again by the tended ship from the tender's declaration and recorded there under the qualified actor `seat@tender`. [SHIPS](../SHIPS.md#crew-commands-on-a-tended-ship) lists the verbs and their refusals.

`[pr_screen]` declares the pull-request screen (see [working](working.md#a-change-from-outside)): `hands = ["hand-a"]`, the hand that reads an outsider's text, or `hands = ["hand-a", "hand-b"]`, two hands, one on each of two models, and `reader = "reviewer"`, the seat ordered to read a request the hand, or both hands, and the search found clean. A flagged request is told to the seat whose role is desk, unless `desk = "seat"` names another. Loading refuses the table when:
- `hands` names no seat, more than two, or the same seat twice;
- any name is not a declared seat;
- a hand is not jailed (an endpoint pool, or `sandbox = true`);
- a hand has a pool that is not an endpoint pool: a hand that reads an outsider's text keeps no sign-in in its home;
- two hands share a pool or a declared model (a single hand has no second to differ from);
- the reader is one of the hands;
- a hand or the reader runs, on any of its pools, a program whose provider's safeguard can refuse, and so lose, a conversation that reads instructions planted for a reader (the adapter's `refuses_planted_instructions`; Codex today).

Without the table the ship has no screen, and the program says so and reads nothing.

`[release_diagnostic]` names the two seats of the one approved diagnostic observation of a release candidate whose ordinary rehearsal is spent (`release_diagnostic`): `approver = "seat"`, the seat whose stored message, named by its exact full id, authorizes it, and `operator = "seat"`, the one seat that carries it out. Loading refuses the table when either key is missing or another is present, when either does not name a declared seat, or when both name the same seat. Without the table the route refuses whole; declaring it starts nothing.

`--ship` wins over `QD_SHIP`. A bare name matches the exact `[ship].name`, which defaults to the folder's name. Fleet addresses and the argument to `qd default` use folder names. Use `./NAME` for a local folder formerly selected with a bare word.

A name lookup checks the invoking copy's own ship and its project's direct non-template ships and declared office. An unanchored executable can use the nearest enclosing checkout. A standalone installed copy knows its own declaration. Missing, ambiguous or incomplete lookups give a remedy before running the verb. The invoking `qd` passes a resolved absolute folder to the installed copy.

With neither selector, a person's shell using the installed copy acts on that copy's ship for ordinary ship-specific commands. A checkout uses `ships/.default` or, when no mark exists, its sole non-template, non-practice ship. An invalid mark or several eligible ships without a mark refuses. Up sets `QD_SHIP` to the ship's absolute folder in every seat. A seat never selects an implicit ship.

`qd default` shows the project's default and how it was chosen. `qd default <ship>` validates the eligible ship's declaration before writing `ships/.default`. Both forms use the invoking checkout, a checkout containing the working directory, or the project containing the installed copy's ship under `ships/`, in that order. Both refuse global `--ship` and report any shell override from `QD_SHIP` or `QD_SEAT`. A copy that supports the checkout default annotation includes it in the text proof or the JSON `default_ship` field. For an older copy the invoking checkout reports the selection on stderr. Doctor warns about `QD_SHIP` in a shell that is no seat.

### Project and runtime

The framework checkout contains ship folders, each with its own declaration repository. The ignored runtime beside each declaration has a third Git repository with no commits: its fence keeps Git commands in a containing repository from entering runtime. Ordinary clean, stash, checkout and reset in the framework preserve the nested declaration/runtime; ordinary clean in a ship preserves runtime. A double-force clean can destroy nested repositories and is outside this protection. Up creates a missing fence and refuses tracked runtime. `qd set` edits existing settings in place, preserves comments and unrelated text, and commits declaration changes in a ship repository. In an existing table, it adds a new setting after the last value or immediately below the header if the table is empty.

The tracked templates are default, drydock, forum, shuttle and office. They cannot be nested declaration repositories; copy a template before using it. Up reports a declaration still tracked by its parent. The live office is a separate ignored project-top folder with its own declaration and runtime fences. [Structures](structures.md) describes the templates, forum groups and office creation.
