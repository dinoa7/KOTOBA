from fastapi import APIRouter

from app.models import SearchResult
from app.search_service import ranked_cards

router = APIRouter(prefix="/search", tags=["search"])

RERANK_TOP_N = 8


@router.get("", response_model=list[SearchResult])
def search(q: str):
    return [
        SearchResult(card=card, score=score)
        for card, score in ranked_cards(q, use_rerank=True)[:RERANK_TOP_N]
    ]
