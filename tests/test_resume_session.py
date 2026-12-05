"""--resume-session and --session-file: continuing a Claude session across runs."""

import sys
import time

import pytest

from claude_nightshift import cli, control, runner, session
from claude_nightshift.budget import FIVE_HOURS, Budget
from claude_nightshift.runner import SKIP_PERMISSIONS_FLAG, Outcome, run
from claude_nightshift.session import SessionResult, run_session, set_session_file
from claude_nightshift.status import status_instruction
from claude_nightshift.usage import Usage

STREAM = ["--output-format", "stream-json", "--verbose"]


def usage(weekly=24.0, five=0.0, five_resets_in=FIVE_HOURS):
    return Usage(weekly_pct=weekly, five_hour_pct=five,
                 five_hour_resets=time.time() + five_resets_in, source="test")


def done(session_id="sess-new"):
    s = SessionResult()
    s.returncode = 0
    s.session_id = session_id
    s.assistant_seen = True
    s.result = {"type": "result", "subtype": "success", "is_error": False}
    s.duration = 1800
    return s


def limited(session_id="sess-new"):
    s = SessionResult()
    s.returncode = 0
    s.session_id = session_id
    s.assistant_seen = True
    s.limit_seen = True
    s.usage = Usage(weekly_pct=30.0, five_hour_pct=100.0,
                    five_hour_resets=time.time() + 600, status="rejected",
                    source="stream")
    s.duration = 4 * 3600
    return s


def resume_not_found(session_id="gone-1"):
    """What claude does for --resume of a session that does not exist: an
    error result before any assistant output, and exit code 1."""
    s = SessionResult()
    s.returncode = 1
    s.session_id = session_id
    s.result = {"type": "result", "subtype": "error_during_execution",
                "is_error": True, "num_turns": 0,
                "errors": [f"No conversation found with session ID: {session_id}"]}
    s.output_text = f"No conversation found with session ID: {session_id}\n"
    s.duration = 1
    return s


class Script:
    """Feeds run() fixed gate readings and session results, records commands."""

    def __init__(self, monkeypatch, usages, sessions):
        gate = iter(usages)
        turns = iter(sessions)
        self.commands = []
        monkeypatch.setattr(control, "interruptible_sleep", lambda secs: False)
        monkeypatch.setattr(runner, "fetch_usage", lambda *a, **k: next(gate))

        def fake_run_session(cmd, structured=True, ledger=None):
            self.commands.append(cmd)
            return next(turns)

        monkeypatch.setattr(runner, "run_session", fake_run_session)


def prompt_of(cmd):
    return cmd[cmd.index("-p") + 1]


# (1) the first session continues the given one


def test_the_first_command_resumes_the_given_session(monkeypatch):
    script = Script(monkeypatch, [usage()], [done("sess-1")])
    outcome = run(["claude", "-p", "do it"], Budget(70.0), base_flags=STREAM,
                  resume_session="sess-1")
    assert outcome == Outcome.COMPLETED
    assert script.commands == [
        ["claude", SKIP_PERMISSIONS_FLAG, *STREAM, "--resume", "sess-1",
         "-p", "continue" + status_instruction()],
    ]


def test_cli_passes_the_session_and_builds_the_resume_command(monkeypatch):
    monkeypatch.setattr(cli, "install_sigint_handler", lambda: None)
    script = Script(monkeypatch, [usage()], [done("sess-1")])
    assert cli.main(["--resume-session", "sess-1", "-m", "opus", "do it"]) == 0
    cmd = script.commands[0]
    assert cmd[cmd.index("--resume") + 1] == "sess-1"
    assert prompt_of(cmd).startswith("continue")
    assert cmd[cmd.index("--model") + 1] == "opus"
    assert "do it" not in prompt_of(cmd)


