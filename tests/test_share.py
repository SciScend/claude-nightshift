"""Shares of the week: the user's reserve, released as the week goes by, and
the tasks' weekly budgets (share.py, and the gate in budget.py)."""

import json

import pytest

from claude_nightshift import control, runner, share
from claude_nightshift.budget import Budget
from claude_nightshift.ledger import Ledger, read_runs
from claude_nightshift.runner import Outcome, run
from claude_nightshift.session import SessionResult
from claude_nightshift.usage import Usage

DAY = 86400
NOW = 1_800_000_000.0


def usage(pct, days_left):
    return Usage(weekly_pct=pct, weekly_resets=NOW + days_left * DAY, five_hour_pct=0.0,
                 source="test")


# 1. The arithmetic


@pytest.mark.parametrize("days_left, mine, kept, released", [
    (6, 2, 50 * 6 / 7, 50 - 2 - 50 * 6 / 7),  # Wednesday, ill
    (2, 5, 50 * 2 / 7, 50 - 5 - 50 * 2 / 7),  # Sunday, still ill
    (4, 30, 20, 0),  # Friday, I used my share: nothing released
    (1, 45, 5, 0),
    (0, 5, 0, 45),  # the reset: all of my unused share is released
])
def test_kept_and_released(days_left, mine, kept, released):
    s = share.compute(mine, NOW + days_left * DAY, NOW, reserve=50, cap=95, tasks_spent=0)
    assert s.mine == pytest.approx(mine)
    assert s.kept == pytest.approx(kept)
    assert s.released == pytest.approx(released)
    assert s.ceiling == pytest.approx(95 - kept)


def test_what_the_tasks_spent_is_not_mine():
    s = share.compute(40, NOW + 3.5 * DAY, NOW, reserve=50, cap=95, tasks_spent=30)
    assert s.mine == 10
    assert s.kept == 25


def test_leftover_is_released_less_what_tasks_spent_past_their_budgets():
    s = share.compute(10, NOW + DAY, NOW, reserve=50, cap=95, tasks_spent=0, overspent=4)
    assert s.leftover == pytest.approx(s.released - 4)


def test_max_by_reset_follows_the_window_cost():
    s = share.compute(10, NOW + 10 * 3600, NOW, reserve=0, cap=95, tasks_spent=0,
                      window_cost=7.5)
    assert s.max_by_reset == pytest.approx(15)


def test_the_reserve_wait_ends_when_enough_is_released():
    # 70% used, never above 95: room 25, so kept must shrink to 25 = 50 x 3.5/7.
    wait = share.reserve_wait(70, 95, 50, NOW + 3.6 * DAY, NOW)
    assert wait == share.MAX_WAIT  # 0.1 day away: look again in an hour
    wait = share.reserve_wait(70, 95, 50, NOW + 3.5 * DAY + 1200, NOW)
    assert wait == pytest.approx(1200)
    assert share.reserve_wait(70, 95, 50, NOW + 3.5 * DAY + 10, NOW) == share.MIN_WAIT


def test_leftover_wait_is_never_after_the_reset():
    resets = NOW + 2 * 3600
    assert share.leftover_wait(7.5, 50, resets, NOW) == resets
    at = share.leftover_wait(7.5, 50, NOW + 5 * DAY, NOW)
    assert at == pytest.approx(NOW + 7.5 / 50 * 7 * DAY)


# 2. The gate


def gate(**kwargs):
    ledger = kwargs.pop("ledger", None)
    b = Budget(kwargs.pop("threshold", 95.0), ledger=ledger, clock=lambda: NOW, **kwargs)
    return b


def spend(ledger, start, end, days_left=3):
    """Let ``ledger``'s run spend from ``start`` to ``end`` percent."""
    ledger.session(True)
    ledger.observe(usage(start, days_left))
    ledger._messages = {"m": 1.0}
    ledger.observe(usage(end, days_left))
    ledger.session(False)


def tasks_spent(pct, days_left=6):
    """A ledger in which a task run spent ``pct`` of the week, from 0."""
    ledger = Ledger("t-1", key="t", clock=lambda: NOW)
    ledger.start()
    spend(ledger, 0, pct, days_left)
    return ledger


def test_the_kept_part_makes_the_run_wait():
    b = gate(reserve=50, ledger=tasks_spent(50))
    allowed, reason = b.check(usage(50, 6))  # mine 0, kept ~42.9, ceiling ~52.1
    assert allowed
    allowed, reason = b.check(usage(53, 6))  # mine 3: still ~42.9 kept
    assert not allowed and b.stop_kind == "wait_reserve"
    assert "kept for you" in reason
    assert share.MIN_WAIT <= b.wait_seconds <= share.MAX_WAIT


def test_near_the_reset_the_kept_part_no_longer_stops_it():
    b = gate(reserve=50)
    allowed, _ = b.check(usage(85, 0.5))  # kept ~3.6
    assert allowed


def test_never_above_still_stops_the_run():
    b = gate(reserve=50)
    allowed, _ = b.check(usage(96, 0.1))
    assert not allowed and b.stop_kind == "weekly_limit"


