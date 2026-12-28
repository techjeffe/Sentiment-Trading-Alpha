from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace


sys.path.append(str(Path(__file__).resolve().parents[1]))

from config.logic_loader import LOGIC
from services.sentiment.engine import SentimentEngine
from services.sentiment.prompts import (
    SYMBOL_SPECIALIST_LEAN_HEADER,
    SYMBOL_SPECIALIST_RESPONSE_PROMPT,
    format_symbol_specialist_context_prompt,
)


def test_compute_symbol_scores_keeps_nonzero_bluster_when_mixed_rhetoric_and_substance():
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "regulatory",
            "confirmed": True,
            "bluster_phrases": ["could possibly", "may consider"],
            "substance_phrases": ["signed executive order", "enacted sanctions"],
            "source_count": 3,
            "symbol_relevance": {
                "QQQ": {
                    "relevant": True,
                    "direction": "bearish",
                }
            },
        },
        "QQQ",
    )

    assert result["bluster_score"] < 0.0
    assert result["bluster_score"] == -0.15
    assert result["policy_score"] > 0.0


def test_compute_symbol_scores_caps_broad_exposure_below_direct_asset_levels():
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "regulatory",
            "confirmed": True,
            "bluster_phrases": [],
            "substance_phrases": ["signed executive order", "enacted sanctions"],
            "source_count": 4,
            "exposure_type": "BROAD",
            "transmission_path": "Broad risk sentiment pressure on diversified equities.",
            "symbol_relevance": {
                "SPY": {
                    "relevant": True,
                    "direction": "bearish",
                    "mechanism": "Broad market sentiment weakens equities.",
                }
            },
        },
        "SPY",
    )

    assert result["exposure_type"] == "BROAD"
    assert result["transmission_path"] == "Broad risk sentiment pressure on diversified equities."
    assert result["policy_score"] == 0.4
    assert result["confidence"] <= 0.62


def test_compute_symbol_scores_cloud_backend_preserves_unrelated_and_noise():
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "noise",
            "confirmed": False,
            "bluster_count": 0,
            "substance_count": 0,
            "exposure_type": "UNRELATED",
            "source_count": 0,
            "symbol_relevance": {
                "NVDA": {
                    "relevant": False,
                    "direction": "bullish",
                    "mechanism": "No direct price mechanism.",
                }
            },
        },
        "NVDA",
        cloud_backend=True,
    )

    assert result["exposure_type"] == "UNRELATED"
    assert result["signal_type"] == "HOLD"
    assert result["directional_score"] == 0.0
    assert result["is_policy_change"] is False
    assert result["policy_score"] == 0.0
    assert result["confidence"] == 0.05


def test_compute_symbol_scores_spy_qqq_does_not_promote_noise():
    for sym in ("SPY", "QQQ"):
        result = SentimentEngine.compute_symbol_scores(
            {
                "event_type": "noise",
                "confirmed": False,
                "bluster_count": 0,
                "substance_count": 0,
                "exposure_type": "BROAD",
                "source_count": 2,
                "symbol_relevance": {
                    sym: {
                        "relevant": False,
                        "direction": "bullish",
                        "mechanism": "Celebrity gossip.",
                    }
                },
            },
            sym,
            cloud_backend=True,
        )
        assert result["signal_type"] == "HOLD"
        assert result["directional_score"] == 0.0
        assert result["is_policy_change"] is False


def test_compute_symbol_scores_zero_source_count_not_coerced_and_forces_hold():
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "monetary_policy",
            "confirmed": True,
            "bluster_count": 4,
            "substance_count": 0,
            "exposure_type": "DIRECT",
            "source_count": 0,
            "symbol_relevance": {
                "USO": {
                    "relevant": True,
                    "direction": "bearish",
                    "mechanism": "Stale >2h headline only.",
                }
            },
        },
        "USO",
    )

    assert result["source_count"] == 0
    assert result["signal_type"] == "HOLD"
    assert result["directional_score"] == 0.0
    assert result["confidence"] <= 0.30


def test_compute_symbol_scores_consensus_tie_forces_hold():
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "monetary_policy",
            "confirmed": True,
            "bluster_count": 0,
            "substance_count": 3,
            "exposure_type": "DIRECT",
            "source_count": 2,
            "bullish_count": 1,
            "bearish_count": 1,
            "neutral_count": 0,
            "symbol_relevance": {
                "SPY": {
                    "relevant": True,
                    "direction": "bullish",
                    "mechanism": "Conflicting Fed commentary.",
                }
            },
        },
        "SPY",
    )

    assert result["signal_type"] == "HOLD"
    assert result["directional_score"] == 0.0
    assert result["consensus_failed"] is True
    assert result["net_bias"] == 0.0


