from datetime import date, datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException

from app import config
from app.db import get_conn
from app.fsrs import FSRS, rating_from_quality
from app.models import CardOut, RecentReview, ReviewGrade
from app.sm2 import ReviewState, grade

router = APIRouter(prefix="/review", tags=["review"])


@router.get("/due", response_model=list[CardOut])
def due_cards():
    today = date.today().isoformat()
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT c.*, r.total_reviews AS review_count FROM cards c
            JOIN reviews r ON r.card_id = c.id
            WHERE r.due_date <= ?
            ORDER BY r.due_date
            """,
            (today,),
        ).fetchall()
    return [CardOut.from_row(r) for r in rows]


@router.post("/grade")
def grade_card(payload: ReviewGrade):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM reviews WHERE card_id = ?", (payload.card_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="no review state for card")

        state = ReviewState(
            easiness=row["easiness"],
            interval_days=row["interval_days"],
            repetitions=row["repetitions"],
            lapses=row["lapses"],
        )
        new_state, due_date = grade(state, payload.quality)
        total_reviews = row["total_reviews"] + 1

        # SCHEDULER=fsrs: SM-2 state above is still computed and stored (so
        # switching back is lossless and undo works unchanged); only the due
        # date comes from FSRS instead.
        fsrs_info = None
        if config.SCHEDULER == "fsrs":
            fsrs_info = _fsrs_schedule(conn, payload.card_id, payload.quality)
            due_date = date.today() + timedelta(days=fsrs_info["interval_days"])

        conn.execute(
            """
            INSERT INTO review_log (card_id, quality, prev_easiness, prev_interval_days,
                prev_repetitions, prev_due_date, prev_lapses, prev_total_reviews)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payload.card_id,
                payload.quality,
                row["easiness"],
                row["interval_days"],
                row["repetitions"],
                row["due_date"],
                row["lapses"],
                row["total_reviews"],
            ),
        )

        conn.execute(
            """
            UPDATE reviews SET easiness = ?, interval_days = ?, repetitions = ?,
                due_date = ?, lapses = ?, total_reviews = ? WHERE card_id = ?
            """,
            (
                new_state.easiness,
                new_state.interval_days,
                new_state.repetitions,
                due_date.isoformat(),
                new_state.lapses,
                total_reviews,
                payload.card_id,
            ),
        )

    result = {
        "card_id": payload.card_id,
        "easiness": new_state.easiness,
        "interval_days": new_state.interval_days,
        "repetitions": new_state.repetitions,
        "due_date": due_date.isoformat(),
        "lapses": new_state.lapses,
        "review_count": total_reviews,
    }
    if fsrs_info is not None:
        result["scheduler"] = "fsrs"
        result["interval_days"] = fsrs_info["interval_days"]
        result["fsrs"] = fsrs_info
    return result


def parse_graded_at(value: str) -> datetime:
    """SQLite CURRENT_TIMESTAMP: 'YYYY-MM-DD HH:MM:SS', UTC, no offset."""
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def _fsrs_schedule(conn, card_id: int, quality: int) -> dict:
    """FSRS state for a card after this grade. The state is not stored: it is
    rebuilt by replaying the card's rows in review_log, which already holds
    every grade and its timestamp. That means no schema change, and undo
    (which deletes the log row) rolls FSRS back for free. Reviews made
    before review_log existed are not replayed; FSRS then treats the first
    logged grade as the card's first review.
    """
    history = [
        (rating_from_quality(r["quality"]), parse_graded_at(r["graded_at"]))
        for r in conn.execute(
            "SELECT quality, graded_at FROM review_log WHERE card_id = ? ORDER BY id", (card_id,)
        )
    ]
    scheduler = FSRS(desired_retention=config.FSRS_RETENTION)
    state = scheduler.replay(history)
    state = scheduler.review(state, rating_from_quality(quality), datetime.now(timezone.utc))
    return {
        "stability": round(state.stability, 4),
        "difficulty": round(state.difficulty, 4),
        "interval_days": scheduler.interval_days(state.stability),
        "desired_retention": config.FSRS_RETENTION,
    }


@router.get("/recent", response_model=list[RecentReview])
def recent_reviews(limit: int = 20):
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT c.*, r.total_reviews AS review_count,
                rl.quality AS log_quality, rl.graded_at AS log_graded_at
            FROM review_log rl
            JOIN cards c ON c.id = rl.card_id
            JOIN reviews r ON r.card_id = c.id
            ORDER BY rl.id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [
        RecentReview(card=CardOut.from_row(r), quality=r["log_quality"], graded_at=r["log_graded_at"])
        for r in rows
    ]


@router.post("/undo")
def undo_last_grade():
    with get_conn() as conn:
        log_row = conn.execute(
            "SELECT * FROM review_log ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if log_row is None:
            raise HTTPException(status_code=404, detail="nothing to undo")

        conn.execute(
            """
            UPDATE reviews SET easiness = ?, interval_days = ?, repetitions = ?,
                due_date = ?, lapses = ?, total_reviews = ? WHERE card_id = ?
            """,
            (
                log_row["prev_easiness"],
                log_row["prev_interval_days"],
                log_row["prev_repetitions"],
                log_row["prev_due_date"],
                log_row["prev_lapses"],
                log_row["prev_total_reviews"],
                log_row["card_id"],
            ),
        )
        conn.execute("DELETE FROM review_log WHERE id = ?", (log_row["id"],))

    return {"card_id": log_row["card_id"], "review_count": log_row["prev_total_reviews"]}
