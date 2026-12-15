from app import search_service
from app.db import get_conn
from app.search_service import expand_query, ranked_cards
from app.vectors import get_store


def _insert(japanese, english):
    with get_conn() as conn:
        cur = conn.execute("INSERT INTO cards (japanese, english) VALUES (?, ?)", (japanese, english))
        conn.execute("INSERT INTO reviews (card_id, due_date) VALUES (?, '2026-01-01')", (cur.lastrowid,))
    return cur.lastrowid


def _setup():
    a = _insert("雨が降っています。", "It is raining.")
    b = _insert("雪が降るかもしれません。", "It might snow.")
    c = _insert("雨が降っています。", "It is raining.")  # duplicate sentence
    store = get_store()
    store.upsert(a, [1.0, 0.0] + [0.0] * 14)
    store.upsert(b, [0.8, 0.2] + [0.0] * 14)
    store.upsert(c, [1.0, 0.0] + [0.0] * 14)
    store.save()
    return a, b, c


def test_embed_only_orders_by_cosine_and_dedupes():
    a, b, c = _setup()
    ranked = ranked_cards("rain", use_rerank=False, query_vector=[1.0, 0.0] + [0.0] * 14)
    ids = [card.id for card, _ in ranked]
    assert ids[0] in (a, c) and b in ids
    assert len([card.japanese for card, _ in ranked]) == len({card.japanese for card, _ in ranked})


def test_rerank_order_wins_over_cosine(monkeypatch):
    a, b, c = _setup()
    # A reranker that prefers the last candidate first.
    monkeypatch.setattr(
        search_service, "rerank",
        lambda q, docs, top_n: [{"index": i, "relevance_score": 1.0 - r * 0.1}
                                for r, i in enumerate(reversed(range(len(docs))))],
    )
    ranked = ranked_cards("rain", use_rerank=True, query_vector=[1.0, 0.0] + [0.0] * 14)
    assert ranked[0][0].id == b


def test_expand_query_appends_kana_for_romaji_only():
    assert expand_query("neko") == "neko ねこ"
    assert expand_query("雨") == "雨"