def test_compute_symbol_scores_consensus_noisy_minority_vs_neutral_majority_holds(monkeypatch):
    # Soft direction (#144) would give this HOLD a small lean; test consensus alone.
    monkeypatch.setitem(LOGIC["sentiment_scoring"], "soft_directional", {"enabled": False})
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "regulatory",
            "confirmed": False,
            "bluster_count": 4,
            "substance_count": 0,
            "exposure_type": "DIRECT",
            "source_count": 3,
            "bullish_count": 0,
            "bearish_count": 1,
            "neutral_count": 2,
            "symbol_relevance": {
                "BITO": {
                    "relevant": True,
                    "direction": "bearish",
                    "mechanism": "One noisy piece vs two neutral reports.",
                }
            },
        },
        "BITO",
    )

    assert result["signal_type"] == "HOLD"
    assert result["directional_score"] == 0.0
    assert result["consensus_failed"] is True


def test_compute_symbol_scores_consensus_clear_majority_fires_long():
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "monetary_policy",
            "confirmed": True,
            "bluster_count": 0,
            "substance_count": 3,
            "exposure_type": "DIRECT",
            "source_count": 3,
            "bullish_count": 3,
            "bearish_count": 0,
            "neutral_count": 0,
            "symbol_relevance": {
                "QQQ": {
                    "relevant": True,
                    "direction": "bullish",
                    "mechanism": "Confirmed 50bps Fed rate cut.",
                }
            },
        },
        "QQQ",
    )

    assert result["signal_type"] == "LONG"
    assert result["directional_score"] > 0.0
    assert result["consensus_failed"] is False
    assert result["net_bias"] == 1.0


def test_compute_symbol_scores_article_sentiments_weighted_by_recency():
    # Two fresh bullish articles (w=1.0) outweigh one stale bearish article (w=0.25)
    # net_bias = (2.0 - 0.25) / 2.25 = 0.778 >= 0.40 -> LONG
    bullish_res = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "monetary_policy",
            "confirmed": True,
            "bluster_count": 0,
            "substance_count": 3,
            "exposure_type": "DIRECT",
            "source_count": 3,
            "article_sentiments": [
                {"direction": "bullish", "weight": 1.0, "relevant": True},
                {"direction": "bullish", "weight": 1.0, "relevant": True},
                {"direction": "bearish", "weight": 0.25, "relevant": True},
            ],
            "symbol_relevance": {
                "QQQ": {"relevant": True, "direction": "bullish", "mechanism": "Fresh cut confirmed."}
            },
        },
        "QQQ",
    )
    assert bullish_res["signal_type"] == "LONG"
    assert bullish_res["directional_score"] > 0.0

    # Equal weights (1.0 vs 1.0) -> HOLD
    tie_res = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "monetary_policy",
            "confirmed": True,
            "bluster_count": 0,
            "substance_count": 3,
            "exposure_type": "DIRECT",
            "source_count": 2,
            "article_sentiments": [
                {"direction": "bullish", "weight": 1.0, "relevant": True},
                {"direction": "bearish", "weight": 1.0, "relevant": True},
            ],
            "symbol_relevance": {
                "QQQ": {"relevant": True, "direction": "bullish", "mechanism": "Mixed."}
            },
        },
        "QQQ",
    )
    assert tie_res["signal_type"] == "HOLD"
    assert tie_res["directional_score"] == 0.0


def test_extract_relevant_articles_removes_10pct_coverage_fallback():
    engine = SentimentEngine(model_name="dummy")
    engine.clear_cache()

    async def _run():
        posts = [
            SimpleNamespace(title="OPEC announces crude oil supply cut", summary="", content="", keywords=[]),
        ] + [
            SimpleNamespace(title=f"Local bakery opens new branch #{i}", summary="", content="", keywords=[])
            for i in range(19)
        ]
        result = await engine.extract_relevant_articles(
            posts=posts,
            symbols=["USO", "NVDA"],
            extraction_model="dummy",
            persisted_proxy_terms_by_symbol={"NVDA": ["nvidia", "gpu"]},
        )
        # 1/20 = 5% < 10%, must NOT fall back to dumping all 20 articles
        assert len(result["filtered_posts"]) == 1
        assert len(result["posts_by_symbol"]["USO"]) == 1
        assert result["posts_by_symbol"]["NVDA"] == []
        assert result["exposure_hints_by_symbol"]["NVDA"] == "UNRELATED"

    asyncio.run(_run())


