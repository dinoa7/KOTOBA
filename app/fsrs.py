"""FSRS-6 spaced-repetition scheduling. Pure arithmetic, no I/O.

FSRS (Free Spaced Repetition Scheduler) is the algorithm Anki adopted as
its modern alternative to SM-2. Where SM-2 tracks an "easiness" multiplier,
FSRS models memory directly: each card has a *stability* (days until recall
probability falls to 90%) and a *difficulty* (1-10), and the next interval
is whatever keeps predicted recall at a target retention.

This is a from-scratch implementation of the published FSRS-6 formulas with
the default parameters, scheduling in whole days (KOTOBA has no minute-level
learning steps; its in-session re-queue plays that role). tests/test_fsrs.py
checks it against the reference `fsrs` package review by review.

Ratings are FSRS's four: 1 Again, 2 Hard, 3 Good, 4 Easy. KOTOBA's 0-5
quality scale maps onto them with rating_from_quality().
"""

import math
from dataclasses import dataclass
from datetime import datetime

# Default FSRS-6 parameters (w0..w20), from the open-spaced-repetition project.
DEFAULT_PARAMETERS = (
    0.212, 1.2931, 2.3065, 8.2956, 6.4133, 0.8334, 3.0194, 0.001, 1.8722, 0.1666, 0.796,
    1.4835, 0.0614, 0.2629, 1.6483, 0.6014, 1.8729, 0.5425, 0.0912, 0.0658, 0.1542,
)
STABILITY_MIN = 0.001
MIN_DIFFICULTY, MAX_DIFFICULTY = 1.0, 10.0
MAX_INTERVAL_DAYS = 36500

AGAIN, HARD, GOOD, EASY = 1, 2, 3, 4


def rating_from_quality(quality: int) -> int:
    """KOTOBA quality (0-5, where <3 is a lapse in SM-2) -> FSRS rating (1-4)."""
    if not 0 <= quality <= 5:
        raise ValueError("quality must be between 0 and 5")
    if quality < 3:
        return AGAIN
    return {3: HARD, 4: GOOD, 5: EASY}[quality]


@dataclass(frozen=True)
class MemoryState:
    stability: float
    difficulty: float
    last_review: datetime


class FSRS:
    def __init__(self, desired_retention: float = 0.9, parameters: tuple[float, ...] = DEFAULT_PARAMETERS):
        if not 0.5 <= desired_retention < 1:
            raise ValueError("desired_retention must be in [0.5, 1)")
        if len(parameters) != 21:
            raise ValueError("FSRS-6 takes 21 parameters")
        self.w = tuple(parameters)
        self.desired_retention = desired_retention
        self._decay = -self.w[20]
        self._factor = 0.9 ** (1 / self._decay) - 1

    # --- forgetting curve -------------------------------------------------
    def retrievability(self, stability: float, elapsed_days: float) -> float:
        """Predicted probability of recall after `elapsed_days`."""
        return (1 + self._factor * max(0.0, elapsed_days) / stability) ** self._decay

    def interval_days(self, stability: float) -> int:
        """Days until predicted recall drops to the desired retention."""
        days = (stability / self._factor) * (self.desired_retention ** (1 / self._decay) - 1)
        return min(max(round(days), 1), MAX_INTERVAL_DAYS)

    # --- state updates ----------------------------------------------------
    def _initial_difficulty(self, rating: int, clamp: bool = True) -> float:
        d = self.w[4] - math.exp(self.w[5] * (rating - 1)) + 1
        return _clamp_difficulty(d) if clamp else d

    def _next_difficulty(self, difficulty: float, rating: int) -> float:
        delta = -(self.w[6] * (rating - 3))
        damped = difficulty + (10.0 - difficulty) * delta / 9.0
        # Mean reversion toward the initial difficulty of an Easy first rating.
        reverted = self.w[7] * self._initial_difficulty(EASY, clamp=False) + (1 - self.w[7]) * damped
        return _clamp_difficulty(reverted)

    def _recall_stability(self, d: float, s: float, r: float, rating: int) -> float:
        hard_penalty = self.w[15] if rating == HARD else 1
        easy_bonus = self.w[16] if rating == EASY else 1
        return s * (
            1 + math.exp(self.w[8]) * (11 - d) * s ** -self.w[9]
            * (math.exp((1 - r) * self.w[10]) - 1) * hard_penalty * easy_bonus
        )

    def _forget_stability(self, d: float, s: float, r: float) -> float:
        long_term = self.w[11] * d ** -self.w[12] * ((s + 1) ** self.w[13] - 1) * math.exp((1 - r) * self.w[14])
        short_term = s / math.exp(self.w[17] * self.w[18])
        return min(long_term, short_term)

    def _same_day_stability(self, s: float, rating: int) -> float:
        increase = math.exp(self.w[17] * (rating - 3 + self.w[18])) * s ** -self.w[19]
        if rating >= HARD:
            increase = max(increase, 1.0)
        return s * increase

    def review(self, state: MemoryState | None, rating: int, now: datetime) -> MemoryState:
        """Apply one review. `state` is None for a card's first review."""
        if rating not in (AGAIN, HARD, GOOD, EASY):
            raise ValueError("rating must be 1 (Again), 2 (Hard), 3 (Good) or 4 (Easy)")
        if state is None:
            return MemoryState(
                stability=max(self.w[rating - 1], STABILITY_MIN),
                difficulty=self._initial_difficulty(rating),
                last_review=now,
            )
        elapsed = (now - state.last_review).days
        if elapsed < 1:
            stability = self._same_day_stability(state.stability, rating)
        else:
            r = self.retrievability(state.stability, elapsed)
            if rating == AGAIN:
                stability = self._forget_stability(state.difficulty, state.stability, r)
            else:
                stability = self._recall_stability(state.difficulty, state.stability, r, rating)
        return MemoryState(
            stability=max(stability, STABILITY_MIN),
            difficulty=self._next_difficulty(state.difficulty, rating),
            last_review=now,
        )

    def replay(self, reviews: list[tuple[int, datetime]]) -> MemoryState | None:
        """Memory state after a card's whole history of (rating, when) reviews."""
        state = None
        for rating, when in reviews:
            state = self.review(state, rating, when)
        return state


def _clamp_difficulty(d: float) -> float:
    return min(max(d, MIN_DIFFICULTY), MAX_DIFFICULTY)
