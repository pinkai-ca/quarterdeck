# Quarterdeck design: Harness adapters

A page of [the design](../DESIGN.md).

## 5. Harness adapters

An adapter owns every fact about one terminal program: launch, home, credentials, records, screen, controls, usage and dialogs. Code outside `harness/` uses that interface rather than naming programs. The base implements common record joining, state/turn reading and declared control lookup. The adapter's card teaches its program; fixtures capture its supported native forms. Unknown evidence stays unknown and grants no action.

### Interface

`Harness` in `harness/base.py` groups these responsibilities:

| Members | Contract |
| --- | --- |
| `name`, `program`, `home_variable` | Registry identity, selected executable and native home variable. |
| `build_home`, `launch`, `owns_launch` | Build a private home from ship files and credential links; produce argv/environment and recognize the saved launch. |
| `preflight`, `workspace_notice` | Read-only readiness and optional workspace information. Preflight performs no native/provider call or write; omitted context never implies the operator's home or cwd. Notices prove no activation or permission. |
| `records`, `first_timestamp`, `session_id`, `reader` | Find records, establish native launch time and resume identity, read state and ended turns. Joining uses the first post-launch record; ambiguity is reported, never guessed. |
| `inputs`, `record_time_resolution` | Accepted/queued/consumed input evidence for the shared exact receipt matcher. Positive timestamp resolution floors only its comparison boundary, never the saved attempt. |
| `recorded_paste`, `paste_ignored` | Only measured native transformations of a typed payload; defaults preserve it. |
| `attribution_inputs` | Additional structured watch-consumption evidence for accounting, never a delivery receipt. Complete post envelopes must still match the immutable store. |
| `screen`, `styled_screen`, `box`, `box_columns` | Composer, work state, dialogs and layout. Styled capture carries current pane identity. Unknown work/layout stays unknown; a boxless dialog-free startup frame waits within `start_seconds` (default 60). |
| `queued_input`, `queued_waiting` | Prove a newly visible native queue after a matched paste and its continued wait. Visibility never replaces an exact record receipt. |
| `paste_clear_rules`, `paste_clear_keys`, `keys` | Versioned cleanup descriptors and proved submit/interrupt gestures. No descriptor means no automatic cleanup. |
| `controls`, `interruptions`, `answer_seconds` | Supported launch/session controls, resulting-state confirmation and recognized dialogs; default answer observation bound is five seconds. |
| `queues_while_working`, `opening_prompt_turn` | Whether work accepts queued input and whether an opening brief starts a native turn. |
| `human_wake_box_margin`, `waking_inapplicability` | Explicit waking-row layout proof or named inapplicability; default unknown never authorizes a wake. |
| `check_tool_evidence` | Check-only bounded reading of the temporary seat's last eight call/result pairs, at most 32 KiB; no receipt/activity authority. |
| `native_provider`, `accepts` | Company identity and pool compatibility. `EndpointHarness` supplies endpoint home/readiness behavior. |
| `credential_file`, `freshness`, grant/renewal readers | Credential location, generation and known fixed/self-renewing/unknown grant facts, read only through declared native fields. |
| Usage readers, `headline_windows`, `shared_usage_key` | Subscription windows, cadence, shared readings and optional background/private-home work. Missing capability leaves usage unknown; key pools use spend. |
| `model_scoped_usage`, `usage_scope` | True/false/unknown model applicability. Running source settings are record-first; destinations use their resolved choices. |
| `quota_wall`, `screen_walls` | Only measured screen quota evidence and resets. |
| `remote_control`, `wrap_slack`, `drill_settings` | Remote access, layout margins and synthetic-only settings. |

JSON-lines adapters supply `take`/`end` on `JsonLinesReader`, optionally `identifies` for a different native envelope. Grok identifies ACP method/update markers without rewriting rows and retains physical line numbers. A database holding all sessions gets a data directory per launch, keeping one-record identity exact.

### Homes, trust and permissions

Managed Claude launches enforce `cleanupPeriodDays = 3650` in the user's settings inside the seat home, after template and seat settings are applied. The launch selects that user settings source. On Claude Code 2.1.331, the native startup sweep removed the 31-day and older generated transcripts at the 30-day default. With the managed value, it preserved the 31-day, 90-day and 3,649-day transcripts byte for byte and still removed the 3,651-day control. The probe used a throwaway home and a synthetic loopback response to let the actual startup sweep run. [Claude Code settings reference](https://code.claude.com/docs/en/settings-reference#cleanupperioddays)

