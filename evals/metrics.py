"""Pure metric helpers, kept free of app imports so they are easy to test."""

import re
import unicodedata

import jaconv


def recall_at_k(ranked: list[str], relevant: set[str], k: int) -> float:
    """Fraction of the relevant items that appear in the top k."""
    if not relevant:
        return 0.0
    return len(set(ranked[:k]) & relevant) / len(relevant)


def reciprocal_rank(ranked: list[str], relevant: set[str]) -> float:
    """1 / rank of the first relevant item, or 0 if none was returned."""
    for i, item in enumerate(ranked, start=1):
        if item in relevant:
            return 1.0 / i
    return 0.0


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


_KANJI_RE = re.compile(r"[㐀-䶿一-鿿豈-﫿]")


def has_kanji(text: str) -> bool:
    return bool(_KANJI_RE.search(text))


def normalize_kana(text: str) -> str:
    """Hiragana-only, no punctuation or spaces, for comparing readings."""
    text = jaconv.kata2hira(unicodedata.normalize("NFKC", text))
    return "".join(
        ch for ch in text
        if not ch.isspace() and not unicodedata.category(ch).startswith("P")
        and ch not in "ー"  # long-vowel mark: katakana loanwords render either way
    )


def strip_for_coverage(text: str) -> str:
    """Sentence text with whitespace and punctuation removed, for checking
    that a breakdown's tokens reassemble the original sentence."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(
        ch for ch in text
        if not ch.isspace() and not unicodedata.category(ch).startswith("P")
    )


CONTENT_POS = ("noun", "verb", "adjective", "adverb")
FUNCTION_POS = ("pronoun", "auxiliary", "particle", "copula", "punctuation", "conjunction")


def is_content_token(part_of_speech: str) -> bool:
    pos = part_of_speech.lower()
    if any(f in pos for f in FUNCTION_POS):
        return False
    return any(c in pos for c in CONTENT_POS)


def out_of_vocab_tokens(tokens: list[dict], vocab: set[str]) -> list[str]:
    """Content words in a drill sentence whose lemma isn't in the learner's
    known vocabulary. Function words (particles, auxiliaries, copula,
    pronouns, punctuation) are allowed, since no sentence is possible
    without them."""
    bad = []
    for t in tokens:
        if not is_content_token(t.get("part_of_speech", "")):
            continue
        lemma = t.get("dictionary_form") or t.get("token", "")
        if lemma in vocab or t.get("token", "") in vocab:
            continue
        bad.append(lemma)
    return bad


def log_loss(preds: list[float], outcomes: list[int]) -> float:
    import math

    eps = 1e-6
    return -mean([
        y * math.log(min(max(p, eps), 1 - eps)) + (1 - y) * math.log(min(max(1 - p, eps), 1 - eps))
        for p, y in zip(preds, outcomes)
    ])


def calibration_rmse(preds: list[float], outcomes: list[int], bins: int = 10) -> float:
    """Weighted RMSE between predicted and observed recall across probability bins."""
    buckets: dict[int, list[tuple[float, int]]] = {}
    for p, y in zip(preds, outcomes):
        buckets.setdefault(min(int(p * bins), bins - 1), []).append((p, y))
    if not preds:
        return 0.0
    total = sum(
        len(b) * (mean([p for p, _ in b]) - mean([float(y) for _, y in b])) ** 2 for b in buckets.values()
    )
    return (total / len(preds)) ** 0.5


def auc(preds: list[float], outcomes: list[int]) -> float | None:
    """Probability a remembered review got a higher prediction than a forgotten one."""
    pos = [p for p, y in zip(preds, outcomes) if y]
    neg = [p for p, y in zip(preds, outcomes) if not y]
    if not pos or not neg:
        return None
    wins = sum((p > n) + 0.5 * (p == n) for p in pos for n in neg)
    return wins / (len(pos) * len(neg))
