"""The retry loop: gate, run a session, interpret it, wait, resume."""

from __future__ import annotations

import enum
import math
import time

from claude_nightshift import control
from claude_nightshift.budget import DEFAULT_MIN_WINDOW_LEFT, FIVE_HOURS, MIN_WINDOW_SECONDS
from claude_nightshift.logsetup import get_logger
from claude_nightshift.session import classify, run_session
from claude_nightshift.status import (
    extract_task_from_command,
    inject_prompt,
    read_status_file,
    status_instruction,
)
from claude_nightshift.timeutil import fmt_epoch
from claude_nightshift.usage import fetch_usage, rate_limited_retry_after, usage_unreachable

__all__ = [
    "Outcome",
    "weekly_gate",
    "rate_limit_wait",
    "window_ready",
    "resolve_wait_target",
    "build_resume_command",
    "build_session_resume_command",
    "watchdog_thread",
    "spend_watch_thread",
    "run",
]

logger = get_logger(__name__)

SKIP_PERMISSIONS_FLAG = "--dangerously-skip-permissions"

# How long to wait when the reset time cannot be determined at all.
FALLBACK_WAIT_SECONDS = 600
# Slack added after a known reset time, so we never wake a moment too early.
RESET_GRACE_SECONDS = 30
# While it waits because of the 5-hour window limit: how often the limits file
# is read again, so that a new limit takes effect without waiting the reset out.
LIMITS_CHECK_SECONDS = 30
# Consecutive pre-session waits before giving up on the 5-hour gate and running
# anyway. Bounds the loop if a usage source is stuck reporting a spent window.
MAX_WINDOW_DEFERRALS = 3
# How long the gate keeps waiting for a usage endpoint that answers HTTP 429
# before it gives up (exit 5), and the steps it waits in between: 5, 10, 15,
# 15 ... minutes, or longer when the endpoint's Retry-After says so.
RATE_LIMIT_PATIENCE = 3600
RATE_LIMIT_STEP = 300
RATE_LIMIT_MAX_STEP = 900


class Outcome(enum.IntEnum):
    """How a run ended. The value is the process exit code.

    1 and 2 keep their usual meanings (generic failure, and the usage error
    argparse already exits with); 130 is the shell convention for SIGINT.
    """

    COMPLETED = 0  # the task finished
    FAILED = 1  # Claude failed or retries ran out
    WEEKLY_LIMIT = 3  # --threshold reached: no budget left this week
    RUN_BUDGET = 4  # this run's window budget is spent, task unfinished
    USAGE_UNKNOWN = 5  # weekly usage could not be read, so no session was started
    WEEK_ENDED = 6  # --week-of: the weekly limit reset, the new week is not this run's
    TASK_BUDGET = 7  # --task-budget spent this week; the ledger says when to retry
    INTERRUPTED = 130  # stopped by the user


def _stopped_outcome():
    """Map a stop request (watchdog or SIGINT) to an Outcome."""
    if control.stop_kind() == "weekly_limit":
        return Outcome.WEEKLY_LIMIT
    if control.stop_kind() == "run_budget":
        return Outcome.RUN_BUDGET
    if control.stop_kind() == "task_budget":
        return Outcome.TASK_BUDGET
    return Outcome.INTERRUPTED


def _window_limit_wait(budget, seconds):
    """Sleep out a wait that the 5-hour window limit set. ``"stop"`` if a
    stop was requested, ``"limits"`` if ``--limits-file`` changed the window
    limit meanwhile (the caller looks again at once), None when the time is up."""
    chunks = 1
    if budget.limits_file:
        chunks = max(1, math.ceil(seconds / LIMITS_CHECK_SECONDS))
    limit = budget.window_threshold
    for _ in range(chunks):
        if control.interruptible_sleep(seconds / chunks):
            return "stop"
        budget.reload_limits()
        if budget.window_threshold != limit:
            logger.info(f"The window limit is now {budget.window_threshold:g}%; "
                        f"looking again instead of waiting for the reset")
            return "limits"
    return None