def test_a_spent_task_budget_ends_the_run_with_a_retry_time():
    ledger = Ledger("t-1", key="t", clock=lambda: NOW)
    ledger.start()
    b = gate(reserve=50, task_budget=10, ledger=ledger)
    ledger.set_task(10, False)
    spend(ledger, 10, 22)
    allowed, reason = b.check(usage(22, 3))
    assert not allowed and b.stop_kind == "task_budget"
    assert "budget is 10%" in reason
    assert read_runs()["t-1"]["retry_at"] == NOW + 3 * DAY  # the weekly reset


def test_a_task_may_go_on_with_what_i_left_unused():
    ledger = Ledger("t-1", key="t", clock=lambda: NOW)
    ledger.start()
    b = gate(reserve=50, task_budget=10, use_leftover=True, ledger=ledger)
    ledger.set_task(10, True)
    spend(ledger, 2, 14, days_left=1)  # the task spent 12; I spent 2
    allowed, _ = b.check(usage(14, 1))  # released 50 - 2 - 7.1, overspent 2
    assert allowed


def test_without_released_usage_the_leftover_task_rests_until_some_is():
    ledger = Ledger("t-1", key="t", clock=lambda: NOW)
    ledger.start()
    b = gate(reserve=50, task_budget=10, use_leftover=True, ledger=ledger)
    ledger.set_task(10, True)
    ledger.session(True)
    ledger.observe(usage(0, 6.9))
    ledger.observe(usage(1, 6.9))  # nobody's: I spent 1
    ledger._messages = {"m": 1.0}
    ledger.observe(usage(13, 6.9))  # the task spent 12
    allowed, _ = b.check(usage(13, 6.9))
    assert not allowed and b.stop_kind == "task_budget"
    retry = read_runs()["t-1"]["retry_at"]
    assert NOW + 3600 <= retry < NOW + 6.9 * DAY


def test_the_budget_counts_every_run_of_the_task_this_week():
    first = Ledger("t-1", key="t", clock=lambda: NOW)
    first.start()
    first.set_task(10, False)
    spend(first, 0, 6)
    first.finish()
    second = Ledger("t-2", key="t", clock=lambda: NOW)
    second.start()
    b = gate(task_budget=10, ledger=second)
    second.set_task(10, False)
    spend(second, 6, 10)
    allowed, _ = b.check(usage(10, 3))
    assert not allowed and b.stop_kind == "task_budget"


def test_the_limits_file_changes_a_running_budget(tmp_path):
    limits = tmp_path / "limits.json"
    limits.write_text(json.dumps({"threshold": 95, "reserve": 50, "task_budget": 10,
                                  "use_leftover": False}))
    ledger = Ledger("t-1", key="t", clock=lambda: NOW)
    ledger.start()
    b = gate(threshold=70, limits_file=str(limits), ledger=ledger)
    b.reload_limits()
    assert (b.threshold, b.reserve, b.task_budget) == (95, 50, 10)
    spend(ledger, 10, 22)
    assert not b.check(usage(22, 3))[0]
    limits.write_text(json.dumps({"task_budget": 30}))
    import os
    os.utime(limits, (NOW + 5, NOW + 5))
    allowed, _ = b.check(usage(22, 3))
    assert allowed
    assert read_runs()["t-1"]["budget"] == 30


# 3. The run


class Gate:
    def __init__(self, monkeypatch, readings):
        self.readings = iter(readings)
        self.sleeps = []
        monkeypatch.setattr(control, "interruptible_sleep",
                            lambda secs: self.sleeps.append(secs) or False)
        monkeypatch.setattr(runner, "fetch_usage", lambda *a, **k: next(self.readings))
        monkeypatch.setattr(runner, "run_session",
                            lambda cmd, structured=True, ledger=None: done())


def done():
    s = SessionResult()
    s.returncode = 0
    s.result = {"type": "result", "subtype": "success", "is_error": False,
                "num_turns": 3, "duration_ms": 1000}
    return s


def test_the_run_waits_for_the_kept_part_and_then_goes_on(monkeypatch):
    ledger = tasks_spent(50)
    gate_ = Gate(monkeypatch, [usage(53, 6), usage(53, 0.5)])
    outcome = run(["claude", "-p", "x"], gate(reserve=50, ledger=ledger))
    assert outcome == Outcome.COMPLETED
    assert len(gate_.sleeps) == 1


def test_the_run_exits_7_when_the_task_budget_is_spent(monkeypatch):
    ledger = Ledger("t-1", key="t", clock=lambda: NOW)
    ledger.start()
    ledger.set_task(5, False)
    spend(ledger, 10, 16)
    Gate(monkeypatch, [usage(16, 3)])
    outcome = run(["claude", "-p", "x"], gate(task_budget=5, ledger=ledger))
    assert outcome == Outcome.TASK_BUDGET


def test_a_session_is_stopped_once_the_task_budget_is_spent():
    ledger = Ledger("t-1", key="t", clock=lambda: NOW)
    ledger.start()
    b = gate(task_budget=10, ledger=ledger)
    ledger.set_task(10, False)
    spend(ledger, 0, 6)
    assert b.session_refusal() is None
    spend(ledger, 6, 11)
    assert "budget is 10%" in b.session_refusal()
