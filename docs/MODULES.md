# Modules

The modules that grew beside the parts, in `src/quarterdeck/` and in its `harness/` folder, each with what it holds. The module of each part itself, such as `ship.py`, `seat.py`, `door.py`, `post.py`, `watch.py` and `ledger.py`, and the adapter of each harness are named in the [repository layout](#repository-layout) below. [CONTRIBUTING.md](../CONTRIBUTING.md) says how to change them.

## The framework

| Module | What it holds |
| --- | --- |
| `status_profile.py` | `qd profile-status`: one full status collection of the service's own profiled at a systems or engineering seat's request, one at a time, written to `runtime/status-profiles/` as code locations (folders included), call counts, times and callers only, with the collecting thread's own CPU and a note that other threads appear, bounded in size and number |
| `status_snapshot.py` | service-produced full and dashboard JSON status, bounded by the reading’s age and owner, with the dashboard privacy policy applied on read and title withholding derived from the observed post graph |
| `check.py` | `qd check`, the live proof of an installed program; scoped report filing through the shared post door when no service is alive |
| `check_timeout.py` | a minimal check's first failed wait for its report or its turn's end, explained on the failing row in fixed words where the program's adapter supplies a check-only deadline reading: the last stage the record proves for the turn of its exact confirmed input, then one screen frame's class; unknown on any failure, drift or answer outside its stages, read at most once per check, and no step, result, reason, wait, launch or teardown changed |
| `check_capacity.py` | a nightly check's one-pass reservation of an existing shared test slot, held through its cleanup |
| `harness/scratch.py` | binds new Claude conversations to a private scratch directory and reports its allocated size and available space in detailed status |
| `harness/scratch_retention.py` | records a settled Claude stop and a joined fresh successor, retains protected scratch, and prunes eligible crew scratch in bounded service slices |
| `compaction_alert.py` | an idle seat that is ready for a fresh start by hand: one report to the systems seats for each such reading, and a named alarm while no systems seat is up |
| `break_alert.py` | the one wake about a crew seat's break after a clean handoff report: an arming refused, a stale or doubled clearance, an armed seat the gate holds after its turn, a requested start that was refused or did not complete, or a handoff fresh-ready named on a systems request in another form than the ship's one (`custom`, naming `qd refresh SEAT --request-text`); each outcome told once, to the systems seats or the request's systems issuer, through the alarm journal (channels `break` and `requested`), checked against the store and fixed words |
| `requested_start.py` | the ship's own counted start of a refresh-enabled crew seat on its systems seat's request: at the exact end of the turn that posted its one self-handoff and one clean report, with the handoff's recorded publication from that turn and the same exact-turn gate, the service files the existing counted act once (why `requested`, asker the ship, the issuer, report, handoff and launch bound and checked again through its commit). Where that answer's handoff is the compaction journal's committed displacement of a lapsed reservation (`compaction.lapse_commit`), it is the counted turn: the gate lifts the recorded queue alone, as a threshold's does, and the filed act's own checks lift waiting input for exactly that act; otherwise nothing is lifted. A report on the request to another seat than ship, or a reservation standing against the answer without proof of its lapse, is refused and told once. Its journal keeps the decided replies, the one filed act and the one outcome to tell. A refusal before filing names the first hold in fixed words in both the journal and the notice. The idle check names the dimension it could not settle and keeps the underlying text private |
| `cost_evidence.py` | a turn's cost evidence, kept beside the Ledger's turns |
| `approval_words.py` | fixed explanations and next steps for refused counted fresh start approvals |
| `counted_approval.py` | one approved counted fresh start of the sole systems seat: `qd fresh <systems-seat> --approval-form` checks the reserved reply and manual readiness before printing the form and posts nothing, `qd fresh <systems-seat> --approval <full-order-id>` files that order, an empty approval or both flags or a release or a cancel or a program pin is refused before anything is written, the full order and the live binding and readiness and the operations caller are checked before the write and again at dispatch and again before the old session ends, and no ordinary `qd fresh` takes the route |
| `counted_reply.py` | a counted handoff's posted reply bound to one filing: `prepare` binds it to the seat's launch, joined record, closed turn and one report, `filing` records it for the act, and `current` and `same_turn` recheck that binding at retirement; the publication proves the posting process, the caller's proof only who may ask, and neither replaces the last-turn proof in `handoff_refresh.check`; `prepare_self`, `bind_self` and `self_candidate` do the same for a seat's own standalone release, chosen only by readiness lines and only on a seat that declares `refresh = true` |
| `credential.py` | the one link a seat shares with its pool, reseeded and relinked on the tick, never from a jailed seat, a seat on an endpoint pool, or a launch naming a pool not declared for the seat. Directory locking for subscription refreshes across ships. Metadata-only review holds and their audited release |
| `daily_live.py` | daily live checks and disposable qualification setup, including staging an exact promoted artifact for a named route, or a verified discovered candidate declared only in the throwaway |
| `daily_render.py` | records a nightly check deferred by a render and claims it once after the engine returns healthy |
| `daily_report.py` | daily report filing, exact post recovery and the rehearsal closures carried to the next report |
| `delivery_hold.py` | the per-seat hold of ordinary deliveries between a qualifying handoff and the seat's fresh start: the drop-time proof `qd post` writes beside a self-handoff (the posting process's descent and its open turn), consumed once under the seat's admission; the hold armed only once the handoff is published, one per request and per handoff, bound to its launch and boot for ten minutes; the gate the door, a resend, the inbox watch and its wake consult, which alarms, the ship's other messages, the operator's own posts and any post due within the hold by one zoned instant pass (a crew post of unreadable due time stays held), the ship's routine notices and marked timer orders held to the original deadline or refusal; the held posts carried in the successor's index; the takeover by a fresh start under the admission it owns; and its end by the deadline, a new boot or launch, the matching refusal before start, another unusable request or `qd fresh --cancel`; one nested compaction-resume publication of a renewed handoff on a later launch, including after the original window has elapsed or the never-started hold has expired, which does not change the hold's state, deadline or delivery eligibility and does not extend the hold or hold ordinary delivery there; a resume opening receipts the journal's compaction request when the index rows name it, including a closed request, and a missing row is not a receipt |
| `delivery_wait.py` | the log of a delivery's first wait before it is typed and of its end: one fixed reason word and the seconds from the post to the wait's observation, then one fixed outcome only on a proved resolution (the delivery's own final attempt, a final result from a complete inventory, a read or report receipt, a settled notice, the delivery's own terminal decision, or an order's closing report from the waiting read's own complete reply index, kept by reference and matched only against open entries and waits of the pass, even at the first flush after a restart), timed at its observation; kept in memory during the delivery walk and flushed once after its last seat, outside every claim, reading and writing only the journals of seats with something to settle; the per-seat journal of active waits, validated and bounded, never dropped as resolved, removed when empty, and left as it is when out of form |
| `desk_hearing.py` | a systems seat's recovery of a desk that cannot hear: the watch's absence the service observes, the three conditions read again at action, one restart then one fresh start per episode, each read back |
| `desk_request.py` | parses terminal requests, resolves the desk, reads bounded UTF-8 input, and finds and receipts replies |
| `doctor.py` | `qd doctor`, the installation checked and handed to a seat to fix. Dates the last copy failure and marks it past after a later proved copy |
| `end_proof.py` | what waits in a seat's program, proved before a hand restart or fresh start ends it: the last step before the old window closes, under the lifecycle claim and the post admission, two whole readings of the launch, the record's queue and the screen that must show nothing waiting and agree; where each program keeps its queue (record and screen, screen only, Codex 0.166.0's and 0.177.1's preview on its proved executable, 0.177.1's after its record, its unsettled deliveries and two readings a settle apart, or unknown, which holds); the hold's words; the automatic recoveries outside it |
| `endpoint.py` | endpoint pools: what a server serves, the model a seat takes from it, the key beside it |
| `fakeharness.py` | the entry point installed as `qd-fakeharness`, for the simulator under `harness/` |
| `follow.py` | `qd attach --follow`, selecting sessions and combining new post arrivals and owned record activity with separate read-only screen captures |
| `follow_geometry.py` | disposable-view intent, service-owned window sizing after input duties, and recovery of the original dimensions and sizing option |
| `follow_view.py` | follow-view room allocation, transitions, terminal composition and asciicast v2 output |
| `headlines.py` | priority and display-column budgeting for live, cached and annotated status lines |
| `input_receipt.py` | the one rule that matches a delivery to the record's evidence of its input |
| `install.py` | `qd sync`: the framework at one commit installed as the ship's own copy, which every `qd` then hands off to |
| `launch_opening.py` | a deferred opening bound to one published launch, its startup proof and one ordinary Door delivery; the service advances it without polling and held openings are never resent; a resume opening receipts the journal's compaction request when the index rows name that request, including when the request is closed, and the receipt is a launch result, not a delivery and not an opening of the request |
| `ledger_recovery.py` | preserves malformed accounting databases, starts fresh replay and keeps named recovery alarms until acknowledged |
| `crew_ledger.py` | `qd ledger --crews`: an office desk's or the operator's read of each project crew's ledger alone, its rollups by order or seat, gap counts and newest turn's end, from named fields only, with subjects only for the desk's own orders |
| `ledger_reading.py` | the Ledger's rows and usage windows as a reading takes them, and their tables, including measured CPU totals and turn coverage |
| `ledger_notice.py` | files one approved missing-turn notice for this ship and reads it for the ledger and doctor without opening records or changing counts |
| `lock_holders.py` | who holds a file's exclusive flock, read from the kernel's lock table and, where the table shows no row, confirmed from the holders' own descriptors; never takes the lock. The one reader for the service's lock and the installer's |
| `machine.py` | a seat's process tree, sampled for the Ledger. CPU needs two distinct observations of the same root process. |
| `inventory_processes.py` | the machine inventory’s same-user process identity, Quarterdeck scope and command grammar, exact seat markers and kernel socket ownership |
| `ship_inventory.py` | `qd ls`: running ships and positively identified orphans, lifetime timers, project declarations and retired-seat names |
| `ship_selection.py` | which ship a name on the command line means. A bare word must match exactly one declared name in the invoking copy's own ship or its project's direct non-template ships and declared office, with a refusal if lookup is incomplete. A path stays a folder. When a person names none, ordinary ship-specific commands can use the installed copy's own ship. A handoff to an installed copy carries the selected folder's full path. |
| `override_stop.py` | `qd down SEAT --override REASON`, a systems seat's stop of one live seat whatever its current handoff: the act recorded before anything changes, with its caller, its one-line reason and the handoffs it voids; the void, by id and by the stopped launch's span, for a reply that lacks proof, kept after an act cut short; the one reply that still counts, the current publication and not an older reply it replaced, kept and not voided, which the next fresh start can carry while it stays current; the reply proved before this stop released the reservation stays for that act and launch, including a stop continued after a cut; an ordinary selection that names the released reply still refuses it, and only this stop's check keeps it, while the reply is still current and no use is open; a later check does not bring back a reply the selection ruled out, and publication alone does not revive it; the captain told once that a stop was requested; the outcome (stopped, still ending, unknown or failed) and the ordinary recovery recorded once a new launch has started; one status line until then |
| `output.py` | one shape for every reading, rendered for a person or serialized as JSON |
| `closed_pipe.py` | a completed command keeps its own status when a standard output pipe closes; only the broken stream is retired |
| `paste_refusal.py` | proved owned-unsubmitted paste cleanup, and refusal evidence scoped by payload, version and geometry |
| `pending.py`, `delivery_record.py` | saved paste evidence, temporary check inbox registration and historical receipts |
| `post_sender.py` | whether a post with no seat named may sign as the operator or `--from`: refused when this process runs in a seat's session of the ship posted to or a fleet peer: by its ancestry, or a program's measured process marker, joined to a launch record by process id and start time; or, apart from that, by a program's measured marker beside a declared seat's own home, every link resolved; or, inside a jail, which hides the pane, by the jail's own first process with HOME in a declared seat's own folder; outside every seat's session, the operator by default only with a controlling terminal (/dev/tty opens), else one fixed line, and no `--from` naming, in any case, a seat, group or retired seat of that ship or a peer |
| `post_notices.py` | derived settlement of exact informational notices; never a read receipt; and which of the ship's reports are routine notices, matched whole (`routine`), held alongside marked timer orders |
| `post_view.py` | a jailed seat's view of the post: copies of what it sent or received, a refused message only as its notice, its own inbox, the shorts taken; kept by the service, bound in the post's place |
| `pr_screen.py` | a pull request from outside screened by a program before any seat reads it: fetched under made-up names, searched, read by its hand (or two hands, one on each model) with a planted check whose posts are held, judged by the answer's shape, and the desk or the First Officer told without quoting it |
| `pr_screen_patterns.py` | the screen's one list of patterns: known forms of an instruction to a reader and of a harmful command |
| `pool_fence.py` | a disposable ship's private pools: the owned scratch record binding its root, ships, sockets and staged pools, each staged folder holding one approved link to the source credential that a newer renewal is carried into, and the refusal every credential action, usage read, seat home, check and service start asks first; and the creation evidence a framework creator writes with the record, which alone lets the lease's end remove a root |
| `pool_plan.py` | a seat's saved pool choice and one-launch override, with the launch decision that settles an interrupted change |
| `scratch_teardown.py` | the one checked cleanup of a disposable scratch. A seat's own down carries its renewal at its proved end and keeps its launch and home when the carry keeps it. Once a teardown has ended its seats' programs, every renewal the declared and temporary seats of every bound ship still hold is carried (`credential.carry_before_teardown`, a held lock polled for a few seconds) and their held homes settled. Only then is the scratch removed; otherwise it is kept whole and named, with why, for the drill's result, the daily check's report and `qd down`'s exit. `qd down` of one ship says the scratch may go only when every sibling ship bound there is down and settled. Each kept seat is named by its own cause, held homes beside it. A marked root is removed only as its recorded folder (a framework cleanup also binds its identity and creation token), moved aside to a tombstone proved the same, one removal at a time; `retain` records a dated reason that delays the lease's removal |
| `disposable_lease.py` | a disposable ship's lifetime: the lease in its scratch record (30 minutes, or a life chosen before its first start, armed once), startup admission that arms it and the shared launch check that requires it armed, proof of the running timer by the recorded pid's own flock, the pin of its tmux server, and the independent timer that at the deadline ends its exact service, pinned servers and recorded programs, carries their renewals and writes the expiry receipt; then removes a root the framework made once every proof holds again under the removal lock (a dated reason delays it, a program still ending is read again for ten minutes), keeps every other root, and logs each decision to the creating ship with its current alert for that ship's status line |
| `pricing.py` | a pool's stated rates, and the price saved beside a launch or a model choice |
| `hand_door.py` | a hand's one order at a time at the door: its order in hand, read as its fresh start reads it; what does not belong to it waits, unread and named on the status line, for the report and the fresh start that carries the next |
| `hand_transcripts.py` | accounted, closed hand transcripts retained outside the seat's write allowance |
| `provenance.py` | which launch and managed program artifact an owned conversation belongs to, and launch events grouped by record for status |
| `launch_records.py` | the records a launch found before it began: its inline list, or a fixed-size reference to the beginning of the seat's record-reader journal, proved while that journal's name holds the file it was read from; every reader of a launch's earlier records goes through it |
| `journal_generation.py` | the journal compatibility generation each copy reads and writes, and the floor that refuses an older reader at every change of active copy |
| `route_cutover.py` | the explicit first-cutover receipt that proves which legacy launches may resume |
| `first_install.py` | what a ship's first install accepts in its runtime: today's absence of launch history, plus a dead tmux socket and unheld empty lifecycle locks |
| `providers.py` | normalizes declared companies and builds public identity metadata |
| `quota.py` | quota walls and the usage refresh |
| `record_location.py` | logical record names that survive retirement without rewriting their ledger keys |
| `record_follow.py` | the status line's failure scans read each seat's JSON-lines record from where they last stopped |
| `record_owner.py` | which program a record belongs to |
| `refusal.py` | a provider-refused crew seat started fresh once, a refused turn alone only noted, the refused message withheld and its sender, a seat of this ship or of the fleet, told by a notice built from the store, never from the journal's words |
| `sandbox.py` | the bubblewrap jail around a sandboxed seat's program |
| `servicectl.py` | the service's heartbeat, lock, start (in a systemd scope of its own, from a declared environment), stop and requests |
| `stop_record.py` | the stop caller’s lock and exit timings, leader ticks and pre-signal log reference, published once per stop |
| `stop_trace.py` | one traceback armed at the standalone service's last unwind after a received stop, while its lock is still held; the stop caller removes only that empty regular file, without opening the name, after the owner is confirmed dead |
| `service_processes.py` | re-read a service's private process scope after its owner has released the lock |
| `ship_locks.py` | the ship's lock files, all under runtime/locks where every jail hides them, and the one bounded wait for each |
| `tmux.py` | the only module that runs tmux |
| `trusted_cache.py` | what the service derives from a seat's trusted files, kept while those files stand as they were read: a seat's launch, and its record's owner |
| `trusted_files.py` | where the files the service writes for a seat and trusts are kept: `runtime/trusted/<seat>`, which no jail can see, and their names |
| `turn_failure.py` | recorded turn failures and open error holds: delivery obstructions, alarms, unsettled receipts and a human seat's operational metadata |
| `output_limit.py` | a seat whose last turn stopped at its output limit with an order open: its status line and its one alarm to the systems seats, cleared when a new turn starts or the order closes |
| `usage_poll.py` | the durable interval for active allowance reads, their child processes and the choice between a record observation and a provider observation |
| `usage_cache.py` | the latest real reading of each usage window, and its last attempt |
| `usage_forecast.py` | bounded weekly usage history, three-hour spending rates, exhaustion forecasts and once-per-period systems notifications |
| `record_growth.py` | owned-pointer size sampling, a once-per-record half-size notice and growth warning, and the current forecast the status line asks on |

## Under `harness/`

| Module | What it holds |
| --- | --- |
| `admission_keys.py` | admission-scoped cache identities and launch-bound projection of owned input receipts |
| `antigravity_deadline.py` | Antigravity's check-only deadline reading for `check_timeout`: one read-only snapshot of the check seat's joined record, and the last stage it proves for the turn of the check's exact confirmed input (only that input, a planner reply, a tool pending or completed, ended) as the record reader would read it, or unknown |
| `antigravity_quota.py` | the Antigravity record's quota facts |
| `antigravity_record.py` | the Antigravity record decoded from its snapshot |
| `antigravity_wire.py` | the Antigravity record's wire format |
| `claude_admission.py` | the Claude Code case and result contracts, the approved exclusions and the phone link's advisory cases, per-attempt admission reads and lookup of a unique complete admission by both pin digests |
| `handoff_prefix.py` | the pre-start Claude record prefix and its exact launch join for confirmed handoff deliveries |
| `claude_eligibility.py` | the central all-gates check over an admission, and the binding that lets a reading of launches proved by their journal read the admitted release as the measured forms, gate by gate |
| `claude_default_eligibility.py` | the decision that a complete Claude admission is eligible to become the default, from admitted_gates; reactive compaction blocks while unbound, usage refusal and the advisory phone link do not, and status names each nonblocking hold as a release limitation of the launch that proved the one complete admission |
| `claude_worker_compaction_trial.py` | the declared worker, generation, attempt and exact release for a compaction trial, selection of the verified pin and return to the default |
| `claude_trial_proof.py` | the worker's launch identity, measured automatic boundary and the proof retained in a publication claim |
| `claude_publication.py` | the one-use default publication, declaration commit and readback, rollback, status and desk notification |
| `claude_publication_evidence.py` | the immutable qualification chain, eligibility and executable checks for default publication |
| `claude_qualification.py` | once-per-digest qualification, sweep and input reservations, temporary seat preparation and visible case outcomes; what a reviewed attempt's own files prove for a settlement of an invocation's unrecorded outcome, under the attempt lock |
| `claude_qualification_evidence.py` | the bounded screen and record observations checked against the qualification contract |
| `claude_qualification_hook.py` | the disposable probe’s fixed tools and one child reservation |
| `claude_qualification_seat.py` | the private seat collector, its Door and inbox watch, and bounded refusal diagnostics |
| `claude_qualification_shapes.py` | bounded, sanitized record shapes for a held disposable qualification |
| `claude_qualification_usage.py` | bounded root and child model response and token counts before disposable seat cleanup |
| `claude_release.py` | Claude Code native publisher discovery, signed manifest verification and immutable candidate staging in private ship runtime |
| `claude_reviewed_publication.py` | the reviewed publication entry's own proof, called by the common publication under its locks: the captain's original approval of exactly that attempt, its one recorded successful invocation in `retry-callers.jsonl`, and the approval's freshness at the claim bounded by that invocation's durable times; returns the attempt's started and result digests and writes nothing |
| `capabilities.py` | what each adapter declares of its harness's efforts and defaults, the checks of a seat's `model` and `effort` against that, and the words for a program's own default; the optional readers a program supplies to generic code, such as `question_screen_measured` for `stalled_turn` and `check_deadline_reader` for `check_timeout`, `activity_unseen_reader` for the door's single delivery after a closed turn, `first_composer_reader` for a first order with proved record absence, `crew_composer_reader` for a capture bracketed by the retained record, and `background_reader`, by which the Codex adapter reaches its 0.180.0 background forms without a screen module joining its record reader's set; and the queue-error markers an adapter establishes that are not waiting input (`unlifted_queue_errors`, read by `idle.unlifted_queue_error`), which no record reader reads, so they stand outside every reader set |
| `composer_frames.py` | a program's own composer frame, as its adapter's screen reader names it, so the systems seat's guard never takes it for a dialog's frame and reads the question above it; and the input frame a typed line is read under on an idle OpenCode or pi screen |
| `costs.py` | an endpoint program's step costs: what its record states, what stated rates prove, and what stays unpriced |
| `failures.py` | a recorded error's bounded first words |
| `held_reading.py` | until when a record's unknown turn state holds only for a time, as its reader says, so that the accounting pass reads the record again once it has passed; the service's alone, in no reader's stamp set |
| `home.py` | building a seat's home: a pool's credential brought into it, a key pool's environment, and the ship's settings layered over a program's own |
| `json_record.py` | JSON-lines records, bounded caches and thread-local observation of projection evictions |
| `model_adoption.py` | each harness's evidence for writing a running model as a launch identifier in `qd set --adopt` |
| `remote_test.py` | remote control is the operator's own seats' alone: which seats are test seats (temporary, disposable or held in another ship's runtime), each launched with its link withheld and refused at its command line if the link still reaches it; the one agreed test, a typed approval post from the origin's desk or captain claimed once by one daily live invocation for one seat of its own throwaway, closed on every exit before its teardown, with the teardown recorded apart |
| `remote_session.py` | which seat a commit of the ship folder came from, by the session trailer its program writes and the session that seat's home records; the service's alone, in no reader's stamp set |
| `record_file.py` | the one opener of a seat's program record: no link at its name or on the way from the seat folder, no fifo, socket or device, only this user's own regular file with one name; one read at most a bound (1 GiB for streamed Claude, 128 MiB for ordinary JSON lines, 512 MiB for SQLite with its log), refused past it; the status line's word on a record near or past its bound |
| `record_presence.py` | metadata-only checks of native record availability for accounting, detailed status and `qd doctor`, including retained copies and unreadable representations |
| `limits.py` | usage windows and walls |
| `muse.py` | Muse's native launch and adapter interfaces, measured at 1.4.20; [Muse contract facts](MUSE.md) |
| `muse_home.py` | Muse's native HOME/XDG layout kept to its owner alone (0700, set through descriptors), contributor-off settings seed and same-home startup proof |
| `muse_program.py` | the selected Muse installation's versioned executable, without running its updating launcher |
| `muse_record.py` | Muse's typed session records, root turn boundaries and exact accepted/materialized input links |
| `muse_release.py` | dormant Muse release checks with generated source and default callbacks, a day from first sight, recovery of unspent misses at the next daily look, one minimal Wonder input after current contributor-off proof, and a day of hourly checks tied to the published generation |
| `muse_screen.py` | Muse's measured styled composer and activity; unmeasured input forms stay unsupported |
| `muse_usage.py` | Muse's native allowance decoded without a provider request |
| `opencode_record.py` | the OpenCode database read session by session: the latest root session is the seat's, and a task's child sessions are accounted on their own |
| `operational_models.py` | model names and footer compatibility measured per program release, for status and model-mismatch comparisons only; no record reader imports it |
| `pi_responses.ts` | Pi's packaged launch hook that caps OpenAI Responses requests for the selected endpoint pool |
| `queue_display.py` | fixed reasons for unknown queues in private status and watch, with the first recorded cause in the summary and additional causes in the details |
| `queue_witness.py` | where each program keeps the input that waits in it, for the hand's input proof (`end_proof.py`): record and screen, screen only, Codex 0.166.0's and 0.177.1's preview on its executable proved by its bytes, each release by its own digest, or unknown, which holds; imported by no record reader |
| `resume_target.py` | launch-only conversation identity from an already joined record, including bounded identity reads of oversized records |
| `session_markers.py` | what each program sets on every command it runs, measured names only: the markers of the program, its home variables and its process marker, for `post_sender.py`; in no reader's stamp set |
| `setup_programs.py` | the six programs that guided setup offers, in order, with their display names taken from the program adapters |
| `simulator.py` | the fake program the drill runs |
| `sqlite_snapshot.py` | a SQLite record read from a snapshot of its bytes and its log, shared by the Antigravity and OpenCode readers |
| `synthetic_control.py` | the rendezvous a test holds the fake program at |
| `synthetic_start.py` | how a cooperating fake launch shows it has started: its own startup nonce written back, and a whole first frame in its pane, which Seat._survives waits for within the harness's start_seconds; a real program has no nonce and keeps its own short watch; in no reader's stamp |
| `synthetic_record.py` | the fake program's records, in Claude Code's or Codex's shape |
| `types.py` | the values the adapters and the framework pass between them: inputs, tokens, turns and their recorded failures, state, keys, controls, screens, boxes, credentials, launches |

## Repository layout

The project folder is the framework's repository.

| Path | What it holds |
| --- | --- |
| `LICENSE` | the MIT licence |
| `README.md` | what Quarterdeck is, its quick start and how to use it |
| `pyproject.toml` | the package: no dependencies, the `qd` and `qd-fakeharness` commands, and the files installed beside the code |
| `.gitignore` | the ignore rules: every ship folder but the templates, each ship's `runtime/`, the live office, `work/` and `.testruns/` |
| `AGENTS.md` | for an agent that arrives to set Quarterdeck up or to use it; `CLAUDE.md` is one line that imports `AGENTS.md` |
| `CONTRIBUTING.md` | for whoever works on Quarterdeck itself, person or agent |
| `src/quarterdeck/` | the framework: the modules in the tables above and below |
| `standing-orders/` | the laws in `laws.md`, and the generic cards in `roles/` and `harnesses/` that a ship starts from |
| `ships/` | the template ships, and each ship of your own |
| `work/` | ignored: worktrees for work on the framework itself |
| `.testruns/` | ignored: the test tool's runs, their results and reports; the suite's sockets are kept outside the project, in a private folder under `/tmp` named from the user's id and the project's path |
| `tests/` | the tests, and the repository's own test tool |
| `docs/` | these pages: the design in `DESIGN.md` and `design/`, and the pages beside the design, such as `ANTIGRAVITY.md` |

The framework needs Python and the Python standard library alone. `pyproject.toml` states the Python version the framework requires and declares no dependency; the `dev` extra in `pyproject.toml` holds `pytest` and `pytest-xdist` for the tests. The repository's own test tool, `tests/testrun.py`, runs the tests, and the framework never imports the tool. [Working on the framework from a ship](design/working.md#running-tests) shows the tool's commands.

### Under `src/quarterdeck/`

The modules that the framework table does not list, the module of each part among them.

| Module | What it holds |
| --- | --- |
| `accounting_health.py` | the Ledger's health as the service reports it: a named cause, such as a busy database or full storage, and disposable status evidence |
| `accounting_slices.py` | the Ledger's catch-up in slices: a low-priority child reads the records and plans the rows, and the service commits the plan in bounded steps and publishes a person's operational turn reading |
| `accounting_gate.py` | private, tick-bounded input evidence lets a completed accounting job wait for a change or a due hold, with a ten-minute backstop and bounded class/count start diagnostics |
| `accounting_scope.py` | committed record and attribution evidence selects whole-seat retries for stale inputs with proven owners, under unchanged global barriers and a fixed full-scan deadline |
| `accounting_history.py` | Local evidence for historical ledger owners, outside record and WAL counts, and the first failed comparison for each withheld historical proof. |
| `acts.py` | `qd press`, `qd type` and `qd set-aside`: a systems seat's answer to what the door cannot settle (a screen it does not know, or one named delivery journal that is provably stuck, moved unchanged into the runtime's evidence), through the door's own path, recorded before anything is sent or moved, and never into a session the human owns; its guard lets a decline, a move past a notice and a provider's terms accepted for the human through, never what spends money, adds paid credit, moves a seat onto a key paid by use, shares his data or types a password, tells the desk which terms were accepted, and sends a refusal to the captain (a measured permission, trust or approval prompt's to the desk); the desk's press of the measured permission prompt on a crew seat |
| `press_outcome.py` | Binds a queued press to its launch and records the decision for `qd watch --press ID` and `qd watch SEAT --press latest`. Reads recognized retained answers without showing the input or screen. |
| `box_text_frames.py` | the frame the door read when it raised 'text in the box' for a crew seat of a program whose adapter asks for it (`capabilities.keeps_box_text_frames`: Codex), kept at the service's alarm transition in the seat's own ship's `runtime/evidence/box-text-frames/<seat>/`: private, credential shapes masked by `acts.masked_box` (a key folded across rows included), published whole, an unchanged frame not written again, bounded in size and number with only its own files rotated; never for a person's session, an unknown owner or a superseding reason, never a later capture, and a failure changes no decision |
| `alarms.py` | the alarms' saved readings, their reports to the systems seats, or to the desk where no systems seat is up or an alarm stays untaken, each rebuilt by the service from checked fields, and the reply that takes an alarm |
| `attribution_cache.py` | the attribution the service writes beside the turn rows, which any turn write invalidates |
| `auth_failure.py` | recorded sign-in failures: the next delivery first, then bounded resumes once the pool's sign-in is renewed |
| `caller_seat.py` | whether the process running qd is a seat's, an ordinary terminal's or uncertain: by its QD_SEAT and by its ancestry, read from /proc and matched against each seat's launch (the pid and start time of that launch's pane process); it authenticates no one |
| `carriage.py` | what a launch carries, and the byte checks on the final command |
| `carriage_plan.py` | the thread index pages, bounded by `carry_bytes`, and a fresh seat's whole handoff to itself |
| `check_outcome.py` | a check's bounded outcome, kept beside the proven marks |
| `cli.py` | the `qd` command: one verb per act, a proof line after every act, every reading as JSON |
| `compaction.py` | fresh starts after compaction: the threshold, the handoff, readiness and the transition journal. The journal preserves the seat's 24-hour refusal re-ask allowance across a proved successor. A reservation whose delivery hold expired with no start taking it gives way to the newer handoff on its systems seat's request in the ship's one form: the older hold's proof is bound when that handoff is posted, before its own hold can replace it, and committed only on that request's one clean answer at the exact end of its turn, by one rule its three callers share (the ship's own start, qd fresh and fresh-ready), on a saved proof validated whole; every counted check then requires that exact committed displacement (qd down's read-only verdict, a proof that would commit whole), a refusal never falls back to another route, and a failed save of the commit, before or after its record was replaced, is a terminal refusal of that request told to its issuer once on every path; keeping the older reservation whole as lapsed across the fresh successor. A reservation that stands against such an answer without that proof (live, taken, unreadable, or its proof lost before it could be bound) refuses it with its fixed word, whatever the queue reads, and releases nothing. A systems request with the refresh subject in another form than the one never counts. A displaced request is never a ship publication: not published from the journal, not attested, not a compaction reply. fresh-ready on a systems request arms nothing and adds no report, and says where its answer stands. |
| `control_confirmation.py` | a consumed control's continuation, kept by the request owner |
| `copy_state.py` | which installed copy runs a ship, read-only, for the CLI and the status path |
| `door.py` | the door: the one typing path, which clears, types, checks, submits and confirms at each speed; the wall the door reads |
| `unread_screen.py` | the screens the door does not type into even where it cannot read a crew seat's screen: plain signs of the kinds the ship names (a training, data, contributor or survey question; an upgrade offer, a plan, a subscription or a payment; a sign-in; a provider's new terms; an undo, rewind, delete or restore; a list of choices with no safe no), the one fixed reason that holds such a delivery for Systems, the reading of that reason by key (`sign_of`), and the digest that tells one list of choices from another without keeping its text (`list_mark`); no sign is sought in a program's own status rows or in the rows the same frame proves are the seat's own transcript |
| `drill.py` | the Drill: the all-hands exercise that proves the ship works |
| `drill_settlement.py` | bounded local evidence captured when the generated drill cannot settle a delivery |
| `durable.py` | a file replaced whole without forcing the write to storage; four fixed records keep a forced write: a delivery's first attempt, a refusal's quarantine, a compaction's transition and the journal generation floor; in a seat's folder, through `seat_files` |
| `endpoint_relay.py` | a jailed seat's one way out: the seat's model endpoint, relayed over a Unix socket into a jail that has no network of its own |
| `fleet.py` | the fleet: an index of the project's declarations, never another configuration |
| `fleet_post.py` | posts between ships: offered by the sender and fetched by the receiver, each writer in its own runtime. Export and service status share the candidate worklist while the complete Store and its routing evidence still match. Each transport or status pass shares one fresh observation of peer declarations. Offers, receipts, refusals and holds are read each time. |
| `tended_access.py` | a crew seat's commands on a ship its own ship tends: the verbs each role may call, the route that clears the seat's own selection and hands the command to the tended ship's own copy, the qualified actor that copy and its service prove again from the tender's declaration, and the tender's alert for a relation it cannot prove |
| `forward_post.py` | recorded forwarding routes from an old address; the original posts stay as they are |
| `fresh_handoff.py` | durable crew order, report and idle-break proof for a new conversation; an immediate start on a chosen pool only when the current pool is walled, and the same handoff staged on that pool when the current pool is open |
| `group_journal.py` | a group journal read for its terminal marker: one bounded regular file, reached without following a link, the same identity before and after |
| `group_post.py` | declared groups: a fixed fanout to the members, and one terminal notice |
| `handoff_refresh.py` | the one form of request for a crew seat's handoff (`request_text`), which a systems seat, the ship's threshold request and its record-size request all use, the ship's two known by their exact lead (`ship_request`); `qd refresh SEAT ORDER`, through the service: one fresh start of a seat on the handoff it posted in answer to the request ORDER, run once for a request and its handoff, each use recorded and shown in status. A refusal before start releases the matching delivery hold when the act can prove that it still owns the transition. A request not applied says the order's own outcome where another request acted or may act on it, and `qd refresh SEAT ORDER --outcome` reads that outcome from the records alone (`order_outcome`). |
| `human_wake.py` | the one fixed waking line for a human seat, through the door, once per watch. The delivery duty shares rechecked attempt results for the initial observation and its alarm. Wake admission reads the candidates afresh. |
| `idle.py` | the one live idle proof that relaunch, failover and selection share, and the move reading that lets a person's seat move past its own completed watch's waiting notice |
| `inbox_watch.py` | a seat's own inbox watch, its retained generation, native binding, and attempt and print evidence |
| `jail_end.py` | a seat's sandbox ends whole: its tree and orphans at the stop, a hold where they do not end, and the sweep of a stray sandbox |
| `launch_teardown.py` | qd's own record, written at a seat's successful teardown, that one launch's processes ended, tied to that exact launch; read only by the move past a previous launch's stopped notices |
| `jail_environment.py` | what an environment may hold, named once: the jail's allowlist, the unjailed panes' and the service's declared lists, the names of the proxy settings that an unjailed seat's launch carries, the pattern of names that look secret, and the launcher that starts each jail from bwrap's `--clearenv` |
| `key_launch.py` | the launcher that puts a pool's key into its program, on no process's command line |
| `key_proof.py` | qd doctor's proof that a key works, by one call to the provider that spends nothing |
| `keyfile.py` | the one file of API keys: where it is, whether it may be read, and what a pool's key is |
| `ledger.py` | the Ledger: turns, tokens, tool calls and machine use, by pool, seat and order; the service writes the Ledger, and every reading opens the Ledger read-only. CPU sampling evidence is stored atomically in a companion table tied to the same turn and reading. |
| `lifecycle.py` | the seat-transition claim that lifecycle acts and ordinary delivery share: an explicit act waits a bounded time for it, a delivery never waits |
| `local_engines.py` | declared local model units, checked on a 30 second cadence from systemd identity, health and metrics. Integral prometheus totals, including decimal and scientific forms, with no rounding. A stall stays alarmed until a healthy reading, and a media hold names itself. One restart is synced to disk, then the declared media reader must answer free, the same process must remain, and the reader path and card mapping must still be the ones the pass opened on. A card id is `GPU-` and a lowercase uuid, passed through unchanged. A ship that declares no unit is not watched |
| `render_lend.py` | serializes a local engine lend with watch restarts, bounds the idle checks in a private reader process, holds new work through drain, stop and explicit return, verifies health before release and reports held work and overdue renders |
| `render_card.py` | checks the declared GPU index and UUID, unit ownership and the identities of existing graphics-only clients, calls the media reader and requests bounded user unit stops and starts |
| `model_mismatch.py` | differences between a seat's observed model and the ship file, and one fixed notice to the systems seats for each |
| `signed_out.py` | a crew seat signed out on a subscription: observed from its standing alarm, bound to its launch, moved at the failover pass to another subscription it names, its hold named on the status line where none is open; the memory of each subscription it was observed signed out on, bound to that pool's credential file identity, never a destination until proved signed in again |
| `limit_dialog.py` | rechecks the current subscription dialog, settled record and delivery proofs and destination for a pool move under admission |
| `move_hold.py` | expiring idle observations and the service's decision stage at a wall, kept for display only |
| `resting_failover.py` | exceptional automatic subscription moves, proven usage eligibility and durable per-generation launch claims |
| `unit_hold.py` | read-only systemd user unit and timer evidence for the ship's optional resting subscription hold |
| `order_attribution.py` | the order a turn is charged to, from reply threads and timestamped evidence, never from prose |
| `pane_death.py` | a bounded, read-only status reading of the death evidence the service keeps for an exact pane launch |
| `pane_obstruction.py` | one small marker that names why the door held a paste, such as a pane too short |
| `pending_lifecycle.py` | journal retirement by the journal's writer, and the last exact join of a retiring launch |
| `overdue_mail.py` | a message an hour old for a person's seat: one notice to the systems seats and the desk, counted from its posted time, standing until a proved catch-up, and its status words |
| `door_wait.py` | a crew seat's door closed past fifteen minutes for reasons that clear by time while messages wait: one report to the systems seats, its clock unchanged by a change of reason, cleared only by an open door or a proved empty wait |
| `person_quiet.py` | a human seat's quiet time, from the seat's record, and one wake per readiness |
| `stalled_restart.py` | the explicit restart of a seat whose open turn has stalled (`qd restart SEAT --stalled`, and the desk's `qd recover` restart step): the measured step bound at filing, decided once at first handling, read again at the stop under end_proof's named exception, resuming exactly the same conversation, one act per launch and step, an uncertain outcome shown and never repeated |
| `stalled_turn.py` | a person's seat whose open turn has had no new step for `[ship] stalled_turn` with its inbox watch off: the service's kept fact of turn progress, dated by the reader's own last measured step where it gives one (Claude's `claude.Progress`) and by the digest of the turn's state otherwise, marked unread from a failed reading, the status line's words and the one alarm report, which starts nothing; a turn whose open call is its program's question to its person reads as waiting on that person, never as stalled (the status line's needs-a-person words, the screen read second, a contradiction reported in words of its own) |
| `post.py` | Post: orders, reports, questions, answers and acknowledgments as immutable files; the store, the inbox, the attempts and the watch. The delivery duty can share candidate history while a complete same-pass inventory remains covered. |
| `file_watch.py` | current watch fallback evidence and fixed diagnostics for private status |
| `inotify_pressure.py` | bounded kernel inotify instance-limit read |
| `post_append.py` | watches one local filing and verifies its inbox and delivery reads against the last complete store inventory |
| `post_index.py` | disposable metadata index for exact post references and recipient inboxes |
| `post_lookup.py` | optional bounded candidate reads for ordinary reply references and threads |
| `post_dir.py` | every path under `runtime/post` opened folder by folder, so that a link is refused by name and never followed |
| `post_message.py` | immutable message JSON, local display metadata and the envelope the message is typed in |
| `post_timer.py` | stage and file a local timer label beside its exact order and read it by name |
| `post_output.py` | byte and line bounds for post tool output and UTF-8 partitioning at line boundaries |
| `post_reads.py` | receipts for a seat's complete `qd thread` readings, with bounded progress for numbered parts of one snapshot |
| `post_retirement.py` | scoped locked checks of quiet post selections and a fresh whole proof for moves, with finished delivery evidence retained in batches that every reader still resolves |
| `retirement_gate.py` | a completed retirement sweep may wait; its certificate never permits a move |
| `retirement_proof.py` | read-only launch, trusted thread and native input evidence for individual retirement attempts |
| `post_threads.py` | thread indexes, complete thread text, and bounded numbered output for `qd thread` |
| `operational_notices.py` | status notices from ship-local tools, with bounded data, expiry and writer identity checks |
| `grading_panel.py` | the grading round's panel mark as one fixed operational alert: no hand on the panel, panel state unreadable or stale, never the file's text |
| `presentation.py` | published operational text and whole status, independent service liveness, local model start delays at display time, stale age and bounded fallback to current facts. Supplies no lifecycle, receipt or usage evidence |
| `procstat.py` | the states `/proc` gives a process that has exited, each read as ended |
| `process_tree.py` | the final-boundary proof, for a person's wall move alone, that no background work of a launch still runs: two whole stat-only observations of the process table, the program's only live descendants its registered inbox watch and that watch's shell |
| `program_holds.py` | timed program holds, which keep a seat's automatic moves on its current program until a set time: their runtime records and their lines |
| `launch_stages.py` | the executables one launch's pane passes through before its program (the shell tmux runs, the start gate's interpreter, the env the gate execs, a key launcher), recorded at its start before the gate's 'go', once the pane process is its known shell or gate (its server's fork and the session's own shell before that are never taken), from the launch's own gate command and that process's environment and working directory read then, as device and inode only, bound to that launch, any earlier route removed first; what a release move's proof waits through |
| `program_rollout.py` | verified release selection, same-conversation moves and returns, canary continuation and review, participant and fresh-only readiness, promoted route approvals, closed-wave catch-up and reviewed recovery |
| `program_use.py` | each program's current activity, and its last use bound to saved launch evidence |
| `push_reminder.py` | after a push of `main`, seen on the local tracking ref alone, one order twenty quiet minutes later to the seat that `push_reminder` under `[ship]` names, where one is declared, to read the hosted runs of the pushed tips |
| `raise_ship.py` | a template ship, declared after the person approves its exact proposal, including a shuttle's raising desk |
| `raise_design.py` | the tender-owned raise, the design forum's and a shuttle's from a crew ship: proposed by its tender's one desk in a human session, binding commissioner (a shuttle's optional), subscription or local pools and the tender's pins, staged and verified before its crew starts |
| `raise_desk.py` | a review forum, or a shuttle on its tender-owned route, raised by its tender's desk on the operator's word: the switch for registered review kinds and that shuttle route alone, the live proof that the command runs under the desk's recorded launch and pane, the desk's own decision record, reused only to resume a matching folder, and the start grant that lets the raise's own installed `qd up` start the ship it declared |
| `raise_notice.py` | every raise seen: the order that told the office's desk of a crew qd raise started, kept beside the raise's records; the status line names the raise while that order is open, and the desk's report on it clears it |
| `receipt_refresh.py` | the service's progress through one closed-record receipt pass per framework revision |
| `recovery.py` | one native continuation after a proved thinking exhaustion, through the door's journal |
| `release_chain.py` | the one shared journal per program that gates a release's counted test on its exact, complete rehearsal and clean teardown: one rehearsal and one counted attempt per digest, holds for review, no wiring or publication of its own |
| `release_daily_rehearsal.py` | one daily rehearsal of a verified release on its chain record and no further (`release_chain.advance` with the rehearsal ceiling; disabled, nothing calls it yet): the look's own clock, nothing while the batch is attempting, a hold on any earlier live attempt of the candidate, manual or daily and under any key, the report to the recipients the caller names by an intent saved per recipient and read back exactly, one notice for each hold whose every reason the delivered report does not state, and the saved result, its report.txt bound by the rehearsal's own renderer and its pool proved signed in throughout, translated into the chain's fields |
| `release_diagnostic.py` | one approved diagnostic observation of a candidate whose single ordinary rehearsal is spent, by the operator `[release_diagnostic]` declares and only on its approver's message named by exact id: the spent claim and its run's receipt pinned by bytes (four left counts 0, the named settled keys True), the current verified candidate, the installed copy and the reviewed script checked apart, every binding checked again under its lock with the ship file read again, one reservation published before the script by the release journal's writer (exclusive, read back), its folder and that folder's entry synced by the journal's folder sync; the script's contract: one launch check right before its real launch (consumed even when it fails), one gate (LiveGate's own, admitted once after that check, the clock read again at admit and each paid input), its teardown free past the cutoff; a closed record on every path it survives, 'clean' only with a passed launch, an unchanged fence, four zero counts and an end in time, else 'held' with its reasons; status only reads, and reconciliation of a positively identified interrupted run removes nothing and never clears the spend |
| `release_discovery.py` | shared publisher polling schedule, daily claims, bounded downloads and release state files |
| `release_qualification.py` | disposable qualification runs, bounded case evidence and exact eligibility receipts, including one attempt inside a publisher batch's claimed day |
| `release_quiet.py` | a sync, and a copy recovery that may stop a running service, holds every release source's poll lock and the qualification thread's attempt lock before it stops the service, all at once or none: a running look is waited for within its bound, none begins meanwhile, and at the bound nothing is stopped and a pending journal is kept |
| `release_rehearsal.py` | the uncounted rehearsal of a verified release beside another: both bundles and the code bound by identity, the account-free start and the live turns in private disposables, cleanup proved on every path, the ship's state fenced, structure-only evidence and the report; one live attempt per candidate digest and key, the key framed over the installed copy's proved bytes of the program's record readers, the code its verdict rests on and every harness module that code imports (a mend outside the key, in the service for one, reopens no release by itself), the attempt from before keys bound to its saved result and read at its commit from git, never run, a cut spending its key, and only a manual rehearsal using a changed key |
| `release_retest.py` | decides whether a reviewed reader correction can use the original eligible batch, joins native history to durable claims and records one spend per artifact and corrected contract under the program lock. No callers or launch of its own |
| `relaunch_intent.py` | a relaunch the service makes as one section a stop waits out: its intent written and a line logged before the down, a line after the up, and an intent a killed service left finished once by the next service, or said on the status line |
| `refresh_attempts.py` | counted fresh-start attempts: one bounded outcome per filed attempt, written by the service, read by `qd fresh SEAT --outcome`; a refusal's first refusing check in fixed words, and the one report, saved with the outcome and posted under its saved id, that tells a seat its own request was refused |
| `refused_fresh.py` | a refused fresh start of a person's seat, kept with its launch, moment and fixed reason class while that launch cannot hear, and its status words |
| `request_answers.py` | a request's answer file: read whole by its own waiting client, removed only while its name still holds the file that was read, and listed by `qd status` for the last hour without its text |
| `request_queue.py` | one owner for queued seat requests, their visible waits and their answers |
| `resources.py` | the framework's resource files, for packaging and `qd sync` |
| `retry_caller.py` | who may take a release check's reviewed retry: an operator shell, or the seat declared `first-officer` running in its own session as `qd post` reads a sender (QD_SEAT unset gains nothing), the captain's review still required; each act appended with its caller and outcome to `runtime/program-releases/<program>/retry-callers.jsonl`, outside every attempt's files, a failed line before the act taking nothing and one after it never replacing the act's own answer, code or exception, with a content-free status alert once its process has ended, paired by the invocation's whole identity and cleared only by its own outcome or an explicit settlement (`qd release-settle-claude-retry`, an operator shell or a systems seat, on what `claude_qualification.settlement_finding` proves under the attempt lock); the reviewed publication and its revert (`qd release-publish-claude-reviewed`, `qd release-revert-claude-publication`) admit and record their acts the same way, in `publish-callers.jsonl`; `operator_only` is the same reading for the commands taken from an operator shell alone (a release move or catch-up, a route qualification, an authorized qualification, a wave's review): no QD_SEAT and no seat's session is the operator, anything else a seat |
| `seat.py` | the Seat: one program in one tmux pane under one role, and its lifecycle: up, down, restart, fresh and a move to another pool; its launch record read whole, and the pools it may name |
| `seat_exit.py` | the service's first observation of each ended launch and its one Systems alarm: for a crew seat declared up (crew_exit's scope), one alarm bound to the launch for an unplanned end, open order or not, unless the ship's server is not proved alive; for every other seat, the status and Systems alarm for an unattended order |
| `crew_exit.py` | one automatic relaunch of a crew seat declared up after an unplanned end, on its own service step after the delivery pass: only on its published alarm and evidence read again under the seat's lifecycle claim, charged in `runtime/recovery/crew-exit/` before any effect, never repeated, every hold respected, a whole server's loss left to `server_recovery.py`; the successor read under that claim, and its own loss within ten minutes stopped across restarts |
| `seat_files.py` | writes into a seat's folder, its home included, that never follow a link its jail could have planted: each folder on the way opened without following, and made so, a temporary renamed over the name, a link refused on an append, and a read that feeds a write reading a link as nothing and refused past 4 MiB |
| `seat_home.py` | a seat's home kept to its owner alone: made 0700, and at every launch proved an owned real directory and mended to 0700 through its own descriptor, an absent one refused where the launch expects it built |
| `seat_migration.py` | the move, once per seat: the files the service once kept in a seat's own folder taken into its trusted folder only where live state confirms them, the rest set aside unchanged in the evidence |
| `seat_command.py` | the exact `qd` command a seat is told to run, shell quoting included, shared by the brief and the record readers |
| `server_recovery.py` | a ship brought back when its own tmux server has gone: only when the server is proved gone, at most twice in an hour, and through `qd up`'s own path; a seat whose records show it was being taken down (a retirement record in any form, a refused relaunch, a held sandbox) is left down, said once, and settled by the ordinary retirement |
| `service.py` | the service: the ship's one long-running process, not a seat, which renders inboxes, delivers, writes attempts, answers requests, the quick ones in short bounded turns between its other duties, re-briefs seats, writes the heartbeat and alone writes the Ledger |
| `service_inbox.py` | selects inboxes affected by a proved post change and verifies the projection, outputs and received-tail deadlines |
| `status_worker.py` | one isolated status collector and its bounded exchange with the service, which alone publishes current readings: a reading older than a publication may be is dropped and its warm collector kept for the next, and only one hung past a wider bound is closed |
| `status_work.py` | one status reading's counted work, a fixed bounded vector of whole numbers (prepares, collections, steps, post refreshes, door seats, record requests, memo hits and kept and unkept loads as the service's memo sees them, export worklist deltas), returned with the reading and charged once to its request's bucket in the minute's summary, with the coalescing rules a post-only reading falls under; physical opens and bytes stay uncounted, since counting them would move every reader stamp |
| `service_status.py` | cheap change hints and bounded comparison of quiet wake, failure and stall observations for status publication; the ship file sets unchanged refresh, thirty seconds by default; never delivery evidence |
| `service_projections.py` | per-pass counts of parent projection cache decisions in four service sweeps, with bounded repeat and eviction evidence |
| `service_sample.py` | `qd service --sample SECONDS` asks the running service for one bounded main-thread sample. The worker folds code locations into counted stacks and publishes one evidence file with revision, pass count and its own CPU cost. |
| `service_timing.py` | one numeric summary per minute: pass count, duty totals/maxima, status modes, resting time, inbox Store replacements and body reads, export worklist reuse and classification deltas by caller, and finished projection counts |
| `service_wait.py` | directory arrival notifications for service rest and drill settlement, a ten-second quiet pass floor, and ship-tick fallback while pending or watcher coverage is unproved |
| `setup.py` | guided setup, which asks Git for a usable identity before it writes anything, with one replaceable boundary for every machine, account and live operation |
| `setup_answers.py` | one answer resolver for setup's conversation, flags, file and summary edits |
| `setup_proposal.py` | read-only setup discovery, and the one renderer of a proposed ship |
| `setup_save.py` | freeze the proposed office and crew files, compare the proposal code and verify each save |
| `ship.py` | the Ship: `ship.toml` read and checked, with its kind, sessions, pools, seats and groups; the line editor that `qd set` writes with; the runtime's fence |
| `program_bundle.py` | digest a program bundle's selected entry and complete file tree, and stage the same verified layout on another ship |
| `shutdown.py` | the service's stop at a durable delivery boundary, held through a relaunch section (`relaunch_intent.py`), the stop's own observations (signal, release, unwinding, a long hold), handed to a writer thread of their own for the service log, the standalone service's direct exit after a complete stop (its gates, the lock released legacy then primary as its last act, and one fixed-word `stop-exit-refused` row on every declined exit), and read-only diagnosis of unresolved startup delivery evidence |
| `stop_barrier.py` | a service stop's process identities, retained until every exit is confirmed |
| `barrier_settle.py` | `qd service --settle-barrier`: an unreadable stop barrier moved aside unchanged, only when no service, scope member or QD_SHIP carrier of the ship runs |
| `delivery_boundary.py` | `qd service --settle-delivery`: a delivery pointer the next service cannot resolve, moved aside unchanged once the old owner is proved stopped; an in-flight journal it names is held uncertain, a wake by its episode, and a cancelled or delivered wake is not held; the mark is forced to disk before the move |
| `standing.py` | standing orders: the laws, the ship's orders, the cards and the brief every seat reads |
| `brief_change.py` | a change to a seat's brief wakes no seat: the brief last told each seat, and the head of changed lines its next message carries, bounded; the editor of a commit not told of its own edit |
| `start_attempt.py` | a seat's start as one attempt in its trusted folder, with one decision, 'go' or 'cancel', made by a link so that the first is never replaced: the newest attempt named in `latest`, every earlier one settled before a start, and those settled for good removed once a newer one has its 'go' |
| `start_gate.py` | the first program a seat's window runs: it waits for its attempt's decision and, on a 'go' that names its own pane, process, start and launch, becomes the seat's program in the same process, with the environment its command file names for an unjailed seat (its launcher's proxy settings); on anything else it removes that file, exits and starts nothing |
| `structure_outcome.py` | read-only proof of an ended turn, and one completed service pass of report grace |
| `tended_sync.py` | `qd sync --tended`: the commit the tender's own service runs, read once, brought to each proved tended ship through the single-ship installer at a quiet moment proved from that ship's own evidence, including watch's measured background reading when only the record's tool state is unknown, with its tested program pins, a reconciliation of each seat's saved launch with the pin of the program it runs (one strict, resuming restart filed per seat, launch and digest), and its own doctor's verdict; a busy or uncertain ship is left as it is and named, and the result counts what is still to do |
| `tended_pins.py` | a tender's tested program pins carried to a tended ship: what check evidence can attest, the executable staged and verified by its digest, a carried record of the tender's check, and the declaration written last at a quiet moment; a ship's own pin without matching tender evidence named and kept; `admitted`, where admission and rollout meet it |
| `tended_copies.py` | each tended ship's running copy against its tender's: the git ancestry of each pair of commits, and the time a proved older ship was first seen behind, kept by the tender's service so the tender's private status can name it after one continuous hour |
| `sync_all.py` | `qd sync --all`: every ship of the project synced in turn through the single-ship installer, the default ship last, stopping at the first failure |
| `thread_context.py` | open-thread context, with incoming carriage kept apart from outgoing explanation |
| `tmux_socket.py` | creator evidence and serialization for the ship's private tmux endpoints |
| `unconfirmed_alert.py` | the alarm for a seat whose earlier launch left a delivery unconfirmed, raised through the common alarms |
| `watch.py` | the Watch: a seat's activity and door, and the status line |
| `watch_absorption.py` | joins accepted inbox watch output to its completed native task for a passive status alert |
| `watch_broker.py` | a jailed seat's inbox watch, kept by the service on the seat's behalf, so that nothing under `runtime/post` is writable inside the jail |
| `watch_marker_retirement.py` | finished inbox-watch generation markers moved, unchanged and under their own names, from `runtime/post/attempts` to `runtime/post/retired/watch-markers` once no reader can consult them, in passes bounded in markers and time that resume from a cursor |
| `write_bound.py` | the write-bound alarm: a jailed seat whose writable folders pass their bound, walked by descriptors in a thread of the service's own, has its jail killed and is held down until a person's word for it |

