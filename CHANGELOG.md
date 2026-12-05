# Changelog

## Unreleased

- `--resume-session ID` starts a run by continuing the Claude session ID
  (`claude --resume ID -p continue`) instead of starting the task afresh, so
  a later run goes on with the same conversation and its sub-agents. If the
  resume fails at once (the session no longer exists), the run logs it and
  starts the task afresh. `--session-file FILE` writes the id of the run's
  session to FILE as soon as it is known, whatever the exit code.
- The startup banner writes `x` instead of a multiplication sign.

- A new `window_threshold` in `--limits-file` ends a wait for the window
  limit at once: the file is read every 30 seconds during that wait, and the
  run looks again instead of sleeping until the 5-hour reset.

- An expired OAuth access token no longer blocks the usage gate for hours.
  Only Claude Code refreshes the token, so after a long wait with no session
  it expires and the usage endpoint answers 401 or 429. nightshift now
  refreshes it with one tiny `claude -p` call (smallest model, no tools, at
  most once every 10 minutes) before asking, and after a 401.
- A `Retry-After` from a rate-limited usage endpoint is honoured only up to
  15 minutes, so a run does not sleep most of an hour on an endpoint that is
  already answering again.
- Distinct exit codes, so a wrapper can tell why a run stopped: `0` completed,
  `1` failed, `2` usage error, `3` weekly limit (`--threshold`) reached, `4` run
  budget (`-w N` / `-w auto`) spent with the task unfinished, `130`
  interrupted. Previously every stop other than completion or Ctrl-C exited `1`.
- `-f/--task-file FILE` reads the task prompt from a file, or from stdin with
  `-f -`.
- Exit code `5` when weekly usage cannot be read and no session is started.
  It was part of `1` before; a wrapper can now tell an environment problem
  from a failed task.
- `--status-file FILE` sets where the progress summary between sessions is
  written (default `.nightshift-status.md` in the working directory).
- `--usage-json` prints the current 5-hour and 7-day usage and reset times as
  JSON and exits (`5` if usage cannot be read).
- Several runs at once: `--run-id ID` records the run in a shared ledger
  (`~/.claude/nightshift-ledger.json`) that splits the rise in weekly usage
  between the runs by the tokens each used. `--spend PCT|auto` caps a run's own
  share of the weekly pool, also during a session (exit `4`), and
  `--spend-share N` splits `auto` between N runs. `--usage-json` lists the runs,
  and `--runs-json` prints only them, without reading usage.
- `--week-of EPOCH|now` keeps a run in one week: once the weekly limit has
  reset after that moment, no session starts and the run exits `6` (week
  ended), instead of spending the next week's pool.
- `--next-threshold PCT` (with `--week-of`) lets a run go on into the next
  week up to PCT% of it: reaching `--threshold` before the weekly reset waits
  for the reset instead of exiting `3`, and the run exits `6` at the reset
  after that.
- A usage endpoint that answers HTTP 429 no longer ends a run: the gate waits
  5, 10, 15, 15 ... minutes (or what `Retry-After` asks) and asks again, for
  up to an hour, before it exits `5`. A 429 at a 5-hour reset used to stop an
  overnight run after three minutes.
- Shares of the week. `--task-budget PCT` with `--task-key KEY`: what a task
  may spend of the week over all its runs, counted per week in the ledger;
  exit `7` when it is spent (also during a session), with a `retry_at` in
  the ledger. `--reserve PCT` keeps part of the week for the user, released
  gradually as the week goes by; the run waits while the kept part is in
  the way. `--use-leftover` lets a task go past its budget with what was
  released. `--limits-file FILE` changes the limits of a running run.
  `--usage-json` prints the shares with `--reserve`; `--runs-json` gives
  each run's key, week's spend, budget and retry time.
- The same wait now covers a usage endpoint that cannot be reached (no DNS,
  no route, a timeout, HTTP 5xx). A short network outage at the gate used to
  stop the run with exit `5`.
- A session that hits the usage limit is a limit, even when it then ends with
  a "success" result (background agents reporting back after the limit).
  nightshift now remembers a rejected `rate_limit_event` or Claude Code's own
  limit notice ("You've hit your 5-hour limit") for the whole session; before,
  only the last result counted and the run ended as completed with the task
  unfinished.
- `--window-threshold PCT`: work in a 5-hour window only while its usage is
  below PCT, so the rest of the window is left for the user. It counts all
  usage, the user's too. At the limit nightshift waits for the window's
  reset before a session, or stops the running session, waits and resumes
  it; it is not an exit. Such a window counts towards `-w`. It can change
  through `--limits-file` (`window_threshold`).

## 1.0.0 - unreleased

First public release.

- Runs a Claude Code task across 5-hour limits: waits for the reset and resumes.
- Weekly budget: `--threshold`, `--max-windows N` and `--max-windows auto --horizon`.
- Measures what one 5-hour window costs in weekly percent and keeps the median
  of recent runs in `~/.claude/nightshift-state.json`.
- Reads usage from Claude's `stream-json` output, the OAuth usage endpoint, or
  `cclimits`, without spending tokens.
- 5-hour gate (`--min-window-left`, default 5%): waits for the reset instead of
  starting a session in an almost spent window, and a session that hits the
  limit within 15 minutes is not counted as a window or a cost sample.
- Long runs switch to fresh sessions seeded with a progress summary after
  `--compress-after` resumes.
