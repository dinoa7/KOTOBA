"""Retrieval eval: recall@10 and MRR for KOTOBA search over a labeled query
set, comparing three rankers on the same sample deck:

  1. lexical baseline  character n-gram cosine, no API (always runs locally)
  2. embed only        embed-v4.0 cosine top-k (the /search recall stage)
  3. embed + rerank    the full /search pipeline (rerank-v4.0-pro on top 25)

Rows 2 and 3 call app.search_service.ranked_cards, the same function the
/search endpoint uses, so the numbers describe the code the app runs.

  python -m evals.retrieval_eval            # offline: no key, no network
  python -m evals.retrieval_eval --live     # real Cohere calls

Live cost: 2 embed calls (deck + all queries in one batch) plus one rerank
call per query (56), about 58 of a trial key's 1,000 calls a month. Trial
keys allow 10 rerank calls a minute, so --live waits between rerank calls
(--rerank-interval, default 6.5s): a full live run takes about 6 minutes.
"""

import argparse
import json
import time

from evals.common import REPO_ROOT, configure, write_results

K = 10
QUERIES_PATH = REPO_ROOT / "evals" / "queries.json"


def _score(rankings: dict[str, list[list[str]]], queries: list[dict]) -> dict:
    from evals.metrics import mean, recall_at_k, reciprocal_rank

    out = {}
    for name, ranked_lists in rankings.items():
        per_lang: dict[str, dict[str, list[float]]] = {}
        rows = []
        for q, ranked in zip(queries, ranked_lists):
            rel = set(q["relevant"])
            r = recall_at_k(ranked, rel, K)
            rr = reciprocal_rank(ranked, rel)
            rows.append({"query": q["query"], f"recall@{K}": r, "rr": rr, "top3": ranked[:3]})
            for lang in ("all", q["lang"]):
                bucket = per_lang.setdefault(lang, {"recall": [], "rr": []})
                bucket["recall"].append(r)
                bucket["rr"].append(rr)
        out[name] = {
            "summary": {
                lang: {f"recall@{K}": round(mean(v["recall"]), 3), "mrr": round(mean(v["rr"]), 3), "n": len(v["rr"])}
                for lang, v in per_lang.items()
            },
            "per_query": rows,
        }
    return out


def run(live: bool, rerank_interval: float) -> dict:
    mode = configure(live, offline_embeddings="demo")

    import numpy as np

    from app import cohere_client
    from app.config import EMBED_MODEL, RERANK_MODEL
    from app.db import get_conn, init_db
    from app.search_service import expand_query, ranked_cards
    from app.seed import load_sample_cards, seed_sample_deck

    init_db()
    key_to_id = seed_sample_deck()
    id_to_key = {v: k for k, v in key_to_id.items()}
    queries = json.loads(QUERIES_PATH.read_text(encoding="utf-8"))["queries"]
    expanded = [expand_query(q["query"]) for q in queries]

    # 1. Lexical baseline, computed directly with numpy (no store, no API).
    cards = load_sample_cards()
    doc_mat = np.array([cohere_client.ngram_embedding(f"{c['japanese']} ||| {c['english']}") for c in cards])
    doc_mat /= np.linalg.norm(doc_mat, axis=1, keepdims=True)
    lexical = []
    for text in expanded:
        qv = np.array(cohere_client.ngram_embedding(text))
        sims = doc_mat @ (qv / np.linalg.norm(qv))
        order = np.argsort(-sims, kind="stable")
        lexical.append([cards[i]["key"] for i in order if sims[i] > 0])

    # 2 + 3. The app's own search pipeline. All queries embedded in one call.
    query_vectors = cohere_client.embed(expanded, input_type="search_query")
    embed_only, embed_rerank = [], []
    started = time.monotonic()
    for i, (q, vec) in enumerate(zip(queries, query_vectors)):
        embed_only.append([id_to_key[c.id] for c, _ in ranked_cards(q["query"], use_rerank=False, query_vector=vec)])
        if live and i > 0:
            time.sleep(rerank_interval)
        embed_rerank.append([id_to_key[c.id] for c, _ in ranked_cards(q["query"], use_rerank=True, query_vector=vec)])
    elapsed = time.monotonic() - started

    rankings = {"lexical baseline (char n-gram, no API)": lexical}
    if live:
        rankings[f"embed only: {EMBED_MODEL}"] = embed_only
        rankings[f"embed + rerank: {RERANK_MODEL}"] = embed_rerank
    # Offline, rows 2 and 3 run on local stand-ins, so their scores mean
    # nothing; only check that the pipeline ranked every query.
    pipeline_ok = len(embed_only) == len(embed_rerank) == len(queries) and all(embed_rerank)
    scores = _score(rankings, queries)
    with get_conn() as conn:
        api_calls = conn.execute("SELECT COUNT(*) AS n FROM api_log").fetchone()["n"]

    payload = {
        "mode": mode,
        "deck_cards": len(cards),
        "queries": len(queries),
        "k": K,
        "recall_candidates": 25,
        "api_calls_logged": api_calls,
        "pipeline_seconds": round(elapsed, 1),
        "pipeline_check": "passed" if pipeline_ok else "failed",
        "results": scores,
    }
    md = _markdown(payload)
    json_path, md_path = write_results("retrieval", mode, payload, md)
    print(md)
    if payload["pipeline_check"] != "passed":
        raise SystemExit("search pipeline check failed")
    print(f"Wrote {json_path} and {md_path}")
    return payload


def _markdown(p: dict) -> str:
    langs = ["all", "en", "ja", "romaji"]
    recall_key = f"recall@{p['k']}"
    lines = [
        f"# Retrieval eval ({p['mode']})",
        "",
        f"{p['queries']} labeled queries over the {p['deck_cards']}-card sample deck. "
        f"Recall@{p['k']} and MRR, higher is better. API calls logged: {p['api_calls_logged']}.",
        "",
    ]
    if p["mode"] != "live":
        lines += [
            "Offline run: only the lexical baseline is a real measurement. The Cohere rows need "
            "`--live`; offline, every query still went through the app's search pipeline (with and "
            f"without rerank) on local stand-ins as a check that it runs: {p['pipeline_check']}.",
            "",
        ]
    k = p["k"]
    header = "| Ranker | " + " | ".join(f"{l} R@{k} | {l} MRR" for l in langs) + " |"
    lines += [header, "|---|" + "---|" * (2 * len(langs))]
    for name, res in p["results"].items():
        s = res["summary"]
        cells = []
        for l in langs:
            v = s.get(l, {})
            cells += [f"{v.get(recall_key, 0):.3f}", f"{v.get('mrr', 0):.3f}"]
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    counts = p["results"][next(iter(p["results"]))]["summary"]
    lines += ["", "Queries per language: " + ", ".join(f"{l} {counts[l]['n']}" for l in langs[1:] if l in counts), ""]
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="call the real Cohere API")
    ap.add_argument("--rerank-interval", type=float, default=6.5, help="seconds between rerank calls in --live mode")
    args = ap.parse_args()
    run(args.live, args.rerank_interval)
