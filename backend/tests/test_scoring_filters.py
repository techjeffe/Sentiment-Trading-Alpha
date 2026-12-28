"""Issue #144: neutral-free net bias and per-symbol regime adaptation."""

from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from config.logic_loader import LOGIC
from services.analysis.signal_service import SignalService
from services.sentiment.engine import SentimentEngine

_EXTRACTION = {
    "event_type": "trade_policy", "confirmed": True, "source_count": 3,
    "exposure_type": "DIRECT", "bluster_count": 0, "substance_count": 3,
    "symbol_relevance": {"NVDA": {"relevant": True, "direction": "bearish"}},
    "bullish_count": 0, "bearish_count": 2, "neutral_count": 5,
}


def test_neutral_articles_dilute_bias_only_when_not_ignored(monkeypatch):
    ss = LOGIC["sentiment_scoring"]
    monkeypatch.setitem(ss, "soft_directional", {"enabled": False})
    monkeypatch.setitem(ss, "consensus_ignore_neutral", False)
    diluted = SentimentEngine.compute_symbol_scores(_EXTRACTION, "NVDA")
    monkeypatch.setitem(ss, "consensus_ignore_neutral", True)
    monkeypatch.setitem(ss, "direction_confidence_min", 0.28)
    ignored = SentimentEngine.compute_symbol_scores(_EXTRACTION, "NVDA")
    assert diluted["directional_score"] == 0.0
    assert ignored["signal_type"] == "SHORT" and ignored["directional_score"] < 0


def _buys(per_symbol: bool) -> set:
    cfg = copy.deepcopy(LOGIC)
    cfg["entry_thresholds"] = {"normal": 0.42, "closed_market": 0.42, "keep_normal": 0.3,
                               "keep_closed_market": 0.22, "by_symbol": {}, "short_multiplier": 1.0}
    cfg["regime_adaptation"] = {"enabled": True, "per_symbol": per_symbol}
    sentiment = {s: {"directional_score": 0.46, "confidence": 0.6, "signal_type": "LONG",
                     "urgency": "LOW"} for s in ("MSFT", "NET")}
    price_context = {"technical_indicators_msft": {"atr_14_pct": 2.0},
                     "technical_indicators_net": {"atr_14_pct": 5.4}}
    signal = SignalService(cfg).generate_trading_signal(
        sentiment, risk_profile="standard", price_context=price_context)
    return {r["underlying_symbol"] for r in (signal.recommendations or [])}


def test_volatile_symbol_raises_every_threshold_when_global():
    assert _buys(per_symbol=False) == set()


def test_volatile_symbol_only_raises_its_own_threshold_per_symbol():
    assert _buys(per_symbol=True) == {"MSFT"}
