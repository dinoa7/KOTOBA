from fastapi.testclient import TestClient

from app import cohere_client
from app.db import get_conn
from app.main import app
from app.mining import extract_candidates, split_sentences
from app.vectors import get_store

client = TestClient(app)

SRT = """﻿1
00:00:01,000 --> 00:00:03,000
<i>（田中）おはようございます。今日は雨が降っていますね。</i>

2
00:00:03,500 --> 00:00:05,000
♪〜

3
00:00:05,500 --> 00:00:08,000
傘を持って行きましょう！
www.example.com

4
00:00:09,000 --> 00:00:10,000
Subtitles by someone
"""


def test_srt_is_stripped_to_spoken_japanese_sentences():
    assert split_sentences(SRT, "ep1.srt") == ["おはようございます。", "今日は雨が降っていますね。", "傘を持って行きましょう！"]


def test_srt_is_detected_without_a_filename():
    assert split_sentences(SRT, "") == split_sentences(SRT, "ep1.srt")


def test_vtt_and_ass_formats():
    vtt = "WEBVTT\n\n00:01.000 --> 00:03.000\n駅まで歩いて行きます。\n\nNOTE comment\n\n00:04.000 --> 00:06.000\n<v 太郎>電車に乗りました。\n"
    assert split_sentences(vtt, "a.vtt") == ["駅まで歩いて行きます。", "電車に乗りました。"]
    ass = (
        "[Script Info]\nTitle: x\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\an8}駅まで歩いて行きます。\\N電車(でんしゃ)に乗りました。\n"
    )
    assert split_sentences(ass, "a.ass") == ["駅まで歩いて行きます。", "電車に乗りました。"]


def test_plain_text_splits_dedupes_and_filters():
    text = "雨が降っています。雨が降っています。\nはい。\nThis is English only.\n" + "あ" * 80 + "。"
    assert split_sentences(text) == ["雨が降っています。"]


def test_candidates_rank_fewest_new_kanji_first_and_deck_cards_last():
    deck = ["雨が降っています。", "今日は天気がいい。"]
    got = extract_candidates("雨が降っています。傘を持って行きましょう。今日は雨が強いですね。", "", deck)
    assert [c.japanese for c in got] == ["今日は雨が強いですね。", "傘を持って行きましょう。", "雨が降っています。"]
    assert got[0].new_kanji == ["強"] and got[2].in_deck


def test_preview_endpoint_makes_no_api_calls(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("preview must not call the API")

    monkeypatch.setattr(cohere_client, "chat", boom)
    monkeypatch.setattr(cohere_client, "embed", boom)
    body = client.post("/mine/preview", json={"text": SRT, "filename": "ep1.srt"}).json()
    assert body["total_sentences"] == 3 and body["already_in_deck"] == 0
    assert body["candidates"][0]["breakdown_cached"] is False


def test_add_creates_searchable_cards_with_reading_and_translation():
    resp = client.post("/mine/add", json={"sentences": ["今日は雨が降っていますね。", "傘を持って行きましょう！"]})
    body = resp.json()
    assert resp.status_code == 200 and len(body["added"]) == 2
    assert body["chat_calls"] == 2 and body["embed_calls"] == 1
    card = body["added"][0]
    assert card["japanese"] == "今日は雨が降っていますね。" and card["english"] and card["reading"] and card["tags"] == "mined"
    # In the deck, due for review, and embedded.
    assert len(client.get("/review/due").json()) == 2
    assert set(get_store().ids.tolist()) == {c["id"] for c in body["added"]}

    # Mining the same text again: flagged in the preview, skipped on add, no new calls.
    preview = client.post("/mine/preview", json={"text": "今日は雨が降っていますね。"}).json()
    assert preview["already_in_deck"] == 1 and preview["candidates"][0]["breakdown_cached"] is True
    again = client.post("/mine/add", json={"sentences": ["今日は雨が降っていますね。"]}).json()
    assert again["added"] == [] and again["skipped_duplicates"] == 1 and again["chat_calls"] == 0


def test_add_reports_a_failed_breakdown_and_keeps_the_rest(monkeypatch):
    real_chat = cohere_client.chat

    def flaky(system_prompt, user_message, temperature=0.2):
        if "傘" in user_message:
            return "not json"
        return real_chat(system_prompt, user_message, temperature)

    monkeypatch.setattr(cohere_client, "chat", flaky)
    body = client.post("/mine/add", json={"sentences": ["傘を持って行きましょう！", "駅まで歩いて行きます。"]}).json()
    assert [c["japanese"] for c in body["added"]] == ["駅まで歩いて行きます。"]
    assert body["failed"] == ["傘を持って行きましょう！"]
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM cards").fetchone()["n"] == 1


def test_add_inserts_nothing_when_embedding_fails(monkeypatch):
    from app.routers import mine

    def boom(*a, **k):
        raise RuntimeError("embed down")

    monkeypatch.setattr(mine, "embed", boom)
    resp = client.post("/mine/add", json={"sentences": ["駅まで歩いて行きます。"]})
    assert resp.status_code == 502
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM cards").fetchone()["n"] == 0


def test_add_limits_batch_size_and_sentence_length():
    assert client.post("/mine/add", json={"sentences": ["雨が降っています。"] * 11}).status_code == 422
    assert client.post("/mine/add", json={"sentences": ["あ" * 61]}).status_code == 400
    assert client.post("/mine/add", json={"sentences": []}).status_code == 422
