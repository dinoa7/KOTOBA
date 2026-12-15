import json

from fastapi.testclient import TestClient

from app.cohere_client import ngram_embedding
from app.demo_responses import demo_chat_response
from app.drill_service import known_vocabulary
from app.main import app
from app.models import Breakdown, ExampleSentence
from app.db import get_conn
from app.seed import card_count, load_sample_cards, seed_sample_deck

client = TestClient(app)


def test_sample_deck_is_well_formed():
    cards = load_sample_cards()
    assert len(cards) == 60
    assert len({c["key"] for c in cards}) == 60
    for c in cards:
        assert c["japanese"] and c["english"] and c["reading"] and c["headword"]
        assert "<b>" in c["highlight"]


def test_seed_loads_deck_once_and_unlocks_drills():
    ids = seed_sample_deck()
    assert len(ids) == 60 and card_count() == 60
    assert seed_sample_deck() == {}  # never touches a non-empty collection
    assert card_count() == 60
    assert len(known_vocabulary()) == 60
    assert len(client.get("/review/due").json()) == 60
    resp = client.post("/drill", json={"grammar_point": "te-form", "count": 1})
    assert resp.status_code == 200


def test_ngram_embedding_matches_shared_text():
    def cos(a, b):
        va, vb = ngram_embedding(a), ngram_embedding(b)
        dot = sum(x * y for x, y in zip(va, vb))
        return dot / (sum(x * x for x in va) ** 0.5 * sum(y * y for y in vb) ** 0.5)

    doc = "雨が降っています。 ||| It is raining."
    assert cos(doc, "rain") > 0
    assert cos(doc, "雨") > 0
    assert cos(doc, "cat") == 0


def test_demo_responses_validate_against_real_contracts():
    seed_sample_deck()
    bd = Breakdown.model_validate_json(demo_chat_response("雨が降っています。"))
    assert bd.english == "It is raining." and bd.breakdown[0].token == "雨"
    ex = ExampleSentence.model_validate_json(demo_chat_response("食べる"))
    assert "食べ" in ex.japanese
    drill = json.loads(demo_chat_response(
        "Generate 2 new Japanese sentences practicing te-request. You may ONLY use words from this list: 橋"
    ))
    assert len(drill) == 2 and all(Breakdown.model_validate(d) for d in drill)
    unknown = Breakdown.model_validate_json(demo_chat_response("知らない文。"))
    assert "demo" in unknown.english


def test_stats_reports_mode_flags():
    stats = client.get("/api/stats").json()
    assert stats["mock"] is True and stats["demo"] is False


def test_demo_drill_picks_sentences_that_fit_the_grammar_point():
    seed_sample_deck()
    for grammar_point, must_contain in [("て-form request", "てください"), ("comparisons with より", "より"),
                                        ("te-request", "てください")]:
        drill = json.loads(demo_chat_response(
            f"Generate 3 new Japanese sentences practicing {grammar_point}. You may ONLY use words from this list: 橋"
        ))
        hits = [d for d in drill if must_contain in d["japanese"]]
        assert len(drill) == 3 and len(hits) >= 2, (grammar_point, [d["japanese"] for d in drill])


def test_sample_history_is_only_seeded_in_demo_mode(monkeypatch):
    from app import seed

    seed_sample_deck()  # MOCK, not DEMO
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM review_log").fetchone()["n"] == 0


def test_demo_history_feeds_analytics_and_undo_leaves_cards_intact(monkeypatch):
    from app import seed

    monkeypatch.setattr(seed, "DEMO", True)
    ids = seed_sample_deck()
    body = client.get("/analytics").json()
    assert body["totals"]["reviews"] > 100 and 0.5 < body["totals"]["recall_rate"] < 1
    assert sum(b["reviews"] for b in body["retention"]) > 50
    with get_conn() as conn:
        last = conn.execute("SELECT card_id FROM review_log ORDER BY id DESC LIMIT 1").fetchone()["card_id"]
        before = dict(conn.execute("SELECT * FROM reviews WHERE card_id = ?", (last,)).fetchone())
    assert client.post("/review/undo").status_code == 200
    with get_conn() as conn:
        after = dict(conn.execute("SELECT * FROM reviews WHERE card_id = ?", (last,)).fetchone())
    # Only the due date may differ (the demo spreads due dates for the forecast).
    before.pop("due_date"), after.pop("due_date")
    assert before == after and len(ids) == 60
