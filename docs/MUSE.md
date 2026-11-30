# Muse contract facts

Muse is registered as harness `muse`, native company `meta`, for a subscription
pool. The contract below was measured on Muse Code 1.4.20, with the contributor
disclosure at startup also measured on 1.4.25. The adapter reads the selected
installation's version marker and runs its versioned executable directly;
it never executes the updating launcher. An executed version observation, not
the marker or an executable hash, establishes the installed version.

## Native home and sign-in

Measured native paths follow the seat's explicit HOME and XDG variables.
The adapter owns `user-home`, `config/muse`, `data`, `cache`, `state` and `tmp`
below its runtime home. The session index, records, attach paths and command
socket were observed under `XDG_DATA_HOME/muse`. No adapter-owned bubblewrap
mask remains. Where the ship declares a jail, the ship's existing jail is the
only jail.

A subscription pool's `config_dir` names its native Muse config folder.
`auth.json` is linked, never copied: the framework's credential link in the
seat home is also reached from `config/muse/auth.json`. A native usage call
rewrote the source file through the link while leaving the link in place.
That observation does not establish token-refresh values or expiry semantics.
No freshness or grant-expiry fields are guessed. A detached native credential
is retained and launch refuses pending review. If either credential name becomes
a regular file or the nested link stops reaching the pool's file, check teardown
and the service keep the home for human review, including for jailed seats.
Jailed seats stay outside pool reseeding.

The status line points to `qd credential release <seat>`. Take the seat down
before running the command. The operator runs it from a shell with `QD_SEAT`
unset and may choose `keep` or `remove`. A declared systems seat may choose
`keep` for a seat in a crew session. Other seats are refused before the command
inspects the home. The review shows whether each credential name is a file,
link, missing, another type, or unreadable, and shows the target of each link.
An unreadable name blocks `keep`. The operator can still archive the directory
intact with `remove`.

Choose `keep` to leave the home in place and clear the hold before the command
returns. The service can hold it again if the home or credential metadata
changes. A kept detached credential can still need attention before Muse will
launch. Choose `remove` to move the reviewed home, or the entire seat folder
for a temporary seat, intact into a private mode-0700 directory under
`runtime/evidence/credential-release/<seat>-<time>/`. The result, audit and
status name the recovery location. Any later deletion is a separate decision.

The audit is in `runtime/trusted/<seat>/acts.jsonl`. If a move fails, the review
hold stays. If the move succeeds but clearing the hold fails, the operator can
run the same command and choose `remove` again. A matching act and the archived
directory's identity must establish the earlier move. For earlier temporary-seat
acts that recorded only the home identity, the `home` directory inside the
archived seat folder supplies that identity. The retry clears the stale hold,
records completion and leaves the archive intact. The recovery location stays
visible in status if recording fails. If recording `keep` fails, the review hold
stays.

The launch removes inherited `META_API_KEY`, `MUSE_AUTH_PATH` and `MUSE_LOGIN`.
Only this adapter's launch removes these sign-in redirects; other adapters keep
their existing environment policy. Direct version/help measurements used an
empty private home. No sign-in values or account settings belong in fixtures.

## Model, settings and opening input

Muse requires an explicit noncontributor model. `muse-spark`, its versioned ids,
and every id ending in `-contributor` are contributor models and refuse in every
declared settings layer, even when another layer would override that choice.
Checks select exactly `muse-wonder-1.0` with `minimal` effort; this supplies no
ordinary-seat model default. A different explicit check selection refuses.

Every home, including a private version-observation home, receives
`schema_version: 1` and `contributor_mode_enabled: false` before execution.
The launch also declares contributor mode off, approval judge off and native
sandbox off. Wonder with this private setting showed contributor mode off on
its first idle screen. Spark had shown contributor mode on despite the off
flag; flags alone never prove the effective state. A contributor-on screen
holds all input. The setting is named in the launch notice.

Muse starts without a prompt. Its launch-opening journal is bound to pane,
process and launch before publication; only that verified owner can bypass
its own opening hold for one ordinary Door delivery. Carried attempts close
only on exact confirmation. The service publishes the reserved opening and returns;
subsequent passes observe startup once, submit once through the Door without
polling, then read the record once per pass. The CLI may wait for startup and
confirmation. Both paths use the same journal; neither retries a transport.
A failed or unconfirmed opening remains held,
without retry or a second queue. Startup observation is bounded by the normal
startup deadline.

