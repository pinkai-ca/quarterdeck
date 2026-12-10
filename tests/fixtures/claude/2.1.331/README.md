# Claude Code 2.1.331 background notice comparisons

The three `notice-*.jsonl` records recreate a private native capture on 9 December 2026. A throwaway project, bound to the declared secondary Claude subscription, ran one disposable seat on the pinned 2.1.331 executable, its digest verified, with its own tmux server and service. Each comparison held a test-owned shell gate (a bounded wait for a file, then a fixed line and a chosen exit code) and released it only after the record showed the earlier event. Ordinary queued inputs were delivered mid-turn through the throwaway's own door. One comparison pressed Escape in the throwaway's own pane. No personal, office or crew conversation was opened, and no provider failure was induced.

Every row keeps its native key set, order, enumerated values, numbers and booleans, and the program's own fixed wording: the notification envelope's tags and status, the background acknowledgements, the stopped-on-resume note and the interrupt marker. Every identity, time, path and free text is synthetic. Equal originals stay equal, and times keep their offsets from the conversation's first launch, which is `2026-01-01T00:00:00Z` here. Each record's file name in a test is its own `sessionId`. Read with the launches named below, every arm of these copies reads exactly as the native record did, at the base of this change and at its parent.

`notice-queued-input-ahead.jsonl`, one fresh launch:

- Rows 1–71: one explicit background Bash call is acknowledged, and its turn ends. Its completion is then an enqueue, a textless dequeue and the recorded carrier on that end. Known.
- Rows 72–120: one background and one foreground call. While the foreground call ran, an ordinary input was queued and then the background job ended. One textless dequeue followed, with both queued. The next root row was the ordinary input, with `promptSource` `queued` and its exact text. The notice later left by its own `remove` with `absorbed_mid_turn`, and its `commandUuid` and `deliveryId` equal the `queued_command` attachment's `source_uuid` and `delivery_id`. That attachment came inside the queued input's prompt, and the reply answered both. Held: `intervening-turn`.

`notice-interrupt-moved.jsonl`, one fresh launch:

- Rows 65–96: a background job ends while a foreground call runs. It is absorbed beside the foreground result. Known.
- Rows 97–132: the same, with an ordinary input queued first. Escape, pressed while the foreground call ran, moved that command to the background with its own acknowledgement form ("Command was moved to the background"). Both queued items left by exact absorbed removes and attachments before `[Request interrupted by user]`, and no `turn_duration` closed the interrupted turn. The moved command's later completion is a sole-item dequeue and a carrier parented on the interrupt row. Held: `dequeued-bash-owner-unproved` and `queue-disposition-unproved`.

`notice-forms-and-resume.jsonl`, a fresh launch at 0 s and resumed launches at 290.570915 s and 324.026196 s:

- Rows 88–128 and 129–168: two background jobs, released one at a time at idle, then two released together while a foreground call ran. Both pairs known.
- Rows 169–203 and 204–241: a job released at idle, then one released while a foreground call ran, with an ordinary input queued after it. Both known.
- Rows 242–276 and 277–310: a foreground call that its 4 s timeout moved to the background, then failed with exit code 17. The first failed at idle; the second failed while another foreground call ran. Both known.
- Rows 311–340 and 341–381: a job released after its acknowledgement was written, then three whose gates were already open. In the second, two notices were written to the file before their own call and acknowledgement rows, though they followed those rows in time. All known. This is a background Bash stand-in, since the inbox watch is a person's seat's form: the watch itself is unmeasured here.
- Rows 382–460: a job completed and consumed, then the seat taken down and resumed. Known on the first resumed launch.
- Rows 461–494: a job still gated when the seat was taken down. The dying launch wrote its `killed` notice as an enqueue and a dequeue with no carrier. The resumed launch wrote the stopped envelope, with its fixed note, as an enqueue, a dequeue and a `queueTranscriptOnly` row from `promptSource` `system` and `rowSource` `harness`, and no model turn. The gate's process had ended. Held: `carrier-unsettled`.
