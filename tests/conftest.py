import pytest

from claude_nightshift import control, session, status, usage
from claude_nightshift.budget import STATE_PATH_ENV
from claude_nightshift.ledger import LEDGER_PATH_ENV


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Keep every test away from the real ~/.claude/nightshift-state.json."""
    path = tmp_path / "nightshift-state.json"
    monkeypatch.setenv(STATE_PATH_ENV, str(path))
    monkeypatch.setenv(LEDGER_PATH_ENV, str(tmp_path / "nightshift-ledger.json"))
    monkeypatch.setattr(usage, "_rate_limited_retry_after", None)
    monkeypatch.setattr(usage, "_usage_unreachable", False)
    # Never the real credentials, and never a real claude call to refresh them.
    monkeypatch.setattr(usage, "CREDENTIALS_PATH", str(tmp_path / "credentials.json"))
    monkeypatch.setattr(usage, "_last_refresh_at", 0.0)
    monkeypatch.setattr(usage, "TOKEN_REFRESH_COMMAND", ["false"])
    control.reset()
    status.set_status_file(None)
    session.set_session_file(None)
    yield path
    control.reset()
    status.set_status_file(None)
    session.set_session_file(None)