For 1.4.25, the exact measured contributor-off disclosure must follow the
current screen's startup header. The home supplies no disclosure evidence for
that release. On 1.4.20, an explicit contributor-off idle screen or a later
idle launch of the same previously proved home with the unchanged
framework-seeded contributor-off setting and a noncontributor model supplies
startup proof. Native
addition of the measured disclosure-acknowledgement flag is the only excluded
settings change. Every other seeded field remains bound. An on notice always
holds. The actual proof is appended to the saved launch notice. Absence of the
banner alone is insufficient.
Resume restored an echo record, but resumed brief carriage remains unproved
and refuses. Native model/effort changes have no guessed slash command.

## Record and screen

Records enumerate only `data/muse/sessions/YYYY/MM/DD/<session>/session.jsonl`.
The native session identity must match the record folder. Current typed rows
use outer schema version 1; accepted and materialized input use payload schema
version 1. The reader retains native text and timestamps, never mutating a
record. A single refill text block and a single model-message text block can
supply exact input evidence. Multi-block rendering is not invented.

A root `runtime.session` event starts with `event.kind=started` and a prompt.
Reminder tasks can also emit started/completed events; they do not replace the
root prompt or close it. A matching root's `event.kind=terminal` closes its
turn, retaining its textual reason or, if absent, its terminal kind. Successful
measured runs used `terminal=completed` and a null reason; other terminal kinds
are endings without an invented success verdict. Reply text and
`model_completed` precede completion. The native Double checking phase stays
busy while reminders finish.

Live `model_completed.model` supplies the exact recorded model. Tool-call
names are readable; complete tool failure semantics, child counts and token
cache/reasoning arithmetic remain unknown. Echo zero tokens are not native
subscription quantities. Accepted/materialized linkage uses explicit native
record/sequence/session/run links, never equality guessed between identifiers.

The 120-column styled fixtures distinguish an empty composer, a draft, working
and queued input. Indexed colors identify the prompt and typed text. The
composer sits between its full-width rules, separate from transcript prompts.
An all-space composer remains text unless the Door's bracketed owned frames
show a visible cursor at its first input cell, after the measured two-cell
prompt. That positive cursor proof reads the native painted padding as empty;
it does not strip spaces from a draft.
Unrecognized styles/layouts report unknown activity. Existing echo queue
observations establish a later distinct turn, not active-run delivery; working
delivery remains held until its record receipt is implemented.

A separate echo-only sample proved exactly one final LF removed from a
12-line brief-like payload, with a literal wrapped draft and no collapsed
marker. That single sample does not establish post-like bodies, multiple
terminal LFs, 80-column wrapping or collapsed counts. The current source
therefore admits only the measured short ordinary single-row form before any
paste: printable ASCII, at most 55 characters, at the 120-column composer.
Other forms are named unsupported and withheld, pending the rest of that
measurement. No old version's projection is borrowed. Literal input retains
every character and collapsed evidence is unmatched.

### Startup colour depth

The 1.4.25 startup reader also recognizes the 273-column check frame with an
RGB `(90, 160, 255)` prompt. It reads pending while the contributor disclosure
is absent. The indexed capture has prompt foreground 75 both before and after
the disclosure appears. Default foreground also works for a plain prompt. The
rules, footer, and exact disclosure are text comparisons. The RGB capture uses
dim `(103, 108, 116)` on the rules and spans of `(103, 108, 116)`,
`(138, 144, 152)`, and `(90, 160, 255)` on the footer. The composer requires
default background on the prefix and body and checks the foreground of the
prompt glyph. Ordinary body text still requires default foreground or index
252. The RGB capture supplies evidence for the prompt glyph alone. The
RGB test with a disclosure inserts the measured plain line synthetically.

`qd check` takes its temporary seat through `Tmux.for_ship`, `Seat.up`, and
`Seat._open_window`. The production tmux server reads the operator's tmux
configuration, and its new-session client starts from the framework's declared
environment. The pane supplies `TERM`. The Muse adapter includes `COLORTERM`
in its `launch_unset` list. `Seat._launch_words` passes that name to
`seat.launch_words`, so the pane's `launch.sh` executes `env -u COLORTERM`
before running the versioned executable. This removes the value even if tmux
supplies it to the pane. The launch carries the pane's `TERM` through unchanged.
The screen reader uses the captured pane text and styles. The separate version
probe starts with `env -i` and supplies only its explicit environment.

