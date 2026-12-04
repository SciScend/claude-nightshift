"""--window-threshold: work in a 5-hour window only below a share of it."""

import json
import os
import time

import pytest

from claude_nightshift import cli, control, runner
from claude_nightshift.budget import FIVE_HOURS, Budget
from claude_nightshift.ledger import Ledger, ledger_path
from claude_nightshift.runner import Outcome, run, spend_watch_thread, window_ready
from claude_nightshift.session import SessionResult
from claude_nightshift.usage import Usage


def usage(weekly=24.0, five=0.0, five_resets_in=FIVE_HOURS, weekly_resets_in=89 * 3600):
    now = time.time()
    return Usage(
        weekly_pct=weekly,
        weekly_resets=now + weekly_resets_in,
        five_hour_pct=five,
        five_hour_resets=now + five_resets_in if five_resets_in else None,
        source="test",
    )


def session(duration=3600, five=50.0, five_resets_in=2 * 3600, success=False):
    s = SessionResult()
    s.session_id = "abc12345-dead-beef"
    s.duration = duration
    s.usage = usage(five=five, five_resets_in=five_resets_in)
    if success:
        s.returncode = 0
        s.result = {"type": "result", "subtype": "success", "is_error": False,
                    "num_turns": 3, "duration_ms": duration * 1000}
    else:
        s.returncode = -15
    return s


# The gate before a session


def test_the_gate_stops_at_the_window_limit():
    assert window_ready(usage(five=40.0), 5.0, 50.0)[0]
    ready, why, reset_at = window_ready(usage(five=46.0), 5.0, 50.0)
    assert not ready
    assert "window limit is 50%" in why
    assert reset_at == pytest.approx(time.time() + FIVE_HOURS, abs=5)


def test_the_window_limit_holds_with_the_min_window_gate_off():
    assert not window_ready(usage(five=50.0), 0, 50.0)[0]
    assert window_ready(usage(five=49.0), 0, 50.0)[0]


def test_no_window_limit_keeps_the_old_gate():
    assert window_ready(usage(five=100.0, five_resets_in=600), 0, 100.0)[0]
    assert window_ready(usage(five=90.0), 5.0)[0]


# The budget


def test_window_refusal():
    budget = Budget(95, window_threshold=50)
    later = time.time() + 3600
    assert budget.window_refusal(49.0, later) is None
    assert "window limit is 50%" in budget.window_refusal(50.0, later)
    assert budget.window_refusal(80.0, time.time() - 60) is None, "the window has reset"
    assert budget.window_refusal(None, later) is None
    assert Budget(95).window_refusal(100.0, later) is None


def test_the_limits_file_changes_the_window_limit(tmp_path):
    path = tmp_path / "limits.json"
    path.write_text(json.dumps({"window_threshold": 40}))
    budget = Budget(95, limits_file=str(path))
    budget.reload_limits()
    assert budget.window_threshold == 40
    path.write_text(json.dumps({"window_threshold": None, "reserve": 10}))
    budget.reload_limits()
    assert budget.window_threshold == 100
    assert not budget.window_limited


def test_the_ledger_keeps_the_five_hour_figure():
    ledger = Ledger("a")
    ledger.start()
    ledger.observe(usage(weekly=30.0, five=42.0))
    last = ledger.last_reading()
    assert last["weekly_pct"] == 30.0
    assert last["five_hour_pct"] == 42.0
    ledger.observe(Usage(five_hour_pct=55.0, five_hour_resets=time.time() + 60,
                         source="stream"))
    assert ledger.last_reading()["five_hour_pct"] == 55.0


# During a session


def test_the_watcher_stops_a_session_at_the_window_limit(monkeypatch):
    ledger = Ledger("a")
    ledger.start()
    ledger.session(True)
    ledger.observe(usage(five=30.0))
    budget = Budget(95, ledger=ledger, window_threshold=50)
    sleeps = iter([False, False, True])
    monkeypatch.setattr(control, "interruptible_sleep", lambda secs: next(sleeps))
    monkeypatch.setattr(control, "get_current_process", lambda: object())
    killed = []
    monkeypatch.setattr(control, "terminate_process", lambda proc: killed.append(proc))
    monkeypatch.setattr(runner, "fetch_usage", lambda *a, **k: usage(five=51.0))
    with open(ledger_path()) as f:
        data = json.load(f)
    data["last"]["at"] -= 1000  # old enough to ask the endpoint
    with open(ledger_path(), "w") as f:
        json.dump(data, f)
    spend_watch_thread(budget, 60)
    assert len(killed) == 2, "the watcher goes on for the next window"
    assert control.stop_kind() == "window_limit"


