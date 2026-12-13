# Quarterdeck design: Standing orders and the laws

A page of [the design](../DESIGN.md).

## 10. Standing orders

A seat receives the framework's guarantees, its ship's operating rules, the cards for its role and program, and its open-message index. These are ordinary editable files, exposed by `qd brief <seat>` and `--sources`. The framework carries a ship's instructions without interpreting its review, command or landing policy.

| Tier | Authority and location |
| --- | --- |
| Laws | Framework-enforced guarantees in `standing-orders/laws.md`, carried by code and tests. Ships cannot override them. |
| Ship's orders | The ship's `orders.md`, describing how that crew behaves. |
| Cards | Generic `roles/<role>.md` and `harnesses/<program>.md`, replaced individually by the same paths in a ship folder. |

Ship `homes/<harness>/` files configure its private program homes in native formats. The operator's own configuration/instruction files are never written. Adapters determine which workspace sources load and state ship-instruction precedence where necessary; [harnesses](harnesses.md) owns those facts. The brief is complete independently of workspace notes. Reading useful notes remains a seat's work.

Briefs are rendered under `runtime/brief/<seat>.md` and supplied through the adapter's system-prompt file, launch override or initial-message channel. [Seats](seats.md#6-seats) describes the subsequent index and restart/fresh context. Each new/fresh launch gets current instructions without relying on retained model memory.

The service hashes the actual rendered text for each resolved seat. Changes in selected program, role, human-session ownership, name or source files publish changed briefs, and wake no seat: no notice is posted, and the change reaches each seat at the head of its next message ([seats](seats.md#a-change-to-the-standing-orders)). Equal text is not rewritten, including timestamp-only edits. A pass renders each resolved brief once and publishes those exact bytes; later edits wait for the next pass. Unresolved selections retain their holds. Pending installed-copy [rebrief requests](working.md#rebrief-and-receipt-refresh) own their saved notice baseline until complete.

The desk translates a person's intent into a rule in the file that owns it, an order for a framework change, or an allowance with scope and end. A quotation is not durable policy. The ship's files and posts hold what must survive context loss; a seat's memory is no authority.

### Connecting laws to implementation

A law is admitted only when code enforces it and a test attempts its violation. An unenforced conduct rule belongs in ship orders. Law IDs are stable names grouped by enforcing part; reasons accompany rules and history belongs in Git.

Carriers and tests use `# law: ID`. `qd laws` prints each statement with its source/test lines. Repository checks reject an unknown tag or a law without a carrier. The canonical [laws file](../../standing-orders/laws.md) owns the statements below; this page explains how they are carried, not another place to change them independently.

## 11. The laws, second draft

**Ship**

- `ship-file` `qd` reads its configuration from the ship file alone; the ship file is the only configuration a ship has.
- `nothing-leaks` Nothing from the runtime enters a repository: no ids, records, credentials or usage.
- `one-folder` The `qd` program writes only inside its project folder: a ship's declaration, which it commits; a ship's runtime, which git never tracks; and the mark of the default ship, which git never tracks either. The user's instruction files, program configuration and code are read, never written. The one exception is a pool's credential file: when a seat's program refreshes its token, the service puts the refreshed file in the pool's place, so the pool and every seat on it stay signed in.

**Harness**

- `one-record` A seat is joined to one record, the first written after its launch. An ambiguous join is reported, never guessed.

**Seat**

- `identity` A seat's identity is its pane id, process id and record. Names and titles are display.
- `one-door` Everything typed into a seat goes through one path, in one process. It clears what it knows how to clear. Where it can read the input box, it types once into an empty box (the message, with at most the one head the service adds at delivery to tell the seat a change to its standing orders) and checks the box as the program shows it. It leaves alone a box holding text it did not type. Where it cannot read the screen, it does not stop: it types the message once, unless the screen shows a sign of a kind the ship names, which it does not type into: it holds that one delivery and wakes a systems seat at once. Where an unread screen shows a list of choices and no input box, it first refuses the choice with the program's own measured safe 'no', which grants and trusts nothing, and then delivers as usual. Either way it submits, and confirms by the record. A delivery made without reading the screen is noted on the seat's watch. For a setting the program can change while it runs, this same path may instead type the program's own measured command once into a seat no human owns, only when the seat is idle and its box reads empty. It records the act before it types, checks the box, and records the outcome once it has found the requested setting in the record or on the screen. If it cannot confirm the change, it holds and does not type again. Where it cannot confirm, it looks once more, record first: text still in the box it submits; a message the record shows it counts as delivered; and a message that neither shows it types once more into an idle seat. What it still cannot settle it holds, and never types again by itself. Any other choice on a screen it does not know is pressed through qd only by a systems seat, through this same path, in a seat no human owns, recorded before it is pressed; it never chooses what spends money, adds paid credit, moves a seat onto a key paid by use, shares the human's data or types a password. Into a session the human owns, it types only when a message waits there, no watch is armed and the box is empty.
- `context-is-cache` After any restart or fresh start a seat receives its brief and an index of its open messages by thread: one line for each, with its sender, its subject, its due time and the messages that amend it. A line names at most the ten newest of the messages that amend it, then how many more there are and the command that lists them. After a fresh start it receives its own handoff in full as well. The index tells the seat to read a thread whole before it acts on any message in it, and one command prints that thread whole, as far as the seat sent or received it: in one result, or in numbered parts that together are the whole. A message its provider refused stands in the index as a notice without the text, while the sender is told. A hand is told less: on a fresh start it receives its brief and the order in hand typed in full, with that order's own conversation so far, and nothing else: no index, no handoff and no earlier thread. It holds one order at a time. Every message stays a file, so a seat may be relaunched at any time and the ship loses nothing it sent.

**Watch**

- `record-first` Read a seat from its record first and its screen second. A reading that could not see something says so, and never reports a default as a fact.
- `nothing-waits-silently` Every withheld or blind delivery, every seat needing a human, every seat held at a limit with no eligible declared destination, a filling disk, a grant about to expire and a dead service show in the status line of every ship session. Tmux refreshes the line independently of the service. Its text contains operational alerts only. Detailed qd status and qd ledger show provider allowances.

**Post**

- `post-is-files` Messages are immutable files addressed to seats by name, whatever program a seat runs. The service renders inboxes and delivers each message once, in full, through the seat's door or its watch, under at most one head that tells the seat a change to its standing orders since it last read them. A message the door types a second time keeps its id, and the seat reads the two as one message.
- `open-until-closed` An order stays open until its addressee reports on it. Acknowledgments claim; they never close and never wake.
- `events-not-clocks` No seat is asked to poll. The service wakes seats on arrivals and retries withheld deliveries on one tick.
- `can-post` Every seat can run `qd post` from its launch: the adapter grants it through the program's own permissions and sandbox, and `qd check` proves it by posting once.

**Ledger**

- `every-turn-accounted` Every turn is accounted, by pool, by seat and by order, from the harness's own record, or counted unattributed and reported.
