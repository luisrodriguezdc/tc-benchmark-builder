"""Reference-error flags finish a batch, and progress stays visible.

These tests use the in-memory demo client and a tiny fake query client.
They do not open DATABASE_URL.
"""

from __future__ import annotations

from uuid import uuid4

from app.core.allocation import batch_segment_progress, effective_batch_status
from app.core.annotations import batch_is_settled, segment_is_settled
from app.core.auth import Profile
from app.core.demo import DEMO_ALEX_ID, DEMO_USER_ID, get_demo_client, reset_demo_store
from app.ui.dashboard import _catalog_rows


class _Result:
    def __init__(self, data):
        self.data = data


class _Query:
    def __init__(self, rows):
        self._rows = [dict(row) for row in rows]

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, key, value):
        self._rows = [row for row in self._rows if row.get(key) == value]
        return self

    def in_(self, key, values):
        allowed = set(values)
        self._rows = [row for row in self._rows if row.get(key) in allowed]
        return self

    def execute(self):
        return _Result(self._rows)


class _FakeClient:
    def __init__(self, tables):
        self.tables = tables

    def table(self, name):
        return _Query(self.tables.get(name, []))


def _profile(user_id: str, role: str, name: str) -> Profile:
    return Profile(
        id=user_id,
        email=f"{role}@example.com",
        display_name=name,
        role=role,
        is_active=True,
    )


def test_reference_error_counts_as_done_without_rewriting_annotations():
    owner = "owner-1"
    items = []
    pins = []
    annotations = []
    for index in range(100):
        item_id = f"item-{index}"
        cand_id = f"cand-{index}"
        flagged = index >= 90
        items.append({"id": item_id, "batch_id": "batch-1", "source_error": flagged})
        pins.append({"batch_item_id": item_id, "candidate_id": cand_id})
        if not flagged:
            annotations.append(
                {
                    "candidate_id": cand_id,
                    "annotator_id": owner,
                    "status": "validated",
                    "edited_text": f"saved-{index}",
                }
            )
    # A flagged segment can still carry a judgment. The flag must not drop it,
    # and the segment must count once.
    annotations.append(
        {
            "candidate_id": "cand-90",
            "annotator_id": owner,
            "status": "rejected",
            "edited_text": "still-here",
        }
    )
    before = [dict(row) for row in annotations]
    client = _FakeClient(
        {
            "batch_items": items,
            "batch_item_candidates": pins,
            "annotations": annotations,
        }
    )

    assert batch_segment_progress(client, "batch-1", owner) == (100, 100)
    assert annotations == before
    assert effective_batch_status("active", 100, 100) == "completed"
    assert effective_batch_status("active", 90, 100) == "active"
    assert effective_batch_status("completed", 90, 100) == "completed"
    assert effective_batch_status("released", 10, 10) == "released"

    open_item = "item-open"
    open_pins = [
        {"batch_item_id": open_item, "candidate_id": "cand-a"},
        {"batch_item_id": open_item, "candidate_id": "cand-b"},
    ]
    partial = _FakeClient(
        {
            "batch_items": [{"id": open_item, "batch_id": "batch-2", "source_error": False}],
            "batch_item_candidates": open_pins,
            "annotations": [
                {"candidate_id": "cand-a", "annotator_id": owner, "status": "validated"}
            ],
        }
    )
    assert batch_segment_progress(partial, "batch-2", owner) == (0, 1)
    partial.tables["batch_items"][0]["source_error"] = True
    assert batch_segment_progress(partial, "batch-2", owner) == (1, 1)


def test_workspace_treats_a_reference_error_as_finished():
    flagged = {
        "item": {"source_error": True},
        "candidates": [{"id": "c1"}],
        "annotations": {"c1": {"status": "draft", "edited_text": "keep"}},
    }
    saved = {
        "item": {"source_error": False},
        "candidates": [{"id": "c2"}],
        "annotations": {"c2": {"status": "rejected", "edited_text": "keep"}},
    }
    open_card = {
        "item": {"source_error": False},
        "candidates": [{"id": "c3"}],
        "annotations": {"c3": {"status": "draft"}},
    }
    assert segment_is_settled(flagged)
    assert segment_is_settled(saved)
    assert not segment_is_settled(open_card)
    assert batch_is_settled([flagged, saved])
    assert not batch_is_settled([flagged, open_card])
    assert not batch_is_settled([])


