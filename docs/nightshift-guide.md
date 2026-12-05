# claude-nightshift — usage guide

Run a Claude Code task autonomously for hours. Each time the 5-hour session
limit is hit, nightshift waits for the window to reset and resumes — so an
unattended stretch uses the session gaps that would otherwise be lost — while
keeping a single task from eating your whole weekly budget.

For Pro and Max plans. Nothing here spends tokens on bookkeeping.

---

## Quick start

```bash
claude-nightshift "fix all the failing tests"
```

That runs the task, waits out every 5-hour limit, and stops when weekly usage
reaches 70%.

Leaving it for a long unattended stretch — the case it is built for:

```bash
claude-nightshift -w auto --horizon 20h "migrate the API layer to v2"
```

Now it also refuses to spend more of the week than a 20-hour stretch is
entitled to.

---

## The two limits, and which one bites

| Window | What it is | What nightshift does |
|---|---|---|
| **5-hour** | Resets every 5 hours, all day | Waits it out and resumes. This is the loop. |
| **7-day** | Your weekly pool | Decides whether there *should* be another session at all. |

Within one stretch the 5-hour window decides how *long* you work; the weekly
pool decides how many *stretches* you get this week. They need different
controls, which is why there are two.

---

## Controlling weekly spend

### `-t, --threshold` — the wall

```bash
claude-nightshift -t 85 "long refactor"
```

Never start a session at or above this weekly percentage. Default 70. This is an
absolute ceiling: nothing below can raise it, and it is the right tool for
"always keep 30% in reserve for my interactive work".

On its own it answers *"am I out of weekly budget?"* — but not *"should this one
task be allowed to spend what's left?"*

### `-w, --max-windows N` — the boring, predictable cap

```bash
claude-nightshift -w 2 "big refactor"
```

At most two 5-hour windows, then stop, even if the threshold is nowhere near.
Use it when you know what a task is worth.

### `-w auto` — spread what's left over the time that's left

```bash
claude-nightshift -w auto --horizon 20h "big refactor"
```

This run is entitled to the share of the remaining pool that its horizon is of
the time before the weekly window resets:

```
allowance = weekly_remaining × (horizon / time_to_reset)
N windows = allowance / measured_cost_of_one_window
```

**Worked example.** 22% used, so 78% left; the weekly window resets in 3d 18h
(90h); you are away for 20h:

```
allowance = 78% × 20/90 = 17.3%     →  run ceiling 22 + 17.3 = 39.3%
N         = 17.3% / ~8% per window  →  2 windows
```

A 20-hour stretch could hold four 5-hour windows. `auto` deliberately takes two
and leaves the rest of the week alone. **That trade is the whole point** — if
you would rather have all four tonight, say `-w 4` or drop `-w` entirely.

### `--horizon` — the one input only you know

How long you are actually leaving it unattended: `20h`, `90m`, `2d`, or a bare
number meaning hours. Default `12h`. Only `-w auto` reads it.

The denominator is wall-clock time to the reset, not time you are *available*.
If you have 90h before the reset but only two 20h stretches in it, `auto`
under-allocates. That errs on the safe side — the slack stays available for your
daytime interactive use — but it is why `auto` can feel stingy. Raise
`--horizon`, or use an explicit `-w N`, when you want it to lean the other way.

### `--no-overshoot` — don't start what you can't finish

Weekly usage moves in lumps of roughly one window at a time. A plain threshold
can only notice you crossed it *after* a session already did. `--no-overshoot`
checks before starting: if `current + one window` lands past the ceiling, it
stops instead.

`-w` turns this on for you. Use the flag alone to get it without a window cap:

```bash
claude-nightshift -t 70 --no-overshoot "long task"
```

### `--min-window-left` — don't start in a window that's already gone

The threshold and the window budget both answer *weekly* questions. Neither
looks at the 5-hour window the next session would actually run in.

Start nine minutes before a 5-hour reset and you get a session that dies on the
limit having done nothing — and, before this flag existed, that stub was still
charged to the window budget. A `-w auto --horizon 10h` run that had budgeted
exactly one window would end after five minutes, having produced nothing.

So before each session the 5-hour window is checked too. If less than
`--min-window-left` percent of it is left, nightshift waits for the reset
instead of spending a budgeted window on it:

