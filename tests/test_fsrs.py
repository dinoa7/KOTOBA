import random
from datetime import datetime, timedelta, timezone

import pytest

from app.fsrs import AGAIN, EASY, FSRS, GOOD, HARD, rating_from_quality

T0 = datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc)


def test_quality_mapping_matches_sm2_pass_fail_boundary():
    assert [rating_from_quality(q) for q in range(6)] == [AGAIN, AGAIN, AGAIN, HARD, GOOD, EASY]
    with pytest.raises(ValueError):
        rating_from_quality(6)


def test_first_review_sets_initial_stability_by_rating():
    f = FSRS()
    stabilities = [f.review(None, r, T0).stability for r in (AGAIN, HARD, GOOD, EASY)]
    assert stabilities == sorted(stabilities) and stabilities[2] == pytest.approx(2.3065)
    difficulties = [f.review(None, r, T0).difficulty for r in (AGAIN, HARD, GOOD, EASY)]
    assert difficulties == sorted(difficulties, reverse=True)


def test_retrievability_is_90_percent_at_stability_and_decays():
    f = FSRS()
    assert f.retrievability(10.0, 0) == pytest.approx(1.0)
    assert f.retrievability(10.0, 10) == pytest.approx(0.9)
    assert f.retrievability(10.0, 30) < f.retrievability(10.0, 10)


def test_interval_equals_stability_at_90_and_shrinks_with_higher_retention():
    assert FSRS(0.9).interval_days(20.0) == 20
    assert FSRS(0.95).interval_days(20.0) < 20 < FSRS(0.8).interval_days(20.0)


def test_success_grows_stability_and_lapse_shrinks_it():
    f = FSRS()
    s1 = f.review(None, GOOD, T0)
    s2 = f.review(s1, GOOD, T0 + timedelta(days=3))
    assert s2.stability > s1.stability
    lapsed = f.review(s2, AGAIN, T0 + timedelta(days=20))
    assert lapsed.stability < s2.stability and lapsed.difficulty > s2.difficulty


def test_replay_equals_stepwise_review():
    f = FSRS()
    history = [(GOOD, T0), (HARD, T0 + timedelta(days=2)), (AGAIN, T0 + timedelta(days=9)), (EASY, T0 + timedelta(days=10))]
    state = None
    for rating, when in history:
        state = f.review(state, rating, when)
    assert f.replay(history) == state
    assert f.replay([]) is None


def test_matches_reference_fsrs_package_on_random_histories():
    """Review-by-review parity with the open-spaced-repetition `fsrs` package,
    configured the way KOTOBA schedules: whole days, no learning steps, no fuzz."""
    ref = pytest.importorskip("fsrs")
    rng = random.Random(7)
    for retention in (0.85, 0.9, 0.95):
        mine = FSRS(desired_retention=retention)
        theirs = ref.Scheduler(
            desired_retention=retention, learning_steps=(), relearning_steps=(), enable_fuzzing=False
        )
        for _ in range(60):
            card, state, now = ref.Card(), None, T0
            for _ in range(rng.randint(1, 12)):
                rating = rng.choice([AGAIN, HARD, GOOD, GOOD, GOOD, EASY])
                # Mix same-day repeats (KOTOBA re-queues in session) with multi-day gaps.
                now += timedelta(hours=rng.choice([1, 5, 30, 72, 240, 900, 3000]))
                state = mine.review(state, rating, now)
                card, _ = theirs.review_card(card, ref.Rating(rating), now)
                assert state.stability == pytest.approx(card.stability, rel=1e-9)
                assert state.difficulty == pytest.approx(card.difficulty, rel=1e-9)
                assert mine.interval_days(state.stability) == (card.due - now).days
