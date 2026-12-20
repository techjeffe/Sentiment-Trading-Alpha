"""Issue #121: risk-filter evaluation helpers."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.append(str(Path(__file__).resolve().parents[1]))

import risk_filter_eval as rf  # noqa: E402


def test_max_drawdown():
    assert rf.max_drawdown([1, -2, -1, 3, -1]) == pytest.approx(3.0)
    assert rf.max_drawdown([1, 1, 1]) == 0.0


def test_filters_match_expected_decisions():
    f = rf.FILTERS
    assert f["bearish_lean"]({"lean": -1}) and not f["bearish_lean"]({"lean": 1})
    assert f["high_bluster"]({"bluster": 0.5}) and not f["high_bluster"]({"bluster": 0.49})
    assert f["earnings_event"]({"reasoning": "Direct exposure to NVDA · Earnings, confirmed"})
    assert not f["earnings_event"]({"reasoning": "sector news"})
    assert f["policy_event"]({"reasoning": "regulatory, confirmed"}) and f["policy_event"]({"reasoning": "Trade policy shift"})
    assert f["no_matched_news"]({"n_posts": 0}) and not f["no_matched_news"]({"n_posts": 3})


def test_random_filter_percentile_detects_a_real_filter():
    # skipping exactly the losers beats nearly every random filter of the same size
    pnls = [-2.0] * 20 + [1.0] * 80
    keep = [p > 0 for p in pnls]
    assert rf.random_filter_percentile(pnls, keep, 200) > 0.99
    # a filter that skips winners does worse than random
    assert rf.random_filter_percentile(pnls, [p < 0 for p in pnls], 200) < 0.01


def test_percentile_is_none_when_nothing_skipped():
    assert rf.random_filter_percentile([1.0, 2.0], [True, True], 50) is None


def test_evaluate_filter_counts_skips():
    trades = [{"step_ts": f"s{i}", "symbol": "A", "pnl_pct": p} for i, p in enumerate([1.0, -1.0, 2.0, -2.0])]
    decs = {(t["step_ts"], "A"): {"lean": -1 if t["pnl_pct"] < 0 else 1} for t in trades}
    r = rf.evaluate_filter(trades, decs, rf.FILTERS["bearish_lean"], n_draws=100)
    assert r["skipped"] == 2 and r["kept"]["avg"] == pytest.approx(1.5) and r["base"]["avg"] == pytest.approx(0.0)