Codex 0.166.0 can compress cold rollouts on startup when its local thread store compression feature is enabled. The native writer publishes a `.jsonl.zst` sibling and removes the plain rollout. Managed launches turn the feature off in the root and profile settings and at the command line, so the framework keeps the plain source it can read. In an isolated startup check, the enabled native feature compressed the 45-day control with identical decompressed bytes. The managed override left both that rollout and a 1-day rollout unchanged. [Pinned startup source](https://raw.githubusercontent.com/openai/codex/rust-v0.166.0/codex-rs/core/src/thread_manager.rs)

`qd doctor` counts distinct ledger-known native record sources that are absent. It checks the ordinary source and any framework-retained copy using file metadata. Unreadable sources and already compressed Codex copies the framework cannot read have a separate count. Neither count carries seat names, source paths or transcript contents.

Adapters pass ship-owned files and launch overrides without editing the operator's configuration, instructions or repository. Operator HOME material stays outside seat homes. Frontier programs trust the declared working folder as their maker intends; program-specific restrictions require the ship's authorization. Generated prompt suggestions and self-update are disabled where supported. Claude Code and Grok Build can use a [ship-owned executable verified by path and SHA-256](ship-file.md#program-executables). Claude Code uses the machine executable on PATH by default.

A fresh Claude Code launch gives the native session a UUID and binds it to an
owned scratch directory beneath the seat's runtime. A later launch of the same
conversation uses its saved binding. A conversation opened before the binding
was available keeps the inherited scratch environment. The framework sets
`CLAUDE_CODE_TMPDIR` for a bound conversation and leaves the shell's `TMPDIR`
and the native sandbox's choice of a fallback alone.

Each new managed scratch binding also records the directory and its parent's
device and inode. The original session marker still provides resume binding.
A settled stop records the joined Claude session only when the stop observed
the exact process, positively confirmed that every recorded process in its
tree has ended, and read a stable final record proving a completed turn with
no pending input or tools and settled delivery. Once the process tree is gone,
scratch retirement also accepts an exact, nonempty prefix of the seven measured
Claude Code 2.1.331 session rows followed at the end of the record by one
well-formed cost checkpoint. All rows must belong to the stopped session, and
the prefix's last-prompt leaf must name the exact turn-duration row that ended
the completed turn.
Handoff refresh still uses its ordinary after-turn check. A successful fresh
launch supersedes that stop once its own record is joined and the old record still
matches its saved identity and stamp. Scratch retires in
place at that confirmation. Resume clears the earlier stop proof. Earlier
bindings without a saved directory identity and legacy scratch outside the
seat's runtime stay where they are.

Crew retention keeps the two newest retirements per seat and every retirement
younger than seven days. The desk and office keep all retirements indefinitely.
Unknown seat classes and active, resumable, held or unproved conversations
stay in place. Each service tick visits at most four seats in rotation and
examines at most one eligible tree per seat, with a limit of 128 directory
entries and 32 levels per tree. The seat lifecycle lock keeps a resume from
crossing a deletion. Each deletion slice requires positive proof that the old
program is gone and that its record still matches. It also rechecks the
binding and the directory identities through open parent descriptors and
stays on the original mount.
The next visit to that seat resumes a partial deletion after checking the same evidence again.
Detailed status reports allocated bytes, folder and retirement counts, and
recorded holds, with unknown readings shown as such. A new proof hold gives a
fixed reason for the first failed check. It carries no record text or raw
diagnostics.

The service log reports exceptions caught by the per-seat sweep guard or
the enclosing scratch duty. A typed lock Busy is a `skipped` event, and
other caught exceptions are `error` events. Both carry the `retire_scratch`
step and exception class name only, at most once per class per hour of
monotonic time in the service process. Eligibility decisions, recorded proof
holds and exhausted deletion slices keep their existing readings.

Programs run without native approval prompts. A seat requests a jail with `sandbox = true`; endpoint seats default to jailed unless explicitly false. A jail starts from an empty environment (`jail_environment`): bwrap's `--clearenv`, behind a launcher that itself execs with PATH alone, then only an allowlist named in one place: PATH, HOME, USER and LOGNAME, TMPDIR, XDG_RUNTIME_DIR, QD_SHIP, QD_SEAT, this ship's qd function for the seat's shells, the git identity, the pane's TERM, LANG, TZ and LC_*, and the variables the seat's harness declares for its program. Nothing whose name looks secret passes, whatever names it: a word of the name ending in KEY, TOKEN, SECRET, PASS, PASSWORD, PASSWD, PASSPHRASE, CREDENTIAL, CREDS, AUTH, COOKIE or JWT (with their plurals), or one of AUTHORIZATION, BEARER, PRIVATE, SIGNATURE and SALT; TOKEN before a word of counting (MAX, MIN, LIMIT, COUNT, BUDGET) is a number of tokens. A declared name that looks secret, such as a keyed endpoint's QD_ENDPOINT_KEY, refuses the launch. Unjailed seats and the service start from declared lists too, never the caller's whole environment, which may be a seat's pane (its QD_SEAT) or the desktop's shell (its secrets). The ship's own tmux server starts, and each new session is made, from the unjailed panes' list (`jail_environment.UNJAILED`): the framework's names the jail also has, the pane's TERM, LANG, TZ and LC_*, and the desktop session's DISPLAY, WAYLAND_DISPLAY, XDG_SESSION_*, XDG_CURRENT_DESKTOP, DBUS_SESSION_BUS_ADDRESS, SSH_AUTH_SOCK and XAUTHORITY, which a jail never receives; XAUTHORITY is the X cookie's path, which with DISPLAY lets an X program reach the desktop through XWayland, and an unjailed seat can read the file anyway. It stays in the operator's login session, so polkit prompts reach the screen. An unjailed seat's program gets its launcher's proxy settings: HTTP_PROXY, HTTPS_PROXY, NO_PROXY and ALL_PROXY, in upper and lower case (`jail_environment.PROXY`). Its launcher is the qd that starts it: `qd up`, `qd check`, setup or the service. The start gate's command file carries them. Before its exec, the gate sets those the launcher has and removes the others, so values left in a long-running tmux server never reach a program. A proxy address can hold a user name and password, so these values pass through no tmux argument, launch script, command line, launch record, log or status. The command file is deleted at 'go', at 'cancel', and when a start that was cut short is settled. A jailed seat gets none of them. SUDO_ASKPASS reaches no seat, jailed or not, nor the ship's server nor the service: every list passes through one refusal beside `looks_secret` (`jail_environment.refused`), which drops it even where a list, a pool key or a harness names it, and every launch unsets it by name, so a seat can never raise a sudo prompt on the operator's screen; root beyond the security door goes only through pkexec. A seat's environment is not the only way in: an unjailed seat inherits the operator's HOME, and a program that runs its commands from a login shell reads that HOME's `~/.profile`, which on this machine exports SUDO_ASKPASS again and defines a `sudo()` function that asks for the password through it. Codex did so for every command, and kept the result in a shell snapshot in the seat's home that it sources before each. Its harness therefore writes `allow_login_shell = false` and `features.shell_snapshot = false` into the seat's config, at the top and in every profile, whatever a template or the seat's settings say; HOME stays the operator's, and his files are never written. Measured on Codex 0.166.0 through qd's own throwaway path, with a decoy HOME whose `.profile` exports a secret-looking name and defines `sudo()` (`tests/measure_codex_login_shell.py`, run by hand where Codex is signed in): before, the name, SUDO_ASKPASS and `sudo()` were in the snapshot and the name and SUDO_ASKPASS in the command's environment; after, no snapshot is written, neither reaches the command, `type sudo` names `/usr/bin/sudo`, and qd, git and python3 are still found. A session the service makes holds the desktop names DISPLAY and SSH_AUTH_SOCK only if whoever started the service had them, since tmux marks them removed in a new session when the creating client lacks them; so a ship raised at boot by its unit, or by a timer, makes sessions without them, as it does today. The service starts from its own list (`SERVICE`), named exactly with no prefix but the unjailed list's: the unjailed panes' list, what it needs to run (a test namespace's TMUX_TMPDIR, certificates and proxies), QD_SHIP and QD_DEFAULT_SHIP, and git's identity names; never a pool's key, whatever `api_key` a pool declares, since each launch's own launcher reads its key from the key file and an unjailed seat of the same user could read one in the service's `/proc/<pid>/environ`; never QD_SEAT, nor GIT_DIR, GIT_WORK_TREE, GIT_INDEX_FILE, GIT_OBJECT_DIRECTORY or GIT_SSH*, and QD_SHIP set to its own ship. QD_TMUX_SOCKET passes only where it is declared, a test's or the drill's private namespace; the ship file declares none. A running server keeps the environment it started with and gives it to every new window, so at each start the service unsets in the ship's own running server's global environment every name the unjailed list would not keep, and logs the names (`server-environment-cleaned`), never the values; the operator's default server and a test's are never touched. The plan refuses a jail that would show the operator's `~/.ssh`: one that leads outside the home, or whose real path is, holds or lies inside any path the jail's command binds. Those paths are read from the very places the command takes its binds from (`sandbox.shown`), so a bind added later is checked too. An unjailed seat is not contained: it keeps the desktop's D-Bus and the ssh agent, and reaches whatever they reach. It runs in a transient systemd scope of its own, `qd-service-<ship>-<random>.scope` (`systemd-run --user --scope --expand-environment=no`, which execs it as the same pid), so a stop of the caller's scope leaves it running; where systemd-run is absent or the user's manager cannot be reached, it starts as before and its proof line says why. Both lists are filtered by `looks_secret`, and an unjailed seat's program refuses a secret-looking name too. A pool's key is the one secret a seat holds, because it is the seat's own credential, needed to run. It is in no launch's declared environment, and so on no command line: `key_launch` reads it from the key file and hands it to the program by the route in `harness/key_routes.py`, into a jail through a pipe that bwrap reads with `--args`. `sandbox.py` builds one recorded bubblewrap launch: read-only root, private capped tmp, empty operator home, empty read-only `/var`, `/media` and `/srv` (with `/var`'s links into `/run` kept, and a folder a seat needs below one of them bound back alone), an IPC space of its own, required program/interpreter/PATH folders bound back read-only, writable workspace and own seat home, read-only ship with other seats hidden, and only that seat's own drop folder writable under a read-only `runtime/post`, so `qd post` writes a drop and the service files it; and that seat's own check proof folder writable, never another seat's. The ship's tmux socket is hidden and `QD_TMUX_SOCKET` absent. The runtime is fenced like the fleet: inside, `runtime/` is an empty folder, read-only once its mounts are in place, and only what a seat needs is shown read-only (`RUNTIME_SHOWN`: its git fence, the seat's own view of the post in the post's place (see the post's design), the seat's own brief (never the folder, which holds every seat's), the ship's own qd in `bin`, `venv`, `venv.prev` and `installed.json`, and the service's heartbeat, by its folder `heartbeat/`, so a running jail sees every beat), with the seat's own folder, drop and check proof folder writable. Everything else there is absent: the ledger, which a read-only reader holding a read could keep every writer from (and which holds every seat's usage); the logs and evidence; the usage readers' homes and the parked sign-ins, which a jail running as the same user could otherwise read; and any folder the runtime grows later. Among them is `runtime/trusted`, every seat's trusted folder (`trusted_files`): what the service writes for a seat and then decides from, its launch record and `launch.sh` among them, which is also an empty private tmpfs inside, as the locks are, so no jail can read or write it, its own seat's included (see the seats' design). Every tmpfs inside is bounded: `/tmp` at 256 MiB, the hidden home at 16 MiB, and every fence and hidden folder (fleet, runtime, tmux, locks, trusted, `/var`, `/media`, `/srv` and a checkout's cover) at 1 MiB, so a jailed seat cannot fill the machine's memory. When qd runs from a checkout, the checkout is an empty read-only folder inside, with only its program code (`src`), its standing orders, the Python environment qd runs from and, where they lie inside it, the jail's other mounts bound back: the ship's own folder, the other ships' declaration files, the seat's folders and its working directory, such as `work/hands/<name>`. If the working directory is the checkout or a folder that holds it, there is no such cover. A jailed seat that declares a `cwd` of its own works in a folder of its own, compared by real path with links resolved: the plan refuses that folder when it is the framework's checkout or holds it, when it lies inside the checkout anywhere but `work/hands/<name>` or below, or, for the office's own seats such as its jailed desk, `office/work/<name>` or below with the office a real folder (the code, its history and hooks, the workers' worktrees and the captain's queue are what unjailed seats read and run), or when it is another declared seat's working directory, holds one or lies inside one, naming both seats and the folder, since the jail binds it writable. A declared cwd below the ship's own `work/` (the office desk's `work/desk`), or below the `work/` of the workspace the ship declares (a hand's `work/hands/<name>` in the framework's folder), is also walked at every launch as the declaration writes it, with `lstat` from the ship folder, or the workspace, down (`sandbox.check_own_work`): every step a real folder of this user, never a link, the folder itself set to 0700 under the ship's own `work/` and refused unless 0700 under the workspace's, since qd changes nothing outside its project folder, and a missing one refused, since only qd init makes one, and only under the ship's own `work/`; a cwd elsewhere that reaches either `work/` through a link is refused too. A ship whose common workspace is its own `work/` or a folder below it (the forum's `workspace = "work"`), or a seat whose cwd is `work/` itself, has that folder walked the same way, from the ship folder down, before a jailed seat working there is launched: no link at any step, a real folder of this user, set to 0700, and refused when the ship found it elsewhere when it was read; a workspace written elsewhere that reaches the ship's own `work/` through a link is refused. In the office, qd init makes such a folder as it makes `work/desk`, and the office's repository then ignores `work/`, since nothing a jailed seat writes there is the office's (`setup.jailed_work_folders`); a jailed seat at `work/` itself works alone there, since the plan refuses one whose folder holds another seat's. An unjailed seat is not checked. Loading a ship resolves a cwd, and a relative workspace, so the declaration's own paths are kept beside them (`declared_cwd`, `declared_workspace`) for this walk. A hand works in `work/hands/<name>`. A seat at the ship's common workspace, and qd check's seats there, are not bound by it, nor counted as another seat; nor is a declared cwd that is the common workspace or holds it, such as a seat's `~/dev` above the project, for a jailed cwd inside the common workspace by real path, since lying inside it there is lying inside the common workspace, which the checkout rule rules; a jailed cwd under such a folder but outside the common workspace lies inside that seat's own folder and is refused, naming both seats and the folder. Jailed readings explain their limited visibility.

A seat's program record lies in its home, which its jail can write, and every reader opens it the same way (`record_file`): the folders from the seat folder down are opened one by one with `O_NOFOLLOW`, so a folder the jail swapped for a link (into another seat's home, or the operator's files, where the owner and inode checks would pass) is refused; the name itself is checked with `lstat` and opened with `O_NOFOLLOW|O_NONBLOCK`, so a link, a fifo, a socket or a device is never read and a fifo can never hold the service's read; and the open descriptor's `fstat` must show this user's own regular file, the one the name showed, with no other name (`st_nlink` 1). A streamed Claude read admits up to 1 GiB raw. The ordinary JSON-lines and Claude compatibility reads admit up to 128 MiB. A SQLite read admits up to 512 MiB with its log (OpenCode and Antigravity). On 15 November the largest were a Codex rollout of 74.1 MiB and a Claude conversation of 61.0 MiB, and an OpenCode database of 198.6 MiB with a 4.0 MiB log; a JSON-lines read cost about 7.4 ms and 11.6 MB of memory per MiB (a 74.1 MiB parse 0.55 s and 864 MB at its peak), a SQLite copy about 3.1 times the file. A record past its bound, by its `fstat` or by what the read finds as it grows, is not read at all: the reading is unknown and says `record past the read bound (<size>, bound <bound>); not read`, never a state taken from part of it, and the accounting's failure for it is `record past the read bound`. Its turns cannot be counted, so they are reported, never guessed: from three quarters of the bound the status line says `<seat>: record <size> of its <bound> read bound; start it fresh at a natural break`, and past it `<seat>: record past the read bound (<size>, bound <bound>); not read; start it fresh`, measured by the read's own walk from the seat folder and never read, so a link on the way gives no figure rather than a followed one; a fresh start begins a new record. The 768 MiB Claude size warning applies alongside a warning for the first estimated projection limit. At every raw size the Claude stream can retain up to 700,000 physical lines and 256 MiB of encoded projection per source. Its decoded containers, strings and per-line reader-state allowance share a 768 MiB charge limit per source. An aggregate projection limit leaves the read unknown and names the limiting resource. A per-row or shape refusal can use the whole-file compatibility read through 128 MiB. The metadata-only forecast uses guarded accounting counts when available and otherwise estimates the dense shape. An operator-owned seat is named from its owned record pointer, without reading its conversation for the warning: those are the longest conversations on the ship, and so the likeliest to reach the bound first. A read larger than 32 MiB waits for any other such read in the process, so the service never holds two near the bound at once. The ship's own ledger goes through the same SQLite snapshot for the accounting's planning book, opened the same way but with no bound, since it is not a seat's; it held 92 MiB on 15 November.

**Large Codex JSONL.** Up to and including 128 MiB, Codex uses the ordinary JSON-lines reader. Above that boundary it walks the exact byte span of the opened record in 1 MiB blocks. It accepts rows through 16 MiB excluding the LF. A row above the budget, conflicting session identity, ambiguous input, incomplete last row or changing source leaves the reading unknown. No partial reading supplies delivery evidence. The ordinary growth warning still gives the crew time to hand off before a record needs this path.

The reader feeds the same turn, input, usage and compaction interpreters as a small record. It keeps exact inputs with their clocks and physical positions, tool dispositions and running process identities, failure evidence, accounting turns, allowance observations and history hashes. Tool output and reasoning bodies leave memory after interpretation. The decoder checks dense rows before expanding them, with a separate ceiling of 262,144 structural tokens for dense JSON. A record has a 96 MiB retained state budget. The reader walks its object graph periodically and before publication, counting shared objects once. Discarded rows and blank lines use no continuing allowance. A process holds at most 16 checkpoints and 256 MiB of measured state. The decoder, active row and copies returned to callers also use memory.

A checkpoint ends at a newline and binds the reader version, launch and ownership metadata, logical and resolved names, device, inode, offset and SHA-256. On change the reader hashes the entire earlier prefix again in blocks. It decodes just additions after a match. A replacement, shrink, changed prefix or new launch starts cold. A partial final line contributes no authority and is read again when completed. Every published generation must still have the same size, timestamps, open descriptor identity and guarded name, and unchanged ownership evidence. A file that grew during the scan can leave an unpublished prefix for rehashing. Only observations begun more than two seconds after both file times permit reuse by metadata alone, including refusals. Restart discards all checkpoints. Compaction prefixes and witnessed resume spans use the same complete bytes and digest. A changed prefix costs linear I/O even for one appended row.

The folders a jail writes on the disk are bounded by the service's write-bound alarm (`write_bound`), which needs no daemon and no root: the seat's own folder at 4 GiB, its workspace at 2 GiB, and its drop, check proof folder and an endpoint seat's relay folder at 64 MiB together. A hand's seat folder held 101 to 642 MiB on 15 November, its transcripts most of it. The alarm finds each jail by its process, the outermost `bwrap` of this user that binds a declared seat's own folder writable in a pid namespace of its own, and measures exactly the folders that process binds writable (`--bind`, `--bind-try`), so a seat's launch record, which its jail can write, is never trusted for a pid or a folder. The alarm never reads a jail's pid from the seat's `launch.json`, which lies in the seat folder the jail writes, so a forged pid there can never aim the kill at another process of the operator. Each folder is walked by descriptors, `openat` with `O_NOFOLLOW` from the held descriptor of its parent and `fstatat` without following, so no path is longer than one name and no link is followed; it stays on the folder's device, counts each inode once in its group by its blocks on the disk, and adds the regular files the jail's processes hold open after unlinking them (from `/proc/<pid>/fd`), which no walk can see, to the largest bound on their device. A walk that passes 200,000 entries, 512 folders deep or 2 s of the alarm thread's own CPU time (`time.thread_time`) reads as over, so a jail cannot hide behind a costly tree; it drives that CPU time only through what it builds, which the entry bound caps. The walk is bounded on the clock too, at 10 s, but the clock measures how busy the service and the machine are, not the jail: on 15 November a hand's 47-entry home passed a 2 s clock bound at load 12 to 16, its alarm thread starved by the busy service, and the hand was killed with 531 MB of its 4 GB. So a walk cut short by the clock reads as unmeasured: the seat stays up, the status line says `<seat>: write bound unmeasured, <n> of 3 passes in a row (<why>); retried each pass, stopped at 3`, and the next pass retries with the same bounds. What the cut walk reached still counts, and if it already passes a bound the seat is over at once. A jail can load the machine on purpose, so unmeasured is no free window: three unmeasured passes in a row stop the seat as a measured over does, about 30 s at most, and a measured pass, a stop, or no jail left running ends the count (`runtime/post/write-bound/unmeasured/<seat>.json`, which no jail is shown); a count that is there but cannot be read starts again at one, and the service says so in one log line, once while it stays so. One look over every jail has 10 s on the clock: a walk once started runs to its own bounds, the seats the look did not reach are measured first on the next look, so no seat waits behind another's slow walk for more than one look. The processes' open files are read first and the small folders walked first, so a walk the clock cuts short has most often read whole every device but the one it was cut on. A backstop no walk can be starved out of ends each look: one `statvfs` for each device a jail writes, its free space as a user's write sees it (`f_bavail`). Under its floor, the smaller of 50 GiB and 5% of the device (`FLOOR_BYTES`, `FLOOR_SHARE`, counted as `f_bavail`), or fallen more than 20 GiB since the last look, the device stops every jailed seat that went unmeasured there this look or whose bytes there grew since its last whole measure; a seat measured whole there and not grown stays up, and its first measure is its baseline, so a restarted service stops nobody for a disk that was already low. A device whose `statvfs` fails is logged and skipped for that look, so its floor fails open while the walks still stand; when it fails two looks running the status line says `write bound: free space unread on <folder>, <n> looks running (<error>); its floor is not watched there` (`runtime/post/write-bound/floor/unread.json`, which no jail is shown), until a reading succeeds again. Its hold says why, the status line says `<seat>: stopped by its disk's free-space floor (<folder>: <free> free, under its floor of <floor>; this seat went unmeasured there); held: qd up <seat> lifts it`, and the service tells the desk and the systems seats at once, by the alarm road a held seat's selection takes. The larger of the two was under both disks of this machine on 15 November: / held 369.3 GiB free of 7389 GiB, 5% being 369.5 GiB, and `/tmp` is 44.9 GiB in all. An endpoint seat's relay folder on `/tmp` is in the 64 MiB group, so its walk catches a jail there long before any floor; the floor is the backstop for the disk. Over a bound the alarm places the seat's hold first, `runtime/post/write-bound/<seat>.json`, which no jail is shown, and clears the seat's relaunch intent; then it stops the jail's whole process tree with SIGSTOP and kills it with SIGKILL, an endpoint seat's relay included, signalling a process only while its pid still has the start it was found with. The hold registers in `relaunch_intent.HOLDS`, every launch refuses while it stands, a whole ship's `qd up` leaves the seat down and says so, and every ship session's status line names it: `<seat>: stopped at its write bound (<group> <held> of <bound>); held: qd up <seat> lifts it`. Only a word for that seat lifts it: `qd up`, `qd fresh` or `qd restart` with the seat named, logged with who gave it; a hold that cannot be read still holds. The service runs the alarm in a thread of its own every second, so a pass that hangs never delays it. The same thread, at most once a minute after a look, sweeps a stray sandbox (see the seats' design, "The sweep of a stray sandbox"). The overshoot is the write rate times the period: measured, a writer at full speed was stopped 0.08 GiB past a 2 GiB bound at a 1 s look, and 1.97 GiB past it at 5 s. A look over the four hands' jails took about 50 ms. Beside it the jail's launcher caps any one file at 1 GiB (`RLIMIT_FSIZE`, soft and hard, from `jail_environment.FILE_BYTES`) and gives `SIGXFSZ` its default action, which Python ignores: a write past the cap fails with EFBIG in Python, Node and Bun, which handle the signal themselves, and ends a program such as `dd`.

An endpoint seat's relay runs its jail as its child and is a subreaper (`PR_SET_CHILD_SUBREAPER`), so a jail's inner `bwrap` orphaned by its outer one's death comes to the relay rather than to the user's manager. Before the relay exits, at its jail's end or at its pane's hangup, which it forwards to the jail, it ends everything left under it through the write bound's own kill, confirms it gone and reaps it, for at most 5 s; its exit status stays its jail's. What still runs then is the seat's stop's to hold (seats' design, "A sandbox ends whole"). Each launch's relay has a folder of its own, named by the seat and a token the plan draws for that launch (`Jail.launch`); the launch record's argv holds that name. A relay removes only its own folder, so an older relay that exits after a relaunch leaves the new launch's folder and its way to the model whole. A folder whose relay died without cleaning stays as it is: a dead socket and a copy of the hosts file, mode 0700, read by no later launch, and cleared with /tmp at boot. No sweep removes it, since a sweep could only guess that its relay is gone, and removing a live relay's folder is the very fault this rule ends.

The program's home is the seat home. The empty-home mount is depth ordered after ancestors and before allowed descendants. A workspace equal to home or any bind-back that exposes home or an ancestor refuses by path. A fleet folder, `ships/` or `office/`, that is the home or contains it refuses the same way. Inside, `ships/` and `office/` are empty read-only folders, with only the seat's own ship and the peer declarations found at launch bound back. A program or PATH folder that would be bound back is judged by its real path as well as the path it is named by, since bubblewrap follows a link: it is dropped where either is, or lies inside, this ship's folder, a fleet folder or another ship's runtime, and where a path through a link leads to a folder holding the fleet or this ship's folder, which the fences cover only at their own paths. The fence is a mount at the folder's own path, which bubblewrap can make only where the jail can write: a fleet folder missing at launch, under a parent seen read-only inside (the root for a project outside the home, or a folder bound back, such as the framework's own checkout that `qd` runs from), would get no fence, and a ship raised there later would show. So the launch makes a missing fleet folder, empty, in the project first, and refuses by path one it cannot make or one that is a link or a file. A workspace inside `ships/` or `office/` refuses by path, since the fence would leave it absent inside, with one exception: the seat's own ship's `work` folder, as the forum's reviewer has it, is mounted writable after the ship's own read-only folder. No other folder of the ship may be a jailed workspace: `homes/` holds settings and code that unjailed seats load, `.git` runs hooks when qd commits the declaration, and `roles/` and `orders.md` go into unjailed seats' briefs, so writing there would escape the jail. A jailed OpenCode hand's finder starts in the folder it works in, which the seat gives its adapter by one rule (`Seat.adapter_spec`, `ship.cwd_of`) at its launch and at every resume's preflight alike: its declared `cwd`, or the ship's workspace when it declares none, so a resume is checked against the folder its launch worked in. `QD_WORKSPACE` names that folder. The adapter's own fallback to the seat's runtime work folder, for a seat given no `cwd` at all, is reached by no seat. Resume requires the saved session directory to match that same folder; a mismatch names the recorded and expected directories and refuses before closing the old program. Fresh start retains the old record and carries open work.

### Versions, checks and controls

Adapters apply their newest known facts to later versions as best effort; an unproven version alone does not hold launch. Status separates running, installed and proven versions. `qd check <harness>` uses a throwaway seat to prove launch, readiness, full folded paste verification, exact receipt, a task/file and closing report, join and ended record. Fixtures separately cover record shapes, usage, controls and dialogs. A changed unrecognized form withholds rather than guesses.

Optional check `--model ID` affects only that seat. Requested identity must be confirmed record-first, with startup screen fallback and an owned-record model at completion. An explicit contradictory screen model prevents success; an absent screen model does not negate a confirming record. Proof names requested, launched and recorded models.

Claude Code 2.1.331's signed-out startup shows a revised workspace trust dialog with No selected, then an empty composer with a `Not logged in · run /login` notice in its footer. The door recognizes these forms at the measured 120×40 size for the same launch and reports them as requiring a human. The launch check reports the corresponding trust or login reason. Neither form supplies an automatic choice or confirms that the seat is ready.

At the measured 120×50 size, the signed-in resume may show a collapsed notice above an ordinary composer. The expanded detailed transcript replaces the composer with its own footer. The door reports the open transcript and waits for the person to close it. The signed-in witness also confirmed the existing short-draft, folded-paste display, working queue indicator and status-line identity readings.

`version(home=None)` normally runs the selected program's version command. Only explicit `private_version_home` adapters receive an empty temporary home under an existing fenced runtime; no context creates a runtime just to inspect a version and no executed call retries without context. Grok uses `env -i`, controlled native ENV, selected PATH and that home for HOME/GROK_HOME. Context-free Grok executes nothing and parses only a recognized selected binary basename; otherwise version is unknown.

Launch controls apply when starting. In-session controls leave their visible command in the native log and avoid a restart. Launch-only changes require a stated restart. Confirmation needs resulting native state, never command echo. A pending control owns its dialog continuation, saved once claim and original thirty-second deadline. Only its requested-value-matched option, proved focus and unchanged command binding allow an answer. Uncertain gestures are observed or expire, never repeated. A person's independent `/model` dialog remains obstructed.

Claude Code 2.1.317's model answer is Enter on the highlighted, exact-display Yes option, at the measured 120×40 styled frame with hidden composer/cursor. Expected display comes from the fresh exact home catalog, without picker overrides. Confirmation requires the linked caveat, exact command and successful result after the saved complete-row byte boundary in the same unchanged-prefix record. Display alone, old results, unsupported geometry/style or missing command linkage cannot confirm it. The synthetic adapter uses its own linked command/result form; an initially unjoined synthetic control may observe a joined result but grants no dialog key. On any other Claude Code version the model control answers nothing, so a change to a seat's model holds untyped, its request waiting on the status line. Measure the model control on a new version, and admit it in the adapter, before the crew runs that version.

### Claude Code native publisher provenance

The stager follows the native installer for the `latest` version pointer
and the uncompressed native executable path. Anthropic documents the
detached `manifest.json.sig`, the release key, and the SHA-256 in each
platform entry. [Native installer](https://claude.ai/install.sh)
[Binary integrity and code signing](https://code.claude.com/docs/en/setup#binary-integrity-and-code-signing)

The source is `https://downloads.claude.ai`. For the selected version, the
stager reads the signed manifest, its detached signature, and
`/keys/claude-code.asc`. The downloaded public key and GnuPG's valid-signature
status must both name the documented fingerprint
`31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE`. GnuPG uses an empty private
keyring and verifies the manifest's original bytes.

Requests use system curl and the system TLS trust store, conditional GET for
`latest`, and HTTPS redirects within that origin. The subprocess environment
contains only its private home, the system path, and a fixed locale. Header
blocks share a 64 KiB budget per request, including any interim responses.
The stager stops curl if the header stream exceeds that budget. Each request
is recorded in `runtime/program-releases/claude/requests.jsonl` with
its URL, HTTP status, received byte count and SHA-256. A process interrupted
during a transfer may leave only the durable attempt reservation and receipts
from preceding requests.

The stager supports glibc Linux x86-64 and arm64 with system curl, GnuPG, and a
filesystem that supports Linux atomic no-replace rename. The signed manifest
must match the requested version and platform and name a `claude` executable
with a size and SHA-256. Each metadata response is bounded, an executable is
limited to 1 GiB, and requests share a five-minute transfer budget. The
download checks free space against the ship's disk floor and reads back the
synchronized executable to recompute the digest. The private
`runtime/programs/.claude-stage` directory holds incomplete attempts. The
published release directory and executable both have mode `0500`.

The `latest` pointer relies on HTTPS for delivery and freshness. The
OpenPGP signature covers the named release and its platform digest. Linux
code integrity relies on that signature and digest. Key rotation, a different
release channel or new origins require review. [Candidate record and adoption](ship-file.md#publisher-release-staging)


### Claude Code release qualification

An optional `[release_qualification]` declaration enables the service’s
background qualification pass. It reads the current verified publisher
receipt and checks both binaries. A throwaway can use an existing staged
receipt with publisher discovery off. The first day a look is switched on only
defers, and that deferral keeps the receipt as it was: it still offers that
receipt when the receipt is whole, names the state's own version and no error
stands beside it. A deferral without a receipt, with another version, or after
a held look offers nothing. One attempted digest gets a durable `started.json`
claim under `runtime/program-releases/claude/qualifications/<binary-sha256>/`
before the transport opens. Each stage publishes its numbered reservation before
the transport can use that stage's input budget. `claude_qualification._publish`
syncs the completed file before linking it at its final name without replacing
an existing file, then syncs the containing directory. These two fixed syncs
preserve the one-attempt claim and the paid-input reservations across a crash.

A held qualification always names why, in fixed words from one closed set (`release_qualification.REASONS`); a state written before that set, with no reason, still reads as before. The first specific failure of an attempt stands, and a new attempt's claim starts with none. A case that cannot finish keeps `case outcome unknown` or `baseline record oversized`; a failure of the case driver outside any case, or of a case's preparation, names that. A stop before any case names the step of the throwaway's setup where `daily_live.invoke` stopped: no compatible pool, a changed pool, the root, the copy, the setup, the pool staging, the fence, the stable bundle, the candidate's installation, the framework's installation, the private roots, the private server or a home not in place. A throwaway left behind is named only when nothing earlier was. The teardown callback writes the reason together with the held result, so a stop cut short after it still says where it stopped. The service log's `qualification-home` line carries the same stage and the failure's class, both as fixed codes. Neither the state nor the log carries any output, message or repr, and a stop before any case never writes the first case's diagnostic record.

A missing, active, overdue or imminent sweep reading
defers the start. The guard reads the sweep again immediately before
staging an action and before its one input. The exclusion starts five
minutes before the old sweep is due. The pass reads the declared systemd
user timer and its target without changing either unit. A stop after the claim leaves the
digest taken, including after an interrupted process. The private seat
uses the ordinary subscription selection, pin and temporary-seat paths.
Its baseline keeps the origin's own form, a flat file or a release-directory
bundle, staged and verified as any pin is; the private ship declares no
admission and no candidate of the origin's, and stages the verified candidate
flat beside it (`claude_qualification.private_declaration`). That choice, and
the subscription it signs in with, read the declaration alone and are made
before the claim: a declaration the private ship cannot carry holds at
preflight, names its form and spends no attempt.
Its conversation and workspace belong to the disposable check. Its private
tmux server gets a fresh mode-0700 socket directory directly under the runtime
that owns the attempt. The attempt records the endpoint in `socket.json`
before the server starts. This creator and its clients use the declared
service environment. Its HOME, XDG roots and every program's home variable
are private roots inside the attempt's scratch instead, made by the daily
live check's own helpers (`daily_live.private_roots`) before the server, and
carried with their two markers to every version probe and to the start gate.
The server and the seat end at the close step, before the remote cleanup is
proved, and the private ship goes with them; the roots stay through the
attempt's last probe, the operator check after the close included, and go
once with the scratch after the verdicts are saved. A held renewal keeps its
private ship and the scratch, as before.
The server's environment is judged once it is up and before any program
starts; `not private` there holds the attempt as `private home not in place`,
as does a probe or a launch judged `not private`. The verdicts by stage
(server, probes, launch: `private`, `not private` or `not observed`) are kept
in `private-home.json` beside the attempt's other evidence, whose files keep
their shapes. The ordinary seat launch supplies the seat's own ship,
home, configuration, pin and socket. The collector removes the socket directory after
confirming server shutdown. If the endpoint is still too long, the hold gives
the reason `private tmux path too long`.

When the origin is itself a disposable ship, the private ship lives in that
ship's runtime and keeps its fence (`pool_fence.bind_nested`). Before any seat
or server starts, it is bound to the origin's scratch with the origin's own
staged pool and the private endpoint. A renewal in the private seat is then
carried to the origin's live sign-in, as the origin's own would be, and the
staged link stays. The origin's lease ends the private server and the
temporary seat's program at its deadline, and the claim left behind settles as
`qualification interrupted`, after its renewal is carried or held with its home.
At cleanup the collector removes the private folder only when no home, hold
record or standing launch is left in it. Otherwise the folder and its binding
stay, so the fence can still carry the renewal later (at `qd down`, settlement
or the lease's end), and the attempt holds as `private renewal held`, named on
the origin's status line. The qualification never clears that hold itself. The
binding is dropped once the private folder is gone. A ship found anywhere in a disposable ship's runtime without that binding
is refused, never run as an ordinary ship. No ordinary reseed writes over a
staged link.

Before any input, the collector checks each start's launch record against the
seat's own adapter: the version, pin, program, remote control, resume and
arguments. A fresh start's arguments include the one conversation argument its
launch adds: `--session-id` with the session of the seat's registered scratch
binding, in the place the binding's `apply` puts it, and nothing else. Its joined
baseline record must be that session's, or it holds as `baseline record
contradictory`. A resume keeps the adapter's exact arguments.

Each check that can end a start fails as `launch failed`, as before, with a
second detail line `launch check: <cause>`. The cause is one fixed word from a
closed set (`claude_qualification.LAUNCH_CAUSES`). Where the seat's own launch
raised, the line adds the exception's class name when it is on a fixed list,
and `other` when it is not. No message, path, argument or environment is kept.
The hold report names the cause only when the line is exactly one of those
labels. The record shapes of a failed start keep the cause, the class and the
shared pool's sign-in as one word: `valid`, `renewable`, `expired`, `unknown` or
`unreadable`. A result saved before these lines existed still reads as it did.

From 3 December, when fresh Claude launches began to add the conversation
argument, until this check took it in, every baseline start failed this way.

| Stage | Input budget | Evidence |
| --- | --- | --- |
| Baseline start | Zero | Verified executable and version, fresh owned launch without an opening input, and an empty signed-in idle composer with measured geometry |
| Baseline turn | One baseline root input | First exact root input past the reservation’s submit boundary, with linked usage and timed close in the saved session prefix |
| Candidate resume | Zero if no provider input | Candidate executable and version, ready composer, same record and old prefix. No phone link is started and none is waited for: remote-resume is recorded as advisory. The first native append is checked here or from the first candidate input |
| Candidate screen | Zero: local commands only | The current effort and model re-selected by `/effort` and `/model` through the door, each proved by its measured local command group (the model's identity by the wrapped input's native answer). The status line: the throwaway's own `statusLine` wraps the ordinary footer renderer, passes its stdin, output and exit status through unchanged, and keeps the callback's model ID, effort and context used. The footer it rendered must be drawn on an idle frame, and a renderer that fails holds the case as `status line renderer failed`. The allowance is the shared pool's reading from the origin's ledger, the reading status shows; a sanctioned fixture is still allowed |
| Wrapped input | Candidate slot one | Measured idle wrapped carrier with matching IDs, one leading tab, U+200B and the opening tag on its own line. The same input first arms the bare `qd inbox --wait` in the background, then starts the fixed, bounded foreground Bash probe |
| Queue | Candidate slot two | The composer, read from frames already shown, with no typing: empty from the ready frame, held from this input's frame before Enter, and folded from the wrapped input's frame before Enter. Expanded boxes are not yet measured. Exact literal queue input while the tool is working, matching removal and materialization, and explicit turn disposition. The foreground turn records usage and native close after the local gate opens. While the foreground Bash holds the turn, a first ship message completes the armed watch before the queue input is typed: busy-watch is its absorbed_mid_turn removal, queued_command attachment and the turn's timed close, all in that launch. That same queue input asks for one re-arm now and one on callback. A second ship message wakes the callback. In the paired form the first completion must prove absorption before the next watch can claim its own dequeue, carrier, timed callback and restoration |
| Task | Candidate slot three, at most one child | Timed Bash call and result, background task and matching stop, and the single child call, child end and final notice |
| Manual compact and rare forms | Candidate slot four | Manual boundary, summary, timestamp and logical parent. Own-watch is the second watch's completion dequeued after its turn, its recorded carrier, the callback turn's re-arm and timed close, and this compaction's restoration of the running re-armed watch. Reactive automatic compaction, terminal overload and usage refusal are approved contract exclusions (below) unless a witness or the owned record shows them |
| Same-version restart | Candidate slot five | A Bash acknowledged in the background at its start, its turn closed with the cost checkpoint while it runs. The candidate is then stopped and resumed on the same version, giving the kill notice and the measured stop join in order. That restarted launch carries every later case |
| Cleanup | Zero | Temporary seat and private server retired, the last launch's process proved ended and the seat's home removed; otherwise the attempt stops as `private cleanup unconfirmed`. Remote-cleanup is recorded as advisory. Operator link and version compared before and after with the updater disabled |

The collector reads bounded native record bytes and joined pane frames.
The versioned case checks compare exact input bytes, fields, identifiers and
boundaries before publishing a normalized observation. Each observation
records the case, form, source, native version, executable digest and
capture digest. Private raw captures are read in the disposable seat and
dropped during its cleanup.

The collector compares the saved launch, pane and process across the ready
capture. Readiness can be established before Claude writes a transcript.
The baseline reservation names the payload and both binaries. Immediately
before Enter, the Door checks the exact idle draft on the same launch and
captures the submit time. The collector briefly waits for an initial write or
partial tail within one readiness window. An empty inventory supplies an
empty boundary. Complete undated rows can supply a boundary when the one
new file belongs to the fresh private launch and its native session matches
the file name. A wait on a pasted draft ends with a fresh check of the owned
idle pane and exact draft before Enter.

After the key-send command returns, a separate 25-second window observes
the ordinary seat join. A verified empty inventory, undated rows, or a tail
whose observed bytes only grow can wait within that window. Only a complete,
dated record joined by the seat can establish the turn. The turn's rows follow their parents in time, with one
measured exception: the program's startup attachments (environment, model,
deferred_tools_delta, agent_listing_delta), the first one parented to the
reserved root prompt, may be stamped up to 1 ms before that prompt, the
same lead the reader takes for an absorbed attachment. Any other kind, a
longer lead or an attachment after another row of the turn still holds as
contradictory. Each candidate turn's chain, from its own root prompt, keeps
the same rule. Its path, device,
inode, native session and bytes must agree with the boundary. The first
ordinary input must match the reserved payload, session and version, be
unique, and be dated at or after the submit boundary. Native usage and the
timed close must belong to that turn. An ambiguous file, changed file or
prefix, or unreadable, malformed or contradictory evidence holds the step.
Each read of the record is bounded at 4 MiB, apart from the saved evidence:
a first turn's record is measured at 0.2 to 0.9 MB, and a record past the
read bound holds as `baseline record oversized`, never as unreadable. A
case whose saved evidence is the native record, from the baseline turn to
the remote cleanup, keeps the whole record within the read's 4 MiB: its
checks replay only on every row (one session on every row, and per case the
reserved input, the bytes before Enter, the turn's chain or the resumed
prefix). The list includes busy watch, own watch and Bash restart. Every
other capture, a launch, a
screen frame or the operator's reading, keeps its 256 KiB cap.
The private qualification seat uses the temporary check inbox and keeps its
normal crew door. Its live check registration lets it run and re-arm
`qd inbox --wait` inside the throwaway until the collector retires the seat.

In the disposable check the wrapped turn can absorb a completed inbox
watch and the literal queue input together. The notice and input enter the
queue in that order, then their two distinct removals precede the foreground
tool result. Its next two rows are the notice attached to that result and
the human input attached to the notice. Each has its own prompt and both
removal IDs. The notice can lead its enqueue by at most 1 ms and the input
by at most 100 ms. Neither may follow its own enqueue in time. Both checks
apply even without a lead. The following row must still respect the time
of the tool result and both attachments. This qualification proof does
not change the ordinary reader’s input-first companion form.

Only an accepted turn supplies the prefix saved for resume. A missing
resumed record, a changed path, device/inode or session, and a changed byte
prefix have separate hold reasons. Complete rows appended to the same
record remain outside the saved byte range.

Before retiring the disposable seat, the collector saves `record-shapes.json`
in the attempt's runtime directory. A held attempt retains the file. A complete
qualification removes it. The collector writes format 6. Retained files may use
earlier formats. Format 3 introduced a record of whether the baseline stopped
before paste, before Enter, in submit transport, at a post-Enter poll or
timeout, or on a guard. It marks an accepted baseline turn separately. A
returned key-send command establishes transport success. Turn acceptance comes
from the record. The submit boundary is a millisecond offset from launch. The
poll trace keeps the first fifteen observations and the latest, with times
relative to the start of the post-Enter window. Each poll distinguishes a
present file, an absent file, an unreadable inventory and a home the poll has
yet to observe. The full poll count and whether a file was ever seen are
retained. Format 2 remains earlier evidence without these fields.

Format 4 adds why each case failed. Every case whose capture was attempted
and did not match keeps its first failing check by a fixed name (such as
`turn duration`, `literal enqueue`, `compact boundary` or `ready screen`),
how often it was tried, the 1-based rows its checks read (the first and last
twelve), and the shapes of up to six of them. Every screen frame judged for
readiness or the working queue is kept by its context as fields alone:
ready, box empty or shown, working, queued count, starting, the
interruption's name, whether an unknown question showed, and the geometry.
The context keeps its first frame and its last three. The remote observation
keeps its branch for the baseline, the candidate's resume and its cleanup:
connected, disconnected, record unreadable, prefix changed, native pointer
unreadable or mismatched, no proved connection, or bridge rows without a
native pointer. It keeps the first eight bridge-session positions of the
current launch after any saved prefix and counts later ones. These positions
are offsets in the whole record. Each shows whether the pointer, status and
link-event rows held. Rejected turn and resume candidates keep the indexes
and shapes read at the failing check.
Format 6 adds, beside each remote branch, how it was reached (`trace`, by
`claude_qualification_evidence.remote_trace`), by structure alone:
- `verdict`: the first check `bridge_connection` or `resumed_connection` fails,
  by a fixed label (`REMOTE_TRACE_VERDICTS`), or `accepted` exactly when it
  connects. It is a duplicate reading of those checks, kept to them by tests on
  generated sequences, and changes no verdict.
- The boundary and the rows after it.
- Each bridge pointer: position relative to the boundary, measured form,
  session and bridge, and the kinds of the two rows after it.
- Each bridge status:
  - its freshness, its shape as it stands and with its slug removed, and
    whether its URL names the bridge;
  - its id's validity and uniqueness, and its slug (absent, valid or invalid);
  - its parent (none, missing, unique or repeated; observed before it or not),
    with the parent's position, kind, session and sidechain;
  - the parent's slug (present, absent, or unknown when no single earlier
    parent is observed), and its agreement with the parent's and the session's
    earlier rows, unknown where either side has none.
- Each data-flow row: its item and link counts.
- The link records across every row after the boundary: their total, how many
  have the measured shape, how many replay an earlier link, and the rows that
  carry one, placed by row.
- The earlier link records before the boundary, counted.
Each list keeps at most eight entries in detail and counts the rest. Nothing
kept is a value, an id, a URL or text.
The type allowlist includes every row kind the Claude reader itself knows.
The seat waits for the evidence's own readiness on a frame captured at each
poll. A candidate that never shows one holds as `candidate composer
unproved`.
The same-version restart stage bounds and names each of its waits: a ready
composer before its input (`restart composer unproved`), the input's
submission (`exact submission unconfirmed`), the probe's exact background job
acknowledged at its start (`restart job acknowledgement unconfirmed`), and
that turn's close in the same launch (`restart turn close unconfirmed`).
On 2.1.358 the check before the restart requires the close to be the
record's last row, since that release writes its cost row only when it
stops; its checkpoint wait is skipped and kept as `skipped`. On other
releases the acknowledged job and closed turn admit the restart, and a
shorter checkpoint wait follows. The restart stage judges the
cost checkpoint between the close and the kill separately, so its absence
holds that case alone. Format 4 keeps each of these waits under
`restart_waits`: its outcome, its polls and time, and the 1-based rows its
last reading looked at, with their shapes. The queue stage keeps its own
waits the same way under `queue_waits`: the working tool, the first enqueue,
the working queue, the root turn, busy watch, the re-arm and the callback.
Each is proved, expired, stopped or unreached; the skipped checkpoint wait
alone reads `skipped`. The watch waits also keep
what their last poll read: its three watch counts, or `record unavailable`
or `record unreadable` where the record could not be read, never the zeros
the driver paces on then. These waits only pace the stage; no case is proved
by one. The stage's waits, their bounds and what each decides are unchanged.

Format 5 adds a bounded summary of row structure where available and counts
omitted rows. It records the qualification hook’s decisions and distinguishes a
child check that found no files from one that never ran.

Each format distinguishes an accepted prefix from an unconfirmed baseline
reading. They show available readings in file order from the saved prefix,
the resume comparison and just before cleanup. They mark the saved byte range,
equal and changed rows by position, trailing rows and omitted rows. The shape
uses fixed field names, JSON types, allowlisted enums, offsets from the
observed baseline input and equality numbers local to the file. Unrecognized
keys are counted by type. Text, native identifiers, paths and raw captures
stay in the disposable seat and are removed by ordinary cleanup.

A held restart at the tools-used step records whether the list matches
the distinct root tools in first-use order across the whole preceding
record, including earlier launches. An unreadable list or incomplete
root inventory gives “unavailable”. Only the verdict is reported. The
existing singleton and every following stop step are still required.

Remote Control starts with the original pointer, native status and link
event. Each resume preserves the record identity and bytes through the
pre-launch boundary. A fresh complete link still qualifies. A continuation
without a link event needs one fresh status immediately after the current
pointer. Its slug must match its earlier parent, its identity must be new,
and its URL and the process registration must agree with that pointer.
The pointer may include the measured true noHistoryBackfill flag with
the native field widths. A new process may register a new bridge.
Cleanup verifies both prefixes, the accepted resume observation, the
restart stage’s independently observed process and its teardown. This
can prove cleanup while the Bash stop sequence remains unproved.

An independently reviewed native witness can settle a case when its
canonical receipt has the exact digest declared for that case. Its
receipt must also name the exact artifact, case and contract revision.
Only cases permitting a prior native source can use those receipts.
During qualification, composer controls, status and allowance variants,
own and busy watch, remote wake and person quiet time, and same-version
Bash restart require separate observations where the scheduled probe does
not capture them. The phone link's two cases, remote-resume and
remote-cleanup, are advisory (`ADVISORY` in the admission contract): a check
of the link, failed or unproved, never holds a release, and the check's
throwaway asks for no link (its launch check requires Remote Control off)
and waits for none. An admission records each as `advisory` with its own
digest, never as observed; its reader gate stays unbound, so every unmeasured
Remote Control form still holds its seat, and default eligibility neither
binds nor blocks on it. A native observation, were one ever made, stands as
itself. A held result writes a phone case never attempted as
`missing observation`, the same bytes as ever, which a held preparation's
details and its reviewed retry compare exactly; its report names both phone
cases apart from the evidence still needed, attempted or not. A phone check that failed (a hold, or
evidence rejected) is never passed either: its fixed reason stays beside its
label (`advisory: <reason>`, a fixed word, or `failed` for any other) and in
the attempt's `advisory.json`, written only then. Its absence says only that
no failure was recorded, never that no check was attempted: a write that
fails is not retried. Every earlier folder, retry shape and replay reads as
before, and a report names only those fixed words, never a stored line. Earlier attempts kept the
remote holds below as they were saved. The contract stays 4: every earlier
admission and result reads as it did. A copy older than this change refuses
an admission that carries an `advisory` record (its admission check knows
only native, witness and excluded), so it reads no admission at all: every
gate keeps its hold and the saved result reads as unreadable storage. It
never reads a phone case as observed.
A held result prints each case's form as what was expected, `(expected:
...)`, never as if it had been observed. A remote hold also names what each
launch's evidence showed, by the reader's fixed branch word and its class:
missing (`disconnected`), observed (`connected`), unproved (`no proved
connection`), contradictory (`prefix changed`, `native pointer mismatched`,
`bridge rows without native pointer`) or unreadable. The hold's reason and
its precedence over the two launches are unchanged. The hold report reads
both this line and the earlier one, which ends in the form alone, and a
notification already saved is posted as it was saved.
Local observations and cleanup continue. Remote wake still requires its
separate authority and witness. The probe does not provoke failures. A future locally
validated emitter or fixture must have a case-specific validator before
it can supply evidence.

Every provider-backed input uses the persisted reservation. The fixed
pre-tool hook admits only the probe’s bounded commands and reserves its
single child before starting it. It also admits the bare inbox watch at most
three times (its arm and two re-arms) and the restart probe once. The paid
ceiling is eight turns: the baseline input, five candidate inputs, the child
and the watch's one callback. There are two candidate launches, the resume
and the same-version restart. The screen step's local commands are unpaid.
The ceiling is charged by the reservation, before any transport. Each
reserved input also keeps a receipt beside its ticket, `NN.input.json`: the
door's one submit key sent (`submitted`), never sent (`not submitted`), or
begun with its outcome unknown (`uncertain`). A reservation without a
readable receipt of its own reads as uncertain, never as submitted, and a
held attempt's report says how many inputs it reserved and how many of them
were submitted, not submitted or uncertain. Missing cases hold at the exact observation. Sign-in,
failed launch or an unfamiliar question stops the attempt and closes the
disposable seat. A terminal hold files one report for each declared
recipient through the ordinary post.

Before removing the private seat, the collector samples its native records
once, including on a hold after restart. The attempt’s `result.json` keeps
only counts under `usage`, separately for root and child. `turns` counts
distinct model responses by message or request ID. `answered_prompts` counts
prompts with at least one linked response, so several tool steps can answer
one prompt. Each reserved payload can match once. Extra prompts and their
linked responses count as unreserved. Missing parent chains and unproved
child links stay separate. A match cannot identify who typed the prompt.
The eight contract slots include one watch callback. Native task notices
count separately as `notice_rows` even on a candidate without a version
binding. A notice alone cannot prove that slot. The callback’s model
responses count toward usage and remain unlinked to typed prompts.

Repeated content blocks contribute each token counter once. An unavailable
or conflicting counter leaves that response out of its sum. The corresponding
`unavailable_` count says how many readings the sum lacks. `spend_unmeasured`
is 1 for missing or incomplete readings, including an unreadable record or
an unanswered prompt. Counts describe the bounded sample at cleanup. They
cannot prove a provider charge or exclude a later write. Older results
lack this field. Review always hashes the original attempt bytes.

Contract revision 4 excludes, by name, the four forms no step of an attempt
can produce, each with the visible hold the ship shows instead where the
form appears unmeasured:
- remote wake: no driver can produce a person's remote input, and the
  reader refuses an unmeasured remote input form and holds the seat;
- reactive compaction: it costs a whole context, and the compaction history
  refuses an unmeasured automatic boundary;
- terminal overload: it cannot be produced safely, and an unmeasured error
  form holds the seat as `api error form unmeasured`;
- usage refusal: a walled seat is read from its pool's allowance, not from
  the refusal row.

An exclusion is a `contract exclusion` source whose evidence digest binds
the contract, the case and that hold. Admission accepts one for those four
names alone, and refuses any other case's exclusion or an altered record.
The attempt fills them only where nothing observed the case, so a witnessed
or native form stands as itself. A held attempt that stops before that fill
does not record one. Its report labels each unobserved name from that table
as a contract exclusion, never as missing evidence, and an error or an
explicit hold on the case stays that reason. Any other unobserved case stays
missing evidence.

Contract revision 3 requires these readiness, turn and remote proofs.
Earlier claims remain spent. Earlier receipts do not supply revision 3
evidence, and their saved files remain in place. The native
auto-default offer, inline and consecutive tabs, queue-normalized text,
queued or unwrapped hidden characters, and inline or queued wrapper-tag
escapes keep their narrow receipt behavior. Generic `local_bash` restore
after compact, generic resume-stopped hints, bounded unreadable old
evidence, generic queue-duration sweep and footer-only rest with unknown
tool state stay unknown. Unbound or alternate queue carriers, unmatched
children, late or completed `task_status`, and failed invocation,
monitor and reaped carriers lack settlement evidence. The reactive
interactive auto-compact form is distinct from full, precomputed, hook
and headless auto-compaction. Unfamiliar dialogs and geometries, other
refusal, renewal and account variants, and undated unbound inputs retain
their existing holds or unknowns.

During qualification the reserved wrapped-paste probe uses the normal
Door submission. Its native receipt must be the unique
matching root appended to the same joined record after the Door's final
pre-submit check, with the launch and the complete pre-submit prefix intact.
The collector requires this receipt before continuing to the queued probe.

A successful pass stores normalized case facts and capture hashes in the
immutable `admission.json` file. The receipt digest survives cleanup of
the staged binary. The persisted result and detailed status report
“qualified as evidence; not eligible” with the missing runtime support:
remote-resume, remote-wake, bash-restart, busy-watch, own-watch,
background-stop, child, model, effort, reactive-compact, terminal-overload,
usage-refusal, accounting and attribution interpretation. If an attempt
stops after publishing the evidence, status reconstructs the same result
from the verified receipt. Pin changes and seat moves require separate
authorization.

Launch, record, cache and receipt readers use the executable and admission
digests in the Claude pin. They check the first attempt and both reviewed
retries. Exactly one attempt for that executable must have a canonical
claim, complete result and matching admission together in its own folder.
Two complete attempts are ambiguous even if their admission digests differ.
A result reconstructed for status alone cannot qualify. Saved results
and publication still read a specific attempt.

The readers check the retry number, review and commit identifiers and the
shape of the prior file digests in that claim. Publication must verify
the review chain separately. Reading a record does not replay the review
or rehash prior attempts to validate these links. A result can include
measured usage or use the earlier format without it.

The Claude publication core takes either a reviewed second or third
attempt or a completed daily first attempt. The daily caller and its
schedule are separate. Publication never launches a check. While holding
the discovery and attempt locks, it compares the saved result, admission,
declared witness list and receipts, ship, baseline and publisher receipt.
It checks each earlier held attempt and hashes the actual claim and result
files. Both allowed first holds (baseline start and same-version restart)
can lead to a second attempt. Only the baseline start can lead through a
held second attempt to a third. The reviewed entry must independently
verify the original approval and invocation interval under these locks
and return the same claim and result hashes.

Daily publication requires a passed counted chain for the same candidate
and baseline with an explicit daily entry and a claim token. The later
daily service must provide
`claude_daily_publication.verify_locked(ship, digest, admission_digest, *, claim)`.
It must read a durable receipt produced only when the counted callback
claimed a new first attempt itself. The receipt must bind the ship, the
program, the chain's claim token, daily entry, time and look day, the
exact chain identity (including route, contract, code, candidate and
baseline), attempt number 1, both pin digests and SHA-256 of the actual
`started.json` and `result.json` bytes. The verifier must compare these
fields to the settled chain and qualification and return the two file
hashes in that order. Missing wiring, a manual or unknown origin, or a
receipt for an earlier attempt holds before publication claims the result.

The default eligibility policy evaluates the unique complete admission.
Only an affirmative decision permits publication. A missing policy or
review verifier holds. A later worker trial must supply any supplemental
proof through validated policy support. Publication changes no observation
or gate and retires no trial. The trial owner can check `published_for`
against the two digests and the original review after confirmed publication.
Only a first attempt carrying the verified counted token matches a
`None` review. A retry always needs its own original review.

Publication saves a claim in
`runtime/program-releases/claude/publication/<sha256>/` only after verification.
The claim binds both digests, the attempt, any review, the two file hashes,
the parent commit and the intended declaration bytes by hash. Until then
a hold leaves the result available. A repeat after the claim cannot apply
the edit again, even after rollback. If interrupted before recording a
verified commit, the same request restores only its own exact edit and
checks the previous pin. Unrelated changes hold for review. After verified
completion a repeat can finish a pending desk report using its saved
message identity. The last publication status appears alongside discovery.

The Door and pending input reader take one verified snapshot and apply
the wrapped-paste projection to an exact typed carrier bound to the active
launch and its joined record.
A resume also needs the old byte prefix, saved before the launch, to
prove the row is in the new suffix. The evidence, process and native row
must agree on the executable and version. An unbound row uses literal
matching. Watch, accounting and attribution use the configured digest in
their Claude cache identities. Accounting and attribution continue to
interpret records under their existing rules.

A reading binds the admission's release to the audited matchers only
through `harness/claude_eligibility.py`. Its central check takes a complete
admission alone: every case at its own executable identity. It then binds
each audited gate whose cases were observed natively or by a same-digest
witness. A partial, mixed or unreadable admission binds nothing. The four
contract exclusions leave their gates unbound, with their named holds.
Model and effort stay held even then: the control's answer and the
request-bound effort check take a bare version, with no record to prove it
by. A bound gate's checks take the admitted version only where the gate's
measured set holds 2.1.331. Forms no case covers keep their exact versions
and hold on the candidate: Monitor, failed-Bash callbacks, the scheduled
prompt, the data-flow bookkeeping, the result-first watch notice, the
timed-out foreground acknowledgement and a child's own background shell.

The rows must be the verified launch's. An admitted pin's launch writes
its executable evidence into its launch-journal event: the verified
digest, the native version and, for a resume, the joined prefix's length
and digest. Journal lines written before this keep matching their launch,
and bind nothing. A reading binds only when every row of the admitted
version lies inside the unbroken run of journaled launches that ends at the
newest one. Each launch in that run must name its boundary, with the bytes
before it unchanged, and the admitted launches' ranges must be the only
ones holding that version. Overlapping, unordered or unproved boundaries
bind nothing. A running launch binds only once it is joined. The seat's
Claude adapter, the accounting child and attribution take the same proof.
Attribution binds a record only through the one seat journal that names it.
Every binding is part of its reader's cache identity, and the module is in
the Claude reader stamp set. Qualification still reports "qualified as
evidence; not eligible": admitting a release, declaring its admission in a
pin and moving seats onto it are separate steps.

### Codex release provenance

OpenAI signs each Codex package archive in openai/codex's release workflow
with keyless cosign. Beside `codex-package-<target>.tar.zst` the release lists
`codex-package-<target>.tar.zst.sigstore`, cosign's own JSON bundle: the
signature, a Fulcio certificate and Rekor's signed entry. The certificate's
identity is `https://github.com/openai/codex/.github/workflows/rust-release.yml@refs/tags/rust-v<version>`
and its issuer is `https://token.actions.githubusercontent.com`. The release's
own SHA-256 listing and GitHub's asset digest come from the same host as the
archive, so they prove integrity only.

The batch reads `https://api.github.com/repos/openai/codex/releases/latest`
and downloads from `github.com/openai/codex/releases/download/` and GitHub's
asset host, nothing else (`codex_release.allowed`). A redirect is followed
only within that list. Requests use the Claude stager's transport: system curl
over HTTPS only, no proxy from the environment, bounded responses and one
shared transfer budget, each request logged in
`runtime/program-releases/codex/requests.jsonl`. The release metadata is
parsed strictly: the tag must be a stable `rust-v<version>` that is neither a
draft nor a prerelease, the asset names and URLs must be exactly those the tag
implies, and each asset appears once. The archive's length and SHA-256 must
match the listing.

Two checks run on the downloaded archive before anything of it is
decompressed, and both must pass (`codex_signature`):

1. The bundle is read as data. The certificate's subject, build signer,
   source repository, source ref and issuer must be exactly the identity
   above for the requested tag. The Rekor entry must be a `hashedrekord` for
   this archive's SHA-256, this signature and this certificate.
2. The declared cosign (`[release_verifier]`, checked by SHA-256 and by its
   reported version v3.1.4, which OpenAI's workflow signs with) runs
   `verify-blob` offline with the same identity and issuer required. It checks
   the signature, the certificate chain, the certificate's CT timestamp and
   Rekor's signed entry timestamp. The keys come only from the declared
   Sigstore trust root, whose SHA-256 is checked before it is read: the Fulcio
   chains, the Rekor key and the CT log key that this bundle names, each valid
   when the entry was logged. cosign reaches nothing beyond its inputs: it
   runs under bwrap with an environment of only its own variables, in network,
   process and IPC namespaces of its own, and of the machine's files it is
   shown only itself and the staging folder, read-only, and its private home
   there, writable. No system folder is shown, since cosign is one static
   executable; run so, it reached its own checks with nothing more. It so
   reaches no IP network, no abstract socket, no socket file of the machine
   (the session bus, a tmux server) and no other process. Without bwrap it
   does not start, and the look holds. Its zero exit is the only passing
   status.

cosign is another process and inherits none of the release code's open
descriptors, so it is never given a `/proc/self/fd` path. The staging folder
is written through the descriptor held open and named to cosign by its
ordinary path, `runtime/programs/.codex-stage/fetch`: the bundle, the archive,
cosign's home and the three key files derived from the trust root. Just
before each start that path must be the very folder held open (the same
device and inode); otherwise the look holds as storage and cosign does not
start.

A failed signature holds the candidate and never falls back to a digest. A
missing or changed verifier or trust root holds with its own reason. On a
refusal the hold keeps the last 300 characters of cosign's error stream,
printable ASCII on one line with the staging folder's name replaced. The
daily state keeps them as `detail` until its next look, and the one-use
command prints them on its held line; the status line shows only the reason.
Changing the verifier, the trust root, the identity or an origin is a
reviewed change. cosign's own release is signed keyless as
`keyless@projectsigstore.iam.gserviceaccount.com` with issuer
`https://accounts.google.com`, not by a GitHub workflow identity; a new trust
root is fetched and verified by the ship's security seat before it is declared.

A published Codex release tree is read-only: every folder `0500`, its files
`0500` or `0400`. The check before each launch takes a bundle folder of `0500`
or `0700`, owned by this user, and refuses any other mode; `runtime/programs`
itself stays exactly `0700`, and the bundle digest, the full-tree verification
and the file rules are unchanged. Anything that removes or replaces a release
tree makes each folder writable first, one at a time and never through a link,
under the release lock (`codex_release.remove_tree`).

Unpacking a verified Codex archive requires Python's `compression.zstd` module.
If the module is unavailable, the release check reports `compression.zstd is
unavailable` and keeps the current pin. No other unpacker runs.

The archive unpacks into a new private directory: plain relative names only,
no links or devices, no setuid, setgid or sticky bits, at most 4096 entries
and 2 GiB unpacked, read through a bounded zstd stream. Executables become
mode `0500`, other files `0400`. The package's own `codex-package.json` must
name `bin/codex`, the version and the target. The tree on disk must equal the
manifest computed while unpacking, and is published once by a no-replace
rename to `runtime/programs/codex-<version>-<target>-<bundle digest>`. An
existing directory of that name is used only after it verifies whole. The
receipt keeps the archive SHA-256, the signing identity and log entry, the
verifier and trust root digests and the installed tree's digest apart.

### Codex release qualification

The batch that verified a candidate qualifies it on the same claimed day, in
the service's background, never on its pass. Only that batch enters this
qualification: the candidate and the bundle must be exactly the saved
receipt's, verified whole again. The disposable ship alone declares the
candidate as its `[programs.codex]` pin, staged like any pin. The origin keeps
its declaration, and its seats keep launching the declared pin.

The case contract (`codex_cases`) binds the Codex reader and attribution
stamps, the source of the files that read and run the candidate, the case
names and their input limits. One check seat on the ship's ordinary Codex
subscription receives one ordinary order of at most 1 KiB. Each case is a
reading of that one turn by the ship's own readers: the launch on the
candidate's entry point and its version; the startup record; the screen as
the door reads it, empty and at rest; no queued input; the tool call and its
end; the turn; the delivery receipt; no limit and no refusal; the record read
twice with the same result; the subscription allowance shape; and the turn's
attribution to its order. A case that does not hold stops the attempt, and the
case stays reserved for review.

For 0.180.0 the fixed check sets its private session to 318 columns by
71 rows before the seat window opens and requests high effort. The longer
disposable workspace and a variable title can wrap the status twice at 80
columns. The measured crew layout already reads an unwrapped status of
varying length. The probe checks the actual launch pane size before delivery.
Quiet still requires the live record-first verdict and a separate composer
at rest. An unknown tool state still needs the door's launch-bound evidence.
The rehearsal and ordinary seats keep their own settings.

On Codex 0.180.0 the waiting-input check for an ordinary fresh start or
restart accepts only the measured 318 by 71 framed layout, GPT-6.3 Astra
with high effort. One queued follow-up during a delayed tool showed a
header five rows above the prompt and an item four rows above. The active
empty control and the final resting pair showed neither. Any preview header,
item or queue hint holds the check. A bound background reading at another
size gives no queue evidence there.

At the start of the first turn the record showed the turn open before the
user item appeared, with no preview on screen. The check requires a joined
record showing a closed turn, the last input completed and nothing queued.
A pending delivery still holds the check. The door must bind the ended
rest to the same launch and live pane. The initial empty control alone
cannot prove completion. Both full readings a settle apart must agree,
including the one running Codex executable proved by its own digest.
The measurement makes no claim about intervals between samples, input
hidden inside the program or a composer behind a popup.

An empty queue after the disposable turn cannot show how the program
displays a waiting message. Before a reviewed default change,
`qd release-default-check codex BUNDLE_SHA256` verifies the saved daily or
authorized candidate again and requires a passing receipt for that bundle,
publisher identity, platform and current contract. Changes to the queue
reader change both the contract and the rehearsal key. The check compares
the entry point's own SHA-256 with the measured queue executable for that
version. It also requires the queue reader at the declared pane size and settings,
counted completion and resting screen readers, and a measured context
window for each declared Codex model, including alternative pool choices.
A missing measurement holds the default. Disposable measurements can still
proceed. Optional features such as active allowance polling, paste clearing
and live setting changes keep their own version checks.

The first failing case also saves `first-failure.json` beside the fixed
campaign's state before the disposable is removed. It records the case,
phase, fixed reason, exception class, named probe verdicts, and the final
screen's recognized footer, box presence and bounded length, activity, and
prompt class. The turn-end wait has its own phase alongside the first
record join. This file stays structural.

Only Codex supplies this final observation. OpenCode shares the fixed
campaign writer and supplies no failure observer. For an unclassified
final screen at a launch held waiting for the composer, Codex also keeps
one private `first-composer-screen.json` per campaign. Its source label
`final-door-read` refers to the diagnostic read before teardown, which
may differ from the earlier hold. There is no extra screen read or input.
Classified or unavailable screens add no file.

The rendering preserves the captured line endings, spaces and cell widths.
Only complete, fixed interface labels and drawing characters survive.
Every other field is masked by cell, including ordinary names, numbers
and wrapped values. A partial frame, uncertain width, unsupported character
or excess size leaves only a withheld marker with the fixed source and phase.
Limits are 512 columns, 128 rows, 32 KiB of UTF-8 input and 64 KiB of
serialized output. The file is mode 0600 inside the mode 0700 campaign.
It never enters a verdict, receipt, log, post or status. Under the campaign
lock a complete private staging file is renamed into place. Reopening the
campaign can finish that rename without another observation. A failure
before staging can leave no capture. Storage failure changes no decision.

For the quiet and tool cases it also keeps `detail`: every sub-condition of the
ship's own idle verdict, as that verdict's own path decided it. idle.reading and
idle.second take an optional in-process observer and report, where each decision
is made, the record state and hold they used, the hold left once the tools are
cleared, the launch version, the screen they captured, the background reading,
and the reason for any skipped screen read. The detail is built from those alone,
with no further record or screen read. That covers the verdict's hold, reason label
and witness; the record's turn, queue and pending tools with its own hold; the
version and its background gate; whether the screen was read or why it was
skipped; the at-rest fields of the judged screen; and the background reading and
the first failing step of the same reader, and the footer area's shape (pane width, status row cells, and each row's class and cells between it and the footer), all on that same screen. Quiet's own at-rest
read keeps its short-circuit: 'not-run' after a held verdict, and 'no-screen'
when it ran and found none. The launch version comes from the launch the case
read, with the gate marked as reached or skipped. An unknown queue is never read
as zero. For tool, the
bounded tool evidence counts are kept too. `first_failed` names the condition that
held, or none. A diagnostic that cannot be read is named as such and never decides
the case.

A passed receipt proves the exact candidate for an explicitly chosen
throwaway launch. Moving seats onto it, or changing the declared pin, is a
separate step.

### The release chain: rehearsal before the counted test

`release_chain.advance` is the one gate between a verified candidate and its
counted test. Each program has one journal, `runtime/release-chain/<program>/`,
with one record per candidate digest. The record is written under the program's
lock and made durable before any spend: content, directory entry and rename. The
lock is the program's folder itself, held by a descriptor of it and checked private
and the caller's: after it is taken, the folder now at the path must be the one
locked, or the lock is let go and taken again on the folder now there. No separate
lock file exists, so none can be removed and created again to let two entries
decide at once. The lock is taken without waiting and held only to read, reconcile
and claim, never across a rehearsal, a test or a report, so a second entry (the
daily batch beside a manual one) finds the stage owned and returns.

A digest has at most one rehearsal and one counted attempt started by the chain,
each claimed in the journal before it runs. The evidence identity is bound when
the rehearsal is claimed: the route's name, its counted mode, its exact case
list and required set, both artifacts by version and digest, the code's commit
and tree, and the contract. A rehearsed record whose identity has changed holds
for review and keeps its evidence. A counted or evidence-only result answers
only its own identity: any other gets no answer and no spend, and the result is
kept as written. A changed baseline, code tip or day, or a restart, never starts
either spend again by itself.

A rehearsal's report is complete when every case of the route's fixed list has
a verdict and the teardown, fence and delivery are on record. It is eligible
only when it is complete, both artifacts were verified as the ones named, the
code and contract match, nothing was left, the fence held, the report was
delivered and no required case failed or went unreached. A `differs` label is
evidence and holds nothing. Only a compact, fixed form of the report is kept:
verdicts, labels, counts and booleans, never its text. On an evidence-only route,
or with an evidence-only result, the chain ends at `evidence-only` and never
admits.

A stage's owner records its outcome in a completion file of its own and applies
it if the lock comes within two seconds; otherwise the next entry applies it under
the lock. Only a legal transition of the running stage is applied. An owner seen
ended is checked once more for an outcome it recorded just before it ended; only
then does an outcome that was never recorded, or an owner that cannot be read,
hold for review, and nothing is retried. An outcome too large to keep leaves a
small hold, and so does an outcome that fits alone but not merged into its record. A route
takes at most 64 cases, so the largest record leaves room to report. A hold's line
keeps as many whole reasons as fit in 512 characters and counts the rest; the full
list stays in the kept rehearsal. The counted step's outcome is kept as a fixed word (passed,
evidence-only, held, busy, deferred, unresolved, error, unknown), never the
callback's text.

Every read revalidates a record against its own saved identity: the kept report's
exact case keys and strict types, its verdict recomputed and compared, an eligible
report under every stage that stands on one, the stage's spend values and the look's
day, the outcome word, and the report intent's key, attempts and owner. A record
that fails any of these, or an illegal recorded outcome, reads as unreadable. It is
never repaired, overwritten or spent on, and no callback runs for it.

The look that found the candidate is kept across midnight: the counted attempt
gets the look's own day, and every deadline counts from the look (10, 30, 50
and 60 minutes for verify, rehearse, count and publish; two hours at most). After
two hours nothing new starts and the candidate holds. A hold is reported under a
durable intent and a delivery key derived from the hold alone. Overlapping
entries never dispatch it together. Only a valid marker for exactly that key
proves a delivery, and once it stands nothing is sent again; a dispatcher seen
ended is checked for its marker once more first. One known to have failed, or
whose dispatcher ended without a marker, is sent again with the same key. `release_chain.status` names each hold and each stage past its
target, late or stalled, and an unreadable journal as unreadable. The chain takes
its rehearsal, counted test and report as arguments: it has no schedule, wiring
or publication of its own.

On a route without an ordinary check, the caller must name `entry`
(`daily` or `manual`) to claim the counted attempt. Under the journal lock,
`spend.counted` records that entry and the owner's claim token alongside
the time and look day before the counted callback runs. A caller that
reconciles or repeats the attempt leaves its origin intact. Older records
with only time and day remain readable with unknown origin. A daily
publication also needs proof binding this claim to its exact result.
The outcome word alone cannot establish that link.

A route may also declare ordinary work (`Route(..., ordinary=True)`, counted
routes only). Its candidate is then counted only when its counted test and an
ordinary check both pass, each under a claim of its own:
`counting -> qualified -> checking -> counted`. Its identity adds the pool and the
staged identity, which are the target, a relative entry path of at most 256
characters and the signed release identity, to the candidate. They are bound at
the rehearsal's claim like everything else. Each phase's spend records when it
was claimed, the look's day, the entry (daily or manual) and the claim's own
token.

The program's four callables (`Proved`) take and return plain JSON alone, and
the chain imports nothing of the program's. Each callable gets snapshots of its
own. The claim it receives is projected from the record (`claim_of`): phase,
token, `started_at`, day, pool, contract, commit, tree and candidate. Baseline,
entry and program stay in the chain. The ordinary check receives the counted
pass's three result fields, never its proof.

The chain takes a verifier's answer only as {outcome, claim, sha256}. A pass
counts only when the claim is exactly the one sent and the digest is the
chain's own SHA-256 of the proof's canonical bytes: sorted keys, compact, ASCII.
The proof must first be exact JSON, all the way down: no float, no non-string
key, and booleans kept apart from integers. It must also fit `PROOF_BYTES`
(12 KiB). Only a verified pass keeps its proof. Anything else keeps its word
alone (incomplete or uncertain) and holds.

Every read checks each kept result against the record's own projection of its
claim, and the proof against its digest. It also checks that the two tokens
differ and that the ordinary claim never starts before the counted one.

Before the ordinary claim, the kept counted proof is verified again outside the
lock. Straight after the locked read, before anything is created, applied, held,
reported or claimed, the record must be byte for byte the one that was verified.
A record that is gone or changed is left exactly as it is, and the entry returns
`changed`. A proof that no longer verifies holds.

Every spend is marked before it is claimed. Under the lock, a claim marker for the
digest and stage (`<digest>.<stage>.claim.json`) is created exclusively and synced,
and only then is the claim written into the record. The chain never removes a
marker. A journal that is gone while any of its candidate's markers, completion or
delivery files remain reads as unreadable, and is never recreated to spend again.
Likewise, no phase is claimed again for a digest whose marker or completion file
for that phase stands, under any owner. So a record restored to an earlier stage,
or deleted, holds as already spent (or reads unreadable) instead of spending its
rehearsal, counted test or ordinary check twice. That holds while the stage is
still running, before any outcome exists, and when a claim's record write was
lost after its marker. A running stage's own owner still reconciles its outcome
as before. Outcome files and delivery markers are written outside the lock only
into the folder the claim's lock was held on, checked by descriptor (device and
inode, owner and mode) before anything is created. A folder replaced meanwhile
takes no write: the outcome is left unrecorded and the stage holds at the next
entry as interrupted, and a delivery stays unmarked, so it is sent again under
the same key.

A verifier that raises while a qualified record's counted proof is verified again
holds the candidate for good: `its counted proof no longer verifies; held for
review`. That fails safe. Nothing retries it, and only a review releases it. On an ordinary route,
every spend time is canonical UTC, and a running phase's owner token is its own
spend's claim. A proof or a verifier's answer is walked without recursion and
refused as soon as its least serialized size passes its bound (`PROOF_BYTES`,
`ANSWER_BYTES`), before it is ever serialized. A route without ordinary work
writes exactly the fields it always did.

The largest ordinary record measured 45,056 bytes: 64 cases, a 128-character
pool, a 256-character path and both proofs at the full 12 KiB. Held with the
longest reason and a report intent, it is 45,772 bytes of the 64 KiB cap.

### Verification of Codex release evidence

`codex_admission` has no live caller. Its inputs are observations for the
release chain. It cannot reserve a phase, start a check, write a journal, mark
a program tested or select a pin. The chain remains responsible for the
original discovery day, the complete rehearsal and one durable claim per
phase before any spend. Rechecking evidence costs no further turn.

The counted qualification and ordinary check each need their own claim and
cleanup proof. A fixed qualification receipt omits the day. Verify it against
the exact campaign state, including the day, all fixed cases, no outstanding
reservation and completed teardown. A reviewed pass needs its corresponding
state. The discovered campaign has no pool scope, so verify the actual
subscription independently. An ordinary check needs the full check in a
disposable copy, the latest and definitive passing outcome, and a fresh,
unique tested mark for that same program. A minimal check cannot supply it.

An absent claim, run or required receipt leaves verification incomplete.
A contradictory claim or a run whose exit or cleanup is uncertain returns
`uncertain`. Neither result authorizes another attempt. Only a pass carries
the claim and a digest of the supplied evidence for the chain to retain.

The data-only entry points `verify_counted_json(claim, proof)` and
`verify_ordinary_json(claim, proof, counted)` take plain JSON values.
Each record must include every field, even those with defaults. The ordinary
check takes the retained counted result with exactly `outcome`, `claim` and
`sha256`. The chain must first call `verify_counted_json` on the retained
counted proof and check that its result still matches the unchanged record
before reserving ordinary. A result alone cannot establish that prerequisite.
Both verifiers return these three fields. The last two are null unless the
result passed. Each claim, result and proof has a 12 KiB limit on the same sorted,
compact ASCII JSON bytes used for its SHA-256, excluding the journal wrapper.
An iterative size and depth check precedes recursive decoding or copying.
Pool names allow up to 128 characters and relative entry paths up to 256.
The Codex verifier also checks the exact bundle path.

### Collecting synthetic observations

`codex_collection` is disabled. Its `collect_counted(claim, observations)`
and `collect_ordinary(claim, observations, counted)` accept one ordered list
of synthetic JSON observations. Each carries `step`, `phase`, `token` and
`data` and fits in 12 KiB. The independent reservation must match the claim.
A fresh counted run requires unused history and explicit consumption on the
original look day before work. A cached campaign pass cannot replace either.
The ordinary reservation must bind the separately reverified counted result.

Both phases compare the clean code, copied pin, selected pool and actual
launch while the seat exists. The counted measurements must match the unique
terminal campaign and its readback. The `written` observation retains the
insertion order of the state supplied to the writer. Its digest covers the
exact spaced ASCII JSON and final newline from `write_record`. The independent
`campaign` observation supplies the raw file bytes decoded as ASCII. The
proof keeps that text intact across journal key sorting. Reverification
checks its digest, writer encoding, complete state and ordered measurements.
The ordinary check also observes the wake
seat and captures the full outcome and unique new mark before the copy goes
away. The mark may cross midnight without changing the look day. Both phases
require clean seat exits, confirmed removal, a successful run return and
the same verified origin receipt and code after cleanup.

The proof retains both origin code and receipt observations, the verified
copy, the task launch and the phase-specific consumption or wake evidence.
Times must match UTC `datetime.isoformat()` with the explicit `+00:00`
offset and six fractional digits only for nonzero microseconds. The chain
supplies each claim's `started_at` from its independent `spend[phase].at`.
The counted reservation cannot predate the look day. The ordinary reservation
must be at least as late as the counted one. Each run must start at or after
its own reservation, with full precision. The ordinary check must start within the run,
and its definitive completion must fall between check start and copy readback.
Only the tested mark can round down to the starting second, as the writer
does. It must never follow completion.

Only a JSON verifier pass returns its result plus `proof`. A truncated list
returns only `outcome` set to `incomplete`. Conflicts, duplicates and unknown
observations give `uncertain`. The collector has no callbacks or storage.
The chain must establish history, reserve each invocation, reverify retained
evidence and hold interrupted spends for review. Replaying an existing verified
result needs no new collection.

### Rehearsing a release, uncounted

`qd rehearse codex --candidate DIGEST --baseline DIGEST` rehearses one staged
bundle beside another (`release_rehearsal`, with the program's adapter from
`harness/release_sources.rehearsal`; Codex's is `codex_rehearsal`). It counts
for nothing: it spends no one-use entry, makes no daily claim, writes no
qualification state, moves no seat and changes no declaration. Nothing of it
calls the fixed driver or its state writers. It shares the fixed cases' list
and predicates (`codex_cases.CASES` and `_case`) and runs each case on its
own: passed, failed with a fixed reason, or not reached with the prerequisite
it lacked (the tool turn, the owned record, the record's state or the one
matched task turn). One case's failure never hides the next.

Both bundles are bound by identity: version, target, the verified tree's
manifest digest, and the archive digest where a signature receipt holds one
(`signature-verified`; a bundle staged from an installed copy is a
`retained-pin`). Each is verified whole again just before every launch, and a
changed byte holds the run. The code is bound too: a clean worktree by its
commit and tree, or an installed copy by the commit its copy record proves;
a worktree with any change refuses. Nothing is fetched, and nothing of the
ship's declaration changes: a bundle in use goes to the leased path as the
declared pin, any other as a discovered candidate that only the disposable
declares.

The account-free start runs each bundle by its absolute path in a private home
(its own model provider at a local address, no credential, the program's update
check off, a measured effort) on a private tmux server, at the narrowest and
widest pane widths of the ship's Codex seats now up and the fixed 80 columns,
each at the longest workspace path a Codex seat has as its status line shows it
(a seat's own folder, or the fixed qualification's disposable). Nothing is
typed into it. A sign-in screen, an account question, an unfamiliar screen, an
exit or no composer within its patience stops that sample by a fixed label.

`--live` adds, at most once per ship and candidate digest and never retried by itself, the fixed probe's tool
turn and one plain turn (fixed words, no tool) on each version. The attempt is claimed for the candidate digest
alone, in this ship's runtime: the baseline is never claimed, and another ship, or a clone of this one, has its own
claim. It runs only once both account-free grids have passed whole on the bound bundles. Every paid input passes
one gate (`LiveGate`). The probe starts the seat, once; at its stage before the paste the launch is read, and it
holds unless what runs is exactly the bound bundle. The preflight is then taken at that moment (the old system's
release sweep quiet, the pool signed in), and, the first time in a run, the candidate's attempt is claimed. Each
turn is reserved immediately before its input: one plain and one tool turn per version, four in all, and a failed
turn counts. The plain turn goes to the seat the tool turn started; nothing starts it again. The baseline runs only
where the candidate's live part started. They run on the ship's own leased subscription path (`daily_live.invoke`),
unchanged, which carries any renewal of the pool's copy home back before the disposable goes. The pool is read
afterwards, and a signed-out reading told to the systems seats and the desk at once, only where a live start
happened; nothing signs in again.

Each account-free start runs offline under bwrap (`harness.rehearsal_jail`): an environment built from nothing, no
network, its own process and session, the system folders and the bound bundle read-only, and only the start's own
place writable; no home folder. A missing bwrap holds the start before anything is launched, with no fallback. A
bwrap that is present but fails when it runs is an invocation that exits at startup: the start was launched, and it
is read as not reached, by its fixed reason that the program exited; the account-free grid then does not pass whole,
so no live turn follows. Nothing runs outside bwrap either way. What ran is read from each process's executable, by path, device and inode against the bundle's own
files as checked just before the launch. The disposable root is swept only by the rehearsal that holds its lock,
at its start and at its end, and never by one that was refused. Each private tmux server a start or live part
makes is recorded, socket, process and start time, the moment it exists. A sweep ends a server a cut left only
through its own socket, once it answers as the recorded process; any doubt keeps that disposable whole and names it.
A start's folder and its record go only once its shutdown is proved: its own close answered yes, and every server
it recorded has ended by its process, never by a missing socket or a server that will not answer alone. Otherwise
both are kept whole, and the run holds at once: no further start and no live turn. Recording a server never stands
in the way of closing it, and a server is recorded once and for good. A start or live part with no server process
to record, or whose process cannot be read, holds before anything runs on it, and a recorded socket that answers as
another process holds the run; its record is never written over. A recorded process that cannot be read is no proof
that it ended. After the candidate's live part its teardown is checked, and one that is not proved stops the run
before the baseline.

Only structure is kept: each screen's kind (framed or plain), box state and
footer shape; each record line's kind, payload type, key names and, for the
forms observed, fixed labels and bounded counts; the tool calls' joins, worked
out from the values inside the disposable and kept as counts; and how the
record holds each typed input (exact, final newline dropped, another boundary
the receipt's rule reads, or absent). No screen text, record text, credential,
header or environment is kept. The evidence lies under
`runtime/release-rehearsals/<program>/<run>/`, folders 0700, files 0600, each
file bounded at 256 KiB and the run at 4 MiB, of which 64 KiB is kept back for a
held record. A result that would not fit, by its own file or by the run's total
with its report, is never dropped: before anything is written it becomes its
held record, with the fixed reason `the result exceeded its evidence bound; only
its held record was kept` in `bound`, and in `held` unless an earlier hold is
already there. The held record keeps the run, the code, each version's
identity, the paid turns, the fence, the pool and the hold, and nothing of the
starts, cases, observations or cleanup, so nothing in it reads as a pass or a
clean teardown; the saved result, the returned one, the report, its delivery
and the command's failing outcome all say the same. Six observations are read from each version's
structure and labelled `shared` or `differs` by that evidence alone, or
`unknown` where either version gave no reading: the composer's framing, the
input boundary, the counted finished messages, the reasoning summary's shape,
the long-path status wrap and the opaque tool finish. Nothing is expected of
any of them.

The Codex record pass also observes completed items, calls and outputs.
The reader's own checks supply the first failed predicate, including the
dated row and native process joins. The earlier session metadata supplies
the version. The facts distinguish missing fields, nulls, booleans,
integers and signs, empty lists, empty strings and mixed lists. Only
schema names, fixed labels, booleans and bounded counts enter these facts.
Additional keys are counted without copying their names.

The isolated reader takes other rows through the normal event and response
dispatch. An unfamiliar row that makes the reader lose track of tools is
reported in record order, even before the first completion. A later failure
cannot replace it. The reader keeps its native process state across turns.

The additional links require ordered dates, a start and end for the same
turn segment and either consecutive ordinals throughout or none throughout.
A tracked process may exit directly or return a session. A continuation
requires a unique earlier return, a matching input at the time of the call
and either the same handle on return or an explicit exit. The input type
and join are separate from the output shape. Where a unique link exists,
`origin_back` counts detail rows back to the original session return. It
ranges from 1 to 47. An opaque call supplies no process evidence, even if
its output resembles a handle. No link proves settlement.

Duplicate calls or outputs withdraw the segment's links, including earlier
ones. Reused handles, overlapping writes or unproved process joins withdraw
that segment's process links. The affected side has `links_known` false.
A gap, missing boundary, unreadable row, unfinished tail or cut at the line,
shape or 48 detail row limit leaves overall coverage and the first failure
unknown. List lengths and extra key counts saturate at 99.

After the standard evidence and any delivery receipt, the adapter's
optional observations go to `turn-facts.json` within the same ordinary
budget. Only that final file counts. Read each side with the same side's
version and manifest digest in the adjacent `result.json`. Binding requires
the matching recorded version and observed executable. Completeness also
requires a whole scan, known links, both live turns, unchanged fence, successful
teardown and no hold. A missing file or side, failed capture, unbound
version or incomplete observation cannot support a version entry. A
reader rejection recorded in a complete observation explains the rejection.
It grants no credit. No extra input, record pass or change to the six
comparisons, verdicts or paid limit follows from the optional evidence.

The disposables lie under the system's temporary folder in a private root that
one rehearsal owns at a time, never under `~/dev`, `~/data` or the scratch
disk. Cleanup runs on every path, interruptions included. Afterwards the run
proves that no process it started is alive (by pid and start time), that none of
their listeners is left, that its tmux sockets and its folders are gone; the next
start sweeps any disposable a cut left. The ship file, the release claims and the
fleet's declarations are digested before and after, and any difference fails
the run. The report is written on every path, and posted with `--to SEAT --re ID`.

#### Claude Code's adapter, offline

`claude_rehearsal` binds a Claude Code executable by its own SHA-256 through the
adapter's `bind`, from exactly one of two sources:
- `retained-pin`: the digest is the declared `[programs.claude]` pin, verified
  by that pin's own `check_entry` and `verified`;
- `signature-verified`: the release look's whole pending receipt names the
  digest (`claude_release.staged_candidate`), verified by
  `claude_release.verified_executable`.
Anything else binds nothing. A staged folder without a receipt is never taken
for a retained pin. Each check runs before the run and again before every
launch, and keeps the device and inode of the file it proved. What ran counts as
the bound digest only where `/proc/<pid>/exe` is that path and that very file.
The identity says `digest_kind: executable-sha256`; Claude Code has no archive
digest and no tree manifest.

A start runs under bwrap and nothing else:
- `--clearenv`, then only HOME and CLAUDE_CONFIG_DIR inside the start's own
  place, TERM, LANG, a minimal PATH and the switches that turn off updates and
  nonessential traffic;
- `--unshare-net`, `--unshare-pid`, `--die-with-parent` and `--new-session`;
- `/usr` and `/etc` and the one executable read-only, the usr-merged links as
  the host has them, and the start's own place read-write. The home folder is
  never bound.
No bwrap, or a sandbox that does not start, holds the start: it never falls back
to an unsandboxed one. A missing bwrap, or a check that fails just before a
launch, raises `HeldBeforeLaunch`: the start is kept as `held` and never counted
as launched, the whole run holds and no comparison is made. Signed out, Claude
Code shows a sign-in, a folder-trust or an account question, or a composer. The
first screen is kept by fixed label and box state only, never its text, an
address or a code. Each sample's reading is kept, and a start that read none is
kept as what stopped it. The offline observations are compared only when every
sample of both versions read its first screen and was read from the process to
be the bound executable. Otherwise they are `unknown`, with what was incomplete
named (the adapter's `incomplete`), even where both versions missed the same
sample. Every observation that needs a sign-in or the live part is `unknown`,
with that prerequisite named. The report names a Claude Code version by its
executable's SHA-256 and, where a receipt holds one, the signed release
manifest's. Its `ran` line says the bound program only where every launched
start was read to be it; otherwise it says how many were.
The registered adapter still refuses live requests before consuming the attempt.

#### Dormant Claude launch rehearsal

`harness/claude_bounded_rehearsal.enter` is an internal entry with no schedule,
command or registered caller. A future dispatcher must supply a verified
candidate, the durable original look, the engineering seat and the discovery
batch state. A carried receipt or a file timestamp cannot establish that look.
The caller must run on the installed copy's main thread with an available
deadline timer. The loaded instance, package proof, commit and that commit's
tree must agree. A single dispatcher and the original look record remain
prerequisites for activation.

The `claude-daily` route binds `claude-ready-v1-q4` with two required cases,
`fresh-pin` and `idle-composer`. It stops at `REHEARSED`. No reservation,
observation or verdict here counts toward the separate qualification.
Both versions must pass the full default offline grid at the narrowest and
widest available widths and 80 columns, deduplicated, at most six starts.
Other settings remain unknown. The candidate goes first in a fresh leased
copy. Only a complete candidate with clean teardown permits the baseline
in another copy. The same declared subscription must be available before
launch, at each use and afterwards. The origin keeps its declaration.
The disposable baseline retains its file or bundle form. The candidate is
copied from the verified stream to a flat pin and verified again after reload.
The copies omit inherited admission digests. A competing candidate holds.

Each side gets one local 120 by 50 worker, no resume, remote control,
opening, inbox work or typed input. Its server, process start, pane, launch
arguments, version and verified executable must match. The captured composer
must be empty and idle with the door open and no queue or question.
A native root or child transcript, even partial, holds for review.
An absent record leaves provider spend unmeasured. The input limit is zero.

Work ends within ten minutes of the claim or thirty minutes of the original
look, whichever comes first. The last minute is reserved for teardown and
reporting. Readiness has at most sixty seconds per side. An overrun holds.
The adapter checks the full case maps on both versions, the origin, the
release pair and the absence of leftovers before saving. Engineering and
the captain receive the report through saved intents. Settlement rechecks
the exact stored result and report. On interruption the owned sweep retires
only proved scratch and retains uncertainty. Recovery can finish a saved
delivery or reconcile an exact completion. It never starts another program.

### Selections and explicit defaults

`harness/capabilities.py` owns pure effort/default metadata. Capabilities distinguish levels, none, unknown and synthetic unrestricted text; complete vocabulary and exact-version measurement are separate. Pi's complete vocabulary is off/minimal/low/medium/high/xhigh, measured on 0.74.2; OpenCode has no seat effort control. Other CLI vocabularies remain unmeasured until established. Catalog/model support cannot be inferred from a level.

Pure ship loading rejects concrete effort on a no-effort harness or outside a universally complete vocabulary. Doctor, launch and running controls reuse their appropriate installed/running version observation. An unmeasured version passes with an explicit unchecked note; missing evidence is never invented. `qd controls --harness NAME` exposes the same metadata without ship lookup, tmux or native probes; it conflicts with an explicit seat.

Independent `model_mode`/`effort_mode` values are named or program-default. Named requires its string; explicit default requires it absent. Omitted modes retain legacy strings, including literal `default`. String pool choices inherit modes; inline choices own/reset theirs. Endpoint programs require a model; effort-default is allowed even when no effort control exists.

Explicit defaults omit native flags/generated selectors. Known conflicting template/settings/profile/environment selectors refuse by scope; unclassified declaration overrides refuse rather than being silently removed. Adapter baselines and unrelated model options remain. A marker neither proves account support nor resets a resumed conversation. Text labels it `program's default (not checked)` and keeps real observations separate. Mode changes need relaunch; named-to-default changes requiring deletion refuse through set with an explicit-edit remedy. Adopt saves actual observations with named modes.

### Measured receipt and screen behavior

The [door](door.md) owns transport and waking policy. Layout recognizes only supported forms. Tmux soft wraps are joined before parsing; padding, hard newlines and punctuation remain significant. Grok 1.0.77 uses styled rounded composer/footer/hint frames; its optional `Weekly limit left: N%` footer field preserves the same composer reading and supplies no quota wall. The exact faint model-argument hint may be discarded only in its measured picker context. Unknown styles or hint tuples stay unknown. Indexed colors 16–255 decode as xterm cube/grey; system colors stay unknown.

Claude Code 2.1.317 expands pasted tabs to four spaces and escapes an opening `<pasted_content` wrapper tag. Its measured hidden-format-character sanitizer is applied symmetrically, preserving native context exceptions. These projections require every version-bearing row since the attempt to name that version; missing/other versions grant no projection. No near match is accepted.

Claude Code 2.1.331 records a single tab before a character of its line as four spaces, wherever it stands in the line, removes zero-width space (U+200B) and escapes a literal opening tag, `<pasted_content>` or `<pasted_content id="…">`, wherever it stands. The leading tab and the tag on its own line were measured in the qualification witness; the tab between words and the bare tag inside a line were measured in a delivered message whose first look missed it, so the door typed it again. Receipt and closed-record checks use these projections for a native wrapped, typed root user row with matching wrapper IDs, equal nonempty `promptId` and `turnPromptId`, and no joined queue input. Every dated version-bearing row since the attempt must name 2.1.331. A closed record checks for presence from the first attempt. It also checks the carrier projection from the current attempt’s receipt boundary for rows at or after that boundary. Closing tags, other tag shapes, other hidden characters, consecutive tabs, a tab that ends its line, and queue inputs retain their literal comparison.

Claude Code 2.1.331 can end a simple root turn on a terminal API overload without writing `turn_duration`. The pinned program text shows the interactive failure path, and a stripped 2.1.330 record corroborates the row shape. For 2.1.331, the reader accepts an explicitly root synthetic assistant error with native HTTP 529, `server_error`, `failedResponseHadNoToolCall` and one text block. The error must follow a dated root prompt from the same version and session, as its first assistant row, with no foreground or unresolved Bash work. The error's timestamp ends the failed turn. Queued input still needs its own receipt and tool lifetimes still require their own evidence. A regular assistant stop reason and the older release's error row still need their existing completion evidence.

The same release writes a simple terminal subscription refusal as a synthetic HTTP 429 assistant error with `rate_limit`, `usage_limit_reached`, rejected plan-window metadata and the same no-tool marker. The loopback witness appended an informational notice and omitted `turn_duration`. The reader closes the turn at the refusal when its native parent links lead to the dated root prompt in the same session, directly or through the witnessed context attachment forms. The existing allowance reader determines the wall from its own refusal metadata and reset time.

The same release ends a turn on a failed connection in two measured forms. Each is the synthetic `server_error` envelope with `apiError` `connection_failed`, no status, no quota or limit parameters and no `turn_duration` after it. When retries never reach the provider, it carries `failedResponseHadNoToolCall` and no stream fields. Its parent is either the result of a tool or the last of a typed prompt's first-request context attachments, in their measured order (`session_context`, `date`, `credential_org`, `prompt_snapshot`). The second parent proves the turn had no model output. When a reply is cut off mid-stream, it carries `truncatedAfterOutput` and `streamCutCause` `stale_connection`. Its parent is an assistant row of text, or of thinking alone ending `end_turn`. Except for the text parent, each new parent must be the last row with a uuid before the error. The typed lineage must also be an unbroken chain of distinct ids from a native typed root, and any further attachment ends it. The reader ends the turn failed (`connection_failed`) only while that row is the record's tail, allowing only the measured untimed bookkeeping (`last-prompt` naming it, `data-flow-records`, `cost-state`, `tools-used`, `derived-from`, `file-history-snapshot`). The same allowance holds after the HTTP form. Any later row voids the end, and queued input and open tools still hold. Any other parent or field stays an open turn.

On any other version, a root assistant row with `isApiErrorMessage` true holds its open turn as `api error form unmeasured`. The door withholds delivery and reports `held: api error form unmeasured`. Status names the seat and the service posts its usual needs-human alarm. A `turn_duration`, another proved close, or a proved new turn ends the hold and the ordinary delivery checks apply again. For a person's seat, sliced accounting carries the named hold beside the turn failure in the service's published operational reading. The qualification's terminal-overload and usage-refusal exclusions name the same hold.

Claude Code 2.1.325's measured Bash background call/result, notification enqueue, remove, queued-command attachment and user notification carriers share the existing task lifetime reading. A terminal enqueue ends its own task immediately. Later copies on measured carriers keep that first terminal time and change no task state when their task identity and terminal status match and their timestamp is at or after the task start; a copy can be stamped earlier than the enqueue. Different identities/statuses, times before the start and unmeasured carriers remain unknown. A running local_bash task_status restoration attachment is also measured at 2.1.325: an isolated native capture compacted with a long background command still running. The synthetic background-running fixture preserves its field shapes without native identities or text. Its user notification also accepts exactly the origin keys `kind`, `producer` and `runId`, with `kind=task-notification`, `producer=session-task` and a nonempty string run id; the original origin shape remains supported. Its `ai-title` rows are title bookkeeping only when they contain exactly `type`, string `aiTitle` and nonempty string `sessionId`. Unmeasured versions and carriers remain unknown. Notice tags inside foreground tool output are ordinary result text: they supply no background execution evidence and cannot invalidate an enqueue completion. The resting-watch candidate recognizes the framework's bare command and the absolute command rendered for the record's own ship; only one current registered candidate is set aside by the shared idle proof. Measured 2.1.325 async Agent calls are joined by their native `agentId` result to `ROOT_SESSION/subagents/agent-AGENT.jsonl` beside the root record. Native same-session, same-agent child Bash calls and their background handles are read separately from root calls; matching root notices settle them, and nowhere notices remain unknown. An async launch result and an interim completion-tagged notice do not finish the Agent: its latest child turn must have returned with measured `end_turn`, with no pending foreground/background work or queued input, and a child return after its background terminal notices so that a callback cannot be mistaken for a final return. Child work without an end notice stays pending. A pending child Bash call before the current measured resumed launch, proved joined to this same root record, is instead `ended-by-relaunch`, never completed; the native exit measurement killed both root and child commands before their normal end. Child and joined-launch fingerprints invalidate cached readings even when the root file is unchanged. Older Task forms, nested/unmeasured delegation and unrelated unknown evidence stay unknown. The shared idle proof is unchanged. API request blobs are copies, so their tool blocks neither open nor close calls. Parallel native calls are joined to their own results by id, independently of result order.

A root background Bash task that the task notice queue holds (`held-task-notification`, and nothing else against it) is `ended-native` in the reader's final tool projection alone when the program itself reported it terminal through an exact, unique chain: one dated, same-session, non-sidechain root call; one such result of it, an exact acknowledgement (a watch only where its arm was exact) naming this task; and one such root `task-notification` callback in a form the queue itself proves by its exact text (the completion, or the timed-out task's no-matches completion or failure), on one explicit version measured on the linked releases, the same for all three, in that row and time order. No second call, result or callback for the call or the task id, before or after, no other mapping of either, one notice text on every carrier, and no running status, stop or other evidence after the callback, by row order or time. `stopped`, `killed`, a resume or transcript form, a queued or attached copy, the earlier releases' carriers and any other invalidity never count. The evidence is read once per complete row, before the queue takes the row, as bounded counts per call and task id, so an append reading and a cold one agree. Both tool views come from one reading of the child sessions, with the same paths, leaves, launch, errors and extra work. The projection is applied last, to the active and pending tools alone, and not where a later hold already made pending tools unknown: turn closure at a limit or a provider error, the turn-end inference, watch completion, the queue and its holds, children and process checks all read the background as before. The task itself is never changed and no process exit is claimed.

On 2.1.331 a described background Bash command can finish during the next typed turn. The reader credits this completion only in the final tool projection. It follows the direct call and its plain acknowledgement through the first timed end to the next typed prompt. A main-thread request and data-flow row precede the enqueue. A thinking block and one direct foreground Bash share that request. Either the notice removal follows immediately or the complete seven-row session metadata run comes first. The foreground result follows the removal in the file, then the recorded attachment on that result. Its time repeats the enqueue time or leads it by one millisecond. The attachment and removal must match the enqueue text, both removal identifiers must match the attachment, and the text must identify the original call, task and acknowledged output file. The ledger must follow that attachment to the turn's own timed end. The entire interval from the background call through that end must fit one joined launch.

The reader checks the launch and uniqueness again on each reading. Duplicate carriers, conflicting ownership, a changed launch or incomplete evidence withdraw credit. The queue still judges consumption from enqueue to end, independently of the longer interval needed for the command. The stored task, queue holds, input receipts, accounting and watch proofs keep their own readings. This form has no measurement on 2.1.358.

Claude Code 2.1.331 also delivers an own Bash notice by a queue enqueue with its content, then a dequeue without content, then the recorded linked notice row with the same text, all in the record's own session and in that order. The queue settles only on that whole sequence. The resume `stopped` notice of a task the previous process left running (its measured row form and fixed note) is a named queue hold until its relation to the watch's own delivery is measured. A Remote Control seat's own Bash exit read through the checkpointed resume arm keeps that name when the attempt does not settle, with the attempt among the hold's details, as it was named before that arm was measured on such a seat. Any other unresolved notice, and any other relaunch that does not settle, keeps the generic queue reason. Measured version-one data-flow rows carry bookkeeping. Snapshot tool uses and ordinary tool events name tools and their identifiers without arguments or input text. The short memory-write event identifies a memory entry, and the session UUID or unknown/null source identifies provenance. These events can also appear in an ordinary row, alone or with one exact listed response reference. An ordinary Read event requires that pair and records neither a user prompt nor a queue operation. A Remote Control link needs its measured startup or resume join. A Remote Control input needs its measured input join or stays held (the person's quiet time also joins the measured plain row to the queued input written right after it, docs/design/door.md). A restart's opening has one more join, proved at every reading against the seat's trusted launch journal (`claude.restart_opening_verdicts`, one verdict per launch; `claude.restart_opening_verdict`, the current launch's): at each Claude restart on a release whose restart opening is measured (2.1.331 alone today, `claude_opening.VERSIONS`), the journal line qd writes for the launch (`record-launches.jsonl`, `provenance.launch_event`, through the adapter's `Harness.restart_opening`) also keeps the opening's SHA-256 digest and the launch's literal version (`restart_opening`), never its text, only where the launch resumes the joined record's own session, so that the proof survives a move or another restart that replaces the launch file; a line without that field, every earlier one among them, proves no opening, and the five exact comparisons of a fresh launch event against its journal line read such an older line without that field alone (`provenance.same_launch`, `provenance.expected_line`). Each launch window, from its start to the next launch's, is proved on its own, so two openings on one record are two proofs, and the whole proof, the request's own time included, lies before the next launch's start and before its first activity in the record, with nothing after that dated before it: the launch is a restart of this same record on 2.1.331 itself (as are the root, each attachment and the request, whatever a binding admits elsewhere), an earlier launch joined before it, its journal line carries the opening's digest, and for the current launch its own saved words still end in `--resume`, the record's session and that opening, as the adapter writes them; exactly one root in the window carries that opening (by its prompt text's digest, list form included), with nothing before it since the launch but the opening's own one enqueue and then one plain dequeue; nothing physically before the launch's place in the record is dated at or after it, and from the previous launch's place through the request every activity dated by its own row is in time order, so a row with a stale time cannot carry an input of this launch behind it; no unreadable, malformed or unfinished line lies anywhere from the launch's place to the request; between that root and the event stand only the measured context attachments, each at most once in their measured order, each parented to the row before it; the event is the exact one-item form and the first Remote Control input since the launch; and its own request write follows it, exactly one user blob holding that opening as one text item and nothing else, whose request names after that blob only this write's own other blobs. The event is then the opening's own and no person's input, in the receipts, the quiet time and the tool state alike. A typed root bound by the full typed join is read by it as before. A phone enqueue after the event, a mixed, second or repeated event, an unknown row, an unproved launch, a record that ends before the request, or any other doubt leaves the event unknown, as before. A second form of the opening, measured once on 2.1.331, is recognized only to say why it is held (`claude._MeasuredRestartOpening`, `claude._measured_window_verdict`). In that form the program delivers the opening through its own queue as a queued human root whose text is the argv opening with exactly its one trailing newline removed; any further terminal whitespace is a rejection of its own. The root has exactly its measured keys, origin and turn origin human, and its prompt id equals its turn prompt id. Then come exactly five context attachments in their measured order (`claude.MEASURED_ATTACHMENTS`, ending in `remote_session_change`), each with its measured keys and parented to the row before it; the bridge session row, `bridge_status` parented to `remote_session_change`, and a file-history snapshot; one data-flow row carrying the Remote Control input event and only a response companion of the measured keys; and the answer, parented to `bridge_status`. Before the root stand only the previous launch's turn end, its last-prompt naming that turn end and its cost-state, then its own relaunch rows, each at its measured place (`claude.MEASURED_PASSAGE`): a killed and a stopped notice of calls in this record, each with its plain dequeue, tools-used and snapshots, a textless enqueue and its dequeue, the stopped notice's carrier, which is the root's parent and carries the stopped notice's text, and a request write. Everything else before the root refuses. Three parts have no proof, and each holds the form wherever it stands: the textless enqueue's origin, the request write's parent and payload, and the `remote_session_change` attachment's own fields, whose keys and types were never measured on 2.1.331. So this form never binds. Its verdict names the parts that hold it, and every hold of the walk, the mixed Remote Control input among them, stays as it is. And a snapshot carrying a Remote Control event needs the measured startup join. A row mixing one Remote Control input event with response entries holds the person's quiet time and moves because the event has no time or established link to typed input. The data-flow envelope carries no program version. Its metadata supplies no turn, input, tool lifetime or time evidence. The program's placeholder reply (model `<synthetic>`, a stop-sequence reply with no output: its API error envelope, or the 2.1.331 resume placeholder marked not an error, made by the program, with its fixed text) never replaces the last model that ran. Claude Code 2.1.331 records an explicit background Bash call and a timed result with its task ID. A timed `TaskStop` call and successful `local_bash` result naming that ID end the root shell. Its async Agent result joins a unique child ID to the child record for the same session. A child Bash completion joins by tool and task IDs through the root queue's matching enqueue and `delivered_to_agent` removal. The child must return with `end_turn` after its own work settles. The final Agent notice must match the same child ID and the result's bounded `outputFile` string. That string is used only for equality. An interim Agent notice names the call and leaves the Agent pending.

Claude Code 2.1.331 can also queue a typed prompt with an enqueue that has no content: exactly the four envelope keys (type, operation, session and time). The input reader binds it to the prompt only on the whole measured sequence, every row physically next to the one before, in the record's own session: that enqueue with nothing else queued (no other enqueue outstanding and the reader's own queue empty); only known bookkeeping (a kind the input walk already ignores, never a queued-command attachment; measured: last-prompt, custom-title, agent-name, mode, permission-mode, session-owner, atis-latch) up to the next queue operation, one dequeue in the same textless shape; then bookkeeping and one compaction boundary on 2.1.331; then bookkeeping and at most one data-flow row the reader takes as metadata (measured: the compaction's snapshot) up to its summary; then bookkeeping (measured: eleven restored attachments and a file-history snapshot) and the informational system row on 2.1.331, then the prompt as a plain typed person row on 2.1.331, and after it only bookkeeping up to its own answer: the root assistant row of the same session on 2.1.331 whose parent is that row. Until the answer is written the binding is unproved and the enqueue stays skipped; the answer is a row the reader's cache counts as input-relevant, so its append gives the same reading as a fresh one. The enqueue's time is no later than the dequeue's, which is no later than the row's, and no other typed input in the record has either time. The prompt is then one consumed input, accepted at the enqueue and taken at that row, never also an accepted input of the row. Any other row in the span, another candidate or a missing part leaves the enqueue skipped as unrecorded queued text, as before.

The native Agent notice is read from a timed enqueue, textless dequeue and user row of the same session. The user row carries the same notice text plus the measured system prompt origin. It starts a root turn at the user row's time and yields no human input receipt. An unresolved carrier leaves the queue and tool state unknown. A notice for work from before manual compaction that arrives after it leaves tool state unknown. A completed `task_status` attachment also leaves tool state unknown. Later ordinary turn completion and a resumption of the same record retain that hold.

On Claude Code 2.1.331 alone, a synchronous `Agent` can also return a `completed` result. Its direct call and unique result share a tool ID. Both parent and source links must name the calling assistant. The typed result names exactly one native child in that session and accounts for every tool it used. The reader checks the child again on every reading. Its dated sidechain must lie between call and result and finish with the two measured `end_turn` blocks of one message. A missing, extra or conflicting child, an unread row or later work keeps the hold.

The child must have the measured sequence of context attachments. The reader checks each attachment's fields, rendering, placement and link to the preceding identified row. Unknown or changed forms keep the hold. The final thinking block must name the last token reminder as its parent. The text block immediately follows and names the thinking block. Times strictly increase along those two links. The two blocks share a fresh message ID and finish the file. API request copies in the metadata gaps are optional and provide no evidence.

After the fixed opening context, one optional thinking block may immediately precede the first direct `WebFetch`. Each group starts with a call and ends with a return or a data-flow row. Every call in the group must have both its return and its data-flow item before the first context attachment that closes the group. The first group closes with the result snapshot, instruction delta, token reminder and request. Later groups close with just the reminder and request. To continue, a thinking block and a text block must lead directly to the next call. Slug presence must be consistent across attachments.

Calls can return in any order. Each call needs its own later doubly linked six-field response or explicit error and exactly one version-one data-flow item. All three counts must agree with the parent. Each item names an existing call and carries one or three nonnegative integer counters. A singleton follows its return and either width is valid for a response. An explicit error takes one counter. Batches name consecutive calls in call order with one width throughout. Three items have one counter each and all three responses must be present. Four items have three counters each and only the first response is still due. It must arrive before the end. Neither bookkeeping nor an API request copy proves completion. Background commands, watches, delegation and unmeasured work remain unproved. The asynchronous notice rules and the root's own tool and queue checks still apply.

A same-session Claude Code restart from 2.1.317 to either 2.1.317 or 2.1.331 can leave two notices about the old inbox watch. The reader joins the old killed enqueue and dequeue, the resumed stopped enqueue and dequeue, and the transcript-only user row to the same acknowledged Bash task, tool call and session. The reader settles the relaunch only when the full sequence is present. The 2.1.317 resume has a tools-used row between the pairs. The 2.1.331 resume records a derived-from link before the user row. Both user rows name their version and the original turn's parent. The old watch ends by relaunch, and the last completed turn and input stay intact. A measured 2.1.331 manual compaction can also retain a running own watch. Its `local_bash` attachment must match the earlier acknowledged task ID, tool call, exact watch command and output path. Idle still requires the seat's current watch registration.

An aggregate stopped notice in 2.1.331 lists distinct task labels and carries no tool-call field. Its own exact enqueue and textless dequeue are followed by a textless enqueue and dequeue, an empty file-history checkpoint, and the matching transcript-only row. The transcript row is dated 1 ms before the second enqueue and after the notice's own dequeue. All six rows must be consecutive and the transport must fit one joined launch. This retires the single notice from the queue. Task ownership, task outcomes, accounting and input receipts still depend on their ordinary evidence. A duplicate or mismatched carrier or a changed launch keeps the notice held.

Claude Code 2.1.351 stops the previous launch's running root Bash tasks as a group at a restart (measured once, m352). After the old turn's end and its checkpoint (the last-prompt naming that end, then the cost-state), on an empty queue, it enqueues one killed notice for each running task, each in its measured killed form (from the task's one proved source: an ordinary task's own acknowledgement or an exactly acknowledged watch's origin) for a distinct pending, valid, dated, uniquely and exactly acknowledged root Bash task of the old launch called no later than that end; every dated row of it in time order, and at its end every task still pending is one it killed, with no unanswered, unknown, unbound or early call beside them; then as many plain dequeues; then one grouped stopped notice (distinct task labels, a summary and a note) and its plain dequeue; then its transcript-only carrier, parented to the old turn's end, with that notice's text, on the same release (`GroupedRestart`, gated on its own literal release whatever a binding admits). The labels are never counted against the kills nor bound to a task. Any other row inside the sequence, a new turn, answer, call or second notice, fails it, and the reading holds (`grouped-restart-unproved`). A completed sequence settles the killed tasks as ended by the relaunch only where each reading proves it again (`claude_watch.grouped_restarts`): the joined launch resumes the record's session on the same release and is the newest of two or more, the old turn ended after the previous launch began and before the current one, each killed task was called, acknowledged and last seen within the previous launch before that end, the carrier was written at or after the current launch began, and qd's teardown record names that previous launch in format 2. Where in time the kills and the stop fall against the current launch's start is not measured, so it is not required. Once the seat is launched again, an earlier stop is no longer proved and holds for the record's life, as an earlier restart watch does. An `api-request-route` row was measured at two places in the sequence (between the last-prompt and the cost-state, and between the stop's dequeue and the carrier), in its measured form (`route_row`, below): it is counted there, once at each place, as the sequence's bookkeeping; anywhere else inside the sequence it fails it. The joiner reads each row before the one-exit relaunch reader; a row that reader takes privately inside an open sequence fails it. On 2.1.351 the release check's bash-restart case reads this same sequence and proof (`claude_qualification_evidence._grouped_bash_restart`, through `grouped_sequence` and `grouped_proof`): every killed job, the probe's among them, its exact carrier, the launch before the restart and qd's teardown record of it, captured from the restarted seat and naming that launch by its time, pid and start in format 2. Passing, the case binds its gate as ever, but the gate's matcher keeps 2.1.351 its own version (`claude_eligibility.PRESERVED`): never aliased to 2.1.331 nor added to a 2.1.331-only set, so the one-exit, remote and restart-run relaunch forms, measured on 2.1.331 alone, never read a 2.1.351 row, and that gate's joined launches never take a 2.1.351 launch.

Claude Code 2.1.351's ordinary bookkeeping, as one ordinary turn's census measured it (kinds, key sets and value types; no value of a record), is read on that literal release alone, in its exact key set and of the record's own session (`claude_background.route_row`, `owner_row_351`, `main_thread_request`). An `api-request-route` row (`type`, `sessionId`, `credential`, `provider`) is neutral bookkeeping: it bears on no input, turn, receipt or tool state. Its `credential` is opaque: the key's presence alone is checked, and its value is never read, typed, compared, copied, logged or shown. `session-owner` gains `via`; the request envelope gains `account`, `echoWireToolInputs` and `thread`, and is read only where the reading admits 2.1.351, its main-thread source, native id and hashes required as on 2.1.331. The route and session-owner rows carry no version: each is proved by its session's witnesses around it (`OrdinaryBookkeeping`): rows of the session, not sidechains, with a literal string version, a 2.1.351 request counting only in its measured shape. The next witness judges it; until one is written, the previous one does only where that is the session's own 2.1.351 turn end followed by nothing but the measured after-end rows. Every session-owner row and every request row is judged, not only the measured forms: on 2.1.351 any other key set, session or owner form is unproved, and a request row with no literal version of its own on a 2.1.351 turn is unproved too; elsewhere they read as ever. The bookkeeping keeps no row and no value, only each waiting row's line and fixed flags, so the route row's credential never enters a reading's state. An appended session-owner or request row always makes the cached receipts read again. A row with no versioned row before it and none yet after it (an unresolved prefix), or followed by another release, is unproved, and holds the receipts (`unproved 2.1.351 bookkeeping`), the state's tools and the compaction history. After a 2.1.351 turn's end the session block is read in its measured 2.1.351 form, session-owner with `via` and the route row last (`after_turn.CLAUDE_BLOCK_351`). Any other key set, session or release of these kinds stays unknown and holds, as before; every older release reads its own bookkeeping as ever.

Claude Code 2.1.358 has a separate rule for ordinary bookkeeping. The next versioned row
of the session can confirm an exact route or owner in the forms above if the preceding
version agrees or there is no preceding version. The observed rows are a root `user`,
`assistant`, `attachment`, a `system` row with subtype `compact_boundary`, and
`api-request-shape`. Transcript-only carriers, requests and turn ends cannot confirm
earlier rows.

At the end of a record, a root 2.1.358 turn duration can provisionally confirm
the bookkeeping immediately after it. A `last-prompt` must point to that end.
The longer form continues with `custom-title`, `agent-name`, `mode`, `permission-mode`,
`session-owner` with `via`, `atis-latch` and two routes. The shorter form has
two routes and an optional cost checkpoint. Every row must match its exact
form and session. A queue operation or any extra row breaks that proof.
The rows remain pending for the next witness. Unbound receipts reconsider
ordinary bookkeeping on a deciding append while rows wait, including any
append to a provisionally proved ending.

The 2.1.358 request has the 2.1.351 keys when `keep` is zero. A positive integer
`keep` adds exactly `base`, a native identifier equal to the immediately previous
proved request ID in the same session on 2.1.358 and distinct from the new ID.
The reader checks the main-thread source, field types, native ID, hashes and nonempty
tail. It keeps only the prior ID's digest. A zero count starts a new chain.
A malformed request holds the reading and cannot supply a link. These checks give
no credit to a main-thread reader, watch, grouped restart or after-turn block.
2.1.355 still recognizes its own forms without releasing any hold.

Claude Code 2.1.358 carries a finished Agent notice that names its call through the
private task queue, as two retained structure samples of its release check and one
structure census showed. The notice is enqueued and taken by a textless dequeue. Then
one recorded notice row carries it. In the direct order, that row is parented to the
duration that closed the turn's proved chain before the enqueue, with no root row since.
The chain is a root prompt, then each own row parented on the chain's last row. In the
intervening order, that turn's own last answer, parented on the chain's last row at the
enqueue, and its duration are written after the dequeue but dated between the enqueue and
it, and the carrier is parented to that duration. The queue reads this
form only on a reading that binds 2.1.358 for both the child and the watch gates
(`claude_background.queued_finished_call`), and the ledger then follows its carrier
(`finished_call_carrier`). It settles only on the measured order with no other row
between, the ledger's exact head, the one textless dequeue and the one carrier that opened
the slot. It also needs a one-to-one Agent join from the root rows: one linked async
launch of that child from the very call named, its result parented to and sourced from
that call's own assistant row, its id in exactly one call block and one result block
anywhere in the record, the child
claimed once, the output its own, before the enqueue, after any boundary, and the only
such notice of the child. Once settled, it holds as `finished-child-consumption-unproved`
until the ledger proves its whole turn. That whole consumption must also lie inside one
launch of the seat's journal, read under the same binding, twice, and only where both reads
agree (`claude.child_launch_scope`), so that an honest 2.1.358 launch counts. Every other
span that `expiry_spans` gives keeps the unbound launch scope, even where it coincides. Any other shape, or later evidence that takes the
join away, holds as `finished-child-owner-unproved`, which is never discharged. Every
other release, binding and form reads as before.

Claude Code 2.1.331 also records a completed own watch in its task queue. In the immediate case, the dequeue precedes the previous turn's answer and duration in file order. The dated callback row names that duration as its parent and starts its own model turn. During foreground Bash work, a matching `absorbed_mid_turn` removal and `queued_command` attachment identify a notice taken into the existing turn. The attachment retains the enqueue time and joins the removal by its command and delivery IDs. The foreground call can be filed just after the enqueue with an earlier timestamp. That call must return and its turn must have a timed end. Both dispositions use the acknowledged watch's session, task, tool and output identities. An input receipt still comes from separate delivery evidence, and an armed watch still needs its own fresh registration.

For an ordinary Bash background command in 2.1.331, one recorded form binds the task and output path to the root call through its dated acknowledgement. The reader accepts the measured working-directory sentence when it is the final line of the acknowledgement and matches `toolUseResult.backgroundCwdHint` exactly. The acknowledgement and foreground result name the active root prompt. The foreground assistant rows share a request reference, and their UUIDs lead from the foreground call through its result to the timed `queued_command` attachment.

After a manual 2.1.331 compaction, a root `local_bash` running attachment can preserve an acknowledged, still-pending ordinary background Bash task. The attachment follows the boundary in the record, even if its timestamp precedes the boundary's. It joins the exact task, call and output. The original command and description must be printable ASCII. Runs of spaces collapse, leading and trailing spaces are removed, and a normalized command longer than 500 characters has the first 500 followed by the native remaining-character count. The description must match in full after space normalization. The ordinary notice still supplies completion proof. Automatic boundaries and other versions confer no ordinary Bash restoration proof.

In another form, the enqueue is written before the assistant, background call and acknowledgement, although they are dated earlier. The initial context attachments lead from the typed prompt to the first assistant, the assistant rows share a request ID, and both Bash results name that prompt, their source assistant UUIDs and their own tool IDs. The acknowledgement's task ID matches its `backgroundTaskId` and the queued notice. The delivered attachment is parented to a `prompt_snapshot` whose parent is the foreground result. The enqueue and both attachment timestamps agree.

In each form, the `absorbed_mid_turn` removal and attachment carry the same text as the enqueue, and the removal's command and delivery IDs match the attachment's. The attachment's row time and its own timestamp are one: the enqueue's, or at most 1 ms before it, as measured in every form. This completes the background task within the existing turn. The untimed `api-request-blob` is request bookkeeping. Incomplete or mismatching links leave the queue unresolved, and any separate hold remains in force.

On 2.1.331, a foreground Bash call can move to the background at its timeout. Its root tool result must name the call's own row and carry a positive native timeout, a matching background task handle and the native acknowledgement naming that handle and its output file. A completed notice absorbed in the same turn uses the measured removal, tool result and attachment links below. When the removal opens the measured ordinary Bash form with the working-directory acknowledgement, the attachment's two equal timestamps can lead the enqueue by at most 1 ms. The acknowledgement and foreground result must name the same prompt.

The explicit-background form can also start with a model text row after the enqueue. Its parent is the recorded text attachment on the background acknowledgement's result. The text row and the subsequent foreground Bash call share both request fields, and the foreground call names the text row as its parent. The result, remove and attachment must join to this prompt and these calls. Both attachment timestamps equal the enqueue's.

The queue also recognizes a completed Bash notice taken through a dequeue and a matching recorded callback, when the task, call and output match its acknowledgement. A dequeued callback for an exactly acknowledged own watch can open a new turn after the preceding turn has ended. The recorded callback supplies the new input time and prompt identity. Its root rows must lead to its own timed end. Until that end is recorded, the callback has no proved completion. The callback's end leaves independent queued input in place. An unmatched carrier, an incomplete delivery and any separate unresolved notice each keep their own hold. These notices supply no receipt for a person's input.

Detailed `qd status` shows the queue's named causes for crew seats, and those causes appear for a seat in a person's session only in an explicit `qd watch <seat>`. The state reading counts unsettled stopped notices, names the phase of an unresolved watch completion or Bash relaunch, and shows the task phase for a failed relaunch. It marks whether the launch boundary is unproved or the record has evidence at or after the boundary. The receipt reading still reports its own record evidence. These details do not affect the queue decision or the compact status line.

A scheduled task's prompt is the one meta row read as input, measured twice on 2.1.331. Its text is enqueued, a textless dequeue takes it at the head of the queue, the task's `scheduled_task_fire` follows, then the meta prompt: on 2.1.331, in the record's own session, parented on that fire, naming the fire's task in `scheduledTaskId` and carrying a `scheduledFireId`, with the dequeued item's text. Each row comes directly after the one before. That prompt settles its item and opens its turn as typed input does, in the turn reader and in the input receipts alike. Any other meta row, a reminder without those ids, or a prompt with another text, task or parent, without a fire id, after any other row or from another version, stays the program's own reminder: a notice turn with no input, and its item stays where the queue left it.

A standalone failed notice for a timeout-promoted Bash task, or, as measured on 2.1.331 (a background `sleep 5; exit 3`), for an explicitly backgrounded one with its own plain acknowledgement (`BackgroundBash.failed_ack`: the timed-out acknowledgement first, else that one; never an absorbed or a watch's, and never a call named by its command), must carry the description from its acknowledgement and the native failed summary with an integer exit code. Its exact enqueue, textless dequeue and recorded callback must agree. The callback names the preceding duration as parent, and its own root branch must reach its timed end before the reader records the failed task outcome. A later prompt or an unrelated duration leaves the notice unresolved.

A standalone Monitor event can carry a task-only header or a terminal envelope with call, task and output fields. The task-only form has a recorded origin without a run ID. On 2.1.331 its Monitor is a linked root call whose one result names that call's row as parent and source, carries a prompt, is not an error and holds exactly `persistent`, `taskId` and `timeoutMs`. That result supplies the task alone; its text and any output path are not read. The event belongs to the one acknowledged Monitor whose task it names, and the terminal envelope must also name that Monitor's call. A task claimed by two calls, or also by a Bash task, has no owner. A measured successful TaskStop on literal 2.1.331 (its linked, dated call and local_bash result, with the exact `Successfully stopped task: <id> (...)` message) settles that one acknowledged Monitor: only where its task has exactly that owner and no Bash task or 2.1.317 Monitor also claims it, that same owner already stands acknowledged at the stop's own call in file order and is still the unique one at its result, both stop rows carry an explicit time offset, the stop's call comes strictly after the acknowledgement within one resume lineage, it is the first stop of that task, and the record holds no Monitor call the walk did not read (a call outside every turn is never handed to it, whatever its release; then the stop is held as `a Monitor call the walk did not read may still own the task`). A 2.1.317 Monitor resumed into the same record, inside its own turn, claims the task and holds the stop. Only that Monitor is marked stopped; a failed stop ends nothing, and any other stop of a task the reader does not own still leaves the tools unknown. The queue reads the event only at the head of an empty queue after a timed turn end, with no other notice pending. Its exact enqueue, the textless dequeue as the next row and the recorded callback with the same text must agree. The callback names that end as parent, has a prompt of its own and opens a callback turn. The turn lends no turn ownership: a tool call in it stands on its own proof, so a background Bash started there is settled only by its own acknowledgement and notice. The callback settles only at its own complete, linked and timed end. The event supplies no outcome, no output and no Bash or task-end evidence. Every row of this evidence, from the Monitor's call to the callback's end, must also lie within one launch of the seat's saved launch and its retained history, read beside the record on each reading and read twice alike. A Monitor called before a resume lineage, or a callback crossing one, has no such proof. Missing, changed or later launch evidence holds the callback as `monitor callback: launch unproved`. Ownership and launch are proved again on every reading, not stored when the callback ends: a later repeated acknowledgement or competing claim for the task, or launch evidence changed after an earlier reading, takes the proof back. Until a reading proves both, the callback turn keeps its observed reply, usage and end but is neither completed nor successful. A delayed carrier after a reply or an end, a Monitor event absorbed into a turn and any other broken link keep the queue unresolved, and independent queued input stays queued.

A task-notice queue hold belongs to the native enqueue it was read from, where that is identifiable: the pending notice's own enqueue, or the one enqueue of a carrier's exact text. A separate ledger follows every complete row, so it sees each enqueue in the record's own FIFO before any reader takes it. A hold is discharged by that enqueue's own consumption. A linked dated turn end proves consumption, and an absorbed notice has the additional queue-only proof below. A textless dequeue must take the item at the exact head, own and dated after the enqueue. Exactly one recorded carrier with the same text must follow it, and the turn that carrier opens must reach its own linked, dated duration. A remove must name the exact item with reason `absorbed_mid_turn`, the measured keys and two distinct IDs that no other removal uses. Exactly one `queued_command` attachment with that text and those IDs must follow it in file order. Its parent chain must reach an exactly linked root tool result written after the enqueue and belonging to the same turn still open since the enqueue, whose prompt is unique. A recorded Bash attachment whose two timestamps equal its enqueue time can follow another such attachment on that chain. Each preceding attachment must have its own uniquely matched removal and prove its own consumption. A linked, dated duration proves the end through the attachment at or after the removal's time. A new root prompt in the same session ends the preceding turn for the absorption proof, even if the new prompt has no usable ID. The evidence from enqueue through consumption for the held notice and every attachment it depends on must all lie within one window of the saved launch history, read beside the record on every reading. A reading carried over an append, or kept for unchanged record bytes, reads that history's journal again whenever its stamp changed or is too young to prove it; where the history differs from the one its readers and receipts were built on, they are rebuilt from every row, as a cold reading builds them, and the same history under a new stamp keeps them. A hold stays when its notice is still queued; when its text was enqueued more than once; or when a second carrier or attachment matches. It also stays across a queue operation the ledger cannot place, a foreign or inexact row, a resume lineage or compaction before the end, or a launch it cannot prove. A hold with no attributable enqueue stays, as do the named holds (`stopped`, `monitor callback: launch unproved`). Ownership holds also stay, because consumption never settles them: whose event a Monitor callback is, which Bash task owns a dequeued notice or a failed callback, and which watch an early notice binds. The enqueue may be proved consumed while such a hold remains. Each walk keeps its own proof, and neither takes the other's verdict. The live reader registers a Bash call only inside a turn it opened. So a held carrier opens its own live turn when it is, so far, its enqueue's own consumption: a native recorded carrier, own and dated, of the one enqueue of its text, taken by a textless dequeue at the exact head, and that enqueue's first carrier. It opens no turn beside one already open. That turn gives no person's input credit and borrows no task result, and its usage is kept for accounting. It completes only at the end the ledger follows, and only while a reading proves the whole consumption and its launch. Otherwise its completion and success are withheld, and its carrier's own hold keeps the queue and the tools held. A Bash started in it is owned only by its own call, result and notice, in both walks alike. The turn is provisional until then: a call made in it carries its carrier. Any settlement of a notice that uses such a task, whether dequeued, absorbed, removed or a failed callback, rests on that carrier. It holds under its own ownership cause until the record proves the carrier's whole consumption. It also holds generically until the saved launch beside the record proves the carrier's window, read again on every reading. A duplicate, a second carrier or a launch change arriving later therefore takes the downstream ownership back. The turn's observed usage and any evidence that does not depend on it are kept. Elapsed time and other turns' durations discharge nothing. A held notice leaves any Bash task it names unknown, and that stays after the hold is discharged. Ordinary queued input is untouched. A Monitor event whose earlier end is unproved falls through to the ordinary queue list. Each ordinary entry is bound to its own enqueue row. A reading leaves out the entry of an enqueue whose carrier turn it proves, by the proof that publishes that turn's completion. Other entries stay listed, and the walk keeps them all, so a later duplicate, carrier or launch change brings the entry back.

An owned Bash notice can also be absorbed in one batch with an ordinary queued input, as measured three times on 2.1.331 on a person's seat. The input is queued earlier in the running turn. Both are removed `absorbed_mid_turn` at one instant, the input's remove written just before the notice's. The result of the call open at the enqueue follows, then the input's `queued_command` attachment on that result (a person's prompt: `humanTurn`, a human origin), then the notice's attachment parented on the input's. The queue reads it only so: the input is the ledger's own (one exact enqueue of its text before the notice's, in the same turn, removed with those ids), the notice's own remove is the very next row at the same instant, and the two attachments come in that order with those parents. The input keeps its own settlement through the ordinary reader. The per-enqueue ledger lets the input's attachment carry the result to the notice's, only where the two were removed at one instant and the input was queued first, and proves each by its own consumption. Another order, another instant, a row between the removes, another parent, a second notice or a second input in the batch, an input never queued, or one queued after the notice keeps the queue unresolved.

On 2.1.331 and bound 2.1.358, the watch can finish first while a foreground Bash call is open on the same typed prompt. The watch notice and one human command enter the empty queue in that order. Both removals follow in the same order at one instant. The foreground result links to its call, the notice attachment to that result, and the human attachment to the notice. Each attachment must match its own removal by text and both IDs. The human command keeps its ordinary receipt. The two calls count once each in the original turn. Both the state and receipt readers require a linked duration on the human attachment’s branch and check the saved launch afresh from the watch call through that duration. A duplicate or a broken link leaves the reading unresolved. Other notices keep their own launch checks.

A recorded Bash attachment with both exact timestamps can also prove queue consumption through its first descendant model response. The response must carry a valid `requestRef` equal to the ID of exactly one dated own-session main-thread request on the measured version. The request is written after the attachment and any intervening attachments on the response's branch, and is dated at or after the removal and at or before the response. The response must arrive before another root prompt, a resume, compaction or a turn end breaks the branch. Repeated or branching identities leave this proof unproved. A response with the exact link settles only the associated queue hold. Turn completion, task ownership and input receipts require their own evidence. The request envelope supplies no message membership.

The seat's own inbox watch can also complete during a turn that is not the typed turn the watch reader follows, as measured on a person's seat on 2.1.331. The enqueue is followed by the turn's own rows, the `absorbed_mid_turn` removal and the `queued_command` attachment, with no dequeue. The removal can be written before the turn's assistant rows, or after an assistant row whose first block is thinking or a tool call. A third form, measured on another person's seat on 2.1.331, opens on the result: the first row after the enqueue is the root result of the call already open at the enqueue, then the removal, then the attachment parented to that result. It opens only there, on the very first row, and only where exactly one call of the turn was open at the enqueue, in any of its calling rows, and that result closes it; with two or more open, whichever result comes first, it falls through as before. Every equality below still applies. Assistant rows can carry a time earlier than the enqueue's although they are written after it, so file order decides. The notice is settled only when its text is the exact completion of the watch the record registered, by call, task and output file, and only that one notice is pending. The removal must carry the enqueue's text and two distinct IDs. The attachment must carry the same prompt and those IDs, give the same time in the row and in its own timestamp, keep the enqueue's time to the millisecond and be parented to the turn's last tool result. That result must close a call that is still open: one recorded in this turn, or one of the last assistant row before the enqueue whose result has not yet come and whose turn has not ended. Each result closes its call once. The Claude reader consumes valid data-flow metadata before the task notice queue, so it counts in neither the enqueue-to-opening window nor the four-row late-binding prefix. Of the rows the queue sees between the enqueue and the attachment, only the turn's tool-calling assistant rows, their results, a deferred-tools attachment, a file-history delta and the bookkeeping the watch reader already treats as ordinary may appear. This holds before the row that opens the absorption as well: only that bookkeeping, the deferred-tools attachment and the file-history delta may come between the enqueue and the opening row, as in the measured sequences. After a row of any other kind there, including a turn's end or a helper's row, the absorption does not open. Such a row still reads as before for a notice that is later dequeued. A broken equality, a second pending notice, another watch or any other row leaves the queue unresolved. This reading ends the watch's task. The durable binding of an absorbed watch is a separate concern and is unchanged.

A seat may arm its inbox watch with no description, as measured on 2.1.331 (a desk on Sonnet did so): the call's input holds only `command` and `run_in_background`, and Claude Code names the shell by its own command, so the notice's summary reads `Background command "<command>" completed (exit code 0)`. The reader takes the command as the description in exactly that case: no description key at all, on 2.1.331, and the seat's own absolute watch command. The bare `qd inbox --wait`, any other command, a near miss of it, and an empty or null description keep every rule they had.

Any other background or timed-out Bash call with no description is named the same way, measured five times on 2.1.331 (a first officer on Sonnet), but with `&`, `<` and `>` written as XML entities in the summary: `Background command "<escaped command>" completed (exit code 0)`. The reader takes the escaped command as the description wherever it compares a completion notice's summary, on 2.1.331, with every other equality unchanged. Quotes and line breaks are kept as they are. A command longer than 491 characters, the longest witness, keeps the call held, since a shortened form is not measured. So do its failed or stopped notice and any other summary. An owned, timed-out Bash whose command exited 1 can also complete with the program's own reading, `completed (exit code 1: No matches found)`, measured once on 2.1.331. That exact text is also read for a described background Bash acknowledged with the native cwd hint when its notice has the one exact enqueue, its textless dequeue at the head of the queue and its recorded carrier parented to the preceding dated turn end. A different code, reason or acknowledgement stays held. The shared reader identifies the physical lines of an owned Bash completion's enqueue, dequeue and recorded carrier when that exact delivery is proved in the current joined launch. A later conflicting carrier, an incomplete reading or an unavailable launch removes that evidence.

Two further forms were each measured once on 2.1.331, on a person's seat, and are read on 2.1.331 alone, never on an admitted later release: the failed notice of a described background Bash acknowledged with the native cwd hint, and the `No matches found` completion of one acknowledged plainly, with no cwd hint. Each is read only with one exact enqueue, its textless dequeue at the head of the queue, its one recorded carrier opening that slot and parented to the preceding dated turn end, the task, call and output file of its own acknowledgement, and a call made outside any provisional carrier turn. The failed form's callback turn may also carry an environment attachment of exactly a type, a list of changes and a snapshot, in that callback alone. Each settles only once the ledger proves the notice's whole consumption to its own timed end, and is held again whenever a later row takes that proof away: a second enqueue or carrier of its text, or an invalid or crossed turn. Until then the queue stays unresolved, in the state and in the input receipts alike, and every row of that evidence must lie within one launch. The failure of a plain or timed-out call, the timed-out call's `No matches found` completion and the projected native end of a held task read as before.

Claude Code stops an idle session's background command itself when the machine is critically low on memory, and says so in a fixed note: the command ended, and nothing in it failed. On 2.1.317 that note is read on its queue enqueue and user notice carriers. On 2.1.331 it was measured on 27 December 2026, in seven kills of root background Bash tasks across five records (four of them the seat's own inbox watch). The note is byte for byte the 2.1.317 one, 575 bytes, in an envelope of exactly the task, call, output file and status `killed`, then the summary `Background command "<description>" was stopped because the system is running low on memory`, then the note. Each kill was written as an unversioned enqueue, the bare dequeue right after it and one recorded user notice of the same text. The task-notice queue reads that chain on literal 2.1.331 alone, never on an admitted later release. A single kill's enqueue is taken only when no other notice is pending, and only if the dequeue comes right after it; the measured batch below is the one other form. The task ends as killed at its carrier, and only when four things hold. The ledger must join the carrier to that dequeue as its first and only one. The notice must be, byte for byte, the one built from the task's own acknowledgement: the seat's own watch on its exact arm, or an explicit background call's plain or cwd-hint acknowledgement, never a timed-out call's or one named by its command. The call, its one result and the kill must come in that order of time, within one launch lineage. And the task must still be pending and valid. The notice opens its own turn, as a completion's carrier does. A killed watch delivers nothing: it is no input, and it only stops being armed, so the waking line reads it as a seat with no watch. Anything short of that chain holds as an unmatched carrier, as it did before this form was read: another wording, summary, header, release, order or carrier, a duplicate or contrary row, and an independent hold such as an earlier resume's stopped notice. Exactly three kills queued together are read as one batch, as measured on 28 December 2026 on a person's seat, and no other count: three kills, one of them its watch, enqueued one after another into an empty queue, then three bare dequeues one after another that left it empty, then, on the very next rows, three recorded notice rows, each its own row and its own prompt, each carrying one kill's text in the order of the enqueues and parented to the one before, and one turn that answered them all. No bare dequeue names its item, so each item's departure is proved by the count alone: all three left by the last dequeue, and the queue ledger places each item there only when its own carrier comes. Each kill then ends its task only on the single chain's own proofs, its owner and its carrier, item by item: an item short of any proof, a task already invalid before its kill among them, holds alone, and the others are still proved; once the chain breaks, the items already carried stay proved and the rest hold. The later carriers join the turn the first one opened. Anything else holds as before: two, four or any other count, a row between the enqueues, the dequeues or the carriers (bookkeeping, a request record or a sidechain row included), another enqueue among them, fewer or more dequeues, a carrier out of order, unchained, repeating a row or a prompt, transcript-only or missing, a repeated text, another release or a resume between.

A root queue item that a child of the record carried is read on 2.1.331 alone, as measured on 27 December 2026 on two person's seats (31 items): a subagent's own background Bash call completes, whether started in the background or timed out into it; its exact completion notice is enqueued in the root queue; the root removes that item, named by its own text and never by its place, as absorbed_mid_turn with a command id and a delivery id; and the subagent's own record holds exactly one queued_command attachment of that text in task-notification mode, its delivery id the removal's, its source the removal's command id, its own time the row's, parented to an earlier row of that record and written after the call's result. Of the 31 carriers measured, 29 were dated at the enqueue and two 1 ms before it; the reader accepts that measured interval alone, from 1 ms before the enqueue through the enqueue, both inclusive, and strictly after the call's result. A carrier dated after the enqueue, even 1 ms, holds until it is measured. The child records are read whole beside the record at each reading: they must not change during it, and an unfinished last line in any of them proves nothing while it is written. A reading of child files whose fingerprints are all unchanged since the last whole one is that reading, so a repeated state reading parses no child again. Each item is settled on its own: its owner is the one call the notice names, made once in one child record and nowhere else, whose one result acknowledged the notice's task; its departure is its own removal, whose ids the root queue uses once; its carrier is the one queued_command attachment of that delivery id in any child record and in any mode, the one of that source and the one of that prompt, in the owner's own record, and no root attachment bears its ids. That discharges the root queue's hold on the item and nothing more: the child's own background stays unread, so its tools still hold. A sibling's record, a repeated call, a call the root also made, another delivery or source, a carrier outside that window, a changed or unreadable child record, or another release holds as before. Two earlier forms still hold: a root completion absorbed with an attachment while its task already reads unknown, and a finished agent's notice naming its call, dequeued as the sole item with an isMeta row before its carrier.

With Remote Control on, a 2.1.331 conversation may begin with the bridge's own status row: a root `system` `bridge_status` row with no parent, in the reader's measured bridge_status form, written before the first prompt, which is then parented to it. The compaction history takes that one leading row as bookkeeping before its origin, so such a conversation's compactions are counted; a second such row, one with a parent, one after the prompt, another subtype or version, or a prompt not parented to it or of another session still leaves the count unknown.

A watch-opened turn is proved to its end through its root lineage, each row parented to the one before and dated no earlier than it. One exception is measured on 2.1.331: its root `deferred_tools_record` attachment (attachment keys exactly `entries`, `toolInputCopies` and `type`) is filed just before the assistant row parented to it and is sometimes dated exactly 1 ms after that child, so that child, an assistant row alone, may be dated up to 1 ms before it. A watch armed in an earlier turn that completes as a later typed turn ends, with no foreground call running, is read as the same turn's end-of-turn dequeue: the plain dequeue, written before the turn's final answer (a thinking row may come before its text) and its duration, then the watch's own callback turn. Other dispositions of a watch completion stay unknown. A completed watch absorbed into the running turn is settled by its own three rows, measured on 2.1.331: its enqueue; its `absorbed_mid_turn` removal with the exact text and two distinct ids; its root `queued_command` attachment with the same prompt and ids, its own time the row's, at the enqueue or 1 ms before it; all in the same root turn before its end. The turn's rows between are its own, in whatever order the native writer gives them, and a second completion may be enqueued, or two removed together, before the first is settled. The completion's task ends at that attachment; whether the turn has ended stays the turn reader's alone, so the seat reads busy until its turn has a timed end. A turn's earlier work written after the enqueue (rows dated before it: thinking, or one foreground call with its result) leaves the end-of-turn dequeue as it was.

On a person's seat on 2.1.331 the watch also returned so quickly that its completion was enqueued before the rows of the call that started it. The first row the notice queue sees after the enqueue must be the request's thinking row. A text row of the same request follows, then the Bash call that starts the seat's own watch, then that call's result, which names the task. Each is timed before the enqueue although written after it, and each is parented to the row before it. Only this four-row prefix is held, row by row. The notice stays pending until the evidence is complete. The result must bind the registered watch to exactly the pending notice. The next row the queue sees must be the same request's next tool call. From that call the reading above takes over with every equality it proves. Only calls recorded from that point can close. The attachment's two equal timestamps can lead the enqueue by at most 1 ms. Between that call and the removal, this form alone also accepts the program's two session bookkeeping rows, `history-suppression` and `bridge-session`, each of its measured own-session shape. The queue keeps the `history-suppression` row, which no other reader reads. Another order, a row outside the prefix, an incomplete or foreign binding, a second notice or a row past the bound leaves the queue unresolved. A stopped resume notice keeps its own named cause.

Claude Code 2.1.333 was measured on a disposable seat for some of these forms, and wrote each byte for byte as 2.1.331 does. The reader keeps each form's measured versions as a set of its own, and only these take 2.1.333: the leading `bridge_status` row and the compaction history's origin; the manual compaction boundary, with the restoration of an armed watch after it; a root background Bash call, its acknowledgement without a cwd hint and its notice; the inbox watch's arm with its description; the end-of-turn dequeue of a notice with its callback turn to its timed end; and the typed root prompt. A notice, a callback or a restoration is read on its own version only. In the compaction count, an automatic boundary on a release after 2.1.331 (or of an unreadable version, or with no version known at all), never measured there, judged by the boundary's own version and never by an earlier row's in place of an unreadable one, refuses the history as `unknown automatic compaction boundary (program version)`; the manual boundary counts, and a notice's end-of-turn callback row is no typed turn there, as in the state reader. Every other 2.1.331 form is left out of these sets and stays on 2.1.331 alone, reading on 2.1.333 as it did before: the automatic compaction, typed paste, the absorbed and early watch forms, the acknowledgement with a cwd hint, the watch arm with no description, Monitor, failed-Bash callbacks, TaskStop, the timed-out foreground Bash, resume, Remote Control input, terminal errors and the screen and control forms. Monitor is measured on 2.1.317 and 2.1.331 alone: on any other version, 2.1.333 among them, a Monitor call leaves the tools unknown and a notice of one (its event envelope, or any notice naming a Monitor call read there, in a queue operation, a recorded notice row or a queued_command attachment) holds the queue under the fixed reason `monitor-version-unmeasured`, never discharged by consumption, with no input and no receipt; the turn a recorded notice of it wakes is still opened, so that its usage is accounted, attributed where proved and unattributed otherwise.

Claude Code 2.1.348 was measured on two disposable sessions of the release check on 16 December, for names, order and equality alone, and three of the check's reads take it, each bound to 2.1.348 by a set of its own and read on every other release exactly as before. Its `api-request-blob` rows repeat whole tool blocks of the transcript: on 2.1.348 the check counts such a block as the same block, not a second one, only where it is identical to its one earlier transcript original, appears once, and sits in a blob with exactly the measured keys, a valid hash, the original's session and the original's role, holding only text, thinking and tool blocks; any other repetition still counts. 2.1.348 offers TaskStop only deferred, and the task step searches for it once, with exactly the arguments `{query: select:TaskStop}`; a form with a further argument, whose name was not measured, stays refused. On that release alone the collector marks the task step so that the check's hook admits exactly that search, once, and the reader takes it only in the measured transcript order: the job's call, its acknowledgement, the search in a row of its own, its one result, not an error, and then the stop, which, bound to the job, is required as before. A stop with no search reads as before; a batched or reordered search holds. Its finished agent notice carries `tool-use-id` in its header, equal to the Agent call's id: the notice reader takes that header only where its caller names 2.1.348, as the check's child case does with its own Agent call, and keeps every other requirement of the finished form. The production readers name no such release and read as before. Claude Code 2.1.351 was measured the same way on one disposable session on 17 December: its request copies and its finished header are the 2.1.348 forms exactly, and both sets take it too. Its TaskStop search was the same query, but the check's hook refused it there and the model then called TaskStop directly, which the reader already takes: the search stays on 2.1.348 alone. Its same-version stop join, like 2.1.348's, is not the 2.1.331 join and is not read on either. Measured on 2.1.351: after the two killed notices (the probe's and the ship's own watch's, each proved by its exact text) and their two dequeues comes one stopped notice naming three tasks, with no call or output field and a summary and note not the 2.1.331 form, its dequeue, and its harness carrier parented to the probe's close; a tools-used row, written when the cumulative tool list grows, came inside the join in one session and before the restart in another. Which tasks the stopped notice names was not measured, so it is not bound to the probe and the join is not read. Claude Code 2.1.352 was measured on one disposable run of the release check's own stages on 18 December, for structure and equality alone: its request copies and its finished header are the 2.1.348 forms exactly, each refused there by its release alone, and both sets take it too, by its exact literal string; nothing else takes it. Its TaskStop search carried a further argument and was refused by the hook, and no stop followed. A second disposable run that evening, whose hook admitted that one search, measured it: the arguments exactly `{query: select:TaskStop, max_results}`, the count an integer; the search in a row of its own after the job's acknowledgement; its one result block with exactly the keys `type`, `tool_use_id` and `content` (a list), with no `is_error` at all; then the stop, bound to the job, and its mirror. So 2.1.352 has a counted search of its own, bound by its exact literal string to a set apart from 2.1.348's: on that release the collector marks the task step so that the check's hook admits exactly that form, once, only after the job's background Bash was admitted, with the count an integer (never a boolean) from 1 to 100; the reader requires the search there, in the measured order, and takes its result only with no `is_error` key, so that an explicit false, true, null or any other value holds. The one-key form stays on 2.1.348 alone, and is neither admitted nor read on 2.1.352. On 2.1.352 the check also counts the task chain's actual blocks, not only its answered pairs: exactly one call of the background command, in the background, and exactly one TaskStop call, each with exactly one result block of its id, after its call in the chain whatever the times; a second job or stop, answered or not, an error result beside a success, or two result blocks in the mirror holds. Every other release reads its pairs as before. Its grouped stop is not the 2.1.351 sequence (two route rows at the early place, and tools-used, derived-from and further route rows inside it), so the grouped joiner stays on 2.1.351 alone and its restart is unmeasured. Claude Code 2.1.353 was measured on one disposable run of the release check's own stages on 19 December, for structure and equality alone. Its request copies, its finished header, and its counted search, stop and mirror are each the measured 2.1.352 form exactly, each refused there by its release alone. Each of the three sets takes it by its own exact literal string, beside 2.1.352: the request copies, the finished header, and the counted search with its count of the task chain's actual blocks. Nothing else takes it. Its grouped stop is the 2.1.352 sequence again, with paired route rows from two providers at three places, tools-used and derived-from between the kills and the stop, a kill of a running inbox watch the reader holds invalid, and a stopped notice naming one task the reader does not hold. So the grouped joiner stays on 2.1.351 alone, and its restart is unread.

Claude Code's bottom line names what the program runs in its background, and the idle proof reads it second (see [seats](seats.md)). The original forms were measured on the ship's own seats through `qd --json watch` on 15 November 2026. On 2.1.317, with nothing in the background the mode is followed by its cycling hint, `⏵⏵ bypass permissions on (shift+tab to cycle)`; with work the hint gives way to a count: `· 1 shell`, `· 2 shells`, `· 1 shell, 1 monitor`. The same version also reads `  ⏵⏵ bypass permissions on (shift+tab to cycle) · 1 feedback draft` as at rest, and `  ⏵⏵ bypass permissions on · 1 shell · 1 feedback draft` as one shell, which must be the seat's own watch, alone. The two leading spaces are required. Other draft counts and combinations are unmeasured. A helper agent running in the background there, captured on a throwaway seat, adds `· ↓ to manage` beside the cycling hint and a panel of its own below the line; for some thirty seconds after it ended the line reads `· /tasks to see subagents` with no panel, and a freshly launched program shows `· ← for agents` for its first seconds with no helper at all: none of the three is read as work or as rest. On 2.1.325 the same two bodies are each followed by the name of the session's published page, `· ⧉ name`. A helper agent started there in the background drew a panel of its own below the line, and the panel went when the helper ended; the line's count of shells did not change with it. On 2.1.331 the cycling hint reports no shell and `· 1 shell · ↓ to manage` reports one. These two forms describe the screen while unknown tool evidence remains held. Only these whole lines are read, each on its own version, as the screen's last line under a read composer. Another mode, another kind or count, a hint beside the line (`← for agents`, `esc to interrupt`), a transient line in its place (`paste again to expand`) and every other version say nothing. The working sign is one of the spinner's glyphs, a verb and the turn's running time. Past the first minute the time leads with minutes (`(1m 32s · …` on 2.1.317, `(3m 38s · …` on 2.1.325), past the first hour with hours (`(1h 0m 43s · …` on 2.1.325), and `✽` is one of the glyphs on 2.1.317. The reader had neither form, so a seat past the first minute of a turn, or drawn with that glyph, read as not working.

The separate 2.1.331 inbox reading for [pool moves](seats.md) and [the waking line](door.md) uses the refresh reader's measured forms. It recognizes a native Read event marked `no_message` alone in its own session, its measured snapshot restatement after that event, and the two exact history suppression notes. Every other observer still sees each row. The reader checks the task and child records again, including the child fingerprint. A pending Remote Control input stays unknown until joined to its request. A metadata session mismatch or a different conversational session beside the startup link holds independently. The startup link in the same session alone adds no work. An unresolved notice, another unknown row, an unreadable child or any unfinished evidence cannot be explained away by the cycling hint. The shared execution and input readings stay unchanged.

Grok 1.0.77's `user_message_chunk` stores the entire text even when the composer folds it; resume appends the same shape to its original updates file. Timestamp resolution is one second. Join time instead comes from the UUIDv7 session folder, only when native rows agree on identity; there is no row-time fallback.

During foreground work Enter queues follow-ups in memory. At 112/256 columns a matched full paste followed by an exact new numbered preview and count increase proves screen queueing. That preview is the envelope's first line. One further line adds ' (+1 line)'; two or more add ' (+N lines)'. The submitted journal stays open. A readable queue of this journal's own envelope waits beyond 600 seconds only while the turn that was open at submission is still open, or within five seconds of that turn's recorded completion. A complete row of that envelope can appear after submit, before the screen flag is saved; a row that does not name this message does not. After that completion the five seconds run from that completion alone; a later turn does not move it, a closed turn with no completion time gives no grace clock, a turn that ended before submission does not enclose it, an agent or tool row after that recorded close is not evidence the input is still open, and another look does not restart it. Still queued after that is a standing alarm and is not retyped. Where the record cannot prove that the turn is open or inside that grace, the ordinary 600-second inspection stands with the reason that the turn state is unknown, and the row is not retyped. On dequeue a second record check precedes an age verdict. Unknown queue evidence retains its hold. Send-now remains unset. Queued prompts reach records as separate exact new turns after completion, including across tool boundaries; a long-running Grok seat is kept fed by reading its own inbox.

Grok's four-line fold count uses LF delimiters, discounting one final terminator; extra terminal blank rows stay significant. Its ordinary text area wraps at pane width minus ten cells. Grok uses the shared textwrap boundary comparator for its measured path and punctuation breaks, including slash breaks before alphabetic text; exact characters, hard newlines and first-fit width stay required. A payload holding a character outside that comparator's table, such as an em dash or an accented letter beyond Latin Extended-B, is also accepted by the generic first-fit wrap it was checked by before, so such a character at a wrap edge is not held; either comparison must account for the whole box. A final LF keeps that same wrapping rule. At the measured 112/256-column, fifteen-row scrollbar, the reader names the scrolled composer as unknown because the full draft is not visible. The door neither scrolls nor reconstructs it; other scrollbar forms remain generic unknowns. Whitespace-only text indistinguishable from empty refuses. For waking, padding-only text counts as empty only with a stable identity-bracketed visible cursor at the adapter's empty cell. In a person's own session the fresh one-row composer before any turn, read idle in a seeded or cleared launch, needs the same cursor at its first cell; a crew seat's fresh form needs none. Known limit: Home/Ctrl-A after spaces can produce that same screen/cursor. No folded cleanup is inferred.

Pi's optional provider footer is supported on 0.79.0; its earlier measured box/working/wrap/fold forms remain. On that release, the whole composer comparison also uses the measured single-cell wraps for curly apostrophes, curly quotation marks, en dashes and em dashes. Each captured row must preserve the literal input and its line boundaries. It launches with no-approve, no-context-files and no-extensions. Its measured native compaction row is checkpoint metadata: a shared validator classifies state and input history, without ending a turn or tool or replaying its summary as input. Only the measured non-hook form with an empty modified-file list, nonempty string read-file list, nonnegative token count and aware timestamp is recognized. Other and unterminated variants remain unknown. Codex recognizes the measured completed sleep, web and context-compaction metadata, and the native checkpoint envelope as non-input history. Checkpoints never replay their retained history as current inputs or execution. Malformed, future and unterminated variants remain unknown. Native item-completion metadata never makes an opaque exec wrapper's detached-child inventory complete. Unknown tool completeness still holds lifecycle operations.

### Grok trust, privacy and model facts

Grok grants its declared workspace's repository root, or cwd outside a repository, native trust through `--trust`. The guard accepts exactly that grant in `trusted_folders.toml`; unknown roots, other grants and malformed state refuse intact. Workspace contents do not refuse launch. Project instructions, rules, skills, hooks, MCP and LSP remain trusted; compatibility Claude/Cursor imports and extra rule directories stay disabled. Native managed/requirements files in home or `/etc/grok` refuse intact because native startup does not provide the claimed enforcement. Memory settings, GROK_MEMORY and no-memory disable native memory.

`workspace_notice` inventories bounded hook/MCP/LSP declarations, escaping paths/names and omitting command, URL, header, environment and token values. Unknown or indirect sources remain unknown. LSP standard-file paths are reported without claiming a serialization or activation. Optional saved `notice` is information, not identity/accounting/permissions. A reader that cannot accept that launch field requires bringing the seat down before rollback.

The measured first-run training question is answered only by the door, in a nonhuman idle empty composer with SGR mouse reporting: one recorded press/release on the unique exact Opt out text, with outcome saved in optional `launch.json.answered`. If mouse reporting is off or unreadable, the status line names the seat, question and reason even with no message waiting. Unknown forms need a person; opt in is never pressed. A human session answers its own question. Templates/settings cannot override privacy.

Only cached `coding_data_retention_opt_out = true` permits a framework banner seed. `quarterdeck-privacy-seed.json` is written before the matching timestamped config acknowledgement. Every rebuild rechecks the flag; withdrawal removes the owned key before the seed. Native acknowledgements without a seed survive. Malformed/linked/mismatched seeds hold. Idle seeded-composer proof requires both the matching seed/config and the launch notice's seed evidence, on the measured version. A notice alone proves nothing. No account preference is changed remotely. Billing homes use the same rule. Older readers rejecting answered/notice fields need identity-checked down before downgrade.

OpenCode keeps one database per launch, `data-<n>`, numbered in launch order. Its reader closes the last open turn of a launch once a later one exists: untimed, at its last step, a running tool noted as left running, and nothing pending. A launch that is still the latest keeps its turn open; nothing is closed by guess. That later launch is part of the record's accounting stamp, so the ledger reads the record again when its successor starts.

pi keeps one file per session, and a resumed launch writes on in the same file. Its reader closes a record's last open turn in the same way once that record's launch has ended: qd's trusted launch record of the seat's current launch lists the record among the home's records before that launch began, and the launch does not resume it (its `--session` names another or none). A record the current launch writes or resumes keeps its turn open, as does every record while no trusted launch record can be read; a session file the seat writes in its home counts for nothing. A cut turn with no step yet stays open. Whether the launch has ended is part of a pi record's accounting stamp, as for OpenCode. For both programs a retired record (moved under `runtime/retired/hand-transcripts/<seat>/home/`, the service's own tree, which no jail writes and no launch resumes) has ended, whether it is named there or in the seat's home: its reading and its stamp agree while the seat is down and after any later launch, whether or not that launch's record names it.

Model identity is adapter-owned: Codex folds case only, pi/OpenCode use literal IDs, Antigravity uses its measured mapping. Grok's listed launch id is grok-4.7; billing grok-4.7-build is not a launch alias. Grok running identity comes from native input/config metadata, never billing keys or ambiguous display labels. Visible startup refusal rows accompany declared/observed selections without rewriting them. Doctor's measured 1.0.77 cache check requires matching id/model/key fields; missing/unknown cache shapes pass with uncertainty, while absence from a complete list fails. These local reads spend no turn. [Grok contract facts](../GROK.md) inventories further native limits.

For relaunch admission only, Claude Code 2.1.317 can set aside a background Bash task whose known start predates this launch and whose sole later evidence is the measured single-shell resume-stopped notice. Other versions, delegated/current tasks, unknown starts or other later evidence remain unknown. This launch-scoped view does not change accounting, status, controls or ordinary moves.

### A turn stopped at the output limit

Each reader says whether a seat's latest ended turn stopped at its program's output limit (`State.ended_at_limit`), in the forms measured in real crew records on 15 November: pi's `stopReason` `length` (123 such messages) and OpenCode's `finish` `length` (14). Claude's records showed no `max_tokens` stop, and Codex's rollouts and Grok's updates no limit form at all: for those it is unknown (`None`), never guessed. Such a turn may have written nothing, and its seat then sits idle with its order open. While its last turn stopped so, no turn runs and an order of its own is open, the status line says `<seat>: its last turn stopped at its output limit with an order open`, and its alarm goes once to the systems seats (`output_limit`, channel `output-limit`); both clear when a new turn starts or the order closes. The stop is paired only with the orders filed by the stopped turn's input (`State.last_input_at`, compared at the millisecond to which the readers time it): an order filed later is the door's to deliver, and the turn it begins is a stop of its own, so one stop is told once. A reader that gives no input time pairs every open order, as before. Nothing is typed into the seat: a systems seat nudges it or starts it fresh. A seat in a human's session is not read for it, since an automatic reading never opens the person's conversation. This is apart from the automatic recovery below, which is for proved reasoning-only stops alone.

### Thinking exhaustion

Automatic recovery is restricted to proved nonhuman Qwen3.8-27B configurations on OpenCode 1.19.5 or pi 0.74.2, with exact launch/configuration evidence. Version prefixes, unknown plugins/budgets or missing compatible native off mode grant no recovery. Endpoint `output` is a positive response allowance below context, default at most 8192 and one quarter of context with a 1024 floor; server limits remain independent.

Eligibility binds one terminal reasoning-only length-capped generation exactly exhausting its effective allowance, with known input/work lineage, empty queues/tools/children, certain receipt and positively idle empty composer. Unknown or superseding work refuses. The service atomically reserves one continuation report, then one door disables thinking, verifies off, submits/confirms the bound continuation and restores the original mode after work ends. The report closes no order; completed tools are not reissued.

Journal phases claimed/disabling/off/submitted/restoring/done precede their gestures. Owner, source, current leaf and settings are rechecked at every boundary. Uncertain controls never replay; active/unknown recovery holds delivery, controls and automatic lifecycle changes. Native marked compaction can authorize waiting only, never completion/restoration or another allowance. Restoration needs exact receipt and idle empty tools/queue/box; intervening settings are preserved. Failed recovery grants no second allowance.

Optional launch recovery hashes and Proof phase/source/input evidence are runtime evidence, not configuration. Missing evidence refuses eligibility; malformed evidence holds visibly. Ownership changes retain holds and once claims without reading a human conversation. Identity-checked down preserves journals. Before downgrade, finish restoration and bring eligible launches down with matching code; never delete unresolved journals to force progress.

The Codex composer reads a standalone background count three rows above the input box. Two blanks separate it from the plain box. A blank and the upper rule separate it from the framed box. The whole measured layout must match before the reader accepts a count. A misplaced or duplicate terminal row leaves activity unknown. Numbers followed by `background` in earlier questions or replies have no bearing on composer activity, even on the last line of a reply. Interrupt markers still matter throughout the history. A live row still has to match in full, including any inline terminal note, and a count fragment in its title or detail rows remains ambiguous. Background and idle proofs check the original screen independently, so an empty, resting box alone cannot clear a pending terminal or settle unknown tool state.

Codex 0.166.0 names live background terminal sessions in a whole status row immediately above its resting composer. Its measured footer with no count supplies the screen's second witness of no background work. A count supplies pending terminal work, including a single terminal. On 0.172.0 the `← for agents · ? for shortcuts` footer with an empty composer is recognized with the measured one- and two-line status layout. Codex 0.177.1 was measured on the subscription with its composer framed and resting. While a terminal runs after the turn, it shows the same whole count row two rows above the upper rule, with one blank row between. That row is blank again once the terminal ends. With fast mode on, the status row carries the processing tier's name after the effort, as the program's source composes it (`GPT-6.3-Astra max fast · …`). Measured on the subscription at 319 by 78, at start, while working and at rest, the framed composer is otherwise unchanged. Only that measured word, ` fast`, is read there, and only through a matched frame: both where the status row is found and where a wrapped status is joined back into its fields. It is read in two unframed forms too, measured on seats whose composer draws no frame (the program draws its frame only where the terminal reports no background colour). Empty: the box's one row, one blank row, the fast status row and the agents footer last, with no rule of a frame. With text in the box: the box's rows, one blank row, the fast status row and, where the footer stood, a blank row, or while a turn runs the exact hint `tab to queue message` beside the working sign. Before the second form was read, the door saw no box after its own paste and sent no Enter, so its message stayed in the box; the message's trailing newline stands there as an empty row, not as an Enter. Any other screen with it that shows no matched frame is read exactly as without the tier, and any other tier name, its case or a second word holds as an unknown screen. So 0.177.1 is a rest version like 0.166.0, read only through a matched frame, with the status row, at most two two-space indented rows no wider than the pane, and the footer immediately after them as the last row. One row was measured with a short workspace path, and two at the fixed qualification's own disposable path. Those rows are read only as the status line's own wrap, as the program's source makes it: its default fields (model with reasoning, current folder, thread name) joined by ` · `, filled first fit to the pane's width less the two-column inset, broken at spaces or, inside the path, after a `/` or `-` that stands before a non-digit. Each row but the last must have ended because its next piece would not fit, and the rows joined back at their breaks must read as those fields. What this proves is the wrap's shape, not the title: the thread name is free text the reader cannot know, so once it has begun, a further row of the right width reads as more of it. An activity row never does. The program draws it above the composer, never in the status area. Under the status row, one that opens with the `•` marker, or carries the row's own elapsed form (`(5s`, `(1m 05s` or `(1h 02m 05s`, then `)` or the interrupt hint), holds, whatever its interrupt key or header. Any other indented text that is not the wrap holds too. Only that exact count row, or that exact blank row, is read. Any other row in that place, a count elsewhere, a row with the program's `esc to interrupt` activity marker, or a count form other than 0.166.0's, holds. A status title that mentions the background is not activity. The fixed qualification's quiet and tool cases take the ship's own verdict (idle.reading): the record first, then this background reading only where the record leaves the tools unknown. A known pending tool, a queue, an open turn or an unproved tool result still holds. The tool case still needs every tool of the turn timed and successful. That screen observation leaves a record's unknown tool state held. The 0.172.0 record reader recognizes the measured `content_token_count` on completed commentary and final-answer messages as metadata. On the subscription, 0.177.1 completes agent messages in the same counted form, and it completes reasoning with its automatic summary: raw content empty, and each summary entry a non-empty string. 0.178.0 and 0.180.0 also complete commentary and final answers with the same count. A turn can end without a reasoning item, as seen on 0.180.0. Only 0.177.1 has the measured nonempty reasoning summary. Raw reasoning text, an empty summary string and every other variant stay unknown. Opaque exec wrappers still yield unknown tool state. That includes 0.177.1's code-mode `exec` tool, whose shell runs carry no structural link to their completions.

On Codex 0.178.0 an ended turn can leave the tool state unknown. The door supplies a second witness when it reads an 80-column pane with 50 rows. Counting from zero, both measured layouts have the empty placeholder at row 44 and the agents and shortcuts footer at row 49. In the plain layout, rows 40–43 and 45 are blank. One standard status line occupies the last one to three rows immediately above the footer. Any unused rows between the gap and the status must be blank. In the framed layout, rows 40–42 are blank and identical 80-cell rules of `─` start at column zero on rows 43 and 45. Only the three-row framed status was measured. The framed status starts immediately below the lower rule on row 46. It can occupy one to three rows, with any unused rows left blank below it through row 48. A blank within the status, an extra rule anywhere in the frame or any terminal text keeps the hold. Both layouts require two-space indentation and the program's wrapping rules at the actual pane width. Matching rules alone cannot establish that width.

In both observations a running terminal showed a count on row 41. After exit the count disappeared. Only the empty form with no activity, count or other obstruction can establish rest. A count never proves a watch. A direct screen reading without the pane width leaves the hold in place. The record must still prove completion and all other conditions for rest.

Codex 0.180.0 is a rest version too. Its resting composer was measured once on the subscription, structure only, in the release rehearsal's live geometry: an 80-column pane with 50 rows and a matched frame of that width. Four readings were taken: no terminal before the first input, then two and one live exec sessions after the turn ended, then none after both had ended. Counting from zero:
- rows 37 to 41 and 43 are blank;
- identical 80-cell rules stand on rows 44 and 46, around the placeholder on row 45;
- row 47 is the composer's status, two-space indented and exactly 77 cells, with no fast tier and not in the standard status form;
- row 48 is one two-space indented row, the status text's wrapped tail;
- row 49, the last, is a two-space indented row of exactly 79 cells, not the agents footer.

Row 48's length moves with what the status shows: 11 cells before the first turn, 34 after it, and 35 at the ordinary rehearsal's live rest of the same candidate. So it is read by its place and class alone: two spaces, then 1 to 78 cells, that are no status, activity, count, rule or `•` row. Rest is never read from it.

Only row 42 differed between the readings:
- Before the first input it held a two-space indented row of 19 cells that names no terminal: nothing in the background. That row is never a count, whatever its place.
- While terminals ran it held the whole count row, `  2 background terminals running · /ps to view · /stop to close` and then the same for one, as 0.177.1 draws it: pending terminal work.
- Once both had ended it was blank. That is nothing in the background, read as a form of its own, distinct from the initial row.

The version-free parse is unchanged. Both rest forms parse at rest as they always did, and the background reading needs the door's own witness of the pane's width. The parse leaves a count unknown. Only the door's launch-bound capture (codex_screen_forms.background_capture) reads it as not working, and only when the whole counted form comes from a live pane of exactly 80 by 50 whose launch is exactly 0.180.0 on that pane and process. The launch is read only after the text has matched, so no other screen gains a launch read. These forms live with the door's other launch-bound Codex screen forms in codex_screen_forms. The adapter's background reading reaches them through capabilities, so the Codex record reader's own module set and its stamp are unchanged. A count for any other number, a cut or reworded count, a count fragment or `background terminal` anywhere else, another row in row 42's place, a second continuation row, another status or last row, other geometry, another version or pane, or any activity marker holds as unknown. The record is read first, as on every version. 0.180.0's exec calls stay opaque, so this screen is what settles their tool state at rest.

The same composer was measured at the crew's own pane sizes, 318 by 71 and 319 by 77, once each in a launch of exactly that size: the fresh rest, two and then one live exec session after the turn, and none after both ended. It is read relative to the composer, not by row number:
- the placeholder is the only one, four rows above the last;
- full-width rules stand directly above and below it, and nowhere else;
- the background row is three rows above it, as at 80 by 50: the 19-cell fresh row, the whole count row for two or one, or blank once ended, with blank rows at -8 to -4 and -2;
- the composer's own status is at +2, exactly one and unwrapped, and its length is read by class and bound, never fixed (86 cells fresh, 108 and 109 after the turn, with the workspace path's length). It carries the crew's high effort and no tier word, and every grapheme's width is established within the pane less its two-space indent;
- the last row, at +3, is the pane's width less one.

The status, the fresh row and the last row count widths only where every character's width is established on its own. Beyond the general cell count's guards, any mark (variation selectors and the enclosing keycap among them), an emoji skin-tone modifier, a regional indicator and a combining Hangul vowel or final jamo make the row unknown. These are sequences whose drawn width the reader cannot know, so a row padded to a measured apparent width with them holds. Ordinary text, single wide characters included, keeps its cells.

A wrapped status, another effort or tier, a second status row, a queue preview, item or hint below the prompt, an activity marker or elapsed time anywhere, or a count anywhere else holds. At these sizes the parse reads both rests not working and the count unknown, but no width witness of its own exists there. So every form, rests included, reads only through the door's launch-bound capture: exactly that size, the frame at the pane's width, exactly 0.180.0 on that pane and process. The launch is read only after the form has matched. The pane's own size and the capture's must agree, and agree with a measured size. The pane is read before the capture, so once the form and the launch have matched, the door reads the pane once more, afresh. It must still be the same live pane and process, not in a mode, of exactly the captured size, and the launch must be unchanged. A frame captured across a resize therefore holds, even one that matched the pane it was captured from. So does a capture where that fresh read is absent, fails or disagrees. A failure of the fresh read alone keeps the ordinary captured screen and withholds only this witness: it is never the capture's failure. That includes a tmux or OS error, or an unreadable launch record, since the seat reads its launch before the pane. The launch record keeps no earlier dimensions. So a pane resized to a measured size reads only once the program has drawn a whole new frame there that the pane, the capture and the fresh read all agree on. Any other size holds until it is measured, including the 61-row tended form. The 80 by 50 reading is unchanged.

Before the first input, initial and settled captures at 318 by 71 and 319 by 77 showed the same plain rest with no record. The native reader left the box and activity unknown. Counting back from the bottom row as −1, rows −16 through −8 and −6 each contain one space. Row −7 has 19 cells including two leading spaces and no trailing padding. Rows −5 and −3 are full-width spaces. The ordinary prompt and placeholder on −4 have 26 cells followed by 292 or 293 spaces. The sole status on −2 has 86 cells followed by 232 or 233 spaces. It shows `GPT-6.3 Astra high` and the directory alone. The shortcuts row spans 317 or 318 cells. The first-draft captures at both sizes show the warning pattern in the last 24 cells, at rest and with a draft.

The initial captures included no paste. First drafts were then measured at both sizes, one paste each of a body that wraps and a body that fills the box, never submitted. The display above stays where it is; the initial 19-cell row and gaps move up with the prompt. A body that fills the box (its 315 or 316 columns) shows that row with exactly one cell of padding, then the cursor's own row of spaces, then the ordinary blank. The reader leaves out that one cursor row, and only after a two-space body row below the prompt; a full prompt row alone is unmeasured and keeps its box. An interior full line keeps the ordinary inserted blank row, and the later plain reading keeps its own rule at 318. The warning stays fixed, shortcuts disappear and a queue hint contradicts rest. The inline form retains the final newline and the ordinary comparison at 315 or 316 editor columns respectively. Above 1,000 characters a fold must show the exact character count, including the newline. The count supplies no evidence of the hidden content.

The first measurements of the later plain working and finished forms covered 318 by 71, at standard tier and high effort. The rules give way to full-width spaces. Counting from zero, the empty placeholder is on row 67, the unwrapped status with a two-word model name is on 69, and the last row has 317 cells. The 63 and 67 visible cells observed on the status row reflect the directory and thread label. Codex 0.180.0 builds those fields dynamically (tui/src/chatwidget.rs and chatwidget/status_surfaces.rs). The reader checks their placement and the full 318 cells including padding. Shortcuts at the left accompany a warning and a field at the right. One finished layout has blank rows 59 through 66 and a triangular duration heading with a clock in history. Another has a clock at 60, a bullet reply at 62 and a two-space continuation at 64. The duration shows minutes and one or two digits of seconds before the 12-hour time. The other rows from 59 through 66 are blank and all eight rows are padded to the pane width. Both require the same record proof. In the working layout a live heading on 63 has one indented detail on 64. A measured 100-cell heading includes a full singular terminal note above a 122-cell detail. A 101-cell heading above a 76-cell detail was measured by width alone. A task title and a heading with the full plural note can both have that width. Both mean work. These layouts give no evidence about a native question, a different tier or effort, or a terminal leaving the plain screen.

After a paste the prompt can hold a folded character count at 67. An inline delivery ends with a blank editor row at 67 for its final newline, then the blank separator at 68. Read back through the two-column indents to the delivery header. All editor rows, including internal blank lines, retain their content and right padding after those two columns. The door compares the whole draft with `EditorBox.matches` at 315 columns, including the ordinary check that the next piece would not fit at a soft break. This supplies no rule for clipped drafts or unfamiliar line breaks. A live draft has the queue hint and a heading three rows above the prompt, or four above a fold with one detail. A complete inline note for one or two terminals is work. A draft at rest keeps the warning at the right, without shortcuts. Above a resting fold, the last row before the two blanks can be indented transcript text or a bullet reply preceded by a clock and a blank. A reply with a continuation moves up with the editor. The clock, bullet reply and continuation stay seven, five and three rows above the prompt, with blank rows between them and two blanks before the prompt. The observed reply and continuation widths were 137 and 187 cells in one example and 138 and 183 in another. Each row must fill 318 known cells including padding, regardless of the text length. A terminal word elsewhere in history still leaves the composer unread. No draft establishes an empty composer or proves terminal departure.

**Plain rest after a turn on 0.180.0.** At both crew sizes the turn closed while two background commands still ran. The count three rows above the prompt fell to one, then disappeared. The program gained one direct helper after input. That helper stayed childless at both counts and after the last command exited. Command completion metadata can arrive after turn closure. A closed turn proves only that the turn ended.

The new reading requires an empty, fully padded placeholder four rows from the bottom, nine full blank rows above it and one below, a single unwrapped high-effort status with directory and title, and the shortcuts and warning footer. One duration heading with a twelve-hour clock appears above the gap. Seconds can stand alone or follow minutes. A count, terminal fragment, activity, queue, question or uncertain width in the measured area keeps the tool state unknown. The initial detail before input gives no background proof.

Only `idle.second` requests this reading, including when an automatic refresh gate needs its own fresh proof. Delivery and status do no census. The door checks the last successful timed completion and input on the retained launch. For a candidate it reads the process tree, captures the same pane again, then reads the tree again. The frame must be identical. The pane, launch, retained record and fingerprint must agree throughout. Each tree consists of the launched program and one direct child, `codex-code-mode-host`, with no descendants. Both images must match their paths and file identities in the same pinned package. Each process must belong to this user and keep its process ID and start tick. The helper's entire birth tick must fall after submission on this launch and before sampling. The reader brackets wall time with boot time in each sample and requires overlapping bounds for the clock offset.

Each process must keep the same threads and child edges. The reader checks every thread's children against an independent scan of process parents. In the independent scan alone a process can disappear between enumeration and its stat read. Only a missing process or file is skipped there. Both members must still appear in the parent scan and both sets of task readings must still agree. An extra process, a missing helper, an unreadable task or any other read error withholds proof. The two snapshots describe the visible tree around this frame. They cannot show work detached from the tree or a process that appeared and disappeared between observations. No process identity is stored. A later gate takes its own reading. The release contract includes this control code and the record reader stamp stays unchanged.

The [readiness diagnostic](seats.md) uses one fixed word per refused census. A failed read takes the word for the step that needed it. The service logs the first refusal of a seat's launch and each change of word. The log carries no screen, path, command, process identifier or error text.
For a declared crew seat the diagnostic also replaces one private, bounded observation on each refusal. It uses the initial frame compared with the ended form, even when the second capture differs. A missing usable frame is recorded explicitly.

| Word | Check that failed |
| --- | --- |
| `frame` | Initial capture, ended layout or unobstructed screen |
| `size` | Measured pane geometry |
| `launch` | Eligible seat, launch, version, pane or startup interval |
| `pin` | Pinned bundle, launch command or program image |
| `record` | Retained record and successful closed turn |
| `input` | Timed input on this launch |
| `sample-pid` | Process identity, parent, start tick or state |
| `children` | Per-thread child listings and the single leaf |
| `host-birth` | Helper birth between input and sampling |
| `host-image` | Helper executable identity |
| `edges` | Independent parent scan and agreement with both members |
| `recapture` | Identical second capture |
| `bracket` | Stable tree and clock bounds across the capture |
| `witness` | Capture binding, final identity or match to the requested launch and state |

A Codex pool's sign-in is read from its own auth file in the program's format (`AuthDotJson`: a `tokens` object with the access, refresh and id tokens), and from nothing else: never a past turn, the file's presence or its time. Its folder must be this user's, written by no one else, or by its group only where that group is the user's own private primary group, and carry no access list. Private is proved through the system's own lookups, and only while the name service answers from local sources alone: the user's primary group, an empty member list, and no other account using it as primary (`harness.private_group`). Any failed or doubtful lookup reads unreadable. The file is opened through that folder's descriptor without following a link, only as a regular file of this user, mode 0600, at most 64 KiB. Only the access token's payload, at most 16 KiB, is decoded, in memory, and only its `exp` claim is kept: a plain integer after 2020 and no more than thirty days ahead. No token value is returned, compared or recorded, and a failure is a fixed word with no content of the file. Only a subscription sign-in gets a word beyond unknown: the ChatGPT mode, or no mode with tokens, and no key, agent, personal access token or Bedrock access beside it. An access token more than ten minutes from its end, with a refresh token, reads valid. Within ten minutes, or past its end, it reads renewable with a refresh token and expired without one; the program renews five minutes before the end. A file that fails its checks reads unreadable; anything else unknown, never valid. The file records no end for the refresh token and no failed renewal, so renewable says renewal can be asked for, not that it will be granted. These words inform and hold: recovery after a failed sign-in shows them and still asks for a person, and nothing starts a sign-in, a refresh, a pool change, a move or a relaunch on them (`credential.sign_in_acts`). The ordering and settlement of a pool's copies keep reading their freshness as before.

Codex 0.177.1 frames its composer between two full-width rules of `─` at column 0: one directly above the first `›` row and one directly above the status row. This was measured credential-free, with an empty composer at 120 columns. Composer rows are indented, so a rule typed into a draft never starts at column 0. The adapter reads the box from the first `›` row down to the lower rule, and keeps every row of a draft, rules included. It excludes the lower rule only when the same rule stands directly above the box, and both are exactly as wide as the captured pane. The capture joins soft wraps, so no row's length is a width witness. The door's admission reading therefore passes the pane's own width through the adapter's optional `screen_at_width`. That method reads through the adapter's own `screen()` and checks the width only on a screen that `screen()` read as framed. Two rules that differ, or that are not that width, are read as an unknown layout. A direct reading with no width reads the two rules' identity alone. One rule alone is uncertain: the screen holds wherever it would otherwise read empty, and a draft beside it is kept whole, which holds the door as any draft does. With no column-0 rule on either side, the unframed 0.166.0 reading is unchanged. The same status row names the model by its catalog display name. Only beside a matched frame does the screen read the measured `GPT-6.2-Sol` as `gpt-6.2-sol`, so the launch-model check agrees with the record, and with the screen alone before a record joins. Unframed and unmatched screens keep the name they show, every other name is read as it stands, and the comparisons stay exact. The folder-trust question is never read as a box.

Codex 0.177.1 also draws a plain composer, with no frame, on the crew's seats. Its empty rest was measured passively, structure only, on six idle crew seats at 319 by 77. One negative form is read from it, and only to settle a record's unknown tool state to nothing in the background (`idle.second`). The door marks a capture as this form's candidate only from its own pane, exactly 319 by 77, live and not in a mode, whose launch is 0.177.1 on that pane and process; no width is inferred from text. The reading then needs that capture's launch to be the current launch exactly (pane, pid, start and version), and a record whose turn is closed, whose tool evidence is unknown alone, with no active or open tool, nothing queued, no queue error and its last input completed. After right padding of ASCII spaces only, the last six rows must be exactly blank, blank, the placeholder, blank, one standard status row indented two and the 32-cell agents footer, with no rule, count, terminal word, activity or activity time, working sign, interrupt marker, queue preview or item on any row. Every other screen, size, release, text-only capture or record keeps the unknown. `background()` itself is unchanged, so no other reader gains a rest from it. The waiting-input proof of a fresh start or restart (`queue_witness`) reads 0.177.1 from rust-v0.177.1's own source: its preview headers and items are 0.166.0's, drawn above the composer whenever input waits, idle or not, but not under a popup, and its slot can be clipped. So it holds on any header or item anywhere, a pane shorter than the measured 77 rows, a screen not shown idle, and any screen that is neither the framed rest (`background()`) nor this plain form's capture checks alone (`plain_rest_capture`, the same rows and launch without the record), on an executable proved by its own digest. The program also holds input it never previews, briefly, around a submission. So the record comes first, with its turn closed and nothing queued, and the ship's own delivery of this launch that is not yet settled holds, as does one it cannot read. The two whole readings are taken a settle apart. No control is admitted by it either: `qd set` of a live setting (model, effort or service_tier) on such a seat no longer waits on the unknown tool state, but Codex's controls are decisive, and their confirmation reads the current value only from a matched framed composer's status row (`CodexHarness.confirms`), so the setting is held with nothing typed, as before.

Two further 0.177.1 rests at 319 by 77 are read the same way, by the same door witness and the same reading, each only with the record's proof and only to settle an unknown tool state to nothing. The framed rest after a short answer: a matched frame whose width is the pane's, and as its last ten rows a blank row, the completed-work header `▸ Worked for <n>s • <h>:<mm> AM|PM` (the seconds form alone), a blank row, `• ` and the answer on one row, a blank row, the frame's two full-width rules around the placeholder, one standard status row and the agents footer, with no other rule and none of the plain form's exclusions on any row. Its answer must equal the reply of the record's last turn, completed and successful, on one line and holding exactly one inline code span, whose two backticks the screen does not draw; nothing else of Markdown is removed. The plain rest with an earlier incoming Markdown list item at its top: rust-v0.177.1's incoming-message cell draws such an item as `  • ` and a four-space continuation. The first two rows must be that one ASCII item wrapped once at the cell's FirstFit break (the pane's width less three), judged by 0.177.1's pinned line-break table on the item's text: the continuation starts at a legal break and the first legal piece after it would not have fitted on the first row, a break the table cannot judge holding; the third row is blank, and the item's one terminal word must end its first row inside the platform name `Windows Terminal`. That match alone is passed over, and only where `- ` and the two rows' text, joined by one space, is a whole line of the input of exactly one completed turn. A tool's output or compaction material holding the same line is never a witness. A recorded input match proves that the record holds that input, not which historical event drew the rows; this is why only this one exact shape is read. The record-free reading (`plain_rest_capture`, which the waiting-input proof uses) stays strict and refuses both forms.

At ultra effort Codex 0.166.0 draws its composer's first row with `»` in place of `›`. This was measured with an empty box, an unsubmitted draft and a pasted three-line draft, at two widths; max and xhigh keep `›`. The adapter reads `»` as the box only where the status line names ultra, and `›` only where it names another effort, so neither glyph is taken for the other's box. Ultra is an effort the pinned program declares in its bundled model catalog. At launch, Codex 0.166.0's effort is checked against the program's own named efforts (none, minimal, low, medium, high, xhigh, max, ultra and persistent): one of them passes with no note. The program also takes any other string as a custom effort, so such a string passes with a note that it is unchecked. These are the program's vocabulary, not the efforts a model offers. These facts belong to 0.166.0 alone. Like Claude's measured vocabulary, they are used only where launch checks that exact installed release. The adapter's own effort capability, which `qd controls --harness codex` shows, stays unknown, and other releases keep the ordinary unchecked note. An adapter whose measured vocabulary does not declare custom acceptance still refuses a string outside it. A working screen at ultra was not measured, since it needs a submitted input: its echoes above `• Working` are still read by `›`, and the background row is unknown at ultra.

### Claude Code 2.1.358 grouped restart

A complete group of killed notices and plain dequeues followed by a grouped stop,
its dequeue and matching transcript carrier is reported as `grouped restart unread`.
The reader checks the session, release, parent, checkpoint, order and dates. A gap,
an unknown intervening row or a sequence longer than 512 rows gives no such
classification. The aggregate labels identify no tasks. The ordinary readers still
judge bookkeeping, receipts and usage independently. The queue keeps the candidate
notices and the tools remain unknown. Activity cannot report idle on that evidence.
It is not waiting input, so no counted lift of a queue clears it: a counted
record-size handoff, the automatic compaction start and a displaced lapse all
hold on it, alone or inside a composite queue error (`idle.unlifted_queue_error`, from the
markers its adapter declares in `harness/capabilities.py`, outside every reader set).

Only a Systems caller's explicit crew fresh start on an existing counted handoff
can proceed with this uncertainty. That handoff must come from a completed turn
on the current launch after the carrier. The reader must place every outstanding candidate
and every doubtful task in this group. Every kill must have its own exact previous
acknowledgement. Independent uncertainty, including held bookkeeping, blocks recovery.
The service checks the joined launch and the handoff again at the stop, with two
agreeing readings of the record and empty, resting composer and no pending delivery.
The checks include eligible posts without a first attempt, queued receipts
without proved consumption, unfinished attempts and active delivery journals.
All other checks still apply. The desk, office roles and office sessions are
excluded even on a crew ship. Restart, automatic recovery and personal sessions
receive no new permission.

### Observing the restart exclusion

The 2.1.358 release check retains the same reserved Bash input and restart stage.
Before stopping, it needs the exact pre-submit prefix, a sent submit key, one
corresponding typed prompt, the linked Bash job and its acknowledgement, the
timed close as the record's last row and a ready empty composer. The private seat must
have no waiting input or pending delivery. The launch must resume the same
record with the prefix intact, without an opening, after a format 2 teardown.

2.1.358 writes its exit block only when the old launch stops: after the
probe's close, the last prompt linked to that close and naming the reserved
input, one route row, the cost state, then the probe's own killed notice
enqueued and dequeued. The collector therefore observes the exit at the seat's
opening guard, which the strict restart calls after the old launch is down and
before the resumed window opens, for this grouped restart alone. It reads the
exact old path, identity and session whole and stable, with the pre-stop read
as its prefix, qd's format 2 end record naming the old launch, that process
gone and no new launch yet, and after the close exactly that block, in that
order. Each row is checked on its own values: the link and the reserved input,
the route and cost key sets, the two queue operations by their operation, the
notice by its exact text for this probe's call and task, all of this session,
the queue rows later than the close and the dequeue no earlier than the
enqueue. The guard still refuses any opening first. That read is kept in
`restart_waits` as `exit` by the shapes of the rows after the close, and it is
the restart's prefix in both the binding and the evidence, marked
`at: exit`; only the grouped verdict takes that mark. The verdict reads the
same block before the mark, and after it exactly the resumed growth: the
aggregate notice enqueued and dequeued, one route row and the transcript-only
carrier on the close, which ends the record, as the stop join reads them. The
carrier keeps its measured key set, and the join's carrier predicate checks its
origin, row and prompt sources, both queue flags and prompt id; its sentAtMs is
held by its presence alone, its value unmeasured. A
queue pair on the wrong side of the mark holds, whatever the bytes of the whole
record; the verdict is otherwise unchanged.

The restart window admits 2.1.358's one tools-used row, by its key set and a
list of tool names, only directly after the window's first request.

The unread state is checked twice: before the input and before the restart.
Each check is a named wait in `restart_waits` (`unread before input` and
`unread before restart`) that keeps its first failed condition and its final
one in fixed words, `settled` where it passed. A check may observe again only
when the record's second read is a strict append to the same file, keeping
every byte read before. It then checks the identities, the inventory, the
readiness, the restart's preview and every predicate again. It does so only within the deadline of
the wait before it, never reset, and neither begins nor settles a
re-observation at or after that deadline. A hold, a drift, an unreadable record
or state, or any changed identity stops at once, under its own word. Nothing is
typed again.

Both readers must identify the grouped hold. The individual kill must match
the probe. The only remaining queue candidates must be the recorded notices,
in order. The idle check must refuse, tools must remain unknown, and no
delivery may occur during the probe. The observation remains provisional.
`Attempt.bound` advances the candidate launch for cleanup and checks the
submission against the restart ticket. The collector records both launches
and the observed exit independently in `restart_binding`.

The observation concerns the queue during this interval. A tool whose
natural completion remains unproved before the probe can still be unknown
after it. Neither its completion nor its membership in the group follows
from this evidence. It still prevents recovery. A separate queue doubt,
an extra input or a missing boundary prevents the observation itself.
Inside the private turn the collector checks the versioned request
envelope and the existing release-specific rule for exact tool copies.
This leaves the ordinary bookkeeping and task readers' release sets intact.

From the first ready check through teardown, the private transport must show
one load of the reserved text, one paste and one submit under that ticket.
The private post history must stay complete and unchanged through retirement,
including any terminal delivery entries. The collector checks the composer and
the resumed launch again. When the private session ends, after the seat goes
down and before its home is removed, the collector requires a format 2 end
record for the resumed launch and reopens the joined path. It must still name
the same file with the same session and contents. The descriptor stays open
through server shutdown to detect later writes. After the private context
exits, the attempt checks the closing evidence against the capture, launch
pair, operator check, saved reservation, submission receipt and cleanup
stage. A missing or changed proof holds the case. This covers only the
private probe interval.

Only that observed exclusion writes an admission in format 5. Only
2.1.358 uses binding policy 3. Older bindings retain policy 2. The admission keeps the
digest of the closing evidence, labels the hold and leaves the restart gate
unbound. Missing or contradictory evidence, a join or a prior witness fails
the case. The four automatic exclusions, contract 4 receipts, reservation
costs, claims and retry rules are unchanged. The exclusion grants no other
gate or authority to move a seat.
