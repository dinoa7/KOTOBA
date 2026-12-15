"""Environment setup shared by the eval scripts.

app.config reads its settings once, at import time, so this must run before
anything under `app` is imported. Every eval run gets a throwaway data
directory: it never reads or writes your real data/kotoba.db.
"""

import os
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = Path(os.getenv("KOTOBA_EVAL_RESULTS_DIR", REPO_ROOT / "evals" / "results"))


def configure(live: bool, offline_embeddings: str = "demo") -> str:
    """Set env vars for the run and return the mode label.

    live=True  -> real Cohere calls (needs COHERE_API_KEY in env or .env).
    live=False -> no network. offline_embeddings="demo" uses the character
                  n-gram stand-in (DEMO=1); "mock" uses the test fixtures.
    """
    if "app.config" in sys.modules:
        raise RuntimeError("evals.common.configure() must run before importing app modules")
    os.environ["KOTOBA_DATA_DIR"] = tempfile.mkdtemp(prefix="kotoba_eval_")
    os.environ["SEED_SAMPLE_DECK"] = "0"
    if live:
        os.environ["MOCK"] = "0"
        os.environ["DEMO"] = "0"
        from app.config import COHERE_API_KEY

        if not COHERE_API_KEY or COHERE_API_KEY.startswith("your-"):
            raise SystemExit("--live needs COHERE_API_KEY in the environment or .env")
        return "live"
    os.environ["MOCK"] = "1"
    os.environ["DEMO"] = "1" if offline_embeddings == "demo" else "0"
    return "offline"


def write_results(name: str, mode: str, payload: dict, markdown: str) -> tuple[Path, Path]:
    import json

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    json_path = RESULTS_DIR / f"{mode}_{name}.json"
    md_path = RESULTS_DIR / f"{mode}_{name}.md"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(markdown, encoding="utf-8")
    return json_path, md_path
