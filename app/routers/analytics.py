"""Study analytics, computed from the tables the app already keeps
(reviews, review_log). Pure SQL and arithmetic: zero API calls.

  heatmap    reviews per calendar day
  retention  share of reviews recalled, by how long since the card's
             previous review (a measured forgetting curve)
  forecast   how many cards come due on each of the next days
"""

from datetime import date, datetime, timedelta

from fastapi import APIRouter
from pydantic import BaseModel

from app.db import get_conn

router = APIRouter(prefix="/analytics", tags=["analytics"])

HEATMAP_WEEKS = 17
FORECAST_DAYS = 14
# (label, first day, last day) by whole days since the card's previous review.
RETENTION_BUCKETS = [("1 day", 1, 1), ("2-3 days", 2, 3), ("4-7 days", 4, 7), ("8-14 days", 8, 14),
                     ("15-30 days", 15, 30), ("31+ days", 31, None)]
MATURE_INTERVAL_DAYS = 21


class Totals(BaseModel):
    cards: int
    reviews: int
    recall_rate: float | None      # share of all logged reviews graded >= 3
    streak_days: int               # consecutive days with a review, ending today or yesterday
    reviewed_today: int
    due_today: int
    mature_cards: int              # SM-2 interval of 21 days or more


class DayCount(BaseModel):
    date: str
    reviews: int
    recalled: int


class RetentionBucket(BaseModel):
    label: str
    reviews: int
    recalled: int
    rate: float | None


class ForecastDay(BaseModel):
    date: str
    due: int


class Analytics(BaseModel):
    totals: Totals
    heatmap: list[DayCount]
    retention: list[RetentionBucket]
    same_day_reviews: int          # repeats within a day, left out of the retention curve
    forecast: list[ForecastDay]


def _streak(days_with_reviews: set[date], today: date) -> int:
    day = today if today in days_with_reviews else today - timedelta(days=1)
    n = 0
    while day in days_with_reviews:
        n += 1
        day -= timedelta(days=1)
    return n


@router.get("", response_model=Analytics)
def analytics():
    today = date.today()
    with get_conn() as conn:
        # graded_at is UTC; bucket by the server's local day, like due dates.
        log = conn.execute(
            "SELECT card_id, quality, graded_at, date(graded_at, 'localtime') AS day "
            "FROM review_log ORDER BY id"
        ).fetchall()
        cards = conn.execute("SELECT COUNT(*) AS n FROM cards").fetchone()["n"]
        mature = conn.execute(
            "SELECT COUNT(*) AS n FROM reviews WHERE interval_days >= ?", (MATURE_INTERVAL_DAYS,)
        ).fetchone()["n"]
        due_rows = conn.execute("SELECT due_date, COUNT(*) AS n FROM reviews GROUP BY due_date").fetchall()

    per_day: dict[str, list[int]] = {}
    for r in log:
        d = per_day.setdefault(r["day"], [0, 0])
        d[0] += 1
        d[1] += r["quality"] >= 3

    first = today - timedelta(days=today.weekday() + 7 * (HEATMAP_WEEKS - 1))  # a Monday
    heatmap = []
    day = first
    while day <= today:
        n, ok = per_day.get(day.isoformat(), (0, 0))
        heatmap.append(DayCount(date=day.isoformat(), reviews=n, recalled=ok))
        day += timedelta(days=1)

    # Measured forgetting curve: for each review after a card's first, how
    # long since its previous review, and was it recalled?
    buckets = [[0, 0] for _ in RETENTION_BUCKETS]
    same_day = 0
    last_seen: dict[int, datetime] = {}
    for r in log:
        when = datetime.strptime(r["graded_at"], "%Y-%m-%d %H:%M:%S")
        prev = last_seen.get(r["card_id"])
        last_seen[r["card_id"]] = when
        if prev is None:
            continue
        elapsed = (when - prev).days
        if elapsed < 1:
            same_day += 1
            continue
        for i, (_, lo, hi) in enumerate(RETENTION_BUCKETS):
            if elapsed >= lo and (hi is None or elapsed <= hi):
                buckets[i][0] += 1
                buckets[i][1] += r["quality"] >= 3
                break

    due_by_day: dict[str, int] = {}
    overdue = 0
    for r in due_rows:
        if r["due_date"] is None:
            continue
        if r["due_date"] <= today.isoformat():
            overdue += r["n"]
        else:
            due_by_day[r["due_date"]] = r["n"]
    forecast = [ForecastDay(date=today.isoformat(), due=overdue)] + [
        ForecastDay(date=(today + timedelta(days=i)).isoformat(),
                    due=due_by_day.get((today + timedelta(days=i)).isoformat(), 0))
        for i in range(1, FORECAST_DAYS)
    ]

    total_reviews = len(log)
    recalled = sum(r["quality"] >= 3 for r in log)
    return Analytics(
        totals=Totals(
            cards=cards,
            reviews=total_reviews,
            recall_rate=round(recalled / total_reviews, 4) if total_reviews else None,
            streak_days=_streak({date.fromisoformat(d) for d in per_day}, today),
            reviewed_today=per_day.get(today.isoformat(), (0, 0))[0],
            due_today=overdue,
            mature_cards=mature,
        ),
        heatmap=heatmap,
        retention=[
            RetentionBucket(label=label, reviews=n, recalled=ok, rate=round(ok / n, 4) if n else None)
            for (label, _, _), (n, ok) in zip(RETENTION_BUCKETS, buckets)
        ],
        same_day_reviews=same_day,
        forecast=forecast,
    )