### Under `src/quarterdeck/harness/`

The adapters, and the harness modules that the `harness/` table does not list.

| Module | What it holds |
| --- | --- |
| `base.py` | the `Harness` interface: everything an adapter knows about one program |
| `antigravity.py`, `claude.py`, `codex.py`, `grok.py`, `opencode.py`, `pi.py` | the adapters for Antigravity, Claude Code, Codex, Grok, OpenCode and pi |
| `key_limits.py` | a provider refusing a key for spend or rate, in the forms measured on the real programs |
| `key_prices.py` | what a turn on a key costs where the program states none: the pool's price or Anthropic's list |
| `key_routes.py` | how each program takes an API key at launch: a table of names, never a value |
| `fake.py` | the fake harness adapter, the reference implementation of the interface; the fake program writes back the launch's startup token once the program has drawn a first screen; a launch carrying it is watched until that token and a whole first frame show (`synthetic_start.py`), while a real program's launch keeps its own short watch |
| `after_turn.py` | a read-only check for the handoff refresh: whether a seat's record holds anything after the row that ended the turn its reader proved ended, read back from the record's end within a byte limit |
| `antigravity_models.py` | exact Antigravity scope facts; a model's name alone establishes no quota membership |
| `antigravity_program.py` | Antigravity launch, version probe and `/usage` command by the verified single-member bundle in `[programs.antigravity]`, requesting updater suppression in the environment, with no fallback to the PATH |
| `antigravity_release.py` | dormant Antigravity staging from the updater's own manifest, over a bounded fresh curl transfer confined to its two fixed URL forms: the archive's SHA-512 checked before it is unpacked, bounded tar.gz unpacking into a read-only bundle whose tree must equal what was unpacked, a 24-hour source wait, rereads before the test and the move, where a direct absence is confirmed only by a whole comparison a minute later, daily recovery of missed checks and a separate 24-hour publication watch that keeps the listing apart from the object; the measured layout, one executable `antigravity` at the archive's root and nothing else, is its default; a previous copy may also be a local baseline, the installed bytes retained under their own path form and verified with their immutable receipt, a prior only |
| `antigravity_baseline.py` | dormant tools that place a local Antigravity baseline, run by hand with `python3 -I -m` one ordered step at a time and never by qd, a schedule, a subprocess or the network: the installed file read through its own folder's descriptor, which is never listed, without following a link or touching its access time, streamed with its hash into a fresh private file, read back, made 0500 in a 0500 folder of its own and renamed without replacing anything, its identity and its folder's stat compared before and after; the comparisons before the proof and before the declaration, one bound reading each, recorded line by line, a held change passing only on an explanation of that very change; the proof records kept, counted only for the expected bytes at the member's own path after the latest first comparison, never on the operator's copy; and the receipt written last, read later against the records it cites |
| `check_evidence.py` | bounded tool evidence from a check's own pinned record, never a receipt |
| `claude_background.py` | Claude Code's Bash background tasks, private task notices and measured restart sequences |
| `claude_children.py` | Claude Code's measured subagent records and task notices joined to their root Agent call, with child reads excluded from parent projection counts |
| `claude_opening.py` | a measured Claude restart's opening as the launch journal keeps it (its digest and literal version, never its text), written only for a resume of the joined record's own session (`ClaudeHarness.restart_opening`) |
| `claude_held_box.py` | Claude's exact-edge word-wrap rules for complete and held drafts |
| `claude_prompt.py` | Claude's permission prompt read twice by the door: the one auto-block countdown row that may tick between the two reads |
| `claude_limits.py` | Claude's native allowance fields, model families and safe shape diagnostics |
| `claude_extra_usage.py` | timestamped refusal metadata, status and doctor wording, and durable private Desk notices |
| `claude_sign_in.py` | Claude access and renewal evidence for login alerts, usage preflight and resting subscription identity |
| `codex_sign_in.py` | the Codex pool's sign-in, read narrowly from its own auth file (no link, this user's, mode 0600, bounded; only the access token's end decoded, in memory) into the shared sign-in evidence and words |
| `private_group.py` | whether a group is this user's own private primary group, proved through the system's own lookups while the name service answers from local sources alone |
| `sign_in_readers.py` | which adapters read their pool's sign-in through a protected reading of their own file, and that reading |
| `claude_screen_forms.py` | Claude Code's measured startup and transcript stops and empty retry hint for the door and launch check |
| `claude_statusline.py` | Claude Code's default footer, run as a standalone standard-library script |
| `claude_record.py` | guarded streaming Claude JSON lines, bounded retained native evidence, raw prefix proof and projection lookup observations |
| `claude_watch.py` | recorded watch output for attribution and the exact native task artifact for passive status |
| `closed_record.py` | whether a payload is absent from a closed launch's record |
| `codex_editor.py` | Codex's measured whole-composer wraps for the door: curly quotes on 0.166.0, and 0.177.1 compared first fit on its pinned line-break table |
| `codex_linebreak_0177.py` | unicode-linebreak 0.1.5's classes and break walk, as Codex 0.177.1 pins the crate, ported from its lib.rs over its own tables, with textwrap 0.16.2's word boundaries; unavailable, and holding, if a digest does not match |
| `codex_linebreak_0177_source.py` | the crate's tables.rs and shared.rs byte for byte, with their digests and the crate's, written by tests/generate_codex_linebreak_0177.py from the crate rust-v0.177.1's Cargo.lock pins |
| `LICENSE-unicode-linebreak-0.1.5` | the Apache License 2.0 under which unicode-linebreak 0.1.5 is published, its own LICENSE file byte for byte, for the two files `codex_linebreak_0177_source.py` carries; the crate holds no NOTICE file, no copyright line beyond the licence's unfilled template, and no Unicode notice |
| `codex_screen_forms.py` | The crew’s plain 0.180.0 initial composer and first draft at 318 by 71 and 319 by 77, and working and finished forms at 318 by 71 alone. None supplies a background witness. Only on the retained 318 by 71 layout, the reader omits the editor’s cursor row beneath an inline message whose last line exactly fills the box. Where the retained composer declines, the same one decision names the measured condition that failed (`CREW_180_CHECKS`), which the door keeps for that capture alone, for a readiness wait's line. Codex's measured provider-wait menu, bound to the launch and read by the door; a new launch's start-up animation over the empty composer, which the door reads as starting within the launch's start-up bound, never as text in the box; and 0.177.1's empty rests at the crew's size (319 by 77): the plain one, the framed one after a short answer that the record's last reply proves, and the plain one under an earlier incoming list item that one completed input proves, each witnessed by the door from its own pane and launch, which idle reads only beside an otherwise idle record to settle an unknown tool state to nothing; `activity_class`, why an empty box's activity was unknown, from the rows above the composer: the door's single delivery after a proved closed turn yields only to interrupt markers in unequivocal history prose or to no sign at all, each named by fixed words for the watch (`activity_unseen`, `UNSEEN_LABELS`, through `capabilities.activity_unseen_reader`); and 0.180.0's background row at its measured rests, read relative to the composer: at 80 by 50 (initial, counted and ended forms), whose count the door captures as not working only on its own 0.180.0 launch and pane, and at the crew's 318 by 71 and 319 by 77, where every form reads only through that capture, with the pane read afresh after it (the door's `_fresh_pane`) so that a frame captured across a resize holds; read by the adapter's `background()` through `capabilities.background_reader` |
| `codex_program.py` | Codex launch and version probes using the verified package bundle in `[programs.codex]` |
| `codex_release.py` | the Codex package bundle's bootstrap, the daily batch that discovers, verifies, unpacks, publishes read-only and qualifies a signed release, the operator's one-use qualifications and the First Officer's reviewed second check of a scheduled hold, and the one remover of a read-only release tree |
| `codex_signature.py` | the Codex release signature: the pinned verifier and trust root, the exact signing identity read from the bundle, the held folder the verifier is given by its ordinary path, and the network-less bwrap frame it runs in |
| `transcript_rows.py` | the rows of an unread frame that the same frame proves are the seat's own transcript, never read for a sign (`unread_screen`): measured for Codex alone, as history cells above a whole bottom pane; every other row, and every other program's, is read as before |
| `codex_cases.py` | the fixed Codex qualification cases on one bounded ordinary order, and the contract that binds them |
| `codex_admission.py` | disabled verification of separately claimed Codex qualification and ordinary check evidence |
| `codex_collection.py` | disabled collection of ordered synthetic observations for one fresh Codex check |
| `codex_proved.py` | disabled adapter connecting synthetic Codex observations and JSON verifiers to the release chain's counted and ordinary checks |
| `claude_rehearsal.py` | the registered offline Claude rehearsal adapter, verified release bindings, geometry, signed-out first screens and refusal of live requests |
| `claude_bounded_rehearsal.py` | the dormant Claude rehearsal contract, claim and time limits, two-sided verdict, recovery and report delivery |
| `claude_daily_dispatch.py` | dormant dispatch of an original verified Claude look through rehearsal, outstanding owner checks and report-only recovery |
| `claude_rehearsal_expiry.py` | original discovery, journal and delivery checks before a newer verified Claude release can close overdue work |
| `claude_rehearsal_identity.py` | the original Claude discovery and installation binding, declared recipients, disposable copy proofs and verified entry hashes |
| `claude_rehearsal_launch.py` | one fresh local launch inside a leased copy, verified private pin, empty composer, open door and bounded check for unexpected records |
| `codex_rehearsal.py` | the Codex adapter of the uncounted release rehearsal: the fleet's geometry, the account-free start under the offline frame, the fixed tool turn (whose probe starts the seat once and passes the live gate before its paste) and one plain turn, every fixed case on its own, the record and screen read into structure, and the observations, unknown where their evidence is not whole on both versions |
| `rehearsal_jail.py` | the offline frame every rehearsal adapter's account-free start runs in (bwrap: no network, its own process and session, read-only system and program, only its own place writable; a missing bwrap holds, never a fallback), and what such a start ran, by path, device and inode |
| `codex_qualification_diagnostics.py` | bounded structural observations and private masked final frame for an unclassified Codex qualification hold |
| `codex_rollout.py` | the manual Codex release pair, native move and return evidence, and owned rollout continuity |
| `opencode_cases.py` | fixed ordinary OpenCode qualification cases and the input limits bound to their contract |
| `opencode_digest.py` | dormant OpenCode 1 comparison of two platform archives, generated two-route handoff and exact-version watch with injected storage and publication callbacks |
| `opencode_program.py` | OpenCode 1 launch and version probes using a verified executable or bundle |
| `opencode_release.py` | OpenCode publisher verification, candidate staging and local-route qualification |
| `opencode_rollout.py` | OpenCode launch and record continuity checks and native witness requirements |
| `opencode_staged.py` | dormant OpenCode batch binding, separate local route claims and independent readback of evidence |
| `pi_editor.py` | pi's measured curly punctuation wraps in the whole composer, for the door |
| `pi_release.py` | a disabled offline check of one standalone archive: both publisher digests must match the compressed bytes before a member is read, file bytes are hashed in chunks inside finite bounds taken from the measured layout, and a supplied label is not publisher signature verification; `offline_checked` does not admit a release, and the receipt says the TLS-only check does not include cooling or a digest recheck |
| `allowance.py` | the Codex status request for a verified release, with a read-only subscription and a dated, normalized response |
| `codex_usage.py` | Codex usage windows, from one snapshot dated by its record event |
| `compactions.py` | a complete snapshot of the current record and its work frontier, for fresh readiness |
| `grok_models.py` | Grok's model selection diagnostics and its cached model list, read only |
| `grok_notice.py` | an information-only inventory of the hooks, MCP and LSP that a Grok workspace declares |
| `grok_record.py` | Grok's native ACP update stream, read through the shared JSON-lines walk |
| `grok_release.py` | dormant Grok Build staging, 24-hour source wait, daily recovery of missed checks and separate 24-hour publication watch |
| `grok_screen.py` | Grok's fullscreen composer, measured with and without color |
| `grok_usage.py` | Grok's own ACP billing reader, with no provider HTTP client and no token handling |
| `grok_workspace.py` | Grok's native folder trust for the whole repository |
| `version_reading.py` | bounded program version commands and evidence tying their result to the selected executable |
| `reader_stamp.py` | reader identities derived from files, independent of where Quarterdeck is installed |
| `reading_scope.py` | one reading's own cache: a program's record that has not changed is read once within that reading, and nothing is kept beyond it |
| `service_scans.py` | the service loop's context for background record scans and deferred reads |
| `release_sources.py` | adapter registry for source proof and waiting, release discovery, qualification, rollout, rehearsal (with each rehearsed program's verdict set, which its live attempt's key frames) and expiry, plus commands for reviewed retries and settlement, and the qualification thread's attempt lock that a sync holds |
| `thinking.py`, `opencode_thinking.py`, `pi_thinking.py` | the proved controls that turn a model's thinking off and back on in OpenCode and pi, and the values and checks the controls share |