def test_extract_relevant_articles_custom_fallback_excludes_generic_earnings_terms():
    engine = SentimentEngine(model_name="dummy")
    engine.clear_cache()

    async def _run():
        async def fail_llm(*args, **kwargs):
            raise RuntimeError("LLM offline")

        engine._call_ollama = fail_llm  # type: ignore[assignment]
        posts = [
            SimpleNamespace(
                title="Apple reports strong Q3 earnings and revenue guidance beat per analyst",
                summary="",
                content="",
                keywords=[],
            ),
        ]
        result = await engine.extract_relevant_articles(
            posts=posts,
            symbols=["ZZZZ"],
            extraction_model="dummy",
        )
        assert result["posts_by_symbol"]["ZZZZ"] == []
        assert result["filtered_posts"] == []
        assert result["exposure_hints_by_symbol"]["ZZZZ"] == "UNRELATED"
        terms_lower = [t.lower() for t in result["proxy_terms_by_symbol"]["ZZZZ"]]
        assert "earnings" not in terms_lower
        assert "revenue" not in terms_lower
        assert "guidance" not in terms_lower
        assert "analyst" not in terms_lower

    asyncio.run(_run())


def test_extract_relevant_articles_short_token_word_boundary_prevents_false_hits():
    engine = SentimentEngine(model_name="dummy")
    engine.clear_cache()

    async def _run():
        posts = [
            SimpleNamespace(
                title="Analysts said market turmoil weighed on regional banks",
                summary="",
                content="",
                keywords=[],
            ),
        ]
        result = await engine.extract_relevant_articles(
            posts=posts,
            symbols=["USO", "NVDA"],
            extraction_model="dummy",
            persisted_proxy_terms_by_symbol={"NVDA": ["ai", "nvidia"]},
        )
        # "said" contains "ai", "turmoil" contains "oil" — word boundaries must block both
        assert result["posts_by_symbol"]["USO"] == []
        assert result["posts_by_symbol"]["NVDA"] == []
        assert result["filtered_posts"] == []

    asyncio.run(_run())


def test_prompts_allow_unrelated_and_noise_without_broad_coercion():
    assert "It is NOT random noise" not in SYMBOL_SPECIALIST_LEAN_HEADER
    assert "at minimum classify it as BROAD" not in SYMBOL_SPECIALIST_LEAN_HEADER
    assert "UNRELATED" in SYMBOL_SPECIALIST_LEAN_HEADER
    assert "coarse pre-filter" in SYMBOL_SPECIALIST_LEAN_HEADER
    assert "unique fresh (<2h) source count" in SYMBOL_SPECIALIST_RESPONSE_PROMPT
    assert "bullish_count" in SYMBOL_SPECIALIST_RESPONSE_PROMPT

    rendered = format_symbol_specialist_context_prompt(
        symbol="NVDA",
        text="Test article",
        source_count=1,
    )
    assert "1 unique fresh (<2h) source" in rendered

    rendered_zero = format_symbol_specialist_context_prompt(
        symbol="NVDA",
        text="Stale article",
        source_count=0,
    )
    assert "0 fresh (<2h) sources" in rendered_zero


def test_analyze_with_context_enforces_authoritative_source_count():
    engine = SentimentEngine(model_name="dummy")
    engine.clear_cache()

    async def _run():
        async def fake_call(*args, **kwargs):
            return {
                "response": json.dumps({
                    "event_type": "monetary_policy",
                    "confirmed": True,
                    "bluster_count": 0,
                    "substance_count": 3,
                    "exposure_type": "DIRECT",
                    "symbol_relevance": {
                        "SPY": {
                            "relevant": True,
                            "direction": "bullish",
                            "mechanism": "Fed cut rates 50bps.",
                        }
                    },
                    "source_count": 10,  # LLM tries to inflate count
                    "bullish_count": 1,
                    "bearish_count": 0,
                    "neutral_count": 0,
                    "trading_type": "SWING",
                })
            }

        engine._call_ollama = fake_call  # type: ignore[assignment]
        res = await engine.analyze(
            text="Fed cuts rates",
            text_source="aggregated_spy",
            include_context=True,
            context_data={"source_count": 0, "active_symbol_price": 500.0},
            specialist_symbol="SPY",
        )
        assert res.parsed_payload["source_count"] == 0
        assert res.signal_type == "HOLD"
        assert res.confidence <= 0.30

    asyncio.run(_run())