def watchdog_thread(threshold, interval) -> None:
    """Poll usage and kill a *running* session at the threshold (``--hard-stop``).

    Off by default: it destroys in-progress work and prevents the status file
    from being written.
    """
    logger.info(
        f"[watchdog] Hard stop armed — threshold={threshold}%, interval={interval}s"
    )

    while True:
        if control.interruptible_sleep(interval):
            break

        usage = fetch_usage(attempts=1)
        if usage is None or usage.weekly_pct is None:
            continue

        logger.info(f"[watchdog] 7-day usage: {usage.weekly_pct:.1f}%")

        if usage.weekly_pct >= threshold:
            reason = (
                f"7-day usage {usage.weekly_pct:.1f}% reached threshold {threshold}%"
            )
            logger.warning(f"[watchdog] 🛑 {reason} — stopping Claude")
            control.set_stop(reason, kind="weekly_limit")
            control.terminate_process(control.get_current_process())
            break

    logger.info("[watchdog] Exited")


def _window_watch(budget, reading) -> bool:
    """Stop a running session at ``--window-threshold``; the runner then
    waits for the 5-hour reset and resumes. True if it stopped it."""
    if not reading:
        return False
    reason = budget.window_refusal(reading.get("five_hour_pct"),
                                   reading.get("five_hour_resets"))
    if not reason:
        return False
    logger.warning(f"[window] {reason} - stopping Claude until the window resets")
    control.set_stop(reason, kind="window_limit")
    control.terminate_process(control.get_current_process())
    return True


def spend_watch_thread(budget, interval) -> None:
    """Stop a *running* session once this run's ``--spend`` budget is used,
    or the 5-hour window reaches ``--window-threshold``.

    Unlike the threshold, a run's spend budget is enforced during a session:
    with several runs sharing the pool, one that ran on past its budget would
    spend what the others were given. The usage endpoint is asked only when no
    run has recorded a reading in the last ``interval`` seconds.
    """
    ledger = budget.ledger
    while not control.interruptible_sleep(interval):
        budget.reload_limits()
        if control.get_current_process() is None or (
                budget.spend_cap is None and budget.task_budget is None
                and not budget.window_limited):
            continue
        if ledger is None:
            # --window-threshold without --run-id: no ledger to share readings.
            usage = fetch_usage(attempts=1)
            if usage is not None:
                _window_watch(budget, {"five_hour_pct": usage.five_hour_pct,
                                       "five_hour_resets": usage.five_hour_resets})
            continue
        age = ledger.last_reading_age()
        if age is None or age >= interval:
            ledger.observe(fetch_usage(attempts=1))
        else:
            # Pick up what the other runs' readings attributed to this one.
            ledger.refresh()
        if budget.window_limited and _window_watch(budget, ledger.last_reading()):
            continue
        if budget.spend_cap is not None and ledger.spent >= budget.spend_cap:
            reason = (
                f"this run spent {ledger.spent:.1f}% of the weekly pool, its "
                f"budget is {budget.spend_cap:.1f}%"
            )
            logger.warning(f"[spend] {reason} - stopping Claude")
            control.set_stop(reason, kind="run_budget")
            control.terminate_process(control.get_current_process())
            break
        reason = budget.session_refusal()
        if reason:
            logger.warning(f"[budget] {reason} - stopping Claude")
            control.set_stop(reason, kind="task_budget")
            control.terminate_process(control.get_current_process())
            break


def _week_ends_before(budget, usage, target) -> bool:
    """Would waiting until ``target`` outlast this run's week (``--week-of``)?
    Then there is nothing to wait for: the run would only stop when it wakes."""
    ends = budget.week_ends(usage)
    if not (ends and target and target >= ends):
        return False
    logger.warning(
        f"The weekly limit resets at {fmt_epoch(ends)}, before the wait ends "
        f"at {fmt_epoch(target)}; this run's week is over (--week-of)"
    )
    return True