```
5-hour window is 100% spent (0% left, need 5%). Waiting for it to reset at
2026-09-04 15:40:00 (~9.5 minutes) rather than spending a window on it.
```

A wait is not a retry and not a window — it costs nothing but time. Three
consecutive waits that fail to clear the window means something is wrong with
the reading, so the session starts anyway rather than looping.

`--min-window-left 0` disables the gate. An unreadable 5-hour figure, or one
with no credible reset time to wait for, always reads as ready: this gate can
only ever block on a number it actually has.

**A stub is also not a window for accounting.** A session that hits the limit
within 15 minutes ran in a window that was already spent, so it is neither
counted against `-w` nor used as a sample of what a window costs. It does still
spend real weekly budget, so a tight run ceiling can still stop the run — which
is the other reason to leave this gate on.

### Two things worth knowing about `auto`

**It never quite empties the pool.** Each run takes a *share* of what remains,
so the remainder decays but never reaches zero. Slight systematic under-use, and
the price of never being caught out.

**The last day is generous.** As the reset approaches, `horizon / time_to_reset`
approaches 1, so the allowance approaches everything left. Use-it-or-lose-it,
automatically. Expect the first day of a weekly window to feel much tighter than
the last.

---

## Leaving part of each 5-hour window for you

```bash
claude-nightshift --window-threshold 50 "long task"
```

The run works in a 5-hour window only while the window's usage is below 50%.
It is a ceiling on the window's whole usage, yours included, not the run's
own share: whatever you have used, the rest of the window stays yours, and
parallel runs keep to it together. The `--min-window-left` gate measures what is left up
to the limit instead of up to 100%, and during a session the figure is
checked every `--spend-interval` seconds. At the limit nightshift stops
Claude, waits for the window's reset and resumes the same session:

```
5-hour window limit reached. Resuming at 2026-09-04 15:40:00 (~92.0 minutes).
```

This is not an exit. Such a window counts towards `-w` (when that uses up
`-w`, the run exits `4` at once rather than wait for a reset it may not
use), but it is not a sample of what a full window costs. The figure comes
in whole percent and is checked every two minutes, so a run can go a few
percent past the limit. `--limits-file` can change the limit
(`window_threshold`) while the run goes on, also while it waits for the
reset: the file is read every 30 seconds then, and a new limit ends the wait
at once, so the run looks again and goes on if the window is now below it.

---

## Several runs, one week

### `--run-id` and `--spend` - a budget per run

All runs on one account share the same 5-hour window and the same weekly
pool, and the usage figures only say what the account as a whole has spent.
To give each of several parallel runs its own budget, name the runs and cap
them:

```bash
claude-nightshift --run-id docs --spend 5 -f docs-task.md
claude-nightshift --run-id api  --spend auto --spend-share 2 -f api-task.md
```

`--spend PCT` stops the run once its own share of the weekly pool reaches
PCT. `--spend auto` gives it an even share of what is left below
`--threshold`, split `--spend-share` ways. Unlike the threshold, the spend
budget is also checked during a session (every `--spend-interval` seconds,
default 120), and a session that runs past it is stopped, with exit code `4`.

