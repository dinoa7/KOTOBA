import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = Path(os.getenv("KOTOBA_DATA_DIR", BASE_DIR / "data"))
DATA_DIR.mkdir(exist_ok=True, parents=True)

DB_PATH = DATA_DIR / "kotoba.db"
VECTORS_PATH = DATA_DIR / "vectors.npz"
PROMPTS_DIR = BASE_DIR / "prompts"

AUDIO_DIR = DATA_DIR / "audio"
AUDIO_DIR.mkdir(exist_ok=True, parents=True)

IMAGES_DIR = DATA_DIR / "images"
IMAGES_DIR.mkdir(exist_ok=True, parents=True)

COHERE_API_KEY = os.getenv("COHERE_API_KEY", "")
# DEMO=1 is the public-demo mode: no API key, every Cohere call answered
# locally (so it implies MOCK), with a character n-gram embedding instead of
# the 16-dim test stub so semantic-ish search still returns sensible cards.
DEMO = os.getenv("DEMO", "0") == "1"
MOCK = os.getenv("MOCK", "0") == "1" or DEMO
# Load the bundled sample deck on startup when the database has no cards.
SEED_SAMPLE_DECK = os.getenv("SEED_SAMPLE_DECK", "0") == "1"
SAMPLE_DECK_PATH = BASE_DIR / "samples" / "sample_deck.json"

CHAT_MODEL = "command-a-03-2025"
EMBED_MODEL = "embed-v4.0"
RERANK_MODEL = "rerank-v4.0-pro"
EMBED_BATCH_SIZE = 96

# Which algorithm sets a card's next due date: "sm2" (default, the original
# behavior) or "fsrs". SM-2 state is always kept up to date either way, so
# switching back and forth is safe. FSRS_RETENTION is FSRS's target recall.
SCHEDULER = os.getenv("SCHEDULER", "sm2").strip().lower()
if SCHEDULER not in ("sm2", "fsrs"):
    raise ValueError(f"SCHEDULER must be 'sm2' or 'fsrs', not {SCHEDULER!r}")
FSRS_RETENTION = float(os.getenv("FSRS_RETENTION", "0.9"))