def weekly_gate(budget, cached, max_age, allow_unknown):
    """Check whether another session may start.

    Uses ``cached`` (from the last rate_limit_event) when it is younger than
    ``max_age`` seconds, otherwise queries the usage endpoint.
    Returns ``(allowed, reason, usage_or_None)``.
    """
    fresh_enough = cached and cached.weekly_pct is not None and cached.age <= max_age
    usage = cached if fresh_enough else fetch_usage()

    if usage is None or usage.weekly_pct is None:
        if allow_unknown:
            return True, "weekly usage unknown — proceeding (--allow-unknown-usage)", None
        return (
            False,
            "weekly usage could not be determined "
            "(use --allow-unknown-usage to proceed anyway)",
            None,
        )

    if budget.ledger:
        budget.ledger.observe(usage)
    budget.plan(usage)
    allowed, reason = budget.check(usage)
    return allowed, reason, usage


def rate_limit_wait(waited, waits, retry_after):
    """Seconds to wait before the gate asks a rate-limited usage endpoint
    again, or None once ``RATE_LIMIT_PATIENCE`` is used up.

    ``waited`` is how long the gate has already waited for it, in ``waits``
    waits; ``retry_after`` is what the endpoint asked for (0 if nothing).
    A 429 is the endpoint being busy, not a sign that the budget is spent, so
    it should not end a run that has hours of work ahead of it.
    A ``Retry-After`` longer than ``RATE_LIMIT_MAX_STEP`` is cut to it: the
    endpoint has asked for most of an hour and answered well before that,
    and one request every 15 minutes is no load on it.
    """
    left = RATE_LIMIT_PATIENCE - waited
    if left <= 0:
        return None
    step = min(RATE_LIMIT_MAX_STEP, RATE_LIMIT_STEP * (waits + 1))
    return min(left, max(step, min(retry_after or 0, RATE_LIMIT_MAX_STEP)))


def window_ready(usage, min_left, limit=100.0):
    """Is there enough of the 5-hour window left to be worth starting a session?

    The weekly gate answers "is there budget this week?"; it says nothing about
    the window the next session would actually run in. Starting nine minutes
    before a reset buys a session that dies on the limit having done nothing.
    With ``--window-threshold`` (``limit``) the window ends there for this run.

    Returns ``(ready, reason, reset_at)``. Anything this cannot establish reads
    as ready - the gate only ever fires on a figure it really has, so an
    unreadable 5-hour window behaves as it did before.
    """
    limit = 100.0 if limit is None else float(limit)
    if (min_left <= 0 and limit >= 100) or usage is None or usage.five_hour_pct is None:
        return True, "", None

    left = limit - usage.five_hour_pct
    if left > 0 and left >= min_left:
        return True, "", None

    reset_at = usage.five_hour_resets
    now = time.time()
    # No credible reset time to wait for: let the session run and let the limit
    # handling deal with it, exactly as before this gate existed.
    if not reset_at or reset_at <= now or reset_at - now > FIVE_HOURS + 600:
        return True, "", None

    if limit < 100:
        return False, (
            f"5-hour window is {usage.five_hour_pct:.0f}% spent, the window "
            f"limit is {limit:g}% ({max(0.0, left):.0f}% left, need "
            f"{max(min_left, 0):.0f}%)"
        ), reset_at
    return False, (
        f"5-hour window is {usage.five_hour_pct:.0f}% spent "
        f"({left:.0f}% left, need {min_left:.0f}%)"
    ), reset_at


def resolve_wait_target(session):
    """Work out when the 5-hour window resets. Unix epoch seconds, or None.

    Prefers the exact reset time Claude streamed to us, then the usage endpoint,
    then falls back to parsing the message text.
    """
    if session.usage and session.usage.five_hour_resets:
        return session.usage.five_hour_resets

    usage = fetch_usage(attempts=2)
    if usage and usage.five_hour_resets:
        return usage.five_hour_resets

    from claude_nightshift.limits import parse_renewal_time

    parsed = parse_renewal_time(session.output_text)
    return parsed.timestamp() if parsed else None


def build_session_resume_command(session_id, base_flags):
    """The command that continues the Claude session ``session_id``."""
    return ["claude", SKIP_PERMISSIONS_FLAG, *base_flags,
            "--resume", session_id, "-p", "continue" + status_instruction()]