def test_compute_symbol_scores_empty_article_sentiments_does_not_coerce_source_count_to_zero():
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "monetary_policy",
            "confirmed": True,
            "bluster_count": 0,
            "substance_count": 3,
            "exposure_type": "DIRECT",
            "article_sentiments": [],
            "symbol_relevance": {
                "QQQ": {
                    "relevant": True,
                    "direction": "bullish",
                    "mechanism": "Fed cut rates 50bps.",
                }
            },
        },
        "QQQ",
    )

    assert result["source_count"] == 1
    assert result["policy_score"] > 0.50
    assert result["confidence"] > 0.50

    bluster_res = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "monetary_policy",
            "confirmed": False,
            "bluster_count": 4,
            "substance_count": 0,
            "exposure_type": "DIRECT",
            "article_sentiments": [],
            "symbol_relevance": {
                "USO": {
                    "relevant": True,
                    "direction": "bearish",
                    "mechanism": "Pure unconfirmed rhetoric.",
                }
            },
        },
        "USO",
    )

    assert bluster_res["source_count"] == 1
    assert bluster_res["signal_type"] == "SHORT"
    assert bluster_res["directional_score"] < 0.0


def test_compute_symbol_scores_and_parse_response_case_insensitive_symbol_relevance():
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "regulatory",
            "confirmed": True,
            "bluster_count": 0,
            "substance_count": 3,
            "exposure_type": "DIRECT",
            "source_count": 2,
            "symbol_relevance": {
                "nvda": {
                    "relevant": True,
                    "direction": "bullish",
                    "mechanism": "Export rule easing boosts GPU shipments.",
                }
            },
        },
        "NVDA",
    )

    assert result["signal_type"] == "LONG"
    assert result["directional_score"] > 0.0

    engine = SentimentEngine(model_name="dummy")
    engine.clear_cache()

    async def _run():
        async def fake_call(*args, **kwargs):
            return {
                "response": json.dumps({
                    "event_type": "regulatory",
                    "confirmed": True,
                    "bluster_count": 0,
                    "substance_count": 3,
                    "exposure_type": "DIRECT",
                    "symbol_relevance": {
                        "nvda": {
                            "relevant": True,
                            "direction": "bullish",
                            "mechanism": "Export rule easing boosts GPU shipments.",
                        }
                    },
                    "source_count": 2,
                    "bullish_count": 2,
                    "bearish_count": 0,
                    "neutral_count": 0,
                    "trading_type": "SWING",
                })
            }

        engine._call_ollama = fake_call  # type: ignore[assignment]
        res = await engine.analyze(
            text="Export rule eased for Nvidia GPUs",
            text_source="aggregated_nvda",
            include_context=True,
            context_data={"source_count": 2, "active_symbol_price": 135.0},
            specialist_symbol="NVDA",
        )
        assert res.entry_symbol == "NVDA"
        assert res.signal_type == "LONG"
        assert "Direct exposure to NVDA" in res.analyst_writeup
        assert "Export rule easing boosts GPU shipments." in res.analyst_writeup

    asyncio.run(_run())


def test_compute_symbol_scores_noise_event_blocks_bluster_only_short():
    result = SentimentEngine.compute_symbol_scores(
        {
            "event_type": "noise",
            "confirmed": False,
            "bluster_count": 4,
            "substance_count": 0,
            "exposure_type": "DIRECT",
            "source_count": 1,
            "symbol_relevance": {
                "USO": {
                    "relevant": True,
                    "direction": "bearish",
                    "mechanism": "Sensationalist non-catalyst chatter.",
                }
            },
        },
        "USO",
        technical_indicators={"rsi_14": 75.0},
    )

    assert result["signal_type"] == "HOLD"
    assert result["directional_score"] == 0.0


def test_extract_relevant_articles_suppresses_is_macro_false_fed_match_on_index_etfs():
    engine = SentimentEngine(model_name="dummy")
    engine.clear_cache()

    async def _run():
        posts = [
            SimpleNamespace(
                title="Fed contractor releases minor payroll patch",
                summary="",
                content="Mentions Fed without macro policy implications.",
                keywords=[],
                is_macro=False,
            ),
            SimpleNamespace(
                title="SPY options volume hits weekly high",
                summary="",
                content="Explicit SPY mention.",
                keywords=[],
                is_macro=False,
            ),
        ]
        result = await engine.extract_relevant_articles(
            posts=posts,
            symbols=["SPY", "QQQ"],
            extraction_model="dummy",
        )
        assert len(result["posts_by_symbol"]["SPY"]) == 1
        assert result["posts_by_symbol"]["SPY"][0].title == "SPY options volume hits weekly high"
        assert result["posts_by_symbol"]["QQQ"] == []
        assert len(result["filtered_posts"]) == 1

    asyncio.run(_run())
