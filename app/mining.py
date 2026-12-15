"""Sentence mining: turn pasted Japanese text or a subtitle file into
candidate cards.

Two steps, so the expensive part is opt-in:

  1. extract_candidates(): pure local text processing, zero API calls.
     Strips subtitle timing/markup (.srt, .vtt, .ass/.ssa), splits into
     sentences, drops non-Japanese and out-of-range lines, dedupes, flags
     sentences already in the deck, and ranks by how much is new: the
     fewest kanji the deck has never shown come first, so the top of the
     list is "one step past what you know" (i+1), not a wall of unknowns.
  2. add_sentences(): for the sentences the learner picks, get a breakdown
     (one chat call each, cached) for the reading and translation, then
     embed the batch in one call and insert the cards.
"""

import re
import unicodedata
from dataclasses import dataclass

MIN_CHARS = 4
MAX_CHARS = 60
MAX_ADD_PER_REQUEST = 10

_KANA_KANJI_RE = re.compile(r"[぀-ヿ一-鿿]")
_KANJI_RE = re.compile(r"[一-鿿]")
_SENTENCE_END_RE = re.compile(r"(?<=[。！？!?])")
_SRT_TIME_RE = re.compile(r"^\d{1,2}:\d{2}:\d{2}[,.]\d{1,3}\s*-->")
_VTT_TIME_RE = re.compile(r"^(\d{1,2}:)?\d{2}:\d{2}\.\d{3}\s*-->")
_TAG_RE = re.compile(r"<[^>]+>|\{[^}]*\}")           # <i>…</i>, {\an8} ASS overrides
_SPEAKER_RE = re.compile(r"^[（(][^）)]{1,12}[）)]\s*")  # （田中） speaker labels
_NOISE_RE = re.compile(r"[♪♬～〜]+")
_FURIGANA_RE = re.compile(r"([一-鿿々]+)[（(][぀-ゟ]+[）)]")  # 漢字(かんじ)


@dataclass
class Candidate:
    japanese: str
    new_kanji: list[str]
    in_deck: bool


def _subtitle_text_lines(raw: str, filename: str) -> list[str]:
    """Spoken lines only, with timing, cue numbers, headers and markup removed."""
    name = filename.lower()
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿").split("\n")
    out = []
    if name.endswith((".ass", ".ssa")):
        for line in lines:
            if line.startswith("Dialogue:"):
                # Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text
                parts = line.split(",", 9)
                if len(parts) == 10:
                    out.extend(parts[9].replace("\\N", "\n").replace("\\n", "\n").split("\n"))
        return out
    is_sub = name.endswith((".srt", ".vtt")) or any(_SRT_TIME_RE.match(l) or _VTT_TIME_RE.match(l) for l in lines[:40])
    if not is_sub:
        return lines
    for line in lines:
        s = line.strip()
        if not s or s.isdigit() or _SRT_TIME_RE.match(s) or _VTT_TIME_RE.match(s):
            continue
        if s.startswith(("WEBVTT", "NOTE", "STYLE", "Kind:", "Language:")):
            continue
        out.append(s)
    return out


def _clean(line: str) -> str:
    line = unicodedata.normalize("NFC", line)
    line = _TAG_RE.sub("", line)
    line = _FURIGANA_RE.sub(r"\1", line)
    line = _NOISE_RE.sub("", line)
    line = _SPEAKER_RE.sub("", line.strip())
    return line.strip(" 　「」『』\"'-‐–—")


def split_sentences(raw: str, filename: str = "") -> list[str]:
    """Cleaned, de-duplicated Japanese sentences in the order they appear."""
    seen, out = set(), []
    for line in _subtitle_text_lines(raw, filename):
        for piece in _SENTENCE_END_RE.split(_clean(line)):
            s = piece.strip(" 　「」『』")
            if not (MIN_CHARS <= len(s) <= MAX_CHARS):
                continue
            # Mostly Japanese: skips credits, URLs and romanized lines.
            jp = len(_KANA_KANJI_RE.findall(s))
            if jp < 3 or jp / len(s) < 0.5:
                continue
            if s not in seen:
                seen.add(s)
                out.append(s)
    return out


def extract_candidates(raw: str, filename: str, deck_sentences: list[str]) -> list[Candidate]:
    known_kanji = set(_KANJI_RE.findall("".join(deck_sentences)))
    deck = set(deck_sentences)
    candidates = []
    for s in split_sentences(raw, filename):
        new_kanji = list(dict.fromkeys(k for k in _KANJI_RE.findall(s) if k not in known_kanji))
        candidates.append(Candidate(japanese=s, new_kanji=new_kanji, in_deck=s in deck))
    # i+1 first: one new kanji, then two, ...; sentences with nothing new
    # after those; cards already in the deck last. Stable within each group.
    def rank(c: Candidate) -> tuple[int, int]:
        if c.in_deck:
            return (2, 0)
        return (0, len(c.new_kanji)) if c.new_kanji else (1, 0)

    return sorted(candidates, key=rank)
