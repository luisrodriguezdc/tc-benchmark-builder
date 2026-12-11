from __future__ import annotations

from unittest.mock import Mock

from app.ui import workspace


class _SessionState(dict):
    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError as exc:
            raise AttributeError(key) from exc

    def __setattr__(self, key, value):
        self[key] = value


def _candidate() -> dict:
    return {
        "id": "cand1",
        "generated_text": "Original target",
        "error_type": "Mistranslation",
        "severity": "Minor",
        "target_span_start": None,
        "target_span_end": None,
        "target_insert_pos": None,
    }


def _dirty_state() -> _SessionState:
    return _SessionState(
        text_cand1="Original target",
        type_cand1="Terminology",
        sev_cand1="Major",
        sentence_type_cand1="Mistranslation",
        editing_cand1=True,
        edit_raw_cand1="Original <target>",
        edit_opened_cand1="Original target",
        save_requested_cand1=True,
        reopen_cand1=True,
    )


def _install(monkeypatch, state, saved):
    monkeypatch.setattr(workspace.st, "session_state", state)
    save = Mock(return_value=saved)
    monkeypatch.setattr(workspace, "save_annotation", save)
    return save


def test_ordinary_reruns_never_save_annotation(monkeypatch):
    state = _dirty_state()
    save = _install(monkeypatch, state, {"id": "annotation-1", "version": 1, "status": "draft"})
    candidate = _candidate()
    client = object()

    for _ in range(5):
        workspace.sync_card_on_rerun(client, "batch-1", candidate, None)

    save.assert_not_called()
    assert state["text_cand1"] == "Original target"
    assert state["sentence_type_cand1"] == "Mistranslation"
    assert state["save_requested_cand1"] is True


def test_accept_saves_once_and_keeps_the_sentence(monkeypatch):
    state = _dirty_state()
    state["editing_cand1"] = False
    save = _install(
        monkeypatch,
        state,
        {"id": "annotation-1", "version": 1, "status": "validated"},
    )
    candidate = _candidate()
    client = object()

    workspace.accept_candidate(client, "batch-1", candidate, None)
    for _ in range(5):
        workspace.sync_card_on_rerun(client, "batch-1", candidate, None)

    save.assert_called_once_with(
        client,
        candidate_id="cand1",
        batch_id="batch-1",
        status="validated",
        edited_text="Original target",
        error_type="Terminology",
        severity="Major",
        rejection_reason=None,
        comment=None,
        expected_version=0,
    )
    assert state["text_cand1"] == "Original target"
    assert state["sentence_type_cand1"] == "Mistranslation"
    assert "reopen_cand1" not in state


def test_reject_saves_once(monkeypatch):
    state = _dirty_state()
    state["editing_cand1"] = False
    state["rejecting_cand1"] = True
    save = _install(
        monkeypatch,
        state,
        {"id": "annotation-1", "version": 1, "status": "rejected"},
    )
    client = object()

    workspace.reject_candidate(
        client,
        "batch-1",
        _candidate(),
        {"status": "draft", "version": 2, "comment": "keep"},
        reason="wrong_error",
        comment=None,
    )
    for _ in range(5):
        workspace.sync_card_on_rerun(client, "batch-1", _candidate(), None)

    save.assert_called_once_with(
        client,
        candidate_id="cand1",
        batch_id="batch-1",
        status="rejected",
        edited_text="Original target",
        error_type="Terminology",
        severity="Major",
        rejection_reason="wrong_error",
        comment=None,
        expected_version=2,
    )
    assert state["rejecting_cand1"] is False


def test_edit_save_saves_once(monkeypatch):
    state = _dirty_state()
    save = _install(
        monkeypatch,
        state,
        {"id": "annotation-1", "version": 1, "status": "draft"},
    )
    candidate = _candidate()
    client = object()

    workspace.save_candidate_edit(client, "batch-1", candidate, {"status": "draft", "version": 4})
    for _ in range(5):
        workspace.sync_card_on_rerun(client, "batch-1", candidate, None)

    save.assert_called_once_with(
        client,
        candidate_id="cand1",
        batch_id="batch-1",
        status="draft",
        edited_text="Original target",
        error_type="Terminology",
        severity="Major",
        rejection_reason=None,
        comment=None,
        expected_version=4,
    )
    assert state["editing_cand1"] is False
    assert state["sentence_type_cand1"] == "Terminology"
    assert state["span_start_cand1"] == 9
    assert state["span_end_cand1"] == 15
