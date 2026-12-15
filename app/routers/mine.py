"""Sentence mining endpoints. Preview is free; adding costs one chat call
per new sentence (for its reading and translation) plus one embed call."""

from datetime import date

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import mining
from app.breakdown_service import get_breakdown, get_cached
from app.cohere_client import embed
from app.db import get_conn
from app.models import CardOut
from app.vectors import get_store

router = APIRouter(prefix="/mine", tags=["mine"])

MAX_TEXT_CHARS = 200_000
MAX_CANDIDATES = 200


class MinePreviewRequest(BaseModel):
    text: str = Field(max_length=MAX_TEXT_CHARS)
    filename: str = ""


class MineCandidate(BaseModel):
    japanese: str
    new_kanji: list[str]
    in_deck: bool
    breakdown_cached: bool


class MinePreview(BaseModel):
    candidates: list[MineCandidate]
    total_sentences: int
    already_in_deck: int
    truncated: bool


class MineAddRequest(BaseModel):
    sentences: list[str] = Field(min_length=1, max_length=mining.MAX_ADD_PER_REQUEST)
    tags: str = "mined"


class MineAddResult(BaseModel):
    added: list[CardOut]
    skipped_duplicates: int
    failed: list[str]
    chat_calls: int
    embed_calls: int


def _deck_sentences() -> list[str]:
    with get_conn() as conn:
        return [r["japanese"] for r in conn.execute("SELECT japanese FROM cards")]


@router.post("/preview", response_model=MinePreview)
def preview(payload: MinePreviewRequest):
    candidates = mining.extract_candidates(payload.text, payload.filename, _deck_sentences())
    shown = candidates[:MAX_CANDIDATES]
    return MinePreview(
        candidates=[
            MineCandidate(
                japanese=c.japanese, new_kanji=c.new_kanji, in_deck=c.in_deck,
                breakdown_cached=get_cached(c.japanese) is not None,
            )
            for c in shown
        ],
        total_sentences=len(candidates),
        already_in_deck=sum(c.in_deck for c in candidates),
        truncated=len(candidates) > len(shown),
    )


@router.post("/add", response_model=MineAddResult)
def add(payload: MineAddRequest):
    deck = set(_deck_sentences())
    wanted = list(dict.fromkeys(s.strip() for s in payload.sentences if s.strip()))
    for s in wanted:
        if len(s) > mining.MAX_CHARS:
            raise HTTPException(status_code=400, detail=f"sentence longer than {mining.MAX_CHARS} characters")
    new = [s for s in wanted if s not in deck]
    skipped = len(wanted) - len(new)

    # Breakdown first (reading + translation). A sentence whose breakdown
    # fails is reported and left out; the rest still go in.
    ready, failed, chat_calls = [], [], 0
    for s in new:
        was_cached = get_cached(s) is not None
        try:
            bd = get_breakdown(s)
        except Exception:
            failed.append(s)
            if not was_cached:
                chat_calls += 1
            continue
        if not was_cached:
            chat_calls += 1
        ready.append((s, bd))
    if not ready:
        return MineAddResult(added=[], skipped_duplicates=skipped, failed=failed, chat_calls=chat_calls, embed_calls=0)

    # Embed before inserting, as the Anki import does, so a failed embed
    # never leaves a card in the deck without a vector.
    try:
        vectors = embed([f"{s} ||| {bd.english}" for s, bd in ready], input_type="search_document")
    except Exception as e:
        raise HTTPException(status_code=502, detail=f"Cohere API error while embedding mined cards: {e}") from e

    store = get_store()
    ids = []
    with get_conn() as conn:
        for s, bd in ready:
            cur = conn.execute(
                "INSERT INTO cards (japanese, reading, english, tags) VALUES (?, ?, ?, ?)",
                (s, bd.hiragana, bd.english, payload.tags),
            )
            ids.append(cur.lastrowid)
            conn.execute(
                "INSERT INTO reviews (card_id, due_date) VALUES (?, ?)", (cur.lastrowid, date.today().isoformat())
            )
        placeholders = ",".join("?" * len(ids))
        rows = conn.execute(f"SELECT * FROM cards WHERE id IN ({placeholders}) ORDER BY id", ids).fetchall()
    for card_id, vec in zip(ids, vectors):
        store.upsert(card_id, vec)
    store.save()

    return MineAddResult(
        added=[CardOut.from_row(r) for r in rows], skipped_duplicates=skipped, failed=failed,
        chat_calls=chat_calls, embed_calls=1,
    )