def build_resume_command(retries, compress_after, session_id, original_task, base_flags):
    """Build the command for resume attempt number ``retries``."""
    if retries < compress_after and session_id:
        # Full context resume — continue the real conversation by id.
        cmd = build_session_resume_command(session_id, base_flags)
        return cmd, f"full context (--resume {session_id[:8]})"

    cmd = ["claude", SKIP_PERMISSIONS_FLAG] + list(base_flags)

    if retries < compress_after:
        # No session id captured; fall back to "most recent in this directory".
        cmd.extend(["-c", "-p", "continue" + status_instruction()])
        return cmd, "full context (-c)"

    # Compressed context resume — fresh start seeded with the status summary.
    status = read_status_file()
    parts = []
    if original_task:
        parts.append(f"Original task: {original_task}")
    if status:
        parts.append(f"Progress from previous session:\n\n{status}")
    parts.append("Continue where you left off." + status_instruction())
    cmd.extend(["-p", "\n\n".join(parts)])
    return cmd, "compressed context (fresh)"


def run(
    command,
    budget,
    max_retries=10,
    compress_after=3,
    base_flags=(),
    structured=True,
    usage_max_age=120,
    allow_unknown=False,
    min_window_left=DEFAULT_MIN_WINDOW_LEFT,
    resume_session=None,
):
    """Run `command` to completion, waiting out limits. Returns an :class:`Outcome`.

    With ``resume_session`` the first session continues that Claude session
    instead of running ``command``; ``command`` (which may then be None) is
    the fresh start used if the resume fails at once.
    """
    original_task = extract_task_from_command(command) if command else None

    # Inject the status-file instruction so Claude writes progress before the
    # session ends; that summary is what a compressed resume is seeded with.
    if original_task:
        command = inject_prompt(command, status_instruction())

    first_run = True
    resuming = bool(resume_session)  # the next session resumes resume_session
    retries = 0
    deferrals = 0
    session_id = resume_session
    cached_usage = None
    window_start_usage = None
    rate_limit_waited = 0.0  # time spent waiting out a rate-limited endpoint
    rate_limit_waits = 0

    while retries < max_retries:
        if control.should_stop():
            logger.info(f"Stopped before retry: {control.stop_reason()}")
            return _stopped_outcome()

        # --- the gate: may we start another session? ---
        allowed, reason, usage = weekly_gate(
            budget, cached_usage, usage_max_age, allow_unknown
        )
        if usage:
            cached_usage = usage
            window_start_usage = usage
            rate_limit_waited, rate_limit_waits = 0.0, 0
        if not allowed and usage is None:
            # A rate-limited endpoint is busy, and an unreachable one is a
            # passing network problem; neither is broken: wait and ask again.
            retry_after = rate_limited_retry_after()
            why = "is rate limited (HTTP 429)"
            if retry_after is None and usage_unreachable():
                retry_after = 0
                why = "could not be reached (network)"
            wait = (None if retry_after is None else
                    rate_limit_wait(rate_limit_waited, rate_limit_waits, retry_after))
            if wait is not None:
                rate_limit_waited += wait
                rate_limit_waits += 1
                logger.warning(
                    f"Weekly usage could not be read: the usage endpoint {why}. "
                    f"Asking again in ~{wait / 60:.0f} minutes "
                    f"(wait {rate_limit_waits}, gives up after "
                    f"{RATE_LIMIT_PATIENCE / 60:.0f} minutes)."
                )
                if control.interruptible_sleep(wait):
                    logger.info(f"Stopped during wait: {control.stop_reason()}")
                    return _stopped_outcome()
                cached_usage = None
                continue
            if retry_after is not None:
                logger.warning(
                    f"The usage endpoint stayed unavailable for "
                    f"{RATE_LIMIT_PATIENCE / 60:.0f} minutes"
                )
        if not allowed and budget.stop_kind == "wait_reserve":
            # The part of the week kept for the user shrinks as time goes by.
            wait_seconds = budget.wait_seconds or FALLBACK_WAIT_SECONDS
            logger.warning(
                f"Not starting another session yet: {reason}. Looking again at "
                f"{fmt_epoch(time.time() + wait_seconds)}."
            )
            if control.interruptible_sleep(wait_seconds):
                logger.info(f"Stopped during wait: {control.stop_reason()}")
                return _stopped_outcome()
            cached_usage = None
            continue
        if not allowed and budget.stop_kind == "wait_week":
            # --next-threshold: this week's share is spent, the next week's is
            # still to come. Wait for the weekly reset like for a 5-hour one.
            wait_seconds = budget.wait_until - time.time() + RESET_GRACE_SECONDS
            if wait_seconds <= RESET_GRACE_SECONDS:
                # The reset time has passed but the reading does not show the
                # new week yet; look again a little later.
                wait_seconds = FALLBACK_WAIT_SECONDS
            logger.warning(
                f"Not starting another session yet: {reason} "
                f"(~{wait_seconds / 3600:.1f} hours)."
            )
            if control.interruptible_sleep(wait_seconds):
                logger.info(f"Stopped during wait: {control.stop_reason()}")
                return _stopped_outcome()
            cached_usage = None  # stale after the wait; force a fresh reading
            continue
        if not allowed:
            logger.warning(f"🛑 Not starting another session: {reason}")
            if budget.stop_kind == "run_budget":
                return Outcome.RUN_BUDGET
            if budget.stop_kind == "weekly_limit":
                return Outcome.WEEKLY_LIMIT
            if budget.stop_kind == "week_ended":
                return Outcome.WEEK_ENDED
            if budget.stop_kind == "task_budget":
                return Outcome.TASK_BUDGET
            if usage is None:
                return Outcome.USAGE_UNKNOWN
            return Outcome.FAILED
        logger.info(f"Gate open: {reason}")

        # --- the 5-hour gate: is there a window to run in? ---
        ready, why, reset_at = window_ready(usage, min_window_left,
                                            budget.window_threshold)
        if not ready and deferrals >= MAX_WINDOW_DEFERRALS:
            logger.warning(
                f"{why}, but {deferrals} wait(s) did not clear it - starting anyway"
            )
        elif not ready and _week_ends_before(budget, usage, reset_at):
            return Outcome.WEEK_ENDED
        elif not ready:
            deferrals += 1
            wait_seconds = max(0.0, reset_at - time.time()) + RESET_GRACE_SECONDS
            logger.warning(
                f"{why}. Waiting for it to reset at {fmt_epoch(reset_at)} "
                f"(~{wait_seconds / 60:.1f} minutes) rather than spending a "
                f"window on it."
            )
            woke = _window_limit_wait(budget, wait_seconds)
            if woke == "stop":
                logger.info(f"Stopped during wait: {control.stop_reason()}")
                return _stopped_outcome()
            if woke == "limits":
                deferrals -= 1  # not waited out: does not count
            cached_usage = None  # stale after the wait; force a fresh reading
            continue
        else:
            deferrals = 0

        if resuming:
            cmd = build_session_resume_command(resume_session, base_flags)
            logger.info(f"Continuing the given session {resume_session}")
            first_run = False
        elif first_run:
            cmd = list(command)
            if SKIP_PERMISSIONS_FLAG not in cmd:
                cmd.insert(1, SKIP_PERMISSIONS_FLAG)
            first_run = False
        else:
            cmd, strategy = build_resume_command(
                retries, compress_after, session_id, original_task, base_flags
            )
            logger.info(f"Resume {retries} using {strategy}")

        logger.info(f"Running: {' '.join(cmd)}")

        ledger = budget.ledger
        if ledger:
            ledger.session(True)
        try:
            session = run_session(cmd, structured=structured, ledger=ledger)
        finally:
            if ledger:
                ledger.session(False)
        if resuming:
            resuming = False
            if (not session.assistant_seen and not control.should_stop()
                    and classify(session) == "failed"):
                # Claude gave up before answering: most likely the session no
                # longer exists. Start the task afresh instead.
                session_id = None
                first_run = True
                if not command:
                    logger.error(f"Could not resume session {resume_session} "
                                 f"(exit code {session.returncode}), and there "
                                 f"is no task to start afresh with.")
                    return Outcome.FAILED
                logger.warning(f"Could not resume session {resume_session} "
                               f"(exit code {session.returncode}); starting the "
                               f"task afresh instead.")
                continue
        if session.session_id:
            session_id = session.session_id
        if session.usage:
            cached_usage = session.usage
            logger.info(f"[usage] {session.usage.describe()}")

        if control.should_stop() and control.stop_kind() == "window_limit":
            # --window-threshold: the rest of this window is left for the
            # user. Wait for the reset and go on with the same session.
            why = control.stop_reason()
            control.clear_stop()
            if session.duration is None or session.duration >= MIN_WINDOW_SECONDS:
                budget.windows_used += 1
            if budget.max_windows is not None and budget.windows_used >= budget.max_windows:
                # No need to wait for a window this run may not use.
                logger.warning(f"{why}; window "
                               f"budget spent - {budget.windows_used} of "
                               f"{budget.max_windows} five-hour window(s) used")
                return Outcome.RUN_BUDGET
            target = resolve_wait_target(session)
            if _week_ends_before(budget, session.usage, target):
                return Outcome.WEEK_ENDED
            if target and target > time.time():
                wait_seconds = target - time.time() + RESET_GRACE_SECONDS
            else:
                target = time.time() + FALLBACK_WAIT_SECONDS
                wait_seconds = FALLBACK_WAIT_SECONDS
            logger.warning(
                f"5-hour window limit reached. Resuming at {fmt_epoch(target)} "
                f"(~{wait_seconds / 60:.1f} minutes)."
            )
            if _window_limit_wait(budget, wait_seconds) == "stop":
                logger.info(f"Stopped during wait: {control.stop_reason()}")
                return _stopped_outcome()
            cached_usage = None
            retries += 1
            continue

        if control.should_stop():
            logger.info(f"\n🛑 Stopped by watchdog: {control.stop_reason()}")
            return _stopped_outcome()

        outcome = classify(session)

        if outcome == "success":
            logger.info("✅ Task completed successfully.")
            return Outcome.COMPLETED

        if outcome == "limit":
            budget.note_window(window_start_usage, session.usage, session.duration)
            target = resolve_wait_target(session)
            # The stream's reading may lack the weekly reset time; the gate's has it.
            if (_week_ends_before(budget, session.usage, target)
                    or _week_ends_before(budget, window_start_usage, target)):
                return Outcome.WEEK_ENDED
            if target:
                wait_seconds = max(0, target - time.time()) + RESET_GRACE_SECONDS
                logger.warning(
                    f"5-hour limit reached. Resuming at {fmt_epoch(target)} "
                    f"(~{wait_seconds / 60:.1f} minutes)."
                )
            else:
                wait_seconds = FALLBACK_WAIT_SECONDS
                logger.error(
                    "Could not determine reset time. Waiting 10 minutes as fallback."
                )

            if control.interruptible_sleep(wait_seconds):
                logger.info(f"Stopped during wait: {control.stop_reason()}")
                return _stopped_outcome()

            # Usage is stale after a multi-hour sleep; force a fresh check.
            cached_usage = None
            retries += 1
            continue

        if outcome == "max_turns":
            logger.warning(
                f"Turn limit reached — resuming to continue "
                f"(attempt {retries + 1}/{max_retries})."
            )
            retries += 1
            continue

        if outcome == "transient":
            retries += 1
            backoff = min(300, 60 * retries)
            logger.warning(
                f"Transient error (exit code {session.returncode}). "
                f"Retrying in {backoff}s (attempt {retries}/{max_retries})..."
            )
            if control.interruptible_sleep(backoff):
                logger.info(f"Stopped during backoff: {control.stop_reason()}")
                return _stopped_outcome()
            continue

        logger.error(f"Claude exited with code {session.returncode}.")
        return Outcome.FAILED

    logger.error("Max retries reached.")
    return Outcome.FAILED
