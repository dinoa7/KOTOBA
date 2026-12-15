"""Generation eval: how often Command A's output passes KOTOBA's strict JSON
contracts, how often the one built-in retry is needed, and how well the
output follows the prompt's own rules.

Breakdowns (default 20 sample-deck sentences):
  - first-try valid, valid after retry, failed
  - token coverage: the breakdown's tokens reassemble the sentence
  - hiragana has no kanji
  - reading match: the hiragana field equals the deck's hand-written reading
Drills (default 5 grammar points x 3 sentences):
  - first-try valid, valid after retry, failed, sentence count as requested
  - vocabulary violations: content words (nouns, verbs, adjectives, adverbs)
    whose dictionary form is not in the known-vocabulary list. Particles,
    auxiliaries, the copula and pronouns are allowed.

It calls app.breakdown_service.get_breakdown and app.drill_service.generate_drill,
the same functions the endpoints use, on a fresh database (no cache hits).

  python -m evals.generation_eval           # offline: canned fixtures, no network
  python -m evals.generation_eval --live    # real Cohere calls

Live cost: about 25 to 35 chat calls plus one embed call for seeding. Trial
keys allow 20 chat calls a minute, so --live spaces calls by --chat-interval
(default 3.5s).
"""

import argparse
import json
import time

from evals.common import REPO_ROOT, configure, write_results

DRILL_GRAMMAR_POINTS = [
    "te-form requests (〜てください)",
    "past tense (〜ました)",
    "wanting to do something (〜たい)",
    "comparisons with より",
    "potential form (can do)",
]


def run(live: bool, n_breakdowns: int, drill_count: int, chat_interval: float) -> dict:
    mode = configure(live, offline_embeddings="mock")

    from pydantic import ValidationError

    from app import cohere_client
    from app.breakdown_service import get_breakdown
    from app.config import CHAT_MODEL
    from app.db import init_db
    from app.drill_service import generate_drill, known_vocabulary
    from app.seed import load_sample_cards, seed_sample_deck
    from evals.metrics import (
        has_kanji,
        mean,
        normalize_kana,
        out_of_vocab_tokens,
        strip_for_coverage,
    )

    init_db()
    seed_sample_deck()
    cards = load_sample_cards()[:n_breakdowns]

    calls = {"n": 0}
    real_chat = cohere_client.chat
    last_call = {"t": 0.0}

    def counting_chat(*args, **kwargs):
        if live:
            wait = chat_interval - (time.monotonic() - last_call["t"])
            if wait > 0:
                time.sleep(wait)
            last_call["t"] = time.monotonic()
        calls["n"] += 1
        return real_chat(*args, **kwargs)

    cohere_client.chat = counting_chat  # services look this up at call time

    def attempt(fn):
        before = calls["n"]
        try:
            result, outcome, err = fn(), None, None
        except (json.JSONDecodeError, ValidationError) as e:
            result, outcome, err = None, "failed", f"{type(e).__name__}: {str(e)[:200]}"
        except Exception as e:  # API errors: reported separately, not as invalid output
            result, outcome, err = None, "error", f"{type(e).__name__}: {str(e)[:200]}"
        used = calls["n"] - before
        if outcome is None:
            outcome = "first_try" if used == 1 else "after_retry"
        return result, outcome, used, err

    # --- breakdowns -------------------------------------------------------
    b_rows = []
    for c in cards:
        bd, outcome, used, err = attempt(lambda: get_breakdown(c["japanese"]))
        row = {"key": c["key"], "japanese": c["japanese"], "outcome": outcome, "calls": used}
        if err:
            row["error"] = err
        if bd is not None:
            tokens = "".join(t.token for t in bd.breakdown)
            row["coverage"] = strip_for_coverage(tokens) == strip_for_coverage(c["japanese"])
            row["hiragana_no_kanji"] = not has_kanji(bd.hiragana)
            row["reading_match"] = normalize_kana(bd.hiragana) == normalize_kana(c["reading"])
            row["hiragana"] = bd.hiragana
        b_rows.append(row)

    # --- drills -----------------------------------------------------------
    vocab = set(known_vocabulary())
    d_rows = []
    for gp in DRILL_GRAMMAR_POINTS:
        resp, outcome, used, err = attempt(lambda: generate_drill(gp, drill_count))
        row = {"grammar_point": gp, "outcome": outcome, "calls": used}
        if err:
            row["error"] = err
        if resp is not None:
            row["sentences"] = []
            for s in resp.sentences:
                oov = out_of_vocab_tokens([t.model_dump() for t in s.breakdown], vocab)
                row["sentences"].append({"japanese": s.japanese, "out_of_vocab": oov})
            row["count_ok"] = len(resp.sentences) == drill_count
        d_rows.append(row)

    def rate(rows, pred):
        return round(mean([1.0 if pred(r) else 0.0 for r in rows]), 3) if rows else 0.0

    b_ok = [r for r in b_rows if r["outcome"] in ("first_try", "after_retry")]
    d_ok = [r for r in d_rows if r["outcome"] in ("first_try", "after_retry")]
    drill_sentences = [s for r in d_ok for s in r["sentences"]]
    summary = {
        "breakdown": {
            "n": len(b_rows),
            "first_try_valid": rate(b_rows, lambda r: r["outcome"] == "first_try"),
            "retry_rate": rate(b_rows, lambda r: r["outcome"] == "after_retry"),
            "final_valid": rate(b_rows, lambda r: r["outcome"] in ("first_try", "after_retry")),
            "api_errors": sum(r["outcome"] == "error" for r in b_rows),
            "token_coverage": rate(b_ok, lambda r: r["coverage"]),
            "hiragana_no_kanji": rate(b_ok, lambda r: r["hiragana_no_kanji"]),
            "reading_match": rate(b_ok, lambda r: r["reading_match"]),
        },
        "drill": {
            "n_requests": len(d_rows),
            "sentences_per_request": drill_count,
            "first_try_valid": rate(d_rows, lambda r: r["outcome"] == "first_try"),
            "retry_rate": rate(d_rows, lambda r: r["outcome"] == "after_retry"),
            "final_valid": rate(d_rows, lambda r: r["outcome"] in ("first_try", "after_retry")),
            "api_errors": sum(r["outcome"] == "error" for r in d_rows),
            "count_as_requested": rate(d_ok, lambda r: r["count_ok"]),
            "sentences": len(drill_sentences),
            "sentences_with_oov": rate(drill_sentences, lambda s: s["out_of_vocab"]),
            "known_vocab_size": len(vocab),
        },
        "chat_calls": calls["n"],
    }
    payload = {"mode": mode, "model": CHAT_MODEL, "summary": summary, "breakdowns": b_rows, "drills": d_rows}
    md = _markdown(payload)
    json_path, md_path = write_results("generation", mode, payload, md)
    print(md)
    print(f"Wrote {json_path} and {md_path}")
    return payload


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


