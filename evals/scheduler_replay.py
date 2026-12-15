"""Scheduler eval: replay a real review history through SM-2 and FSRS and
score how well each one predicted what happened.

For every review of a card after its first, each scheduler is asked, using
only that card's earlier reviews: "what is the chance this card is
remembered right now?" The answer is scored against what the learner
actually did (quality >= 3 counts as remembered).

  FSRS   predicts recall directly: R = retrievability(stability, days elapsed).
  SM-2   has no probability model, so it gets the standard conversion used
         in FSRS benchmarks: its interval is treated as the point where
         recall is 90%, giving R = 0.9 ** (days elapsed / interval).

Metrics: log loss and calibration RMSE (lower is better), AUC (higher is
better). Reviews less than a day after the previous one are left out of
the scores, as in the FSRS benchmark: they measure short-term memory, which
neither algorithm schedules. They still update each scheduler's state.

  python -m evals.scheduler_replay                       # your data/kotoba.db, opened read-only
  python -m evals.scheduler_replay --db path/to/kotoba.db
  python -m evals.scheduler_replay --synthetic           # simulated learner: pipeline check only

No API calls. The database is opened read-only and never modified.
"""

import argparse
import json
import random
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.fsrs import FSRS, rating_from_quality
from app.sm2 import ReviewState, grade
from evals.common import REPO_ROOT, RESULTS_DIR
from evals.metrics import auc, calibration_rmse, log_loss, mean

MIN_SCORED = 30


