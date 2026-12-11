"""OTP login screen."""

from __future__ import annotations

import streamlit as st

from app.core.auth import (
    cookie_clear_js,
    fetch_profile_after_login,
    profile_unavailable_message,
    restore_session,
    send_otp,
    verify_otp,
)
from app.core.constants import APP_TITLE
from app.core.db import create_anon_client
from app.ui import styles


def _clear_pending_login(state) -> None:
    for key in ("pending_access_token", "pending_refresh_token", "pending_client"):
        state.pop(key, None)


def finish_accepted_login(state, access: str, refresh: str, client, profile_loader) -> str:
    """Keep an accepted sign-in while the profile read is retried.

    The one-time code is already spent. A later click must reuse these tokens
    instead of sending the code to Supabase again.
    """
    state["pending_access_token"] = access
    state["pending_refresh_token"] = refresh
    state["pending_client"] = client
    try:
        profile = profile_loader(client)
    except Exception as exc:
        state["profile_load_error"] = profile_unavailable_message(exc)
        return "profile_error"
    if profile is None or not profile.is_active:
        state["profile_load_error"] = "This account is not invited or has been deactivated."
        _clear_pending_login(state)
        return "inactive"
    state["access_token"] = access
    state["refresh_token"] = refresh
    state["client"] = client
    state["profile"] = profile
    state["page"] = "dashboard"
    state.pop("profile_load_error", None)
    _clear_pending_login(state)
    return "ok"


def render_login() -> None:
    styles.inject()
    # Pop the flag before any widget. The clear script is rendered after the
    # form so adding it cannot move the Send button and drop the click.
    clear_cookies = st.session_state.pop("clear_auth_cookies", False)
    st.markdown(f"### {APP_TITLE}")
    st.caption("Invitation-only. Use the email address Translation Commons invited.")

    if "otp_stage" not in st.session_state:
        st.session_state.otp_stage = "email"

    email = st.text_input("Email", key="login_email")
    if st.session_state.otp_stage == "email":
        if st.button("Send one-time code", type="primary"):
            if not email or "@" not in email:
                st.error("Enter a valid email address.")
                return
            try:
                send_otp(email)
            except Exception as exc:
                # Do not reveal whether the address is invited.
                st.warning(f"If this email is invited, a code was sent. ({exc.__class__.__name__})")
            else:
                st.session_state.otp_stage = "code"
                st.success("If this email is invited, a code was sent. Check your inbox.")
                st.rerun()
        if clear_cookies:
            st.html(cookie_clear_js(), unsafe_allow_javascript=True)
        return

    token = st.text_input("One-time code", key="login_otp")
    if st.session_state.get("profile_load_error"):
        st.error(st.session_state.profile_load_error)
    pending = st.session_state.get("pending_access_token") and st.session_state.get("pending_refresh_token")
    cols = st.columns(2)
    with cols[0]:
        if pending and st.button("Load profile again", type="primary"):
            _load_pending_profile()
        elif st.button("Verify and sign in", type="primary"):
            if pending:
                _load_pending_profile()
            else:
                try:
                    access, refresh = verify_otp(email, token)
                    client = restore_session(access, refresh)
                except Exception as exc:
                    st.error(f"Could not verify that code. {exc}")
                    return
                finish_accepted_login(
                    st.session_state,
                    access,
                    refresh,
                    client,
                    fetch_profile_after_login,
                )
                st.rerun()
    with cols[1]:
        if st.button("Use a different email"):
            _clear_pending_login(st.session_state)
            st.session_state.pop("profile_load_error", None)
            st.session_state.otp_stage = "email"
            st.rerun()
    if clear_cookies:
        st.html(cookie_clear_js(), unsafe_allow_javascript=True)


def _load_pending_profile() -> None:
    access = st.session_state.get("pending_access_token")
    refresh = st.session_state.get("pending_refresh_token")
    client = st.session_state.get("pending_client")
    if client is None and access and refresh:
        try:
            client = restore_session(access, refresh)
        except Exception as exc:
            st.session_state.profile_load_error = profile_unavailable_message(exc)
            st.rerun()
    finish_accepted_login(
        st.session_state,
        access,
        refresh,
        client,
        fetch_profile_after_login,
    )
    st.rerun()


def healthcheck() -> str | None:
    from app.core.demo import demo_enabled

    if demo_enabled():
        return None
    try:
        create_anon_client()
    except Exception as exc:
        return str(exc)
    return None
