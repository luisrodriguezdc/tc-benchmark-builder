from __future__ import annotations

import pytest

from app.core import auth
from app.core.auth import Profile


class _PoolBusy(Exception):
    def __init__(self):
        super().__init__("timeout acquiring connection")
        self.code = "PGRST003"


def _profile() -> Profile:
    return Profile(
        id="user-1",
        email="linguist@example.com",
        display_name="Linguist",
        role="translator",
        is_active=True,
    )


def test_profile_read_retries_pgrst003_then_succeeds(monkeypatch):
    calls = {"n": 0}

    def fetch(_client):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("PGRST003: timed out acquiring connection from pool")
        return _profile()

    slept = []
    monkeypatch.setattr(auth, "fetch_profile", fetch)
    monkeypatch.setattr(auth.time, "sleep", slept.append)

    assert auth.fetch_profile_after_login(object()) == _profile()
    assert calls["n"] == 3
    assert slept == [0.2, 0.4]


def test_profile_read_does_not_retry_other_errors(monkeypatch):
    calls = {"n": 0}

    def fetch(_client):
        calls["n"] += 1
        raise RuntimeError("permission denied")

    slept = []
    monkeypatch.setattr(auth, "fetch_profile", fetch)
    monkeypatch.setattr(auth.time, "sleep", slept.append)

    with pytest.raises(RuntimeError, match="permission denied"):
        auth.fetch_profile_after_login(object())
    assert calls["n"] == 1
    assert slept == []


def test_profile_read_stops_after_three_pool_timeouts(monkeypatch):
    calls = {"n": 0}

    def fetch(_client):
        calls["n"] += 1
        raise _PoolBusy()

    slept = []
    monkeypatch.setattr(auth, "fetch_profile", fetch)
    monkeypatch.setattr(auth.time, "sleep", slept.append)

    with pytest.raises(_PoolBusy):
        auth.fetch_profile_after_login(object())
    assert calls["n"] == auth.PROFILE_READ_ATTEMPTS == 3
    assert slept == [0.2, 0.4]


def test_pool_busy_message_says_the_code_was_accepted():
    message = auth.profile_unavailable_message(_PoolBusy())
    assert "one-time code was accepted" in message
    assert "PGRST003" in message
    assert "connection pool is busy" in message
    assert "Load profile again" in message
    assert "same code" not in message.lower()
    assert "Could not verify" not in message
    assert "invalid" not in message.lower()
    assert "rejected" not in message.lower()


def test_accepted_login_keeps_tokens_when_profile_pool_is_busy():
    from app.ui.auth import finish_accepted_login

    state = {}
    client = object()

    def loader(_client):
        raise _PoolBusy()

    assert finish_accepted_login(state, "access", "refresh", client, loader) == "profile_error"
    assert state["pending_access_token"] == "access"
    assert state["pending_refresh_token"] == "refresh"
    assert state["pending_client"] is client
    assert "profile" not in state
    assert "PGRST003" in state["profile_load_error"]


def test_profile_retry_uses_the_accepted_session_once():
    from app.ui.auth import finish_accepted_login

    state = {}
    client = object()
    calls = {"n": 0}

    def loader(_client):
        calls["n"] += 1
        if calls["n"] == 1:
            raise _PoolBusy()
        return _profile()

    assert finish_accepted_login(state, "access", "refresh", client, loader) == "profile_error"
    assert (
        finish_accepted_login(
            state,
            state["pending_access_token"],
            state["pending_refresh_token"],
            state["pending_client"],
            loader,
        )
        == "ok"
    )
    assert calls["n"] == 2
    assert state["profile"] == _profile()
    assert state["page"] == "dashboard"
    assert "pending_access_token" not in state
    assert "profile_load_error" not in state


def test_other_profile_error_still_says_the_code_was_accepted():
    message = auth.profile_unavailable_message(RuntimeError("profile table unavailable"))
    assert message.startswith("Your one-time code was accepted")
    assert "profile table unavailable" in message
    assert "Could not verify" not in message
