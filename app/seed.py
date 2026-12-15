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

from app.config import EMBED_BATCH_SIZE, SAMPLE_DECK_PATH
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
    return key_to_id


if __name__ == "__main__":
    from app.db import init_db

    init_db()
    seeded = seed_sample_deck()
    print(f"Seeded {len(seeded)} sample cards." if seeded else "Database already has cards; nothing seeded.")
