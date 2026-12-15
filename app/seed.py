"""Load the bundled sample deck (samples/sample_deck.json) into an empty
database, so a fresh install or the hosted demo has something to review,
search and drill without importing an Anki deck first.

Runs automatically at startup when SEED_SAMPLE_DECK=1, and only when the
cards table is empty, so it never touches a real collection. Run it by hand
with `python -m app.seed`. With a real key that costs one embed call; in
MOCK/DEMO mode it costs nothing.
"""

import json
from datetime import date
from pathlib import Path

from app.config import DEMO, EMBED_BATCH_SIZE, SAMPLE_DECK_PATH
from app.cohere_client import embed
from app.db import get_conn
from app.routers.cards import _insert_batch
from app.vectors import get_store

# Every sample card starts as "reviewed twice", so drills have known
# vocabulary to draw from (drill_service needs repetitions >= 2).
SEED_REPETITIONS = 2


def load_sample_cards(path: Path = SAMPLE_DECK_PATH) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["cards"]


def card_count() -> int:
    with get_conn() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM cards").fetchone()["n"]


def seed_sample_deck(path: Path = SAMPLE_DECK_PATH) -> dict[str, int]:
    """Insert and embed the sample deck. Returns {sample key: card id}.

    Does nothing (returns {}) if the database already has cards.
    """
    if card_count() > 0:
        return {}

    cards = load_sample_cards(path)
    store = get_store()
    key_to_id: dict[str, int] = {}
    today = date.today().isoformat()
    for start in range(0, len(cards), EMBED_BATCH_SIZE):
        batch = cards[start : start + EMBED_BATCH_SIZE]
        vectors = embed(
            [f"{c['japanese']} ||| {c['english']}" for c in batch],
            input_type="search_document",
        )
        rows = [
            {
                "japanese": c["japanese"],
                "reading": c.get("reading"),
                "english": c["english"],
                "tags": c.get("tags", "sample"),
                "headword": c.get("headword", ""),
                "word_reading": c.get("word_reading", ""),
                "word_meaning": c.get("word_meaning", ""),
                "highlight": c.get("highlight"),
                "audio_path": None,
                "image_path": None,
            }
            for c in batch
        ]
        ids = _insert_batch(rows)
        with get_conn() as conn:
            for c, card_id in zip(batch, ids):
                conn.execute(
                    "UPDATE reviews SET repetitions = ?, lapses = ?, interval_days = 6, "
                    "total_reviews = ?, due_date = ? WHERE card_id = ?",
                    (SEED_REPETITIONS, c.get("lapses", 0),
                     SEED_REPETITIONS + c.get("lapses", 0), today, card_id),
                )
        for card_id, vec in zip(ids, vectors):
            store.upsert(card_id, vec)
        store.save()
        key_to_id.update({c["key"]: card_id for c, card_id in zip(batch, ids)})
    if DEMO:
        _seed_demo_history(cards, key_to_id)
    return key_to_id


def _seed_demo_history(cards: list[dict], key_to_id: dict[str, int]) -> None:
    """Demo mode only: a made-up, deterministic review history for the
    sample deck, so the Recent and Stats tabs have something to show. It is
    never written outside DEMO=1, so it can't leak into a real collection
    or into the scheduler replay of real data.

    Each row's "previous state" snapshot equals the card's seeded state, so
    pressing Back on one of these rows changes nothing about the card.
    """
    import random
    from datetime import datetime, timedelta, timezone

    rng = random.Random(20261215)
    now = datetime.now(timezone.utc).replace(microsecond=0)
    rows = []
    for c in cards:
        card_id = key_to_id[c["key"]]
        lapses = c.get("lapses", 0)
        state = (2.5, 6, SEED_REPETITIONS, date.today().isoformat(), lapses, SEED_REPETITIONS + lapses)
        when = now - timedelta(days=rng.randint(38, 75), hours=rng.randint(0, 10))
        gap = 1
        for i in range(rng.randint(4, 7)):
            # Longer gaps are forgotten more often; cards with seeded lapses more so.
            p_recall = max(0.45, 0.97 - 0.012 * gap - 0.05 * lapses) if i else 0.8
            quality = rng.choice([4, 4, 5, 3]) if rng.random() < p_recall else rng.choice([0, 2])
            rows.append((card_id, quality, *state, when.strftime("%Y-%m-%d %H:%M:%S")))
            gap = rng.choice([1, 2, 3]) if quality < 3 else min(30, round(gap * rng.uniform(1.8, 2.6)) + 1)
            when += timedelta(days=gap, minutes=rng.randint(0, 90))
            if when >= now:
                break
    rows.sort(key=lambda r: r[-1])
    with get_conn() as conn:
        conn.executemany(
            "INSERT INTO review_log (card_id, quality, prev_easiness, prev_interval_days, prev_repetitions, "
            "prev_due_date, prev_lapses, prev_total_reviews, graded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            rows,
        )
        # Spread due dates so the forecast isn't one bar: about half due now.
        for c in cards:
            offset = rng.choice([0, 0, 0, 0, 1, 2, 3, 4, 6, 8, 11])
            conn.execute(
                "UPDATE reviews SET due_date = ? WHERE card_id = ?",
                ((date.today() + timedelta(days=offset)).isoformat(), key_to_id[c["key"]]),
            )


if __name__ == "__main__":
    from app.db import init_db

    init_db()
    seeded = seed_sample_deck()
    print(f"Seeded {len(seeded)} sample cards." if seeded else "Database already has cards; nothing seeded.")