The runs keep a shared ledger in `~/.claude/nightshift-ledger.json`. Each
time the weekly figure rises, the rise is split between the runs by the
tokens each used since the last rise, priced per model (replaced by
Claude's exact cost when a session ends). It is an estimate: the figures
come in whole percent, and your own use of Claude during a session is
charged to the runs that are in one. `--runs-json` prints the runs with what
each spent and its budget.

### `--week-of` and `--next-threshold` - staying in one week

The weekly figure drops to about zero when the weekly limit resets, so a run
that is still going would carry on into the new week. `--week-of EPOCH|now`
ties the run to the week that was current at that moment: once the weekly
limit has reset after it, no session starts and the run exits `6`. A session
that is running at the reset is not cut short.

`--next-threshold PCT` lets the run go on into the next week, up to PCT% of
it. Reaching `--threshold` before the reset is then a wait, not a stop; the
run exits `6` at the reset after that.

```bash
# Up to all of this week, but at most 50% of the next one
claude-nightshift -t 100 --week-of now --next-threshold 50 -f task.md
```

### `--reserve` and `--task-budget` - sharing the week with yourself

For a queue of tasks that should work while you are away, but not eat the
whole week:

```bash
claude-nightshift -t 95 --reserve 50 --run-id api-1 --task-key api \
  --task-budget 15 --use-leftover -f api-task.md
```

- `--task-budget PCT` is what the task (all runs with the same
  `--task-key`) may spend of the week since the weekly reset. When it is
  spent the run exits `7`, also during a session, and records in the ledger
  when to try again.
- `--reserve PCT` keeps that much of the week for you, but only the part
  you may still need: `kept = min(PCT x time left / week, PCT - what you
  spent)`. No session starts while the week's usage would reach
  `--threshold - kept`; the run waits and looks again within an hour.
- What you did not use and no longer need is *released*. A run with
  `--use-leftover` may go past its task budget with it.
- `-t` stays the hard ceiling.

`--usage-json -t 95 --reserve 50` prints the shares (`kept`, `released`,
`leftover`, `max_by_reset`) next to the usage.

### `--limits-file` - changing the limits of a running run

`--limits-file FILE` is a JSON file with any of `threshold`, `reserve`,
`task_budget`, `use_leftover` and `window_threshold`. It is read again before
every session, during one and during a wait for the window limit, so a wrapper (such as claude-backlog) can
change the limits of a run that is already going.

---

## Window cost is measured, not guessed

The budget maths needs one number: what a full 5-hour window costs in weekly
percent. Nightshift reads the weekly figure before and after every window that
ends on a limit — the difference is the real cost, and it is free, because the
figures are already in Claude's output stream.

The median of the last 20 samples lives in `~/.claude/nightshift-state.json`.
After your first real run the arithmetic is calibrated to your actual workload
instead of an assumption.

Until then a conservative estimate (8%) is used, and the log says so:

```
Window cost   : ~8.0% of weekly (estimated, no samples yet)
...
[budget] window 1 cost 6.4% of the weekly pool (estimate now 6.4% from 1 sample(s))
```

Samples that can't be real are discarded: a negative delta (the weekly window
reset mid-run) or an absurd one. Delete the state file to start over.

---

## Reading the startup banner

```
Starting claude-nightshift
  Command       : claude --model opus --output-format stream-json --verbose -p ...
  Weekly gate   : start a session only below 70.0%
  Window budget : auto, over a 20h horizon
  Window cost   : ~6.4% of weekly (measured)
  Max retries   : 10
  Compress after: 3 resumes
  Auto budget   : 17.3% of the weekly pool (78.0% left, 20h horizon of 90h to reset)
  Window budget : 2 x 5h window(s) at ~6.4%/window (measured)
  Run ceiling   : stop before 7-day usage reaches 39.3%
Gate open: 7-day usage 22.0%, run ceiling 39.3%, window 1/2
```

The first `Window budget` line is what you asked for; the second is what that
worked out to once real usage was read. `Run ceiling` is the number actually
enforced — always the *lower* of your threshold and the auto allowance.

### Why it stopped