The host configuration sets `default-terminal` to `tmux-256color` and declares
RGB features for outer `xterm-256color` and `alacritty` clients. In a private,
detached tmux 3.6 probe, the prior launch passed `TERM=tmux-256color` and
`COLORTERM=truecolor` to an inert program. Repeating the launch with the Muse
adapter's removal kept `TERM=tmux-256color` and left `COLORTERM` absent, even
when set in the tmux pane environment. The indexed Muse capture used `env -i`
with `TERM=xterm-256color` and no `COLORTERM`.

Static inspection of the installed ELF at `$HOME/.local/bin/muse-bin-1.4.25-R9361.1`
shows the detector at `0x108c0be0` reading `COLORTERM` first and falling back to
`TERM` when absent. A match for `24bit` or `truecolor` returns `0xffff`. On the
`tmux-256color` fallback, the `256` substring returns `0x100` (indexed colour).
The retired check retained the styled and plain frames. Its terminal environment
and effective native colour-depth setting remain unknown.

## Allowance and remaining proof

The native command is exactly `muse usage --json`; TUI flags do not prefix it.
Measured schema version 1 gives `usedPercent` and `resetsAtMs` in `window` and
`weekly` buckets. Percentages become fractions; reset timestamps are epoch
milliseconds. No short-window duration is guessed. Account/catalog labels are
ignored. Absent or unreadable allowance stays unknown, never zero used.

The decoder is pure; native periodic usage execution is not yet enabled.
An explicitly requested minimal check reads `usage --json` before and after
its one turn in its built private home. When Muse explicitly reports that
allowance is unavailable, the check continues. The affected reading and the
share spent are reported and saved as unknown. An unreadable or refused read
still fails the check. Private evidence holds decoded readings and
diagnostics. Raw responses and account labels are discarded.
The shared usage owner preserves one pool reader, an absolute 1800-second
minimum interval and persisted refusal pacing. No destination gate performs
a demand read. The nightly live check runs this minimal check, and its report
gives the change in the `weekly` bucket between the two readings, or says that
there is no measured one. Synthetic source/tests spend no allowance.

Still required: independent deferred-opening gates, current paste projection,
migration of the old mask gates, auth-link review, the mechanical watch
unit-test union check, the combined whole suite, review and exact-tip signature.

The full brief and index remain unsupported by the measured single-row input
form and hold without typing. A minimal check instead owns a fresh temporary
seat with an empty brief and the exact opening `Write OK to proof.txt.`:
22 printable ASCII characters, without a final LF. Its working directory is
the private check task folder. The existing launch-opening journal and Door
confirm that one paste by the record. The check then verifies `proof.txt`,
exactly one ended root turn and the requested model, and sends no second
order. Both forms of the check require the measured contributor-off line on
the current launch's startup screen before the opening is typed. They report
the observed contributor mode. A screen showing on or one with no usable
contributor reading fails the check. The native proof remains pending.

## Shared interfaces

The adapter's obstruction methods default to no action in every other harness.
Unknown activity stays unknown through Door, watch, service and interrupt
callers. An absent pane reads off even if its last launch remains saved;
an unreadable live pane still holds. The follow view starts from not working
before a fresh launch's first record, so its first turn is shown. Relaunch and in-session
controls require an explicit idle answer. Main's unread-screen journal evidence remains in front of the
unknown-activity hold. Exact receipts retain the current launch's join
provenance and every delivered form recognized by the shared receipt owner.
Screen activity before a record is joined is an explicit Muse capability;
other programs keep their record-first startup reading, with admission still
decided separately by the Door. Notice dismissal requires known activity in
both frames. An adapter may declare only its exact measured composerless
startup choice as an exception, using Down or Enter; Escape is never sent on
unknown activity. Unknown post-paste activity retains the journal's
unread-screen and short-pane diagnostics without clearing or submitting.

The adapter declares no exclusion from unattended daily live checks: the
nightly check includes Muse, on `muse-wonder-1.0` at `minimal` effort, with one
attempt at its one-line task. The adapter names the bucket that the nightly
report measures (`daily_live_week_window = "weekly"`). No seat runs Muse, so
it opts in to being planned by its declared pool (`daily_live_by_pool`); no
other program does.

Strict usage pacing is opt-in. Its persisted refusal deadline lives beside the
existing attempt table, retains the absolute minimum interval, and bounds
malformed native retry values. It introduces no provider request at a
destination gate. A standalone usage writer rolls back incomplete attempt/hold
writes, so a later commit cannot publish an attempt whose hold failed. The
module inventory is in [Modules](MODULES.md).