def _seed_batch(store, *, pair_id: str, owner_id: str, number: int, status: str, segments: list[tuple]) -> str:
    batch_id = str(uuid4())
    store.tables["batches"].append(
        {
            "id": batch_id,
            "language_pair_id": pair_id,
            "owner_id": owner_id,
            "batch_number": number,
            "status": status,
            "last_position": 1,
        }
    )
    for index, (ann_status, flagged) in enumerate(segments, start=1):
        item_id = str(uuid4())
        cand_id = str(uuid4())
        store.tables["batch_items"].append(
            {
                "id": item_id,
                "batch_id": batch_id,
                "segment_id": str(uuid4()),
                "position": index,
                "source_error": flagged,
            }
        )
        store.tables["batch_item_candidates"].append(
            {"batch_item_id": item_id, "candidate_id": cand_id}
        )
        if ann_status:
            store.tables["annotations"].append(
                {
                    "id": str(uuid4()),
                    "candidate_id": cand_id,
                    "annotator_id": owner_id,
                    "batch_id": batch_id,
                    "status": ann_status,
                    "edited_text": f"kept-{number}-{index}",
                    "version": 1,
                }
            )
    return batch_id


def _row(rows: list[dict], pair: str, number: str) -> dict:
    return next(row for row in rows if row["pair"] == pair and row["batch"] == number)


def test_catalog_shows_complete_and_progress_for_every_visible_status(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "0")
    reset_demo_store()
    try:
        client = get_demo_client()
        store = client._store
        pair_id = store.tables["language_pairs"][0]["id"]
        pair = "English → Spanish"
        finished = [("validated", False)] * 90 + [(None, True)] * 10
        finished_id = _seed_batch(
            store,
            pair_id=pair_id,
            owner_id=DEMO_USER_ID,
            number=2,
            status="active",
            segments=finished,
        )
        wip_id = _seed_batch(
            store,
            pair_id=pair_id,
            owner_id=DEMO_USER_ID,
            number=3,
            status="active",
            segments=[("validated", False), (None, False), ("rejected", False), (None, False)],
        )
        done_id = _seed_batch(
            store,
            pair_id=pair_id,
            owner_id=DEMO_USER_ID,
            number=4,
            status="completed",
            segments=[("validated", False), ("rejected", False)],
        )
        flags_before = [
            (row["id"], row["source_error"])
            for row in store.tables["batch_items"]
            if row["batch_id"] == finished_id
        ]
        annotations_before = [
            (row["id"], row["status"], row["edited_text"])
            for row in store.tables["annotations"]
            if row["batch_id"] == finished_id
        ]

        owner = _profile(DEMO_USER_ID, "translator", "Demo Linguist")
        admin = _profile(str(uuid4()), "admin", "Admin")
        manager = _profile(str(uuid4()), "project_manager", "Project Manager")
        colleague = _profile(DEMO_ALEX_ID, "translator", "Alex")

        owner_rows = _catalog_rows(client, owner)
        admin_rows = _catalog_rows(client, admin)
        manager_rows = _catalog_rows(client, manager)
        colleague_rows = _catalog_rows(client, colleague)

        for rows in (owner_rows, admin_rows, manager_rows):
            finished_row = _row(rows, pair, "2")
            assert finished_row["status"] == "Completed"
            assert finished_row["progress"] == "100 / 100"
            wip_row = _row(rows, pair, "3")
            assert wip_row["status"] == "WIP"
            assert wip_row["progress"] == "2 / 4"
            done_row = _row(rows, pair, "4")
            assert done_row["status"] == "Completed"
            assert done_row["progress"] == "2 / 2"
            fresh = _row(rows, pair, "1")
            assert fresh["status"] == "Not started"
            assert fresh["progress"].startswith("0 /")

        hidden = _row(colleague_rows, pair, "2")
        assert hidden["progress"] == "100 / 100"
        assert hidden["status"] == "Completed"
        assert hidden["action"] == "none"
        assert _row(colleague_rows, pair, "3")["progress"] == "2 / 4"
        assert _row(colleague_rows, pair, "3")["status"] == "WIP"
        assert _row(colleague_rows, pair, "4")["progress"] == "2 / 2"
        assert _row(colleague_rows, pair, "4")["status"] == "Completed"
        assert _row(colleague_rows, pair, "1")["progress"].startswith("0 /")
        assert _row(colleague_rows, pair, "1")["status"] == "Not started"

        stored = {row["id"]: row["status"] for row in store.tables["batches"]}
        assert stored[finished_id] == "active"
        assert stored[wip_id] == "active"
        assert stored[done_id] == "completed"
        assert [
            (row["id"], row["source_error"])
            for row in store.tables["batch_items"]
            if row["batch_id"] == finished_id
        ] == flags_before
        assert [
            (row["id"], row["status"], row["edited_text"])
            for row in store.tables["annotations"]
            if row["batch_id"] == finished_id
        ] == annotations_before
        assert sum(1 for _id, flagged in flags_before if flagged) == 10
    finally:
        reset_demo_store()