def test_dry_run_shows_the_resume_command(capsys):
    assert cli.main(["--resume-session", "sess-1", "--raw-output", "--dry-run",
                     "do it"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"claude {SKIP_PERMISSIONS_FLAG} --resume sess-1 -p continue")


def test_a_session_alone_is_enough_to_start(monkeypatch):
    monkeypatch.setattr(cli, "install_sigint_handler", lambda: None)
    script = Script(monkeypatch, [usage()], [done("sess-1")])
    assert cli.main(["--resume-session", "sess-1"]) == 0
    assert "--resume" in script.commands[0]


@pytest.mark.parametrize("argv, message", [
    (["--resume", "--resume-session", "x", "--dry-run"], "not both"),
    (["--resume-session", " ", "t", "--dry-run"], "needs a session id"),
])
def test_resume_session_usage_errors(capsys, argv, message):
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    assert message in capsys.readouterr().err


def test_later_resumes_continue_the_same_conversation(monkeypatch):
    script = Script(monkeypatch, [usage(), usage()],
                    [limited("sess-1"), done("sess-1")])
    run(["claude", "-p", "do it"], Budget(70.0), resume_session="sess-1")
    second = script.commands[1]
    assert second[second.index("--resume") + 1] == "sess-1"


def test_the_compress_count_starts_at_zero(monkeypatch):
    """The resumed first session is not a resume of this run: with
    --compress-after 2 the next one still has full context, the one after
    that is compressed and seeded with the task given with the run."""
    script = Script(monkeypatch, [usage()] * 3,
                    [limited("sess-1"), limited("sess-1"), done("sess-2")])
    run(["claude", "-p", "do it"], Budget(70.0), compress_after=2,
        resume_session="sess-1")
    assert "--resume" in script.commands[0]
    assert "--resume" in script.commands[1]
    assert "--resume" not in script.commands[2]
    assert "Original task: do it" in prompt_of(script.commands[2])


def test_a_transient_error_resumes_the_given_session_again(monkeypatch):
    flaky = SessionResult()
    flaky.returncode = 1
    flaky.output_text = "API Error: 503 Service Unavailable"
    script = Script(monkeypatch, [usage(), usage()], [flaky, done("sess-1")])
    assert run(["claude", "-p", "do it"], Budget(70.0),
               resume_session="sess-1") == Outcome.COMPLETED
    second = script.commands[1]
    assert second[second.index("--resume") + 1] == "sess-1"


# (3) a resume that fails at once falls back to a fresh start


def test_a_missing_session_falls_back_to_a_fresh_start(monkeypatch, caplog):
    script = Script(monkeypatch, [usage(), usage()],
                    [resume_not_found("gone-1"), done("sess-2")])
    caplog.set_level("WARNING")
    outcome = run(["claude", "-p", "do it"], Budget(70.0), resume_session="gone-1")
    assert outcome == Outcome.COMPLETED
    assert len(script.commands) == 2
    assert "--resume" in script.commands[0]
    assert script.commands[1] == ["claude", SKIP_PERMISSIONS_FLAG,
                                  "-p", "do it" + status_instruction()]
    assert "Could not resume session gone-1" in caplog.text
    assert "afresh" in caplog.text


def test_after_the_fallback_resumes_use_the_new_session(monkeypatch):
    script = Script(monkeypatch, [usage()] * 3,
                    [resume_not_found("gone-1"), limited("sess-2"), done("sess-2")])
    run(["claude", "-p", "do it"], Budget(70.0), resume_session="gone-1")
    third = script.commands[2]
    assert third[third.index("--resume") + 1] == "sess-2"


def test_no_fallback_without_a_task(monkeypatch):
    script = Script(monkeypatch, [usage()], [resume_not_found("gone-1")])
    assert run(None, Budget(70.0), resume_session="gone-1") == Outcome.FAILED
    assert len(script.commands) == 1


def test_a_failure_after_claude_answered_is_not_a_fallback(monkeypatch):
    broken = resume_not_found("sess-1")
    broken.assistant_seen = True
    script = Script(monkeypatch, [usage()], [broken])
    assert run(["claude", "-p", "do it"], Budget(70.0),
               resume_session="sess-1") == Outcome.FAILED
    assert len(script.commands) == 1


def test_a_limit_on_the_resume_waits_and_resumes_it_again(monkeypatch):
    stub = limited("sess-1")
    stub.assistant_seen = False  # the limit notice came before any answer
    stub.duration = 5
    script = Script(monkeypatch, [usage(), usage()], [stub, done("sess-1")])
    assert run(["claude", "-p", "do it"], Budget(70.0),
               resume_session="sess-1") == Outcome.COMPLETED
    assert "--resume" in script.commands[1]


# (2) --session-file


FAKE_CLAUDE = """
import json, sys
sid = sys.argv[1]
print(json.dumps({"type": "system", "subtype": "init", "session_id": sid}), flush=True)
print(json.dumps({"type": "assistant", "session_id": sid,
                  "message": {"content": [{"type": "text", "text": "working"}]}}),
      flush=True)
if sys.argv[2] == "limit":
    print(json.dumps({"type": "rate_limit_event", "session_id": sid,
                      "rate_limit_info": {"status": "rejected",
                                          "unifiedWindows": {
                                              "five_hour": {"utilization": 1.0},
                                              "seven_day": {"utilization": 0.3}}}}),
          flush=True)
print(json.dumps({"type": "result", "subtype": "success", "is_error": False,
                  "session_id": sid}), flush=True)
"""


def test_run_session_writes_the_session_id_as_soon_as_it_is_seen(tmp_path):
    target = tmp_path / "session.txt"
    set_session_file(str(target))
    result = run_session([sys.executable, "-c", FAKE_CLAUDE, "sess-abc", "ok"])
    assert result.session_id == "sess-abc"
    assert result.assistant_seen
    assert target.read_text() == "sess-abc\n"


def test_the_session_file_is_written_when_the_run_stops_on_a_limit(monkeypatch, tmp_path):
    """The session hits the 5-hour limit, and after the wait the weekly
    threshold is reached: the run exits 3, and the session file still holds
    the id, for the next run to continue."""
    real_run_session = runner.run_session
    monkeypatch.setattr(control, "interruptible_sleep", lambda secs: False)
    readings = [usage(weekly=24.0), usage(weekly=71.0)]
    monkeypatch.setattr(runner, "fetch_usage",
                        lambda *a, **k: readings.pop(0) if len(readings) > 1
                        else readings[0])
    monkeypatch.setattr(
        runner, "run_session",
        lambda cmd, **kw: real_run_session(
            [sys.executable, "-c", FAKE_CLAUDE, "sess-lim", "limit"], **kw),
    )
    target = tmp_path / "session.txt"
    set_session_file(str(target))
    outcome = run(["claude", "-p", "do it"], Budget(70.0))
    assert outcome == Outcome.WEEKLY_LIMIT
    assert target.read_text() == "sess-lim\n"


def test_the_session_file_holds_the_last_session(monkeypatch, tmp_path):
    real_run_session = runner.run_session
    ids = iter(["gone-1", "sess-2"])
    monkeypatch.setattr(control, "interruptible_sleep", lambda secs: False)
    monkeypatch.setattr(runner, "fetch_usage", lambda *a, **k: usage())

    def fake(cmd, **kw):
        sid = next(ids)
        if sid == "gone-1":
            # The missing session: an error result, no assistant output, exit 1.
            script = ("import json, sys; print(json.dumps({'type': 'result', "
                      "'subtype': 'error_during_execution', 'is_error': True, "
                      "'session_id': 'gone-1'})); sys.exit(1)")
            return real_run_session([sys.executable, "-c", script], **kw)
        return real_run_session([sys.executable, "-c", FAKE_CLAUDE, sid, "ok"], **kw)

    monkeypatch.setattr(runner, "run_session", fake)
    target = tmp_path / "session.txt"
    set_session_file(str(target))
    assert run(["claude", "-p", "do it"], Budget(70.0),
               resume_session="gone-1") == Outcome.COMPLETED
    assert target.read_text() == "sess-2\n"


def test_cli_sets_the_session_file(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(cli, "install_sigint_handler", lambda: None)

    def fake_run(*a, **k):
        seen["path"] = session._session_file
        seen["resume"] = k.get("resume_session")
        return Outcome.COMPLETED

    monkeypatch.setattr(cli, "run", fake_run)
    target = str(tmp_path / "s.txt")
    assert cli.main(["--session-file", target, "some task"]) == 0
    assert seen == {"path": target, "resume": None}


def test_help_lists_the_options(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--help"])
    out = capsys.readouterr().out
    assert "--resume-session ID" in out
    assert "--session-file FILE" in out


# (4) without the new options nothing changes


def test_without_the_options_the_commands_are_unchanged(monkeypatch, tmp_path):
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    script = Script(monkeypatch, [usage(), usage()],
                    [limited("sess-1"), done("sess-1")])
    assert run(["claude", *STREAM, "-p", "do it"], Budget(70.0),
               base_flags=STREAM) == Outcome.COMPLETED
    assert script.commands == [
        ["claude", SKIP_PERMISSIONS_FLAG, *STREAM, "-p", "do it" + status_instruction()],
        ["claude", SKIP_PERMISSIONS_FLAG, *STREAM, "--resume", "sess-1",
         "-p", "continue" + status_instruction()],
    ]
    assert list(workdir.iterdir()) == []


def test_without_the_options_no_session_file_is_written(tmp_path, monkeypatch):
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    run_session([sys.executable, "-c", FAKE_CLAUDE, "sess-abc", "ok"])
    assert list(workdir.iterdir()) == []


def test_dry_run_without_the_options_is_unchanged(capsys):
    assert cli.main(["--raw-output", "--dry-run", "do it"]) == 0
    assert capsys.readouterr().out == f"claude {SKIP_PERMISSIONS_FLAG} -p do it\n"


def test_cli_passes_no_session_by_default(monkeypatch):
    seen = {}
    monkeypatch.setattr(cli, "install_sigint_handler", lambda: None)
    monkeypatch.setattr(cli, "run", lambda *a, **k: seen.update(k) or Outcome.COMPLETED)
    assert cli.main(["some task"]) == 0
    assert seen["resume_session"] is None
    assert session._session_file is None

