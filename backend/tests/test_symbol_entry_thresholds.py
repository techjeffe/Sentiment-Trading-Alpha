"""Tests for issue #114: per-symbol entry thresholds (entry_thresholds.by_symbol)
and the asymmetric short gate (entry_thresholds.short_multiplier), plus the
SHORT blend alignment in SentimentService._derive_directional_score."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from config.logic_loader import LOGIC as _REAL_LOGIC
from services.analysis.signal_service import SignalService
from services.analysis.sentiment_service import SentimentService


def _config(**threshold_overrides) -> dict:
    cfg = copy.deepcopy(_REAL_LOGIC)
    cfg["entry_thresholds"] = {
        "normal": 0.42,
        "closed_market": 0.42,
        "keep_normal": 0.3,
        "keep_closed_market": 0.22,
        "by_symbol": {},
        "short_multiplier": 1.0,
        **threshold_overrides,
    }
    # Disable regime adaptation so tests exercise the raw thresholds.
    cfg["regime_adaptation"] = {"enabled": False}
    return cfg


def _sentiment(symbol: str, directional: float, confidence: float = 0.6) -> dict:
    return {
        symbol: {
            "directional_score": directional,
            "confidence": confidence,
            "signal_type": "LONG" if directional > 0 else "SHORT" if directional < 0 else "HOLD",
            "urgency": "LOW",
        }
    }


def _actions(cfg, sentiment_results, risk_profile: str = "aggressive", **kwargs) -> dict:
    svc = SignalService(cfg)
    signal = svc.generate_trading_signal(sentiment_results, risk_profile=risk_profile, **kwargs)
    return {
        rec["underlying_symbol"]: rec.get("action", "")
        for rec in (signal.recommendations or [])
    }


def test_global_threshold_unchanged_for_unmapped_symbol():
    cfg = _config()
    # 0.46 clears the global 0.42 gate -> BUY recommended.
    assert _actions(cfg, _sentiment("MSFT", 0.46)) == {"MSFT": "BUY"}


def test_by_symbol_override_blocks_entry():
    cfg = _config(by_symbol={"SPCX": 0.55})
    # 0.46 clears the global 0.42 gate but not SPCX's 0.55 override -> no entry.
    assert "SPCX" not in _actions(cfg, _sentiment("SPCX", 0.46))
    # 0.60 clears the override -> BUY.
    assert _actions(cfg, _sentiment("SPCX", 0.60)) == {"SPCX": "BUY"}


def test_by_symbol_override_is_per_symbol_only():
    cfg = _config(by_symbol={"SPCX": 0.55})
    actions = _actions(cfg, {**_sentiment("SPCX", 0.46), **_sentiment("MSFT", 0.46)})
    assert actions.get("SPCX", "") == ""
    assert actions.get("MSFT") == "BUY"


def test_short_multiplier_makes_shorts_harder():
    cfg = _config(short_multiplier=1.2)
    # Global 0.42 * 1.2 = 0.504 needed for a SHORT; 0.46 is not enough.
    assert "SPCY" not in _actions(cfg, _sentiment("SPCY", -0.46))
    assert _actions(cfg, _sentiment("SPCY", -0.55)) == {"SPCY": "SELL"}


def test_short_multiplier_does_not_affect_longs():
    cfg = _config(short_multiplier=1.2)
    assert _actions(cfg, _sentiment("MSFT", 0.46)) == {"MSFT": "BUY"}


def test_by_symbol_applies_to_crazy_profile_base_too():
    cfg = _config(by_symbol={"SPCX": 0.55})
    actions = _actions(cfg, _sentiment("SPCX", 0.46), risk_profile="crazy")
    # Crazy base is 0.35, but the per-symbol override raises the bar to 0.55.
    assert "SPCX" not in actions


def test_derive_directional_score_short_uses_configured_blend():
    svc = SentimentService(price_cache=None, logic_config=_REAL_LOGIC)
    blend = (_REAL_LOGIC.get("sentiment_scoring", {}) or {}).get("short_directional_blend", {})
    bw = float(blend.get("bluster_weight", 0.4))
    pw = float(blend.get("policy_weight", 0.6))
    bluster, policy = -0.8, 0.5
    expected = -(abs(bluster) * bw + policy * pw)
    got = svc._derive_directional_score("SHORT", policy, bluster, "")
    assert abs(got - expected) < 1e-6
    # Old max(|bluster|, policy) formula would have returned -0.8.
    assert got > -0.8