def test_last_reference_error_completes_the_batch_and_unlocks_the_next_claim(monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "0")
    reset_demo_store()
    try:
        client = get_demo_client()
        store = client._store
        pair_id = store.tables["language_pairs"][0]["id"]
        saved_segment = str(uuid4())
        flagged_segment = str(uuid4())
        saved_item = str(uuid4())
        flagged_item = str(uuid4())
        saved_candidate = str(uuid4())
        annotation_id = str(uuid4())
        batch_id = str(uuid4())
        store.tables["batches"].append(
            {
                "id": batch_id,
                "language_pair_id": pair_id,
                "owner_id": DEMO_USER_ID,
                "batch_number": 9,
                "status": "active",
            }
        )
        store.tables["batch_items"].extend(
            [
                {
                    "id": saved_item,
                    "batch_id": batch_id,
                    "segment_id": saved_segment,
                    "source_error": False,
                },
                {
                    "id": flagged_item,
                    "batch_id": batch_id,
                    "segment_id": flagged_segment,
                    "source_error": False,
                },
            ]
        )
        store.tables["batch_item_candidates"].extend(
            [
                {"batch_item_id": saved_item, "candidate_id": saved_candidate},
                {"batch_item_id": flagged_item, "candidate_id": str(uuid4())},
            ]
        )
        store.tables["annotations"].append(
            {
                "id": annotation_id,
                "candidate_id": saved_candidate,
                "annotator_id": DEMO_USER_ID,
                "batch_id": batch_id,
                "status": "validated",
                "edited_text": "keep-this",
            }
        )

        import pytest

        with pytest.raises(RuntimeError, match="active batch"):
            client.rpc("claim_batch", {"p_language_pair_id": pair_id}).execute()

        client.rpc(
            "flag_source_error",
            {
                "p_batch_id": batch_id,
                "p_segment_id": flagged_segment,
                "p_flagged": True,
            },
        ).execute()

        batch = next(row for row in store.tables["batches"] if row["id"] == batch_id)
        assert batch["status"] == "completed"
        kept = next(row for row in store.tables["annotations"] if row["id"] == annotation_id)
        assert kept["status"] == "validated"
        assert kept["edited_text"] == "keep-this"
        flagged = next(row for row in store.tables["batch_items"] if row["id"] == flagged_item)
        assert flagged["source_error"] is True

        claimed = client.rpc("claim_batch", {"p_language_pair_id": pair_id}).execute().data
        assert claimed
        assert claimed != batch_id
    finally:
        reset_demo_store()


def test_migration_completes_a_batch_when_segments_are_flagged_or_annotated():
    from pathlib import Path

    sql = (
        Path(__file__).resolve().parents[1]
        / "supabase/migrations/0010_reference_error_completes_batch.sql"
    ).read_text(encoding="utf-8")
    assert "source_error" in sql
    assert "validated" in sql
    assert "rejected" in sql
    assert "SET status = 'completed'" in sql
    assert "PERFORM refresh_batch_completion" in sql
    assert "DELETE FROM annotations" not in sql
    refresh = sql.split("CREATE OR REPLACE FUNCTION refresh_batch_completion", 1)[1]
    refresh = refresh.split("CREATE OR REPLACE FUNCTION batch_segment_counts", 1)[0]
    assert "UPDATE batches" in refresh
    assert "UPDATE annotations" not in refresh
    backfill = sql.split("DO $$", 1)[1]
    assert "UPDATE annotations" not in backfill
    assert "You already have an active batch" in (
        Path(__file__).resolve().parents[1] / "supabase/migrations/0008_claim_lowest_open_batch.sql"
    ).read_text(encoding="utf-8")
