import json
import sys

import pytest

from claude_nightshift.session import (
    SessionResult,
    classify,
    is_limit_message,
    run_session,
    usage_from_rate_limit_event,
)
from claude_nightshift.usage import Usage


def test_rate_limit_event_fractions_become_percentages():
    usage = usage_from_rate_limit_event(
        {
            "type": "rate_limit_event",
            "rate_limit_info": {
                "status": "allowed",
                "unifiedWindows": {
                    "seven_day": {"utilization": 0.42, "resetsAt": 1000},
                    "five_hour": {
                        "utilization": 0.9,
                        "resetsAt": "1970-01-01T00:01:00Z",
                    },
                },
            },
        }
    )
    assert usage.weekly_pct == pytest.approx(42)
    assert usage.five_hour_pct == pytest.approx(90)
    assert usage.weekly_resets == 1000
    assert usage.five_hour_resets == 60
    assert usage.status == "allowed"
    assert usage.source == "stream"


def test_rate_limit_event_falls_back_to_top_level_reset():
    usage = usage_from_rate_limit_event(
        {
            "rate_limit_info": {
                "rateLimitType": "five_hour",
                "resetsAt": "500",
                "unifiedWindows": {"five_hour": {"utilization": 1.0}},
            }
        }
    )
    assert usage.five_hour_resets == 500


def test_rate_limit_event_without_windows():
    assert usage_from_rate_limit_event({"rate_limit_info": {}}) is None


def make_session(result=None, returncode=1, text="", usage=None, text_limit=False):
    session = SessionResult()
    session.result = result
    session.returncode = returncode
    session.output_text = text
    session.usage = usage
    session.text_limit_seen = text_limit
    return session


@pytest.mark.parametrize(
    ("session", "expected"),
    [
        (make_session({"subtype": "success", "is_error": False}), "success"),
        (make_session({"subtype": "error_max_turns"}), "max_turns"),
        (make_session({"subtype": "error", "api_error_status": 429}), "limit"),
        (make_session({"subtype": "error", "errors": ["Usage limit reached"]}), "limit"),
        (make_session(usage=Usage(weekly_pct=10, status="rejected")), "limit"),
        (make_session(text_limit=True, returncode=0), "limit"),
        (make_session(returncode=0), "success"),
        (make_session(text="Error: Reached max turns (5)"), "max_turns"),
        (make_session(text="API Error: 503 Service Unavailable"), "transient"),
        (make_session(text="something broke"), "failed"),
    ],
)
def test_classify(session, expected):
    assert classify(session) == expected


# --- regression: a limit hit mid-session followed by "success" results -------
# On 2026-11-30 a session hit the 5-hour limit, then ended with three result
# events (success, 19 turns; success, 0 turns; success, 0 turns) as background
# agents reported back. The last result said "success", so the run ended as
# "completed" and the task was left without its SUMMARY.md.

LIMIT_NOTICE = {
    "type": "assistant",
    "error": "rate_limit",
    "message": {
        "model": "<synthetic>",
        "role": "assistant",
        "content": [{"type": "text",
                     "text": "You've hit your 5-hour limit - resets 7:20pm (Europe/Sofia)"}],
    },
}


def result(turns):
    return {"type": "result", "subtype": "success", "is_error": False,
            "num_turns": turns, "duration_ms": 1000}


def stream(*events):
    """A command that prints these events as stream-json, like claude -p."""
    lines = "\n".join(json.dumps(e) for e in events)
    return [sys.executable, "-c", f"import sys; sys.stdout.write({lines!r} + '\\n')"]


def test_regression_a_limit_before_success_results_is_a_limit():
    session = run_session(stream(LIMIT_NOTICE, result(19), result(0), result(0)))
    assert session.limit_seen
    assert classify(session) == "limit"


def test_a_rejected_rate_limit_event_is_remembered():
    rejected = {"type": "rate_limit_event", "rate_limit_info": {
        "status": "rejected", "rateLimitType": "five_hour",
        "unifiedWindows": {"five_hour": {"utilization": 1.0}}}}
    allowed = {"type": "rate_limit_event", "rate_limit_info": {
        "status": "allowed", "unifiedWindows": {"five_hour": {"utilization": 0.1}}}}
    session = run_session(stream(rejected, allowed, result(3)))
    assert session.usage.status == "allowed"
    assert classify(session) == "limit"


def test_a_plain_success_stays_a_success():
    session = run_session(stream(result(5)))
    assert not session.limit_seen
    assert classify(session) == "success"


def test_claude_writing_about_limits_is_not_a_limit():
    own_text = {"type": "assistant", "message": {
        "model": "claude-opus-5-5", "role": "assistant",
        "content": [{"type": "text", "text": "When you hit your 5-hour limit, nightshift waits."}]}}
    assert not is_limit_message(own_text)
    session = run_session(stream(own_text, result(2)))
    assert classify(session) == "success"


def test_the_limit_notice_is_recognised_by_its_text_too():
    notice = {"type": "assistant", "message": LIMIT_NOTICE["message"]}
    assert is_limit_message(notice)
