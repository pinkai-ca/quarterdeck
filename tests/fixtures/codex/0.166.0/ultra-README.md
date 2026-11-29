# Codex 0.166.0 at ultra effort

Measured 29 November 2026 on the pinned 0.166.0 binary (sha256 b8a11fedf24b2dfb59a70c9e52b030f9a508dcd49cd2dd0d41956f4c785156b8)
in a throwaway home: a made-up API key, a closed local endpoint, a private tmux server, no prompt submitted and no
Enter pressed. The working folder's path is replaced by `/srv/ship/work` in the header and the status line; nothing
else was changed.

- `ultra-idle.txt` (112x30), `ultra-idle-80x24.txt`: the empty box draws `» Ask Codex to do anything`; the status line
  reads `<model> ultra · <folder>`.
- `ultra-idle-catalog-slug.txt`: the same with `gpt-6.2-astra`, which the program's bundled catalog does not list,
  so the status line names the slug.
- `ultra-draft.txt`: an unsubmitted draft typed into the box; the shortcuts hint goes, as at other efforts.
- `ultra-paste-3-lines.txt`: a bracketed three-line paste; continuation rows keep the two-column indent.
- `max-idle.txt`, `xhigh-idle.txt`: the same launch at max and xhigh still draws `›`. The alternate glyph is ultra's.

Ultra is an effort the pinned program declares: its bundled model catalog lists `"effort": "ultra"` ("Maximum
reasoning with automatic task delegation") beside low to max.

Each screen keeps every row of the 30-row (or 24-row) pane as captured. In `ultra-draft.txt` and
`ultra-paste-3-lines.txt` the last row is the empty row under the status line where the shortcuts hint stands when
the box is empty, so those files end with a blank line, as `paste-6-lines-shown.txt` and `paste-long-folded.txt` do;
`git diff --check` reports it as a blank line at the end of the file, and it is kept deliberately.

## Effort vocabulary

The adapter's installed effort levels for 0.166.0 are the program's own effort names: none, minimal, low, medium,
high, xhigh, max, ultra and persistent. The binary names them as its reasoning-effort values, with a custom form
beside them. Each was launched on the pinned binary in the same throwaway home, without input. `none` drew
`default` on the status line and every other name drew itself. A made-up value also launched and drew itself, so a
launch proves only that the program takes a value, not that a model offers it. The bundled catalog offers low to
ultra (low to max on a few models), and so does the downloaded catalog that the crew's Codex home holds, written by
a later client. The installed levels are therefore the program's named values: its vocabulary, not what a model
offers. On 0.166.0 a named effort launches with no note. A custom string launches too, as the program takes it, with
a note that it is not one of the named efforts and is unchecked. Only the launch check of that exact installed
release uses these facts: with no version or any other release the effort capability is unknown, with no levels
and no custom acceptance, so every other release keeps the ordinary unchecked note, and a pure load refuses nothing.

`ultra-working-fabricated.txt` is not a recording. A working state needs a submitted input, which this measurement
did not make. It is `working.txt` (native 0.166.0 at low effort) with only its composer row and status line drawn as
the measured ultra idle screen draws them. Unmeasured: whether the echoes of the turn's prompt and of a queued
message above `• Working` keep `›` at ultra, and the background-terminal row at ultra; the adapter reads neither
from an ultra screen.