| Message | Meaning |
|---|---|
| `window budget spent — 2 of 2 five-hour window(s) used` | `-w` count exhausted. |
| `7-day usage X% is at or above the run ceiling Y%` | The `auto` allowance for this run is gone. The week isn't — a new run gets a fresh share. |
| `7-day usage X% is at or above the threshold Y%` | The real wall. |
| `another window would reach ~X%, past the ceiling Y%` | `--no-overshoot` declined to start a window that wouldn't fit. |
| `5-hour window is X% spent … Waiting for it to reset` | Not a stop — a wait. The next window is worth more than the minutes left in this one. |
| `... at or above the threshold Y%; waiting for the weekly reset` | Not a stop either: `--next-threshold` lets the run go on in the next week, up to its own limit. |
| `the usage endpoint is rate limited (HTTP 429)` or `could not be reached (network). Asking again in ~N minutes` | Not a stop: the endpoint is busy or the network is down. The gate waits 5, 10, 15, 15 ... minutes (up to 15 if the endpoint's `Retry-After` asks for longer) and gives up after an hour. An expired access token gets 429 too: nightshift refreshes it first with one tiny `claude -p` call. |
| `... would reach the X% kept for you ... Looking again at <time>` | Not a stop: `--reserve` keeps part of the week for you, and that part shrinks as the week goes by. |
| `this task spent X% of the week, its budget is Y%; try again at <time>` | `--task-budget` is spent (exit `7`). |
| `5-hour window limit reached. Resuming at <time>` | Not a stop: `--window-threshold` leaves the rest of the window for you; the session goes on after the reset. |
| `weekly usage could not be determined` | Couldn't read usage; stopping rather than running blind. `--allow-unknown-usage` flips this. |

Exit code is `0` only when the task actually completed. The other codes say
why the run stopped, so a script can decide what to do next:

| Exit code | Meaning | What a wrapper should do |
|---|---|---|
| `0` | The task completed. | Mark it done. |
| `1` | Failed: Claude exited with an error, or `--max-retries` ran out. | Look at the log. |
| `2` | Usage error: bad arguments (argparse), unreadable or empty `--task-file`. | Fix the command. |
| `3` | Weekly limit: `--threshold` reached (also by `--hard-stop`). No budget left this week. | Stop; nothing else should start either. |
| `4` | Run budget spent: the `-w N` window count, the `-w auto` run ceiling or `--spend`, task not finished. | Run it again later; it resumes from the status file. |
| `5` | Weekly usage could not be read (a rate-limited or unreachable endpoint after an hour of waiting), so no session was started. | Stop; it is an environment problem (login, network), not the task. |
| `6` | The week ended: the weekly limit reset after `--week-of` (with `--next-threshold`: reset a second time). | Stop; start again when you want to spend the new week. |
| `7` | The task's weekly budget (`--task-budget`) is spent, and nothing of the `--reserve` is released for it. | Let the task rest until the `retry_at` the ledger gives (`--runs-json`), and run other tasks meanwhile. |
| `130` | Interrupted (Ctrl-C). | Stop. |

---

## Everything else

### Resuming and context

On each limit hit nightshift resumes automatically. The first `--compress-after`
resumes (default 3) continue the real conversation by session id, carrying full
history. After that it starts fresh sessions seeded with the original task plus
a progress summary Claude writes to `.nightshift-status.md` before each session
ends — which keeps context from growing without bound across a long night.

```bash
claude-nightshift --compress-after 2 "very large refactor"
```

Commit `.nightshift-status.md` or add it to `.gitignore`; it is the handoff
between sessions and is rewritten constantly.

### Continuing a session in the next run

A run that stops before the task is done (a window budget, a task budget, a
pause) can hand its conversation to the next run:

```bash
claude-nightshift -w 1 --session-file task.session -f task.md
claude-nightshift -w 1 --session-file task.session \
  --resume-session "$(cat task.session)" -f task.md
```

`--session-file PATH` writes the id of the run's Claude session to PATH (just
the id, one line) as soon as it appears in the stream, so it is there whatever
the exit code. `--resume-session ID` makes the first session continue that
session (`claude --resume ID -p continue`, plus the status-file instruction)
instead of starting with the task prompt; sub-agents that the earlier session
started can then still be continued with SendMessage. The task, if given, is
still the original task of a compressed resume, and `--compress-after` counts
from 0 in every run.

If the resume fails at once - claude exits with an error before any answer, as
it does for a session that no longer exists - the run logs `Could not resume
session ID ...; starting the task afresh instead` and starts the task with its
prompt. Without a task it exits 1. A usage limit or a network error on the
resume is handled as on any resume: wait or retry, then resume the same session.

### Model and effort

```bash
claude-nightshift -m opus -e medium "long refactor"
```

`-e/--effort` is `low|medium|high|xhigh|max`. Lower effort spends fewer thinking
tokens, so more work fits inside one 5-hour window — often a better trade than a
bigger budget.

### Bounded sessions

```bash
claude-nightshift --max-turns 50 "fix all lint errors"
```

Hitting the turn cap ends the session and nightshift resumes; it is not an
error. Turn-capped sessions do **not** count against `-w`, because they don't
consume a whole 5-hour window.

### Logging

```bash
claude-nightshift -l "task"              # nightshift_YYYYMMDD_HHMMSS.log
claude-nightshift --log-file run.log "task"
```

### Full control

```bash
claude-nightshift -w auto -- claude -p "task" --model opus --allowedTools Edit,Write
```

Everything after `--` is passed to `claude` verbatim; nightshift only adds
`--dangerously-skip-permissions` and the stream format.

### Other flags

