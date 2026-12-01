"""Shares of the week: the user's reserve and the tasks' weekly budgets.

The weekly pool is one for the whole account. ``--reserve R`` keeps R% of
the week for the user, but only the part the user may still need: with
``frac`` the share of the week that is left until the reset,

    kept     = min(R * frac, R - spent by the user)
    released = R - spent by the user - kept

so the kept part shrinks as the week goes by, and the part of the user's
share that was not used and is no longer needed is released for tasks
that may use it (``--use-leftover``). What the user spent is the week's
usage minus what the runs in the ledger spent this week.

A task (``--task-key``) may spend ``--task-budget`` percent of the week
over all its runs. With ``--use-leftover`` it may go past it while the
released share is not used up by the tasks that went past their budgets.

The account can spend only about one 5-hour window's cost per 5 hours, so
``max_by_reset`` says how much it can still spend before the reset.

Everything here is plain arithmetic on figures in weekly percent; reading
usage and the ledger is done by the callers.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["FIVE_HOURS", "WEEK", "Shares", "compute", "leftover_wait", "reserve_wait"]

WEEK = 7 * 24 * 3600
FIVE_HOURS = 5 * 3600

# Bounds on how long a run waits before it looks at the shares again: the
# user's own use changes them, so never more than an hour at a time.
MIN_WAIT = 600
MAX_WAIT = 3600


@dataclass
class Shares:
    week_pct: float  # the week's usage
    tasks: float  # what the runs in the ledger spent this week
    mine: float  # what the user spent this week
    kept: float  # the part of the reserve still kept for the user
    released: float  # the part of the reserve released for the tasks
    overspent: float  # what tasks spent past their own budgets
    leftover: float  # released and not used yet
    ceiling: float  # the week's usage at which tasks stop: never above - kept
    max_by_reset: float | None  # what the account can still spend before the reset

    def as_dict(self) -> dict:
        return {k: (round(v, 2) if isinstance(v, float) else v)
                for k, v in self.__dict__.items()}


def week_left(resets, now) -> float:
    """The share of the week left until ``resets`` (0..1); 1 when unknown."""
    if not resets:
        return 1.0
    return min(1.0, max(0.0, (resets - now) / WEEK))


def compute(week_pct, resets, now, reserve, cap, tasks_spent, overspent=0.0,
            window_cost=None) -> Shares:
    """The shares of the week at ``now``."""
    reserve = max(0.0, float(reserve or 0.0))
    mine = max(0.0, week_pct - tasks_spent)
    kept = max(0.0, min(reserve * week_left(resets, now), reserve - mine))
    released = max(0.0, reserve - mine - kept)
    leftover = max(0.0, released - overspent)
    max_by_reset = None
    if resets and window_cost:
        max_by_reset = max(0.0, min(resets - now, WEEK) / FIVE_HOURS * window_cost)
    return Shares(week_pct, tasks_spent, mine, kept, released, overspent, leftover,
                  cap - kept, max_by_reset)


def reserve_wait(week_pct, cap, reserve, resets, now, margin=0.0) -> float:
    """Seconds until the kept part has shrunk enough for the week's usage
    plus ``margin`` to be below the ceiling, bounded to MIN_WAIT..MAX_WAIT.

    Only time shrinks the kept part (``reserve * frac``); the user's own use
    can make the wait longer, which the next look will see.
    """
    if not reserve or not resets:
        return MAX_WAIT
    room = max(0.0, cap - week_pct - margin)
    target = resets - room / reserve * WEEK
    return min(MAX_WAIT, max(MIN_WAIT, target - now))


def leftover_wait(need, reserve, resets, now) -> float:
    """When about ``need`` percent more will be released (at the pace the
    reserve is released if the user spends nothing): a unix time, never
    after the reset and at least an hour away."""
    if not reserve:
        return resets or now + MAX_WAIT
    seconds = need / reserve * WEEK
    at = now + max(MAX_WAIT, seconds)
    return min(at, resets) if resets and resets > now else at