def test_a_run_waits_for_the_reset_and_resumes(monkeypatch):
    sleeps, commands = [], []
    monkeypatch.setattr(control, "interruptible_sleep",
                        lambda secs: sleeps.append(secs) or False)
    gate = iter([usage(five=10.0), usage(five=0.0)])
    monkeypatch.setattr(runner, "fetch_usage", lambda *a, **k: next(gate))
    turns = iter([session(five=50.0, five_resets_in=2 * 3600),
                  session(duration=600, success=True)])

    def fake_run_session(cmd, structured=True, ledger=None):
        commands.append(cmd)
        s = next(turns)
        if s.returncode != 0:
            control.set_stop("the window limit", kind="window_limit")
        return s

    monkeypatch.setattr(runner, "run_session", fake_run_session)
    budget = Budget(95, window_threshold=50)
    assert run(["claude", "-p", "x"], budget, max_retries=10) == Outcome.COMPLETED
    assert len(commands) == 2
    assert "--resume" in commands[1]
    assert sleeps == [pytest.approx(2 * 3600 + 30, abs=5)]
    assert budget.windows_used == 1
    assert not control.should_stop()


def test_a_window_stopped_at_the_limit_counts_for_max_windows(monkeypatch):
    sleeps = []
    monkeypatch.setattr(control, "interruptible_sleep",
                        lambda secs: sleeps.append(secs) or False)
    gate = iter([usage(five=10.0), usage(five=0.0)])
    monkeypatch.setattr(runner, "fetch_usage", lambda *a, **k: next(gate))

    def fake_run_session(cmd, structured=True, ledger=None):
        control.set_stop("the window limit", kind="window_limit")
        return session()

    monkeypatch.setattr(runner, "run_session", fake_run_session)
    budget = Budget(95, max_windows=1, window_threshold=50)
    assert run(["claude", "-p", "x"], budget, max_retries=10) == Outcome.RUN_BUDGET
    assert sleeps == [], "no wait for a window the run may not use"


def limits(path, value):
    path.write_text(json.dumps({"window_threshold": value}))
    stamp = time.time() + value  # a new mtime each time
    os.utime(path, (stamp, stamp))


def test_a_higher_window_limit_ends_the_wait_after_a_stop(monkeypatch, tmp_path):
    path = tmp_path / "limits.json"
    limits(path, 50)
    sleeps, commands = [], []

    def fake_sleep(secs):
        sleeps.append(secs)
        if len(sleeps) == 2:
            limits(path, 80)  # the board raised the limit during the wait
        return False

    monkeypatch.setattr(control, "interruptible_sleep", fake_sleep)
    readings = iter([usage(five=10.0)])
    monkeypatch.setattr(runner, "fetch_usage",
                        lambda *a, **k: next(readings, usage(five=60.0)))
    turns = iter([session(five=60.0), session(duration=600, success=True)])

    def fake_run_session(cmd, structured=True, ledger=None):
        commands.append(cmd)
        s = next(turns)
        if s.returncode != 0:
            control.set_stop("the window limit", kind="window_limit")
        return s

    monkeypatch.setattr(runner, "run_session", fake_run_session)
    budget = Budget(95, limits_file=str(path))
    budget.reload_limits()
    assert run(["claude", "-p", "x"], budget, max_retries=10) == Outcome.COMPLETED
    assert len(sleeps) == 2, "it goes on at once, not after the reset"
    assert sleeps[0] == pytest.approx(runner.LIMITS_CHECK_SECONDS, abs=1)
    assert "--resume" in commands[1]


def test_a_new_window_limit_ends_the_wait_before_a_session(monkeypatch, tmp_path):
    path = tmp_path / "limits.json"
    limits(path, 50)
    sleeps, commands = [], []

    def fake_sleep(secs):
        sleeps.append(secs)
        if len(sleeps) == 1:
            limits(path, 40)  # lower still: it waits again
        if len(sleeps) == 3:
            limits(path, 80)
        return False

    monkeypatch.setattr(control, "interruptible_sleep", fake_sleep)
    monkeypatch.setattr(runner, "fetch_usage", lambda *a, **k: usage(five=60.0))

    def fake_run_session(cmd, structured=True, ledger=None):
        commands.append(cmd)
        return session(duration=600, success=True)

    monkeypatch.setattr(runner, "run_session", fake_run_session)
    budget = Budget(95, limits_file=str(path))
    budget.reload_limits()
    assert run(["claude", "-p", "x"], budget, max_retries=10) == Outcome.COMPLETED
    assert len(sleeps) == 3
    assert len(commands) == 1


def test_without_a_limits_file_the_wait_is_one_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(control, "interruptible_sleep",
                        lambda secs: sleeps.append(secs) or False)
    assert runner._window_limit_wait(Budget(95, window_threshold=50), 3600) is None
    assert sleeps == [3600]


# The CLI


@pytest.mark.parametrize("value", ["0", "101", "half"])
def test_the_cli_rejects_a_bad_window_threshold(value):
    with pytest.raises(SystemExit):
        cli.main(["--window-threshold", value, "task"])


def test_the_cli_passes_the_window_threshold(monkeypatch):
    monkeypatch.setattr(cli, "install_sigint_handler", lambda: None)
    seen = {}

    def fake_run(cmd, budget, **kwargs):
        seen["limit"] = budget.window_threshold
        return Outcome.COMPLETED

    monkeypatch.setattr(cli, "run", fake_run)
    monkeypatch.setattr(cli.threading, "Thread", lambda **kw: type(
        "T", (), {"start": lambda self: seen.setdefault("thread", kw["target"])})())
    assert cli.main(["--window-threshold", "50", "task"]) == 0
    assert seen["limit"] == 50
    assert seen["thread"] is cli.spend_watch_thread
