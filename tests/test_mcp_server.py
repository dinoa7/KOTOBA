"""The MCP server, exercised the way a client would: in-process through the
SDK's Client for each tool, and once over real stdio as a subprocess.
Skipped if the optional `mcp` dependency (requirements-mcp.txt) is absent."""

import asyncio
import os
import sys
from pathlib import Path

import pytest

pytest.importorskip("mcp")

from mcp import Client, StdioServerParameters  # noqa: E402

from app.db import get_conn  # noqa: E402
from app.mcp_server import mcp as server  # noqa: E402
from app.seed import seed_sample_deck  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


def call(tool: str, args: dict | None = None, raise_exceptions: bool = True):
    async def go():
        async with Client(server, raise_exceptions=raise_exceptions) as client:
            return await client.call_tool(tool, args or {})

    return asyncio.run(go())


def test_lists_six_tools_with_schemas():
    async def go():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(go())}
    assert set(tools) == {
        "search_cards", "find_confusions", "due_cards", "generate_drill", "breakdown_sentence", "deck_stats",
    }
    assert tools["search_cards"].input_schema["required"] == ["query"]
    assert all(t.description and t.output_schema for t in tools.values())
    assert tools["find_confusions"].annotations.read_only_hint is True


def test_search_cards_returns_cards_and_respects_limit():
    seed_sample_deck()
    result = call("search_cards", {"query": "ください", "limit": 3})
    hits = result.structured_content["result"]
    assert not result.is_error and 1 <= len(hits) <= 3
    assert {"id", "japanese", "english", "headword"} <= set(hits[0]["card"])


def test_search_on_empty_deck_is_empty_not_an_error():
    result = call("search_cards", {"query": "rain"})
    assert not result.is_error and result.structured_content["result"] == []


def test_find_confusions_and_due_cards_and_stats():
    seed_sample_deck()
    pairs = call("find_confusions", {"limit": 5}).structured_content["result"]
    assert 1 <= len(pairs) <= 5
    assert all(p["card_a"]["japanese"] != p["card_b"]["japanese"] for p in pairs)

    due = call("due_cards", {"limit": 7}).structured_content["result"]
    assert len(due) == 7 and "due_date" in due[0]

    stats = call("deck_stats").structured_content
    assert stats["cards"] == 60 and stats["due_today"] == 60 and stats["mode"] == "mock"


def test_generate_drill_and_breakdown_use_the_app_services():
    seed_sample_deck()
    drill = call("generate_drill", {"grammar_point": "te-form", "count": 1}).structured_content["result"]
    assert drill and {"japanese", "hiragana", "english", "breakdown"} <= set(drill[0])

    bd = call("breakdown_sentence", {"japanese": "これはテストです。"}).structured_content
    assert bd["breakdown"][0]["token"] == "これ"
    with get_conn() as conn:  # cached, exactly as the web app does
        assert conn.execute("SELECT COUNT(*) AS n FROM breakdown_cache").fetchone()["n"] == 1


def test_generate_drill_with_no_known_vocabulary_is_a_tool_error():
    result = call("generate_drill", {"grammar_point": "te-form"}, raise_exceptions=False)
    assert result.is_error
    assert "reviewed" in result.content[0].text


def test_tools_do_not_change_review_state():
    seed_sample_deck()
    with get_conn() as conn:
        before = [tuple(r) for r in conn.execute("SELECT * FROM reviews ORDER BY card_id")]
    for tool, args in [("search_cards", {"query": "rain"}), ("find_confusions", {}), ("due_cards", {}),
                       ("deck_stats", {}), ("generate_drill", {"grammar_point": "te-form"})]:
        call(tool, args)
    with get_conn() as conn:
        after = [tuple(r) for r in conn.execute("SELECT * FROM reviews ORDER BY card_id")]
        assert conn.execute("SELECT COUNT(*) AS n FROM review_log").fetchone()["n"] == 0
    assert before == after


def test_stdio_server_end_to_end(tmp_path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server"],
        cwd=str(REPO),
        env={**os.environ, "DEMO": "1", "SEED_SAMPLE_DECK": "1", "KOTOBA_DATA_DIR": str(tmp_path)},
    )

    async def go():
        async with Client(params) as client:
            tools = (await client.list_tools()).tools
            stats = await client.call_tool("deck_stats", {})
            hits = await client.call_tool("search_cards", {"query": "rain", "limit": 1})
            return tools, stats, hits

    tools, stats, hits = asyncio.run(go())
    assert len(tools) == 6
    assert stats.structured_content["cards"] == 60 and stats.structured_content["mode"] == "demo"
    assert hits.structured_content["result"][0]["card"]["english"] == "It is raining."