def load_history(db_path: Path) -> dict[int, list[tuple[int, datetime]]]:
    """{card_id: [(quality, graded_at), ...]} in review order, read-only."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT card_id, quality, graded_at FROM review_log ORDER BY id").fetchall()
    finally:
        conn.close()
    history: dict[int, list[tuple[int, datetime]]] = {}
    for card_id, quality, graded_at in rows:
        when = datetime.strptime(graded_at, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        history.setdefault(card_id, []).append((quality, when))
    return history


def synthetic_history(cards: int = 300, days: int = 120, seed: int = 11) -> dict[int, list[tuple[int, datetime]]]:
    """A simulated learner, so the eval can run with no real data. Memory
    here follows a plain exponential forgetting curve whose half-life grows
    on success: deliberately neither SM-2's nor FSRS's own model. The
    learner studies on an SM-2 schedule but is often late. Numbers from
    this are a check that the pipeline runs, not a result.
    """
    rng = random.Random(seed)
    start = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
    history: dict[int, list[tuple[int, datetime]]] = {}
    for card_id in range(1, cards + 1):
        ease = rng.uniform(0.6, 1.6)          # per-card: how easily this card sticks
        half_life = rng.uniform(2.0, 8.0) * ease
        state, last = ReviewState(), None
        now = start + timedelta(days=rng.randint(0, 30), minutes=rng.randint(0, 600))
        log = []
        while now < start + timedelta(days=days):
            elapsed = (now - last).total_seconds() / 86400 if last else None
            p = 1.0 if elapsed is None else 0.5 ** (elapsed / half_life)
            remembered = rng.random() < (0.75 if elapsed is None else p)
            quality = rng.choice([4, 4, 5, 3]) if remembered else rng.choice([0, 2])
            log.append((quality, now))
            half_life = half_life * rng.uniform(1.6, 2.6) * ease ** 0.3 if remembered else max(1.0, half_life * 0.5)
            state, _ = grade(state, quality, today=now.date())
            last = now
            late = rng.choice([0, 0, 0, 1, 2, 5])  # days late
            now = now + timedelta(days=state.interval_days + late, minutes=rng.randint(0, 180))
        history[card_id] = log
    return history


def replay(history: dict[int, list[tuple[int, datetime]]], retention: float = 0.9) -> dict:
    fsrs = FSRS(desired_retention=retention)
    preds = {"sm2": [], "fsrs": []}
    outcomes: list[int] = []
    next_intervals = {"sm2": [], "fsrs": []}
    total = same_day = 0

    for reviews in history.values():
        sm2_state, fsrs_state, last = ReviewState(), None, None
        for quality, when in reviews:
            total += 1
            if last is not None:
                elapsed = (when - last).days
                if elapsed >= 1:
                    preds["fsrs"].append(fsrs.retrievability(fsrs_state.stability, elapsed))
                    preds["sm2"].append(0.9 ** (elapsed / max(sm2_state.interval_days, 1)))
                    outcomes.append(1 if quality >= 3 else 0)
                else:
                    same_day += 1
            sm2_state, _ = grade(sm2_state, quality, today=when.date())
            fsrs_state = fsrs.review(fsrs_state, rating_from_quality(quality), when)
            last = when
            next_intervals["sm2"].append(sm2_state.interval_days)
            next_intervals["fsrs"].append(fsrs.interval_days(fsrs_state.stability))

    def score(name: str) -> dict:
        a = auc(preds[name], outcomes)
        return {
            "log_loss": round(log_loss(preds[name], outcomes), 4) if outcomes else None,
            "calibration_rmse": round(calibration_rmse(preds[name], outcomes), 4) if outcomes else None,
            "auc": round(a, 4) if a is not None else None,
            "mean_predicted_recall": round(mean(preds[name]), 4) if outcomes else None,
            "mean_next_interval_days": round(mean([float(x) for x in next_intervals[name]]), 2),
        }

    return {
        "cards": len(history),
        "reviews": total,
        "same_day_reviews_not_scored": same_day,
        "scored_reviews": len(outcomes),
        "observed_recall": round(mean([float(y) for y in outcomes]), 4) if outcomes else None,
        "enough_data": len(outcomes) >= MIN_SCORED,
        "fsrs_desired_retention": retention,
        "sm2": score("sm2"),
        "fsrs": score("fsrs"),
    }


def markdown(result: dict, source: str) -> str:
    lines = [f"# Scheduler replay: SM-2 vs FSRS ({source})", ""]
    if source == "synthetic":
        lines += ["Simulated learner. This checks that the replay runs; it is not a result about real studying.", ""]
    lines += [
        f"{result['cards']} cards, {result['reviews']} reviews. {result['scored_reviews']} scored "
        f"(not scored: each card's first review and {result['same_day_reviews_not_scored']} same-day repeats). "
        f"Observed recall on scored reviews: {result['observed_recall']}.",
        "",
    ]
    if not result["enough_data"]:
        lines += [
            f"Fewer than {MIN_SCORED} scored reviews: too little history for these numbers to mean much. "
            "Keep reviewing across several days and run this again.",
            "",
        ]
    lines += [
        "| Scheduler | Log loss (lower is better) | Calibration RMSE (lower) | AUC (higher) | Mean predicted recall | Mean next interval (days) |",
        "|---|---|---|---|---|---|",
    ]
    for name, label in (("sm2", "SM-2"), ("fsrs", "FSRS-6 (default parameters)")):
        s = result[name]
        lines.append(
            f"| {label} | {s['log_loss']} | {s['calibration_rmse']} | {s['auc']} | "
            f"{s['mean_predicted_recall']} | {s['mean_next_interval_days']} |"
        )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", type=Path, default=REPO_ROOT / "data" / "kotoba.db")
    ap.add_argument("--synthetic", action="store_true", help="use a simulated learner instead of a database")
    ap.add_argument("--retention", type=float, default=0.9)
    args = ap.parse_args()

    if args.synthetic:
        source, history = "synthetic", synthetic_history()
    else:
        if not args.db.exists():
            raise SystemExit(f"No database at {args.db}. Pass --db, or --synthetic for a simulated run.")
        source, history = "review log", load_history(args.db)
    result = replay(history, args.retention)
    md = markdown(result, source)
    name = "synthetic" if args.synthetic else "live"
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / f"{name}_scheduler_replay.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    (RESULTS_DIR / f"{name}_scheduler_replay.md").write_text(md, encoding="utf-8")
    print(md)
    print(f"Wrote {RESULTS_DIR / f'{name}_scheduler_replay.md'}")
