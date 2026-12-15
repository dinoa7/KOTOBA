"""SCHEDULER=fsrs end to end through the review endpoints. The default
(sm2) path is covered by the existing review tests, which are unchanged."""

from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import config
from app.db import get_conn
from app.main import app
from app.sm2 import ReviewState, grade

client = TestClient(app)


def _card():
    with get_conn() as conn:
        cur = conn.execute("INSERT INTO cards (japanese, english) VALUES ('水を飲む。', 'I drink water.')")
        conn.execute("INSERT INTO reviews (card_id, due_date) VALUES (?, ?)", (cur.lastrowid, date.today().isoformat()))
    return cur.lastrowid


def _review_row(card_id):
    with get_conn() as conn:
        return dict(conn.execute("SELECT * FROM reviews WHERE card_id = ?", (card_id,)).fetchone())


@pytest.fixture
def fsrs_mode(monkeypatch):
    monkeypatch.setattr(config, "SCHEDULER", "fsrs")


def test_default_scheduler_is_sm2_and_response_is_unchanged():
    card_id = _card()
    body = client.post("/review/grade", json={"card_id": card_id, "quality": 4}).json()
    assert set(body) == {"card_id", "easiness", "interval_days", "repetitions", "due_date", "lapses", "review_count"}
    assert body["due_date"] == (date.today() + timedelta(days=1)).isoformat()


def test_fsrs_sets_due_date_from_stability(fsrs_mode):
    card_id = _card()
    body = client.post("/review/grade", json={"card_id": card_id, "quality": 5}).json()
    # First review rated Easy: initial stability w3 = 8.2956 days -> 8-day interval at 90%.
    assert body["scheduler"] == "fsrs" and body["fsrs"]["stability"] == pytest.approx(8.2956)
    assert body["interval_days"] == 8
    assert _review_row(card_id)["due_date"] == (date.today() + timedelta(days=8)).isoformat()


def test_fsrs_keeps_sm2_state_identical_to_pure_sm2(fsrs_mode):
    card_id = _card()
    expected = ReviewState()
    for q in (4, 5, 2, 4):
        client.post("/review/grade", json={"card_id": card_id, "quality": q})
        expected, _ = grade(expected, q)
    row = _review_row(card_id)
    assert (row["easiness"], row["interval_days"], row["repetitions"], row["lapses"]) == (
        pytest.approx(expected.easiness), expected.interval_days, expected.repetitions, expected.lapses,
    )
    assert row["total_reviews"] == 4


def test_fsrs_lapse_comes_back_tomorrow_and_history_is_replayed(fsrs_mode):
    card_id = _card()
    first = client.post("/review/grade", json={"card_id": card_id, "quality": 4}).json()
    second = client.post("/review/grade", json={"card_id": card_id, "quality": 4}).json()
    # Second grade is replayed on top of the first (same-day rule: stability can't drop on Good).
    assert second["fsrs"]["stability"] >= first["fsrs"]["stability"]
    lapse = client.post("/review/grade", json={"card_id": card_id, "quality": 0}).json()
    assert lapse["interval_days"] == 1 and lapse["fsrs"]["difficulty"] > second["fsrs"]["difficulty"]


def test_undo_under_fsrs_restores_state_and_rolls_back_history(fsrs_mode):
    card_id = _card()
    first = client.post("/review/grade", json={"card_id": card_id, "quality": 4}).json()
    before = _review_row(card_id)
    client.post("/review/grade", json={"card_id": card_id, "quality": 0})
    assert client.post("/review/undo").status_code == 200
    assert _review_row(card_id) == before
    # Re-grading after the undo gives the same FSRS answer as if the lapse never happened.
    again = client.post("/review/grade", json={"card_id": card_id, "quality": 4}).json()
    assert again["fsrs"]["stability"] >= first["fsrs"]["stability"]
    assert again["fsrs"]["difficulty"] == pytest.approx(first["fsrs"]["difficulty"], abs=0.01)


def test_stats_reports_scheduler():
    assert client.get("/api/stats").json()["scheduler"] == "sm2"


def test_scheduler_replay_scores_a_real_database_read_only(tmp_path):
    """Grade through the API, then replay that database's review_log."""
    import shutil
    import sqlite3

    from app.db import DB_PATH
    from evals.scheduler_replay import load_history, replay, synthetic_history

    card_id = _card()
    for q in (4, 5, 0):
        client.post("/review/grade", json={"card_id": card_id, "quality": q})
    # Spread the three grades over several days so later ones are scored.
    with get_conn() as conn:
        ids = [r["id"] for r in conn.execute("SELECT id FROM review_log ORDER BY id")]
        for i, log_id in enumerate(ids):
            conn.execute("UPDATE review_log SET graded_at = ? WHERE id = ?", (f"2026-03-{1 + i * 4:02d} 09:00:00", log_id))
    copy = tmp_path / "copy.db"
    shutil.copy(DB_PATH, copy)
    before = copy.read_bytes()

    result = replay(load_history(copy))
    assert result["reviews"] == 3 and result["scored_reviews"] == 2 and result["enough_data"] is False
    assert result["observed_recall"] == 0.5
    assert 0 < result["fsrs"]["mean_predicted_recall"] < 1 and 0 < result["sm2"]["mean_predicted_recall"] < 1
    assert copy.read_bytes() == before  # opened read-only
    with pytest.raises(sqlite3.OperationalError):
        conn = sqlite3.connect(f"file:{copy}?mode=ro", uri=True)
        conn.execute("DELETE FROM review_log")

    synthetic = replay(synthetic_history(cards=40, days=60))
    assert synthetic["enough_data"] and synthetic["fsrs"]["auc"] is not None


def test_metric_helpers():
    from evals.metrics import auc, calibration_rmse, log_loss

    assert auc([0.9, 0.8, 0.2], [1, 1, 0]) == 1.0
    assert auc([0.5, 0.5], [1, 0]) == 0.5 and auc([0.5], [1]) is None
    assert calibration_rmse([1.0, 0.0], [1, 0]) == 0.0
    assert log_loss([0.9, 0.1], [1, 0]) == pytest.approx(0.10536, abs=1e-4)
