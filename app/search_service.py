"""Search pipeline shared by the /search endpoint and the retrieval evals:
romaji-aware query expansion -> embed -> brute-force cosine recall ->
optional rerank -> dedupe by sentence text.

Kept in one place so evals/retrieval_eval.py measures exactly the code the
app runs, with the rerank stage switchable for the embed-only comparison.
"""

from app.cohere_client import embed, rerank
from app.db import get_conn
from app.models import CardOut
from app.romaji import romaji_hint
from app.vectors import get_store

RECALL_K = 25


def expand_query(q: str) -> str:
    # Someone without a Japanese IME can type "te" and have it understood
    # as て. Appended, not substituted, so a query that's genuinely English
    # ("good", "counting people") is untouched — romaji_hint() only returns
    # kana for words that round-trip cleanly as romaji in the first place.
    hint = romaji_hint(q)
    return f"{q} {hint}" if hint else q


def _card_by_id(conn, card_id: int) -> CardOut:
    row = conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
    return CardOut.from_row(row)


def ranked_cards(
    q: str,
    use_rerank: bool = True,
    query_vector: list[float] | None = None,
) -> list[tuple[CardOut, float]]:
    """All recalled candidates in final order, deduped by sentence text.

    `query_vector` lets a caller that already embedded the expanded query
    (the evals batch every query into one embed call) skip the per-query
    embed. With use_rerank=False the order is plain cosine similarity.
    """
    expanded_q = expand_query(q)
    if query_vector is None:
        query_vector = embed([expanded_q], input_type="search_query")[0]
    candidates = get_store().top_k(query_vector, RECALL_K)
    if not candidates:
        return []

    with get_conn() as conn:
        cand_cards = {cid: _card_by_id(conn, cid) for cid, _ in candidates}

    if use_rerank:
        documents = [
            f"{cand_cards[cid].japanese} ||| {cand_cards[cid].english}" for cid, _ in candidates
        ]
        # Rank *all* recalled candidates (free — top_n only limits what's
        # returned, not the cost) so deduping by sentence text below still
        # leaves enough distinct results.
        ranked = rerank(expanded_q, documents, top_n=len(documents))
        ordered = [(candidates[r["index"]][0], r["relevance_score"]) for r in ranked]
    else:
        ordered = candidates

    # Anki decks commonly reuse one example sentence across several vocab
    # notes (different headword, same text), which would otherwise show the
    # same sentence twice in a row.
    results = []
    seen_sentences = set()
    for card_id, score in ordered:
        card = cand_cards[card_id]
        if card.japanese in seen_sentences:
            continue
        seen_sentences.add(card.japanese)
        results.append((card, score))
    return results
