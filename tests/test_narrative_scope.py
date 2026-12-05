"""A lab-wide claim must be true of the whole lab."""
from modeldrift.narrative import Row, claim_cheap_matches_flagship


def _row(mid, label, tier, acc):
    return Row(mid, {"t": "2026-07-18T00:00:00Z", "acc": acc, "reliability": 1.0,
                     "latency_ms": 900, "out_chars": 40, "refusal_rate": 0.0},
               {"label": label, "group": "OpenAI", "tier": tier})


def test_one_losing_cheap_tier_blocks_the_lab_wide_claim():
    rows = [_row("o:5", "GPT-5", "flagship", 0.97), _row("o:5m", "GPT-5 mini", "mini", 1.0),
            _row("o:5n", "GPT-5 nano", "nano", 1.0), _row("o:4om", "GPT-4o mini", "mini", 0.8)]
    assert claim_cheap_matches_flagship(rows) is None


def test_the_claim_fires_when_every_cheap_tier_wins_and_says_every():
    rows = [_row("o:5", "GPT-5", "flagship", 0.97), _row("o:5m", "GPT-5 mini", "mini", 1.0),
            _row("o:5n", "GPT-5 nano", "nano", 0.98)]
    c = claim_cheap_matches_flagship(rows)
    assert c and "every cheaper tier" in c and "every cheaper tier beats its own flagship" in c


def test_a_single_cheap_tier_gets_a_singular_verb():
    rows = [_row("o:5", "GPT-5", "flagship", 0.97), _row("o:5m", "GPT-5 mini", "mini", 0.97)]
    c = claim_cheap_matches_flagship(rows)
    assert c and "its cheaper tier matches its own flagship" in c


def test_no_dash_punctuation_in_generated_prose():
    rows = [_row("o:5", "GPT-5", "flagship", 0.97), _row("o:5m", "GPT-5 mini", "mini", 1.0)]
    c = claim_cheap_matches_flagship(rows)
    assert "\u2014" not in c and "\u2013" not in c
