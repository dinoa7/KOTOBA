"""The eval scripts themselves: metric math, plus end-to-end runs of both
scripts offline and through their --live code path against a fake Cohere
client. Each run is a subprocess because the evals configure app settings
before importing app."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from evals.metrics import (
    has_kanji,
    normalize_kana,
    out_of_vocab_tokens,
    recall_at_k,
    reciprocal_rank,
    strip_for_coverage,
)

REPO = Path(__file__).resolve().parent.parent


def test_recall_at_k_counts_relevant_items_in_top_k():
    assert recall_at_k(["a", "b", "c", "d"], {"a", "d"}, k=2) == 0.5
    assert recall_at_k(["a", "b"], {"a", "b"}, k=10) == 1.0
    assert recall_at_k(["x"], set(), k=10) == 0.0


def test_reciprocal_rank_uses_first_relevant_hit():
    assert reciprocal_rank(["x", "y", "a"], {"a", "y"}) == 0.5
    assert reciprocal_rank(["x"], {"a"}) == 0.0


def test_kana_helpers():
    assert has_kanji("雨が降る") and not has_kanji("あめがふる")
    assert normalize_kana("タクシー に のりました。") == "たくしにのりました"
    assert strip_for_coverage("雨が 降っています。") == "雨が降っています"


def test_out_of_vocab_ignores_function_words_and_accepts_lemmas():
    tokens = [
        {"token": "水", "dictionary_form": "水", "part_of_speech": "noun"},
        {"token": "を", "dictionary_form": "を", "part_of_speech": "particle"},
        {"token": "飲みます", "dictionary_form": "飲む", "part_of_speech": "verb"},
        {"token": "私", "dictionary_form": "私", "part_of_speech": "pronoun"},
        {"token": "ます", "dictionary_form": "ます", "part_of_speech": "auxiliary verb"},
    ]
    assert out_of_vocab_tokens(tokens, {"飲む"}) == ["水"]
    assert out_of_vocab_tokens(tokens, {"飲む", "水"}) == []


def _run(args, tmp_path):
    proc = subprocess.run(
        [sys.executable, *args],
        cwd=REPO, capture_output=True, text=True, timeout=120,
        env={**__import__("os").environ, "KOTOBA_EVAL_RESULTS_DIR": str(tmp_path), "MOCK": "", "DEMO": ""},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc.stdout


def test_retrieval_eval_runs_offline(tmp_path):
    _run(["-m", "evals.retrieval_eval"], tmp_path)
    payload = json.loads((tmp_path / "offline_retrieval.json").read_text(encoding="utf-8"))
    assert payload["queries"] >= 50 and payload["api_calls_logged"] == 0
    assert payload["pipeline_check"] == "passed"
    lexical = payload["results"]["lexical baseline (char n-gram, no API)"]["summary"]["all"]
    assert 0.0 < lexical["recall@10"] <= 1.0


def test_generation_eval_runs_offline(tmp_path):
    _run(["-m", "evals.generation_eval", "--breakdowns", "3"], tmp_path)
    payload = json.loads((tmp_path / "offline_generation.json").read_text(encoding="utf-8"))
    assert payload["summary"]["breakdown"]["n"] == 3
    assert payload["summary"]["breakdown"]["final_valid"] == 1.0


def test_retrieval_eval_live_path_with_fake_cohere(tmp_path):
    out = _run(["tests/_fake_cohere.py", "retrieval", str(tmp_path)], tmp_path)
    calls = json.loads(out.split("FAKE_CALLS ", 1)[1])
    payload = json.loads((tmp_path / "live_retrieval.json").read_text(encoding="utf-8"))
    # deck embed + one batched query embed; one rerank per query
    assert calls["embed"] == 2
    assert calls["rerank"] == payload["queries"]
    assert len(payload["results"]) == 3
    assert payload["api_calls_logged"] == calls["embed"] + calls["rerank"]


def test_generation_eval_live_path_counts_retries(tmp_path):
    _run(["tests/_fake_cohere.py", "generation", str(tmp_path)], tmp_path)
    s = json.loads((tmp_path / "live_generation.json").read_text(encoding="utf-8"))["summary"]
    assert s["breakdown"]["n"] == 6
    # The fake breaks every third call, so some requests must have retried.
    assert s["breakdown"]["retry_rate"] + s["drill"]["retry_rate"] > 0
    assert s["breakdown"]["final_valid"] == 1.0 and s["drill"]["final_valid"] == 1.0
    assert s["drill"]["count_as_requested"] == 1.0