| Flag | Default | Purpose |
|---|---|---|
| `-f, --task-file FILE` | - | Read the task prompt from a file, `-` for stdin. Not together with a task argument. |
| `--min-window-left` | 5 | Minimum % of the 5-hour window left before a session may start; `0` disables. |
| `--window-threshold` | 100 | Work in a 5-hour window only below this % of it (all usage, yours too); at the limit wait for the reset, also stopping and later resuming a running session. |
| `--run-id ID` | - | Name the run in the shared ledger. Needed for `--spend` and `--task-budget`. |
| `--spend PCT\|auto` | off | Stop once this run has spent PCT% of the week (its own share), also during a session. |
| `--spend-share N` | 1 | With `--spend auto`: how many runs share what is left. |
| `--spend-interval SEC` | 120 | How often the budgets and the window limit are checked during a session. |
| `--reserve PCT` | 0 | Keep PCT% of the week for you, the part you may still need. |
| `--task-key KEY` | the run id | Runs with the same key share one `--task-budget`. |
| `--task-budget PCT` | off | The task may spend PCT% of the week, over all its runs; then exit 7. |
| `--use-leftover` | off | With `--task-budget`: go on with the released part of the reserve. |
| `--limits-file FILE` | - | JSON with limits that are read again before and during sessions. |
| `-r, --max-retries` | 10 | Resume attempts across limits and turn caps. |
| `--resume` | off | Resume the last Claude session. |
| `--resume-session ID` | - | Start by continuing Claude session ID; if that fails at once, start the task afresh. |
| `--session-file FILE` | - | Write the id of the run's Claude session to FILE as soon as it is known. |
| `--status-file FILE` | `.nightshift-status.md` | Where the progress summary between sessions goes. |
| `--usage-json` | off | Print the current usage (and the shares, with `--reserve`) as JSON, then exit. |
| `--runs-json` | off | Print the runs in the ledger as JSON, then exit. |
| `--usage-max-age` | 120 | How long a usage reading from the stream stays fresh before re-querying. |
| `--allow-unknown-usage` | off | Run even when usage can't be read. |
| `--raw-output` | off | Plain text instead of stream-json; falls back to matching limit messages as English. |
| `--dry-run` | off | Print the command that would run, then exit. |
| `--week-of EPOCH\|now` | off | Stop when the weekly limit resets after this moment (exit 6). |
| `--next-threshold PCT` | off | With `--week-of`: go on into the next week up to PCT%; reaching `-t` first waits for the weekly reset. |
| `--hard-stop` | off | Kill a *running* session at the threshold. Destroys in-progress work — see below. |
| `-i, --interval` | 300 | Poll interval, `--hard-stop` only. |

### `--hard-stop`

By default the threshold is a **gate before a session starts**; a session
already running always finishes. `--hard-stop` restores the old behaviour of
polling and killing mid-session. It loses unsaved work and prevents the status
file from being written, so the compressed-resume handoff breaks. Off for a
reason.

---

## Where the numbers come from

In priority order, none of which cost tokens:

1. **`rate_limit_event` in Claude's own output stream** — free, already there,
   carries both windows and the exact reset time.
2. **`https://api.anthropic.com/api/oauth/usage`** — one ~0.5s request, using the
   OAuth token Claude Code keeps in `~/.claude/.credentials.json`. Same endpoint
   `/usage` uses.
3. **`cclimits --claude --json`** — fallback only, if both above fail.

A typical overnight run makes one request at startup and one after each 5-hour
wait. Everything else is read out of the stream.

---

## Recipes

```bash
# Overnight, unattended, don't blow the week
claude-nightshift -w auto --horizon 10h "task"

# Long weekend stretch, generous
claude-nightshift -w auto --horizon 20h -t 85 "task"

# Exactly two windows, no arithmetic
claude-nightshift -w 2 "task"

# Old behaviour, plus don't overshoot the wall
claude-nightshift -t 70 --no-overshoot "task"

# Everything you've got before the weekly reset
claude-nightshift -t 95 "task"

# Leave half of every 5-hour window for yourself
claude-nightshift --window-threshold 50 -w auto --horizon 10h "task"

# A task from a queue: 15% of the week, half of the week kept for you
claude-nightshift -t 95 --reserve 50 --run-id t-1 --task-key t --task-budget 15 "task"

# Cheap and bounded, for something exploratory
claude-nightshift -m haiku -e low --max-turns 30 -w 1 "task"
```
