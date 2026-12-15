"""Runs an eval's --live code path against a fake Cohere client, in its own
process (evals configure app settings before app is imported, which a
pytest process has already done). Not a test module: no test_* functions.

usage: python tests/_fake_cohere.py retrieval|generation RESULTS_DIR
"""

import json
import os
import sys
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cohere  # noqa: E402

CALLS = {"embed": 0, "rerank": 0, "chat": 0}


class FakeClientV2:
    def __init__(self, *args, **kwargs):
        pass

    def embed(self, model, input_type, embedding_types, texts):
        CALLS["embed"] += 1
        vecs = [[float(len(t) % 7 + 1), float(len(t) % 5 + 1), 1.0] for t in texts]
        return SimpleNamespace(embeddings=SimpleNamespace(float_=vecs))

    def rerank(self, model, query, documents, top_n):
        CALLS["rerank"] += 1
        order = list(reversed(range(len(documents))))[:top_n]
        return SimpleNamespace(
            results=[SimpleNamespace(index=i, relevance_score=1.0 / (r + 1)) for r, i in enumerate(order)]
        )

    def chat(self, model, messages, temperature):
        CALLS["chat"] += 1
        user = messages[-1]["content"]
        # Every third call returns broken JSON, to exercise the retry path.
        if CALLS["chat"] % 3 == 0 and "previous response was invalid" not in user:
            text = "not json"
        else:
            first = user.split("\n", 1)[0]
            item = {
                "japanese": first if not first.startswith("Generate ") else "水を飲みます。",
                "hiragana": "みずをのみます。",
                "english": "x",
                "breakdown": [{"token": first, "reading": "", "part_of_speech": "noun", "meaning": "x"}],
            }
            text = json.dumps([item] * 3 if first.startswith("Generate ") else item, ensure_ascii=False)
        return SimpleNamespace(message=SimpleNamespace(content=[SimpleNamespace(text=text)]))


cohere.ClientV2 = FakeClientV2

if __name__ == "__main__":
    which, results_dir = sys.argv[1], sys.argv[2]
    os.environ["KOTOBA_EVAL_RESULTS_DIR"] = results_dir
    os.environ["COHERE_API_KEY"] = "fake-key-for-tests"
    if which == "retrieval":
        from evals.retrieval_eval import run

        payload = run(live=True, rerank_interval=0)
    else:
        from evals.generation_eval import run

        payload = run(live=True, n_breakdowns=6, drill_count=3, chat_interval=0)
    print("FAKE_CALLS " + json.dumps(CALLS))
