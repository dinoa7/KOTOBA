"""Stand-in Command A answers for DEMO=1 (the hosted demo, no API key).

The test-suite MOCK fixture answers every prompt with the same canned
sentence, which would look broken to someone clicking around a demo. Here
the answers are built from the card data already in the database, and every
one says plainly that it is a demo answer, not model output. The JSON shapes
are the same strict contracts the real prompts ask for, so the responses go
through the normal Pydantic validation path.
"""

import json
import re

from app.db import get_conn

DEMO_NOTE = "Demo mode: sample answer built from the deck. Run locally with a Cohere key for a full breakdown."

_DRILL_RE = re.compile(r"^Generate (\d+) new Japanese sentences practicing (.+?)\. You may ONLY use")


def _card_breakdown(row, grammar_points: list[str]) -> dict:
    headword = row["headword"] or row["japanese"]
    return {
        "japanese": row["japanese"],
        "hiragana": row["reading"] or row["japanese"],
        "english": row["english"],
        "breakdown": [
            {
                "token": headword,
                "reading": row["word_reading"] or "",
                "dictionary_form": headword,
                "part_of_speech": "target word",
                "meaning": row["word_meaning"] or row["english"],
                "grammar_note": DEMO_NOTE,
            }
        ],
        "grammar_points": grammar_points,
    }


def _generic(text: str) -> dict:
    return {
        "japanese": text,
        "hiragana": text,
        "english": "(demo mode: no translation without an API key)",
        "breakdown": [
            {
                "token": text,
                "reading": "",
                "dictionary_form": text,
                "part_of_speech": "demo",
                "meaning": "(demo mode)",
                "grammar_note": DEMO_NOTE,
            }
        ],
        "grammar_points": [],
    }


def _pick_for_grammar_point(rows, grammar_point: str, count: int) -> list:
    """Known cards that best fit the grammar point: its kana must appear in
    the sentence (て for "て-form request", より for comparisons), and its
    English words are matched against the card's tags. Cards that fit come
    first, in deck order; the rest only fill a short list."""
    gp = grammar_point.lower()
    kana_runs = re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]+", gp)
    words = {w for w in re.findall(r"[a-z]+", gp) if len(w) > 2 and w != "form"}

    def score(row) -> int:
        tag_words = set(re.findall(r"[a-z]+", (row["tags"] or "").lower()))
        return 2 * len(words & tag_words) + sum(run in row["japanese"] for run in kana_runs)

    ranked = sorted(rows, key=lambda r: (-score(r), r["id"]))
    return ranked[:count]


def demo_chat_response(user_message: str) -> str:
    # Retry prompts repeat the original message first; only that part matters.
    first_line = user_message.split("\n", 1)[0].strip()

    drill = _DRILL_RE.match(first_line)
    if drill:
        count, grammar_point = int(drill.group(1)), drill.group(2)
        with get_conn() as conn:
            known = conn.execute(
                "SELECT c.* FROM cards c JOIN reviews r ON r.card_id = c.id "
                "WHERE r.repetitions >= 2 ORDER BY c.id"
            ).fetchall()
        rows = _pick_for_grammar_point(known, grammar_point, count)
        label = f"{grammar_point} (demo: sentence taken from your deck, not generated)"
        return json.dumps([_card_breakdown(r, [label]) for r in rows], ensure_ascii=False)

    with get_conn() as conn:
        row = conn.execute("SELECT * FROM cards WHERE japanese = ?", (first_line,)).fetchone()
        if row is None:
            # Example requests send a single dictionary-form word.
            row = conn.execute(
                "SELECT * FROM cards WHERE headword = ? ORDER BY id LIMIT 1", (first_line,)
            ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT * FROM cards WHERE japanese LIKE ? ORDER BY id LIMIT 1", (f"%{first_line}%",)
            ).fetchone()
    if row is None:
        return json.dumps(_generic(first_line), ensure_ascii=False)
    return json.dumps(_card_breakdown(row, []), ensure_ascii=False)
