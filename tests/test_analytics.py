from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app import cohere_client
from app.db import get_conn
from app.main import app
from app.routers.analytics import FORECAST_DAYS, HEATMAP_WEEKS, _streak

client = TestClient(app)


def _card(due_in_days=0, interval=0):
    with get_conn() as conn:
        cur = conn.execute("INSERT INTO cards (japanese, english) VALUES ('水を飲む。', 'I drink water.')")
        conn.execute(
            "INSERT INTO reviews (card_id, due_date, interval_days) VALUES (?, ?, ?)",
            (cur.lastrowid, (date.today() + timedelta(days=due_in_days)).isoformat(), interval),
        )
    return cur.lastrowid


def _log(card_id, quality, days_ago, hour=12):
    # Midday local time, stored as UTC like SQLite's CURRENT_TIMESTAMP.
    local = datetime.combine(date.today() - timedelta(days=days_ago), datetime.min.time()).replace(hour=hour)
    utc = local.astimezone().astimezone(timezone.utc)
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO review_log (card_id, quality, graded_at) VALUES (?, ?, ?)",
            (card_id, quality, utc.strftime("%Y-%m-%d %H:%M:%S")),
        )


def test_empty_database_returns_zeroes_not_errors():
    body = client.get("/analytics").json()
    assert body["totals"] == {
        "cards": 0, "reviews": 0, "recall_rate": None, "streak_days": 0,
        "reviewed_today": 0, "due_today": 0, "mature_cards": 0,
    }
    assert all(b["rate"] is None for b in body["retention"])
    assert len(body["forecast"]) == FORECAST_DAYS and sum(f["due"] for f in body["forecast"]) == 0


def test_heatmap_covers_17_weeks_ending_today_and_counts_by_day():
    card = _card()
    _log(card, 4, days_ago=0)
    _log(card, 0, days_ago=0, hour=13)
    _log(card, 5, days_ago=3)
    heatmap = client.get("/analytics").json()["heatmap"]
    assert heatmap[-1] == {"date": date.today().isoformat(), "reviews": 2, "recalled": 1}
    assert date.fromisoformat(heatmap[0]["date"]).weekday() == 0  # starts on a Monday
    assert 7 * (HEATMAP_WEEKS - 1) < len(heatmap) <= 7 * HEATMAP_WEEKS
    by_date = {d["date"]: d["reviews"] for d in heatmap}
    assert by_date[(date.today() - timedelta(days=3)).isoformat()] == 1


def test_retention_buckets_by_gap_and_skips_first_and_same_day_reviews():
    a, b = _card(), _card()
    _log(a, 4, days_ago=20)       # first review of a: not scored
    _log(a, 4, days_ago=19)       # 1 day gap, recalled
    _log(a, 0, days_ago=14)       # 5 day gap, forgotten
    _log(a, 5, days_ago=14, hour=13)  # same day: not scored
    _log(b, 4, days_ago=10)       # first review of b
    _log(b, 3, days_ago=4)        # 6 day gap, recalled
    body = client.get("/analytics").json()
    buckets = {x["label"]: x for x in body["retention"]}
    assert buckets["1 day"] == {"label": "1 day", "reviews": 1, "recalled": 1, "rate": 1.0}
    assert buckets["4-7 days"] == {"label": "4-7 days", "reviews": 2, "recalled": 1, "rate": 0.5}
    assert buckets["31+ days"]["rate"] is None
    assert body["same_day_reviews"] == 1
    assert body["totals"]["reviews"] == 6 and body["totals"]["recall_rate"] == round(5 / 6, 4)


def test_forecast_lumps_overdue_into_today_and_counts_future_days():
    _card(due_in_days=-5)
    _card(due_in_days=0)
    _card(due_in_days=2)
    _card(due_in_days=2)
    _card(due_in_days=40, interval=40)   # beyond the window, but mature
    body = client.get("/analytics").json()
    due = [f["due"] for f in body["forecast"]]
    assert due[0] == 2 and due[2] == 2 and sum(due) == 4
    assert body["totals"]["due_today"] == 2 and body["totals"]["mature_cards"] == 1


def test_streak_counts_back_from_today_or_yesterday():
    today = date(2026, 12, 15)
    d = lambda n: today - timedelta(days=n)  # noqa: E731
    assert _streak({d(0), d(1), d(2)}, today) == 3
    assert _streak({d(1), d(2)}, today) == 2       # not broken until today ends
    assert _streak({d(2), d(3)}, today) == 0
    assert _streak(set(), today) == 0


def test_analytics_reflects_grades_made_through_the_api_and_makes_no_api_calls(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("analytics must not call the API")

    for fn in ("chat", "embed", "rerank"):
        monkeypatch.setattr(cohere_client, fn, boom)
    card = _card()
    client.post("/review/grade", json={"card_id": card, "quality": 5})
    totals = client.get("/analytics").json()["totals"]
    assert totals["reviews"] == 1 and totals["reviewed_today"] == 1 and totals["streak_days"] == 1
    client.post("/review/undo")
    assert client.get("/analytics").json()["totals"]["reviews"] == 0