def _markdown(p: dict) -> str:
    b, d = p["summary"]["breakdown"], p["summary"]["drill"]
    lines = [f"# Generation eval ({p['mode']}, {p['model']})", ""]
    if p["mode"] != "live":
        lines += [
            "Offline run: every answer is the test-suite fixture, so these numbers only prove the "
            "eval and the validation path run. Run with `--live` for Command A numbers.",
            "",
        ]
    lines += [
        f"Chat calls used: {p['summary']['chat_calls']}.",
        "",
        f"## Breakdowns ({b['n']} sample-deck sentences)",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Valid JSON on first try | {_pct(b['first_try_valid'])} |",
        f"| Needed the retry | {_pct(b['retry_rate'])} |",
        f"| Valid after retry (final) | {_pct(b['final_valid'])} |",
        f"| API errors | {b['api_errors']} |",
        f"| Tokens reassemble the sentence | {_pct(b['token_coverage'])} |",
        f"| Hiragana field has no kanji | {_pct(b['hiragana_no_kanji'])} |",
        f"| Hiragana matches the hand-written reading | {_pct(b['reading_match'])} |",
        "",
        f"## Drills ({d['n_requests']} grammar points x {d['sentences_per_request']} sentences, "
        f"{d['known_vocab_size']} known words)",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Valid JSON on first try | {_pct(d['first_try_valid'])} |",
        f"| Needed the retry | {_pct(d['retry_rate'])} |",
        f"| Valid after retry (final) | {_pct(d['final_valid'])} |",
        f"| API errors | {d['api_errors']} |",
        f"| Returned the requested sentence count | {_pct(d['count_as_requested'])} |",
        f"| Sentences using a content word outside known vocab | {_pct(d['sentences_with_oov'])} ({d['sentences']} sentences) |",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="call the real Cohere API")
    ap.add_argument("--breakdowns", type=int, default=20, help="sample sentences to break down")
    ap.add_argument("--drill-count", type=int, default=3, help="sentences per drill request")
    ap.add_argument("--chat-interval", type=float, default=3.5, help="seconds between chat calls in --live mode")
    args = ap.parse_args()
    run(args.live, args.breakdowns, args.drill_count, args.chat_interval)