### Under `ships/`

Each template holds a `ship.toml` and an `orders.md`.

| Folder | What it holds |
| --- | --- |
| `drydock/` | fake seats, one in each kind of session; the tests and the drill run here |
| `default/` | the smallest crew on real programs: a desk, a captain and an engineer; copy `default/` for a ship of your own |
| `forum/` | a lead and independent reviewers, with `roles/lead.md` and `roles/reviewer.md` |
| `shuttle/` | a captain, an engineer and a first officer for reviewed and signed missions, with `roles/`, a `README.md` and `mission-record.md` |
| `office/` | the template for the project's separate office, with `roles/desk.md` and a `README.md` |
| `<yours>/` | a ship of your own, a nested repository that the project ignores: `ship.toml`, `orders.md`, `roles/`, `harnesses/`, `homes/` and `runtime/` |
| `*/runtime/` | a nested repository with no commits: the fence around a ship's state |

### Under `tests/`

| Path | What it holds |
| --- | --- |
| `unit/`, `contract/`, `integration/` | the tests |
| `fixtures/` | each program's native forms, ship files and the other fixed inputs the tests read |
| `testrun.py`, `testrunner/` | the repository's own test tool, standard library only |
| `turn_parity.py` | offline turn parity of a ship's records under two copies of the code: one pinned snapshot (the ledger and any SQLite record by the no-write snapshot, every record the ledger names with a seat, each read by its proved program, regular files only, no link, sign-in, key or message content, the people's records only with `--people`), each code's own reader and order attribution under a version label, numbers and identifiers only; `unit/test_turn_parity.py` its generated cases |
| `hand_evaluation.py` | replays screened hand orders, scores work and report form, rescores saved receipts offline, and exports shuffled results for grading |
| `hand_evaluation_scores.py` | reads bounded report formats and compares complete answers with expected values and order |
| `testrunner/selection_check.py` | compares saved run selectors with reviewer-supplied test files |
| `testrunner/selection_imports.py` | traces local import dependencies across both revisions without loading their code |
| `testrunner/selection_inspect.py` | identifies whole test files that read changed source through `inspect.getsource` without executing the tests, and requires the reader stamp test when a change touches a reader or attribution stamp set |
| `testrunner/selection_preview.py` | compares supplied lists against likely affected tests and writes the advisory `select` outputs |
| `testrunner/source_map_plugin.py` | disposable observer installed in a measurement environment only, recording source paths per test and phase |
| `testrunner/source_map.py` | relates observations to ordinary collection and terminal reports and validates measurement pairs |
| `testrunner/source_map_review.py` | times separate comparison runs and reports observed dependencies, additions and unknowns for review |
| `testrunner/standing.py` | groups of standing tests and how fast and named runs include each file once; the Claude-only standing files and each run's record of them |
| `testrunner/headroom.py` | bounded host and ancestor capacity readings and interval arithmetic |
| `testrunner/quiet.py` | reserved whole-run admission, capacity evidence and wide trial stop rules |
| `testrunner/builder_checks.py` | `run --builder-checks`: a builder's run refused at admission, in fixed words naming the check, unless the machine is quiet enough; during the run, the newest builder run stopping itself when disk runs low |
| `testrunner/builder_survivors.py` | checks for surviving processes after builder retirement and records the verdict in `cleanup.builder_survivors` |
| `testrunner/run.py` | one run of a clean committed target, in fresh scratch the run owns |
| `testrunner/gitops.py` | Git as the authority on what is tested |
| `testrunner/environment.py` | the run's environment: the caller's own, less what changes where the target is imported from or how Python, pip, pytest and git start |
| `testrunner/scratch.py` | a run's working storage; durable evidence stays in `.testruns/results` |
| `testrunner/clean.py` | a change's registration, a run's retirement and recovery, `clean`, `keep` and `release` |
| `testrunner/evidence_plugin.py`, `testrunner/evidence.py`, `testrunner/report.py` | the events and session layout a run records, what the events prove, including collection intervals and setup, call and teardown totals taken from events already recorded, and the result and report a run leaves |
| `testrunner/schedule.py`, `testrunner/order_plugin.py`, `testrunner/durations.json` | how a run hands its tests to its workers: one shared queue, the longest known files first, then those the catalogue does not know; the order plugin a run installs (and ci.yml, through `install-order`, into its own `.venv`), and the catalogue of seconds per test file it orders by |
| `testrunner/sessions.py`, `testrunner/servers.py` | the records of a run's session containers and private tmux servers, and the servers' bounded shutdown |
| `testrunner/usersite.py` | the ordinary interpreter's user site, made visible to the run's environment, nested CI runs included |
| `testrunner/jail.py` | `run --jail`: every step that runs the target's code runs inside bubblewrap, a jail built by listing what goes in |
| `testrunner/owned.py` | measuring and removing a tree the tool owns, never following a link, never crossing a filesystem, and refusing what is not this user's |
| `testrunner/procs.py` | which processes belong to a run: this user's, in the run's own process group or using its folder; one that cannot be inspected is counted as such |
| `testrunner/socket_paths.py`, `testrunner/socket_roots.py` | the length a test socket's path may have, and the short private folder under `/tmp` that holds a project's test sockets, named from the user's id and a hash of the project's path, with its sweep once the project is gone and the read-only check that an inherited socket folder lies in such a root of this user |
| `shared_install.py` | worker-local, immutable wheel and install fixtures; a test that changes an install clones its own |
| `sender.py` | how a test posts from no seat's session: as the person at a terminal (the probe stood in, or a pseudo-terminal made a child's controlling terminal), or as a seat by its `QD_SEAT` |
| `authentication_shapes.py` | a measured Claude API-error envelope, with invented text, paths and identities |
| `screen_standins.py` | stand-in hands for the pull-request screen's tests, holding no planted case and no corpus, so a fast test may use them |
| `integration/test_pr_screen.py`, `integration/test_hand_screen_records.py` | the pull-request screen and the hand-transcript retirement on the screen's planted cases, run on Claude alone (`standing.CLAUDE_ONLY`) |
| `integration/waiting.py` | `wait_for`, a condition polled until its deadline, and `attached_client`, which owns a terminal client, keeps the client's whole output and retires the client's own command group |
| `unit/test_attached_client_retirement.py` | real-process cases of retiring an attached client |
| `unit/test_ci_lane_options.py` | CI selection, command and declared disk-layout cases |
| `unit/test_testrun_shared_queue.py` | the shared queue's pytest arguments, the order it gives the tests, the catalogue's checks and building, its install and `install-order`, and the timing a result records |
| `unit/test_ci_workflow_command.py` | ci.yml's pytest command against the CI layout's argv, equal once the local executable, the evidence plugin and the targets are set aside, with each kind of difference caught; the step's install before pytest |
| `unit/test_testrun_ci_ordered.py` | the retired `--ci-ordered`: its refusal, and the CI layout ordering by itself with nothing experimental left |
| `integration/test_testrun_shared_queue.py` | real runs of the shared queue on generated tests: a failed item, an unstarted item, a worker whose collection order differs, and a malformed catalogue |
| `unit/test_fast_lane_selection.py`, `unit/test_fast_lane_slots.py` | lane selection and its presentation, and scheduling on private slot files |
| `integration/ci_layout_probe.py`, `integration/ci_layout_ordinary_probe.py` | real-checkout probes that only the CI-layout mode selects |
| `integration/test_testrun_ci_layout_gates.py`, `integration/test_testrun_ci_layout_corrections.py`, `integration/test_testrun_tests_origin.py`, `unit/test_testrun_ci_layout.py`, `unit/test_testrun_ci_layout_gates.py` | the gates and corrections of the test tool's CI layout, and where a run's `tests` come from |
| `unit/test_structure_outcome.py`, `integration/test_structure_outcome.py` | ended-turn outcomes, with the fake program and invented pi records, through real doors and service passes |
| `unit/test_shuttle_template.py`, `integration/test_shuttle.py` | the shuttle declaration and its installed resources, and scripted fake missions that prove transport and artifacts, not an agent's judgment |
