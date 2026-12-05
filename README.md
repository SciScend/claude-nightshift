# claude-nightshift

> **Moved.** claude-nightshift now lives in the
> [claude-backlog](https://github.com/SciScend/claude-backlog) repository, in
> [`nightshift/`](https://github.com/SciScend/claude-backlog/tree/main/nightshift),
> and is developed and released from there. This repository is archived.
> Install the current version with:
>
> ```bash
> uv tool install "git+https://github.com/SciScend/claude-backlog#subdirectory=nightshift"
> ```

**Run a Claude Code task autonomously for hours — across every 5-hour limit — without blowing your weekly budget.**

[![CI](https://github.com/SciScend/claude-nightshift/actions/workflows/ci.yml/badge.svg)](https://github.com/SciScend/claude-nightshift/actions/workflows/ci.yml)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Claude Code on a Pro or Max plan has two limits: a **5-hour session window** that
resets all day, and a **7-day pool** that decides how many of those windows you
get. Start a long task in the evening and the 5-hour limit stops it an hour
later — the remaining windows overnight go unused.

`claude-nightshift` uses them. It runs your task, and each time the 5-hour limit
lands it waits for the reset and resumes — while a weekly budget you control
decides whether there should be another session at all.

```bash
claude-nightshift -w auto --horizon 20h "migrate the API layer to v2"
```

No tokens are spent on bookkeeping: usage figures are read out of Claude's own
output stream, or from the same OAuth endpoint `/usage` uses.

---

## Install

```bash
uv tool install git+https://github.com/SciScend/claude-nightshift   # recommended
pipx install git+https://github.com/SciScend/claude-nightshift
```

Requires Python 3.10+ and the [Claude Code](https://claude.com/claude-code) CLI on
your `PATH`, already authenticated on a Pro or Max plan.

From a checkout:

```bash
git clone https://github.com/SciScend/claude-nightshift
cd claude-nightshift
uv tool install .
```

---

## Quick start

```bash
# Run until done, stop when weekly usage reaches 70%
claude-nightshift "fix all the failing tests"

# Overnight, unattended, don't eat the whole week
claude-nightshift -w auto --horizon 10h "refactor the auth module"

# Exactly two 5-hour windows, no arithmetic
claude-nightshift -w 2 "big refactor"

# See what would run, change nothing
claude-nightshift --dry-run "some task"

# Long prompt from a file (or `-f -` for stdin)
claude-nightshift -w auto --horizon 10h -f task.md

# Current usage as JSON, for scripts (costs no tokens)
claude-nightshift --usage-json
```

Exit code is `0` only when the task actually completed. The other codes tell a
script (a queue, a cron job) why the run stopped:

| Exit code | Meaning | What a wrapper should do |
|---|---|---|
| `0` | The task completed. | Mark it done. |
| `1` | Failed: Claude exited with an error, or `--max-retries` ran out. | Look at the log. |
| `2` | Usage error: bad arguments (argparse), unreadable or empty `--task-file`. | Fix the command. |
| `3` | Weekly limit: `--threshold` reached (also by `--hard-stop`). No budget left this week. | Stop; nothing else should start either. |
| `4` | Run budget spent: the `-w N` window count or the `-w auto` run ceiling, task not finished. | Run it again later; it resumes from the status file. |
| `5` | Weekly usage could not be read (a rate-limited or unreachable endpoint after an hour of waiting), so no session was started (see `--allow-unknown-usage`). | Stop; it is an environment problem (login, network), not the task. |
| `6` | The week ended: the weekly limit reset after `--week-of` (with `--next-threshold`: reset a second time). | Stop; start again when you want to spend the new week. |
| `7` | The task's weekly budget (`--task-budget`) is spent, and nothing of the `--reserve` is released for it. | Let the task rest until the `retry_at` the ledger gives (`--runs-json`), and run other tasks meanwhile. |
| `130` | Interrupted (Ctrl-C). | Stop. |

> **Heads up:** every session runs with `--dangerously-skip-permissions`, because
> nobody is there to approve tool calls. Run it on work you are willing to leave
> unsupervised — a checkout you can `git reset`, ideally in a container.

---

## The three controls

| Flag | Answers | Default |
|---|---|---|
| `-t, --threshold` | *Am I out of weekly budget?* Never start a session at or above this weekly percentage. | `70` |
| `-w, --max-windows N` | *What is this one task worth?* Stop after N five-hour windows. | no cap |
| `-w auto --horizon 20h` | *What share of the week does an unattended 20h stretch deserve?* | — |

`auto` gives this run an even spread of what is left over the time that is left:

```
allowance = weekly_remaining × (horizon / time_to_reset)
N windows = allowance / measured_cost_of_one_window
```

With 78% left, 3d18h until the weekly reset and a 20h horizon, this run is
entitled to `78 × 20/90 = 17.3%` of the pool — about two windows. The other two
that a 20-hour stretch could have held are left for the rest of the week.

**What a window costs is measured, not guessed.** The weekly figure is read
before and after every window that ends on a limit; the difference is that
window's real cost, and the median of recent samples lives in
`~/.claude/nightshift-state.json`. After your first run the arithmetic is
calibrated to your actual workload.

### Several runs at once

All runs on one account share the same 5-hour window and the same weekly pool,
and the usage figures only say what the account as a whole has spent. To give
each of several parallel runs its own budget, name the runs and cap them:

```bash
claude-nightshift --run-id docs --spend 5 -f docs-task.md
claude-nightshift --run-id api  --spend auto --spend-share 2 -f api-task.md
```

`--spend PCT` stops the run once its own share of the weekly pool reaches PCT.
`--spend auto` gives it an even share of what is left below `--threshold`,
split `--spend-share` ways. Unlike the threshold, the spend budget is also
checked during a session (every `--spend-interval` seconds, default 120), and a
session that runs past it is stopped, with exit code `4`.

The runs keep a shared ledger in `~/.claude/nightshift-ledger.json`. Each time
the weekly figure rises, the rise is split between the runs by the tokens each
used since the last rise, priced per model (replaced by Claude's exact cost
when a session ends). It is an estimate: the figures come in whole percent,
and your own use of Claude during a session is charged to the runs that are in
one. `--usage-json` lists the runs with what each spent and its budget, and
`--runs-json` lists only the runs, without reading usage.

### Staying in one week

`--threshold` compares against the account's weekly usage, which drops to
about zero when the weekly limit resets. A run that is still going then would
carry on into the new week. `--week-of EPOCH|now` ties the run to the week
that was current at that moment: once the weekly limit has reset after it, no
session starts and the run exits `6`. A wait for a 5-hour reset that falls
after the weekly reset ends the run at once instead of sleeping. A session
that is running at the weekly reset is not cut short. A wrapper that starts
several runs passes all of them the same moment, so a run it starts after the
reset stops at once too.

`--next-threshold PCT` (with `--week-of`) lets the run go on into the next
week, with a limit of its own for that week:

```bash
# Up to all of this week, but at most 50% of the next one
claude-nightshift -t 100 --week-of now --next-threshold 50 -f task.md
```

Reaching `--threshold` before the weekly reset is then a wait, not a stop:
the run sleeps until the reset, as it does for a 5-hour one, and goes on in
the new week until weekly usage reaches PCT (exit `3`). A wait for a 5-hour
reset that falls in the next week is kept. With `--spend auto` the run's
budget grows by its share of what is left below PCT in the new week. At the
reset after that the run exits `6`. Not together with `--hard-stop`.

### Sharing the week with yourself: reserve and task budgets

For a queue of tasks that should work while you are away, but not eat the
whole week, three numbers do the job:

```bash
claude-nightshift -t 95 --reserve 50 --run-id api-1 --task-key api \
  --task-budget 15 --use-leftover -f api-task.md
```

- `--task-budget PCT` is what the task (all runs with the same `--task-key`)
  may spend of the week since the weekly reset. It is counted in the ledger,
  per week, and starts again at the reset. When it is spent the run exits
  `7`, also during a session, and records in the ledger when to try again.
- `--reserve PCT` keeps that much of the week for you, but only the part you
  may still need: `kept = min(PCT x time left / week, PCT - what you spent)`.
  It shrinks as the week goes by. What you spent is the week's usage less
  what the runs in the ledger spent. No session starts while the week's usage
  would reach `--threshold - kept`; the run waits and looks again within an
  hour.
- What you did not use and no longer need is *released*:
  `released = PCT - what you spent - kept`. A run with `--use-leftover` may go
  past its task budget with it, while the tasks that went past their budgets
  have not used it up.
- `-t` stays the hard ceiling.

One full 5-hour window costs about 7-8% of the week on a busy account,
whatever the model: heavier work only reaches the 5-hour limit sooner. So
the account can spend about 1.5% of the week per hour at most, and what is
released only at the very end could not be spent any more. That is why the
reserve is released gradually, from the start of the week. `--usage-json -t
95 --reserve 50` prints the shares (`kept`, `released`, `leftover`,
`max_by_reset`) next to the usage.

`--window-threshold PCT` does the same for the 5-hour window: the run works
in a window only while the window's usage is below PCT, yours included, so
the rest of it is left for you. At the limit it waits for the window's
reset, also stopping a running session (checked every `--spend-interval`
seconds) and resuming it after the reset. This is not an exit, and such a
window counts towards `-w`. With 50, a window costs about half of the week
that a full one does.

`--limits-file FILE` (JSON with any of `threshold`, `reserve`, `task_budget`,
`use_leftover`, `window_threshold`) is read again before every session,
during one and during a wait for the window limit (a new `window_threshold`
ends that wait at once), so a wrapper can change the limits of a run that is already
going.

---

## Long runs without unbounded context

On each limit hit nightshift resumes. The first `--compress-after` resumes
(default 3) continue the real conversation by session id, carrying full history.
After that it starts fresh sessions seeded with the original task plus a progress
summary Claude writes to `.nightshift-status.md` before each session ends — so an
all-night run does not drag a growing transcript behind it.

Add `.nightshift-status.md` to your `.gitignore`, or commit it; it is the handoff
between sessions and is rewritten constantly. `--status-file PATH` puts it
somewhere else, for example outside the repository, or one file per task when
several tasks share a folder.

A later run can go on with the same conversation. `--session-file PATH` writes
the id of the run's Claude session to PATH (just the id, one line) as soon as
it is known, so it is there whatever the exit code. `--resume-session ID` makes
the first session of the next run continue that session (`claude --resume ID
-p continue`) instead of starting the task afresh, so sub-agents the earlier
session started can still be continued with SendMessage. If the resume fails
at once (the session no longer exists: claude exits with an error before any
answer), the run says so in the log and starts the task afresh. The task, if
given, is still used for compressed resumes, and `--compress-after` counts from
0 again in every run.

```bash
claude-nightshift -w 1 --session-file task.session -f task.md
claude-nightshift -w 1 --session-file task.session \
  --resume-session "$(cat task.session)" -f task.md
```

---

## Where the numbers come from

In priority order, none of which cost tokens:

1. **`rate_limit_event` in Claude's own `stream-json` output** — free, already
   there, carries both windows and the exact reset time.
2. **`https://api.anthropic.com/api/oauth/usage`** — one ~0.5s request using the
   OAuth token Claude Code keeps in `~/.claude/.credentials.json`. The same
   endpoint `/usage` uses. The token is read locally and sent only to Anthropic.
3. **`cclimits --claude --json`** — fallback, only if both above fail.

A typical overnight run makes one request at startup and one after each 5-hour
wait. Everything else is read out of the stream.

> **Note:** neither the `rate_limit_event` stream fields nor the
> `/api/oauth/usage` endpoint are documented by Anthropic, and either may change
> without notice. If every source fails, nightshift refuses to start a session
> rather than guess (pass `--allow-unknown-usage` to run anyway). A usage
> endpoint that answers HTTP 429, or cannot be reached, is waited out for up to an hour first. The 5-hour
> wait falls back to the reset time in Claude's limit message.
>
> The endpoint uses the OAuth token Claude Code keeps in `~/.claude/.credentials.json`,
> and only Claude Code refreshes it. After hours with no session running (a long wait for a
> reset) the token has expired, and the endpoint answers 401 or 429. nightshift then makes one
> tiny `claude -p` call with the smallest model (at most one every 10 minutes), which refreshes
> the token, and asks again.

---

## Documentation

- **[Usage guide](docs/nightshift-guide.md)** — every flag, the budget maths,
  worked examples, and how to read the startup banner.
- **[Contributing](CONTRIBUTING.md)** — dev setup, tests, and the release flow.

---

## Contributing

Issues and pull requests are welcome. `uv sync --extra dev && uv run pytest`
gets you a working checkout; see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE) © Iva Popova
