"""MCP server for a KOTOBA deck: lets an MCP client such as Claude Desktop
or Claude Code search your cards, pull the pairs you keep confusing, see
what is due, break a sentence down and build drills, as tools.

It is a second front end on the same services the web app uses
(search_service, drill_service, breakdown_service, the confusions and
review queries), over the same database, so it follows the same settings:
COHERE_API_KEY for live calls, or MOCK=1 / DEMO=1 for none.

    pip install -r requirements-mcp.txt
    python -m app.mcp_server                      # stdio, for desktop clients
    python -m app.mcp_server --http --port 8001   # streamable HTTP

Every tool is read-only with respect to your study data: nothing here
grades a card or edits the deck. (Breakdowns are cached, as in the app.)
"""

import argparse
from datetime import date

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from app.breakdown_service import get_breakdown
from app.config import DEMO, MOCK, SEED_SAMPLE_DECK
from app.db import get_conn, init_db
from app.drill_service import NoKnownVocabularyError, generate_drill, known_vocabulary
from app.models import Breakdown, CardOut
from app.routers.confusions import confusions as _confusion_pairs
from app.search_service import ranked_cards

INSTRUCTIONS = (
    "Tools over the user's personal Japanese flashcard deck (KOTOBA). Cards are full example "
    "sentences with a target word. Use search_cards to find cards by meaning, grammar or romaji; "
    "find_confusions for pairs the user keeps mixing up; due_cards for today's review queue; "
    "generate_drill for new practice sentences limited to words the user already knows; "
    "breakdown_sentence for a word-by-word analysis. Nothing here changes review history."
)

mcp = MCPServer("kotoba", instructions=INSTRUCTIONS)

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)
# Tools that call the Cohere API (or cache a result) are not strictly read-only.
CALLS_MODEL = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True)


class Card(BaseModel):
    id: int
    japanese: str
    reading: str | None = None
    english: str
    headword: str = Field("", description="The target word this sentence drills")
    word_reading: str = ""
    word_meaning: str = ""
    tags: str = ""

    @classmethod
    def from_card(cls, c: CardOut) -> "Card":
        return cls(
            id=c.id, japanese=c.japanese, reading=c.reading, english=c.english, headword=c.headword,
            word_reading=c.word_reading, word_meaning=c.word_meaning, tags=c.tags,
        )


class SearchHit(BaseModel):
    card: Card
    score: float = Field(description="Reranker relevance score, higher is more relevant")


class Confusion(BaseModel):
    card_a: Card
    card_b: Card
    similarity: float = Field(description="Cosine similarity of the two cards' embeddings")
    combined_lapses: int = Field(description="Times the user has failed either card")


class DueCard(BaseModel):
    card: Card
    due_date: str
    repetitions: int
    lapses: int


class DeckStats(BaseModel):
    cards: int
    due_today: int
    known_vocabulary: int = Field(description="Words reviewed at least twice; drills are limited to these")
    total_reviews: int
    cohere_calls_logged: int
    mode: str = Field(description="live, mock or demo")


def _limit(n: int, hi: int) -> int:
    return max(1, min(n, hi))


@mcp.tool(annotations=CALLS_MODEL)
def search_cards(query: str, limit: int = 8) -> list[SearchHit]:
    """Semantic search over the deck. The query can be English ("asking politely"),
    Japanese (ください) or romaji typed without an IME (kudasai). Returns up to
    `limit` cards (max 25), best first. Costs one embed and one rerank call."""
    return [
        SearchHit(card=Card.from_card(card), score=score)
        for card, score in ranked_cards(query, use_rerank=True)[: _limit(limit, 25)]
    ]


@mcp.tool(annotations=READ_ONLY)
def find_confusions(limit: int = 10) -> list[Confusion]:
    """Pairs of different cards that are close in meaning and that the user keeps
    failing, most-failed first. Pure local math over stored embeddings: no API call."""
    return [
        Confusion(
            card_a=Card.from_card(p.card_a), card_b=Card.from_card(p.card_b),
            similarity=p.similarity, combined_lapses=p.combined_lapses,
        )
        for p in _confusion_pairs()[: _limit(limit, 15)]
    ]


@mcp.tool(annotations=READ_ONLY)
def due_cards(limit: int = 20) -> list[DueCard]:
    """Cards due for review today or earlier, most overdue first (max 100). No API call."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT c.*, r.due_date, r.repetitions, r.lapses FROM cards c "
            "JOIN reviews r ON r.card_id = c.id WHERE r.due_date <= ? "
            "ORDER BY r.due_date, c.id LIMIT ?",
            (date.today().isoformat(), _limit(limit, 100)),
        ).fetchall()
    return [
        DueCard(card=Card.from_card(CardOut.from_row(r)), due_date=r["due_date"],
                repetitions=r["repetitions"], lapses=r["lapses"])
        for r in rows
    ]


@mcp.tool(name="generate_drill", annotations=CALLS_MODEL)
def generate_drill_tool(grammar_point: str, count: int = 3) -> list[Breakdown]:
    """Write `count` (max 5) new practice sentences for a grammar point, using only
    vocabulary the user has reviewed at least twice. Each comes with its hiragana
    reading, translation and word-by-word breakdown. Costs one chat call."""
    try:
        return generate_drill(grammar_point, _limit(count, 5)).sentences
    except NoKnownVocabularyError as e:
        raise ToolError(str(e)) from e


@mcp.tool(annotations=CALLS_MODEL)
def breakdown_sentence(japanese: str) -> Breakdown:
    """Word-by-word breakdown of a Japanese sentence: hiragana reading, translation,
    and each token's reading, dictionary form, part of speech and grammar note.
    Cached by sentence, so a repeat costs nothing; a new sentence costs one chat call."""
    return get_breakdown(japanese.strip())


@mcp.tool(annotations=READ_ONLY)
def deck_stats() -> DeckStats:
    """Size of the deck, how many cards are due today, known-vocabulary size and API usage."""
    with get_conn() as conn:
        cards = conn.execute("SELECT COUNT(*) AS n FROM cards").fetchone()["n"]
        due = conn.execute(
            "SELECT COUNT(*) AS n FROM reviews WHERE due_date <= ?", (date.today().isoformat(),)
        ).fetchone()["n"]
        reviews = conn.execute("SELECT COALESCE(SUM(total_reviews), 0) AS n FROM reviews").fetchone()["n"]
        calls = conn.execute("SELECT COUNT(*) AS n FROM api_log").fetchone()["n"]
    return DeckStats(
        cards=cards, due_today=due, known_vocabulary=len(known_vocabulary()), total_reviews=reviews,
        cohere_calls_logged=calls, mode="demo" if DEMO else "mock" if MOCK else "live",
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="KOTOBA MCP server")
    ap.add_argument("--http", action="store_true", help="serve streamable HTTP instead of stdio")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8001)
    args = ap.parse_args()

    init_db()
    if SEED_SAMPLE_DECK:
        from app.seed import seed_sample_deck

        seed_sample_deck()
    if args.http:
        mcp.run("streamable-http", host=args.host, port=args.port)
    else:
        mcp.run("stdio")


if __name__ == "__main__":
    main()
