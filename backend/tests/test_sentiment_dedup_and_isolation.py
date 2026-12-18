from __future__ import annotations

import asyncio
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.append(str(Path(__file__).resolve().parents[1]))

from config.logic_loader import LOGIC
from database.models import AnalysisResult, Base
from services.analysis.sentiment_service import SentimentService
from services.sentiment.engine import SentimentEngine


def _make_service() -> SentimentService:
    return SentimentService(price_cache=None, logic_config=LOGIC)


def _extraction_json(symbol: str, *, direction: str = "bullish", source_count: int = 1, event_type: str = "monetary_policy") -> dict:
    return {
        "response": json.dumps({
            "event_type": event_type,
            "confirmed": True,
            "bluster_count": 0,
            "substance_count": 3,
            "exposure_type": "DIRECT",
            "symbol_relevance": {
                symbol: {
                    "relevant": True,
                    "direction": direction,
                    "mechanism": f"Confirmed catalyst for {symbol}.",
                }
            },
            "source_count": source_count,
            "bullish_count": 1 if direction == "bullish" else 0,
            "bearish_count": 1 if direction == "bearish" else 0,
            "neutral_count": 1 if direction == "neutral" else 0,
            "trading_type": "SWING",
        })
    }


def test_zero_match_non_index_symbol_returns_immediate_hold_without_llm():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    posts = [
        SimpleNamespace(
            source="Reuters",
            title="OPEC agrees to cut crude oil output by 1M bpd",
            summary="Crude oil rallied after OPEC announcement.",
            content="Crude oil rallied after OPEC announcement.",
            keywords=["oil", "opec"],
            published_date=now - timedelta(minutes=20),
        ),
    ]
    called_symbols: list[str] = []

    async def fake_call_ollama(self, prompt, **kwargs):
        # Identify symbol from specialist prompt header
        for sym in ("USO", "NVDA", "BITO"):
            if f"fact extraction for {sym} " in prompt:
                called_symbols.append(sym)
                return _extraction_json(sym, direction="bullish", source_count=1, event_type="geopolitical")
        raise AssertionError("Unexpected prompt")

    service = _make_service()
    with patch.object(SentimentEngine, "_call_ollama", fake_call_ollama):
        results, trace = asyncio.run(
            service.analyze_sentiment(
                posts=posts,
                symbols=["USO", "NVDA", "BITO"],
                price_context={"uso_price": 75.0, "nvda_price": 130.0, "bito_price": 24.0},
                prompt_overrides=None,
                model_name="qwen3:8b",
                extraction_model="qwen3:8b",
                symbol_proxy_terms_by_symbol={"NVDA": ["nvidia", "gpu", "datacenter"]},
                now_ts=now,
            )
        )

    assert called_symbols == ["USO"]
    for zero_sym in ("NVDA", "BITO"):
        res = results[zero_sym]
        assert res["signal_type"] == "HOLD"
        assert res["confidence"] == 0.05
        assert res["exposure_type"] == "UNRELATED"
        assert res["event_type"] == "noise"
        assert res["source_count"] == 0
        assert res["directional_score"] == 0.0
        assert res["has_fresh_news"] is False
        assert res["earliest_unpublished_article_ts"] is None

    assert results["USO"]["source_count"] == 1
    assert results["USO"]["has_fresh_news"] is True
    assert trace["stage_metrics"]["stage2"]["details"]["source_count_by_symbol"]["NVDA"] == 0
    assert trace["stage_metrics"]["stage2"]["details"]["has_fresh_news_by_symbol"]["NVDA"] is False


def test_zero_match_all_symbols_returns_hold_without_value_error():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    posts = [
        SimpleNamespace(
            source="Local Sports",
            title=f"High school basketball tournament final #{i}",
            summary="Local sports coverage.",
            content="Local sports coverage.",
            keywords=[],
            published_date=now - timedelta(minutes=15),
        )
        for i in range(15)
    ]

    async def should_not_call(self, *args, **kwargs):
        raise AssertionError("Stage 2 LLM should not be called when zero symbols match")

    service = _make_service()
    with patch.object(SentimentEngine, "_call_ollama", should_not_call):
        results, trace = asyncio.run(
            service.analyze_sentiment(
                posts=posts,
                symbols=["USO", "BITO", "NVDA"],
                price_context={},
                prompt_overrides=None,
                model_name="qwen3:8b",
                extraction_model="qwen3:8b",
                symbol_proxy_terms_by_symbol={"NVDA": ["nvidia", "gpu"]},
                now_ts=now,
            )
        )

    assert trace["stage1"]["filtered_article_count"] == 0
    for sym in ("USO", "BITO", "NVDA"):
        assert results[sym]["signal_type"] == "HOLD"
        assert results[sym]["confidence"] == 0.05
        assert results[sym]["exposure_type"] == "UNRELATED"
        assert results[sym]["source_count"] == 0


def test_stage1_skipped_still_isolates_per_symbol():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source": "CoinDesk",
            "title": "Bitcoin surges after SEC crypto ETF custody approval",
            "content": "Bitcoin and BTC inflows accelerate.",
            "published_at": now - timedelta(minutes=10),
        }
    ]
    called_symbols: list[str] = []

    async def fake_call_ollama(self, prompt, **kwargs):
        for sym in ("IBIT", "USO"):
            if f"fact extraction for {sym} " in prompt:
                called_symbols.append(sym)
                return _extraction_json(sym, direction="bullish", source_count=1, event_type="regulatory")
        raise AssertionError("Unexpected symbol")

    service = _make_service()
    with patch.object(SentimentEngine, "_call_ollama", fake_call_ollama):
        results, trace = asyncio.run(
            service.analyze_sentiment(
                posts=posts,
                symbols=["IBIT", "USO"],
                price_context={},
                prompt_overrides=None,
                model_name=None,
                extraction_model=None,
                reasoning_model="qwen3:8b",
                now_ts=now,
            )
        )

    assert trace["stage_metrics"]["stage1"]["status"] == "skipped"
    assert called_symbols == ["IBIT"]
    assert results["USO"]["signal_type"] == "HOLD"
    assert results["USO"]["confidence"] == 0.05
    assert results["USO"]["exposure_type"] == "UNRELATED"
    assert results["USO"]["source_count"] == 0


def test_spy_qqq_macro_fallback_only_triggers_on_explicit_macro_tags():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    service = _make_service()

    # Case 1: Only single-stock / explicit is_macro=False articles -> SPY/QQQ must HOLD
    non_macro_posts = [
        {
            "source": "TechBlog",
            "title": "Acme Widget Corp opens new regional warehouse",
            "content": "Warehouse logistics expansion.",
            "is_macro": False,
            "published_at": now - timedelta(minutes=15),
        },
        {
            "source": "EnergyWire",
            "title": "OPEC+ ministers meet on crude oil quotas",
            "content": "Oil supply meeting.",
            "is_macro": False,
            "published_at": now - timedelta(minutes=10),
        },
    ]

    async def fail_if_called(self, prompt, **kwargs):
        for sym in ("SPY", "QQQ", "NVDA"):
            if f"fact extraction for {sym} " in prompt:
                raise AssertionError(f"Should not call LLM for {sym}")
        return _extraction_json("USO", direction="bullish", source_count=1, event_type="geopolitical")

    with patch.object(SentimentEngine, "_call_ollama", fail_if_called):
        res_no_macro, _ = asyncio.run(
            service.analyze_sentiment(
                posts=non_macro_posts,
                symbols=["SPY", "QQQ", "NVDA"],
                price_context={},
                prompt_overrides=None,
                model_name="qwen3:8b",
                extraction_model="qwen3:8b",
                symbol_proxy_terms_by_symbol={"NVDA": ["nvidia"]},
                now_ts=now,
            )
        )
    for sym in ("SPY", "QQQ", "NVDA"):
        assert res_no_macro[sym]["signal_type"] == "HOLD"
        assert res_no_macro[sym]["confidence"] == 0.05
        assert res_no_macro[sym]["exposure_type"] == "UNRELATED"

    # Case 2: Explicitly tagged macro policy article (without SPY/QQQ proxy keywords)
    explicit_macro_posts = [
        {
            "source": "MacroDesk",
            "title": "Global central bankers coordinate cross-border dollar liquidity facility",
            "content": "Coordinated liquidity swap lines announced.",
            "is_macro": True,
            "category": "monetary_policy",
            "published_at": now - timedelta(minutes=12),
        }
    ]
    called_syms: list[str] = []

    async def fake_macro_call(self, prompt, **kwargs):
        for sym in ("SPY", "QQQ", "USO"):
            if f"fact extraction for {sym} " in prompt:
                called_syms.append(sym)
                return _extraction_json(sym, direction="bullish", source_count=1, event_type="monetary_policy")
        raise AssertionError("Unexpected")

    with patch.object(SentimentEngine, "_call_ollama", fake_macro_call):
        res_macro, trace_macro = asyncio.run(
            service.analyze_sentiment(
                posts=explicit_macro_posts,
                symbols=["SPY", "QQQ", "USO"],
                price_context={},
                prompt_overrides=None,
                model_name="qwen3:8b",
                extraction_model="qwen3:8b",
                now_ts=now,
            )
        )

    assert set(called_syms) == {"SPY", "QQQ"}
    assert res_macro["USO"]["signal_type"] == "HOLD"
    assert res_macro["USO"]["exposure_type"] == "UNRELATED"
    assert res_macro["SPY"]["source_count"] == 1
    assert res_macro["QQQ"]["source_count"] == 1
    assert trace_macro["stage_metrics"]["stage2"]["details"]["macro_fallback_symbols"] == ["QQQ", "SPY"]


def test_build_symbol_specific_news_context_has_no_shared_macro_spillover():
    service = _make_service()
    posts = [
        SimpleNamespace(
            source="OilWire",
            title="Crude oil tankers reroute around storm",
            summary="Oil shipping update",
            content="Crude oil shipping update",
            keywords=["oil"],
        )
    ]
    ctx = service._build_symbol_specific_news_context(posts, "NVDA", "fallback", proxy_terms=["nvidia", "gpu"])
    assert "No article in this batch matched NVDA proxy terms" in ctx
    assert "Do NOT assume DIRECT exposure for NVDA" in ctx
    assert "Shared macro headlines" not in ctx
    assert "shared macro headlines" not in ctx.lower()
    assert "Crude oil tankers" not in ctx
    assert "Oil shipping update" not in ctx
    assert "fallback" not in ctx


def test_syndicated_copies_collapse_to_single_source_count():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    outlets = [
        "Reuters", "Bloomberg", "CNBC", "MarketWatch", "WSJ",
        "Yahoo Finance", "Seeking Alpha", "Benzinga", "Investing.com", "AFP",
    ]
    headlines = [
        "OPEC+ agrees to cut crude oil output by 1M bpd",
        "UPDATE 1-OPEC+ agrees to cut crude oil output by 1M bpd - Reuters",
        "OPEC+ agrees to cut crude oil output by 1M bpd | CNBC",
        "OPEC+ agrees to cut crude oil output by 1M bpd (AP)",
        "BREAKING: OPEC+ agrees to cut crude oil output by 1M bpd",
        "OPEC+ agrees to cut crude oil output by 1M bpd - Bloomberg",
        "UPDATE 2 - OPEC+ agrees to cut crude oil output by 1M bpd",
        "OPEC+ agrees to cut crude oil output by 1M bpd - WSJ",
        "EXCLUSIVE: OPEC+ agrees to cut crude oil output by 1M bpd",
        "OPEC+ agrees to cut crude oil output by 1M bpd - AFP",
    ]
    posts = [
        SimpleNamespace(
            source=outlet,
            title=headline,
            summary="OPEC+ ministers confirmed a 1M bpd crude oil production cut.",
            content="OPEC+ ministers confirmed a 1M bpd crude oil production cut.",
            keywords=["oil", "opec"],
            published_date=now - timedelta(minutes=30 - idx),
        )
        for idx, (outlet, headline) in enumerate(zip(outlets, headlines))
    ]
    captured_prompts: list[str] = []

    async def fake_call(self, prompt, **kwargs):
        captured_prompts.append(prompt)
        # Even if LLM echoes 10, Python must compute and enforce 1
        return _extraction_json("USO", direction="bullish", source_count=10, event_type="geopolitical")

    service = _make_service()
    with patch.object(SentimentEngine, "_call_ollama", fake_call):
        results, trace = asyncio.run(
            service.analyze_sentiment(
                posts=posts,
                symbols=["USO"],
                price_context={"uso_price": 76.0},
                prompt_overrides=None,
                model_name="qwen3:8b",
                extraction_model="qwen3:8b",
                now_ts=now,
            )
        )

    assert len(captured_prompts) == 1
    assert "1 unique fresh (<2h) source" in captured_prompts[0]
    assert "also carried by 9 other outlets" in captured_prompts[0]
    assert results["USO"]["source_count"] == 1
    assert results["USO"]["parsed_payload"]["source_count"] == 1
    assert results["USO"]["has_fresh_news"] is True
    assert results["USO"]["earliest_unpublished_article_ts"] == (now - timedelta(minutes=30)).isoformat()
    assert trace["stage_metrics"]["stage2"]["details"]["source_count_by_symbol"]["USO"] == 1


def test_distinct_fresh_articles_count_unique_publishers():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    # 3 distinct stories across 3 different publishers -> source_count == 3
    posts_3_pubs = [
        SimpleNamespace(
            source="Reuters",
            title="OPEC+ approves emergency crude oil output cut",
            content="Crude oil production cut.",
            published_date=now - timedelta(minutes=15),
        ),
        SimpleNamespace(
            source="EIA",
            title="US crude oil inventories drop 6.5 million barrels in weekly report",
            content="EIA crude oil stocks fell.",
            published_date=now - timedelta(minutes=25),
        ),
        SimpleNamespace(
            source="Bloomberg",
            title="Gulf Coast refinery fire halts gasoline and diesel shipments",
            content="Refinery outage disrupts fuel supply.",
            published_date=now - timedelta(minutes=35),
        ),
    ]
    # Same 3 distinct stories from the SAME publisher -> source_count == 1
    posts_1_pub = [
        SimpleNamespace(
            source="Reuters",
            title=p.title,
            content=p.content,
            published_date=p.published_date,
        )
        for p in posts_3_pubs
    ]

    async def fake_call(self, prompt, **kwargs):
        return _extraction_json("USO", direction="bullish", source_count=3, event_type="geopolitical")

    service = _make_service()
    with patch.object(SentimentEngine, "_call_ollama", fake_call):
        res_3, _ = asyncio.run(
            service.analyze_sentiment(
                posts=posts_3_pubs,
                symbols=["USO"],
                price_context={},
                prompt_overrides=None,
                model_name="qwen3:8b",
                extraction_model="qwen3:8b",
                now_ts=now,
            )
        )
        res_1, _ = asyncio.run(
            service.analyze_sentiment(
                posts=posts_1_pub,
                symbols=["USO"],
                price_context={},
                prompt_overrides=None,
                model_name="qwen3:8b",
                extraction_model="qwen3:8b",
                now_ts=now,
            )
        )

    assert res_3["USO"]["source_count"] == 3
    assert res_1["USO"]["source_count"] == 1


def test_stale_articles_and_mixed_timestamps_produce_zero_fresh_sources():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    posts = [
        # Naive datetime (3h old)
        {
            "source": "Reuters",
            "title": "OPEC talks continue over crude oil production quotas",
            "content": "Older oil coverage.",
            "published_at": (now - timedelta(hours=3)).replace(tzinfo=None),
        },
        # ISO string with Z (8h old)
        {
            "source": "Bloomberg",
            "title": "Refinery maintenance trims weekly crude oil demand",
            "content": "Much older oil coverage.",
            "published_date": (now - timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
        # discovered_at only (4h old)
        SimpleNamespace(
            source="CNBC",
            title="WTI crude settles flat ahead of inventory data",
            content="WTI crude settles.",
            discovered_at=now - timedelta(hours=4),
        ),
    ]
    captured_prompts: list[str] = []

    async def fake_call(self, prompt, **kwargs):
        captured_prompts.append(prompt)
        return _extraction_json("USO", direction="bullish", source_count=5, event_type="geopolitical")

    service = _make_service()
    with patch.object(SentimentEngine, "_call_ollama", fake_call):
        results, _ = asyncio.run(
            service.analyze_sentiment(
                posts=posts,
                symbols=["USO"],
                price_context={},
                prompt_overrides=None,
                model_name="qwen3:8b",
                extraction_model="qwen3:8b",
                now_ts=now,
            )
        )

    assert results["USO"]["source_count"] == 0
    assert results["USO"]["has_fresh_news"] is False
    assert results["USO"]["earliest_unpublished_article_ts"] is None
    # Enforced source_count == 0 in compute_symbol_scores forces HOLD and low confidence
    assert results["USO"]["signal_type"] == "HOLD"
    assert results["USO"]["confidence"] <= 0.30
    assert "[STALE]" in captured_prompts[0]
    assert "[PRIOR]" in captured_prompts[0]


def test_recency_prompt_ordering_and_earliest_unpublished_with_prior_run_ts():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    prior_run = now - timedelta(minutes=45)
    ts_old_stale = now - timedelta(hours=7)
    ts_prior_seen = now - timedelta(minutes=60)  # < 2h, but <= prior_run
    ts_new_earliest = now - timedelta(minutes=25)  # > prior_run (earliest unseen)
    ts_new_latest = now - timedelta(minutes=5)  # > prior_run (newest)

    posts = [
        SimpleNamespace(
            source="OldOutlet",
            title="Stale crude oil commentary from overnight session",
            content="A" * 500,
            published_date=ts_old_stale,
        ),
        SimpleNamespace(
            source="PriorOutlet",
            title="Crude oil inventories steady before prior run",
            content="B" * 500,
            published_date=ts_prior_seen,
        ),
        SimpleNamespace(
            source="EarliestNewOutlet",
            title="First fresh crude oil pipeline disruption confirmed",
            content="C" * 500,
            published_date=ts_new_earliest,
        ),
        SimpleNamespace(
            source="NewestOutlet",
            title="Latest OPEC emergency crude oil supply cut enacted",
            content="D" * 500,
            published_date=ts_new_latest,
        ),
    ]
    captured_prompts: list[str] = []

    async def fake_call(self, prompt, **kwargs):
        captured_prompts.append(prompt)
        return _extraction_json("USO", direction="bullish", source_count=3, event_type="geopolitical")

    service = _make_service()
    with patch.object(SentimentEngine, "_call_ollama", fake_call):
        results, _ = asyncio.run(
            service.analyze_sentiment(
                posts=posts,
                symbols=["USO"],
                price_context={},
                prompt_overrides=None,
                model_name="qwen3:8b",
                extraction_model="qwen3:8b",
                prior_run_ts=prior_run,
                now_ts=now,
            )
        )

    prompt = captured_prompts[0]
    pos_newest = prompt.index("Latest OPEC emergency crude oil supply cut enacted")
    pos_earliest_new = prompt.index("First fresh crude oil pipeline disruption confirmed")
    pos_prior = prompt.index("Crude oil inventories steady before prior run")
    pos_stale = prompt.index("Stale crude oil commentary from overnight session")
    assert pos_newest < pos_earliest_new < pos_prior < pos_stale
    assert "[FRESH / NEW] | weight=1.00" in prompt
    assert "[PRIOR] | weight=0.40" in prompt
    assert "[STALE] | weight=0.15" in prompt
    assert results["USO"]["has_fresh_news"] is True
    assert results["USO"]["earliest_unpublished_article_ts"] == ts_new_earliest.isoformat()


def test_prior_run_ts_autoloaded_from_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    try:
        now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
        db.add(
            AnalysisResult(
                request_id="prev-run",
                timestamp=now - timedelta(minutes=30),
                sentiment_data={"USO": {"confidence": 0.5}},
                signal={"signal_type": "HOLD", "urgency": "LOW"},
            )
        )
        db.commit()

        posts = [
            SimpleNamespace(
                source="Reuters",
                title="Earlier crude oil headline seen before DB prior run",
                content="Crude oil earlier.",
                published_date=now - timedelta(minutes=45),
            ),
            SimpleNamespace(
                source="Bloomberg",
                title="Newer crude oil headline published after DB prior run",
                content="Crude oil newer.",
                published_date=now - timedelta(minutes=10),
            ),
        ]

        async def fake_call(self, prompt, **kwargs):
            return _extraction_json("USO", direction="bullish", source_count=2, event_type="geopolitical")

        service = _make_service()
        with patch.object(SentimentEngine, "_call_ollama", fake_call):
            results, _ = asyncio.run(
                service.analyze_sentiment(
                    posts=posts,
                    symbols=["USO"],
                    price_context={},
                    prompt_overrides=None,
                    model_name="qwen3:8b",
                    extraction_model="qwen3:8b",
                    db=db,
                    now_ts=now,
                )
            )

        assert results["USO"]["has_fresh_news"] is True
        assert results["USO"]["earliest_unpublished_article_ts"] == (now - timedelta(minutes=10)).isoformat()
    finally:
        db.close()


def test_mixed_batch_uso_and_explicit_macro_routes_to_spy_qqq():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source": "EnergyWire",
            "title": "OPEC+ agrees to cut crude oil output by 1M bpd",
            "content": "Crude oil supply cut takes effect next month.",
            "published_at": now - timedelta(minutes=15),
        },
        {
            "source": "MacroDesk",
            "title": "Global central bankers coordinate cross-border dollar liquidity facility",
            "content": "Coordinated liquidity swap lines announced without mentioning indexes.",
            "is_macro": True,
            "category": "monetary_policy",
            "published_at": now - timedelta(minutes=10),
        },
        {
            "source": "LocalBlog",
            "title": "Global central bankers conference cancelled after local storm",
            "content": "Opted out of macro classification.",
            "is_macro": False,
            "category": "monetary_policy",
            "published_at": now - timedelta(minutes=5),
        },
    ]

    for stage1_model in ("qwen3:8b", None):
        called_syms: list[str] = []
        prompts_by_sym: dict[str, str] = {}

        async def fake_call(self, prompt, **kwargs):
            for sym in ("USO", "SPY", "QQQ", "NVDA"):
                if f"fact extraction for {sym} " in prompt:
                    called_syms.append(sym)
                    prompts_by_sym[sym] = prompt
                    return _extraction_json(sym, direction="bullish", source_count=1, event_type="monetary_policy")
            raise AssertionError("Unexpected prompt")

        service = _make_service()
        with patch.object(SentimentEngine, "_call_ollama", fake_call):
            results, trace = asyncio.run(
                service.analyze_sentiment(
                    posts=posts,
                    symbols=["USO", "SPY", "QQQ", "NVDA"],
                    price_context={},
                    prompt_overrides=None,
                    model_name="qwen3:8b" if stage1_model else None,
                    extraction_model=stage1_model,
                    reasoning_model="qwen3:8b",
                    symbol_proxy_terms_by_symbol={"NVDA": ["nvidia", "gpu"]},
                    now_ts=now,
                )
            )

        assert set(called_syms) == {"USO", "SPY", "QQQ"}
        assert results["NVDA"]["signal_type"] == "HOLD"
        assert results["NVDA"]["exposure_type"] == "UNRELATED"
        assert results["SPY"]["source_count"] == 1
        assert results["QQQ"]["source_count"] == 1
        assert "coordinate cross-border dollar liquidity facility" in prompts_by_sym["SPY"]
        assert "conference cancelled after local storm" not in prompts_by_sym["SPY"]
        assert trace["stage_metrics"]["stage2"]["details"]["macro_fallback_symbols"] == ["QQQ", "SPY"]


def test_is_macro_false_with_fed_keyword_suppressed_for_index_etfs_in_stage1_and_context():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source": "TechWire",
            "title": "Fed contractor updates internal billing software",
            "content": "Routine vendor software update mentioning Fed without index impact.",
            "is_macro": False,
            "published_at": now - timedelta(minutes=15),
        },
    ]

    async def should_not_call(self, *args, **kwargs):
        raise AssertionError("Stage 2 LLM should not be called when is_macro=False suppresses SPY/QQQ")

    service = _make_service()
    for stage1_model in ("qwen3:8b", None):
        with patch.object(SentimentEngine, "_call_ollama", should_not_call):
            results, _ = asyncio.run(
                service.analyze_sentiment(
                    posts=posts,
                    symbols=["SPY", "QQQ"],
                    price_context={},
                    prompt_overrides=None,
                    model_name="qwen3:8b" if stage1_model else None,
                    extraction_model=stage1_model,
                    reasoning_model="qwen3:8b",
                    now_ts=now,
                )
            )
        for sym in ("SPY", "QQQ"):
            assert results[sym]["signal_type"] == "HOLD"
            assert results[sym]["exposure_type"] == "UNRELATED"
            assert results[sym]["source_count"] == 0

    ctx = service._build_symbol_specific_news_context(posts, "SPY", "fallback")
    assert "No article in this batch matched SPY proxy terms" in ctx
    assert "billing software" not in ctx

    # Explicit ETF ticker mention still matches even with is_macro=False
    explicit_ticker_post = [
        {
            "source": "MarketWire",
            "title": "SPY option volume spikes into close",
            "content": "Heavy SPY trading activity.",
            "is_macro": False,
            "published_at": now - timedelta(minutes=10),
        }
    ]
    ctx_explicit = service._build_symbol_specific_news_context(explicit_ticker_post, "SPY", "fallback")
    assert "SPY option volume spikes into close" in ctx_explicit


def test_cluster_with_stale_longer_copy_and_fresh_update_renders_fresh_with_full_budget():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    stale_long = SimpleNamespace(
        source="Reuters",
        title="OPEC agrees to cut crude oil output by 1M bpd",
        content="S" * 500,
        published_date=now - timedelta(hours=7),
    )
    fresh_short = SimpleNamespace(
        source="Bloomberg",
        title="UPDATE 1-OPEC agrees to cut crude oil output by 1M bpd - Bloomberg",
        content="F" * 240,
        published_date=now - timedelta(minutes=10),
    )

    service = _make_service()
    info = service._compute_symbol_freshness_and_context(
        posts=[stale_long, fresh_short],
        now=now,
        prior_run_ts=None,
    )
    prompt_text = info["prompt_text"]
    assert info["source_count"] == 1
    assert info["has_fresh_news"] is True
    assert "[FRESH / NEW]" in prompt_text
    assert "[STALE]" not in prompt_text
    assert "F" * 240 in prompt_text
    assert "Source: Bloomberg (also carried by 1 other outlet)" in prompt_text


def test_bipartite_matching_fresh_source_count_handles_shared_and_asymmetric_publishers():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    service = _make_service()

    # Case A: 2 distinct stories, both carried by {Reuters, Bloomberg} -> source_count == 2
    two_stories_same_two_pubs = [
        SimpleNamespace(
            source="Reuters",
            title="OPEC+ announces emergency crude oil output cut",
            content="Longer Reuters report on OPEC crude oil output cut " + ("X" * 200),
            published_date=now - timedelta(minutes=15),
        ),
        SimpleNamespace(
            source="Bloomberg",
            title="OPEC+ announces emergency crude oil output cut - Bloomberg",
            content="Short Bloomberg wire.",
            published_date=now - timedelta(minutes=14),
        ),
        SimpleNamespace(
            source="Reuters",
            title="US Gulf Coast refinery fire halts gasoline shipments",
            content="Longer Reuters report on Gulf Coast refinery outage " + ("Y" * 200),
            published_date=now - timedelta(minutes=25),
        ),
        SimpleNamespace(
            source="Bloomberg",
            title="US Gulf Coast refinery fire halts gasoline shipments - Bloomberg",
            content="Short Bloomberg wire.",
            published_date=now - timedelta(minutes=24),
        ),
    ]
    info_a = service._compute_symbol_freshness_and_context(
        posts=two_stories_same_two_pubs, now=now, prior_run_ts=None
    )
    assert info_a["source_count"] == 2

    # Case B: Asymmetric {AP, Reuters} + {AP} -> source_count == 2
    asymmetric_posts = [
        SimpleNamespace(
            source="AP",
            title="OPEC+ announces emergency crude oil output cut",
            content="AP wire " + ("X" * 200),
            published_date=now - timedelta(minutes=15),
        ),
        SimpleNamespace(
            source="Reuters",
            title="OPEC+ announces emergency crude oil output cut - Reuters",
            content="Reuters wire.",
            published_date=now - timedelta(minutes=14),
        ),
        SimpleNamespace(
            source="AP",
            title="US Gulf Coast refinery fire halts gasoline shipments",
            content="AP refinery report.",
            published_date=now - timedelta(minutes=25),
        ),
    ]
    info_b = service._compute_symbol_freshness_and_context(
        posts=asymmetric_posts, now=now, prior_run_ts=None
    )
    assert info_b["source_count"] == 2

    # Case C: 3 distinct stories solely by Reuters -> source_count == 1
    reuters_only = [
        SimpleNamespace(
            source="Reuters",
            title="OPEC+ announces emergency crude oil output cut",
            content="Story 1.",
            published_date=now - timedelta(minutes=15),
        ),
        SimpleNamespace(
            source="Reuters",
            title="US Gulf Coast refinery fire halts gasoline shipments",
            content="Story 2.",
            published_date=now - timedelta(minutes=20),
        ),
        SimpleNamespace(
            source="Reuters",
            title="Strait of Hormuz tanker delays lift Brent crude futures",
            content="Story 3.",
            published_date=now - timedelta(minutes=25),
        ),
    ]
    info_c = service._compute_symbol_freshness_and_context(
        posts=reuters_only, now=now, prior_run_ts=None
    )
    assert info_c["source_count"] == 1

    # Case D: Story 1 has {Reuters, Unknown} and Story 2 has {Reuters} -> 1 (unknown does not inflate)
    unknown_mixed = [
        SimpleNamespace(
            source="Reuters",
            title="OPEC+ announces emergency crude oil output cut",
            content="Story 1.",
            published_date=now - timedelta(minutes=15),
        ),
        SimpleNamespace(
            source="",
            title="OPEC+ announces emergency crude oil output cut",
            content="Unattributed copy.",
            published_date=now - timedelta(minutes=14),
        ),
        SimpleNamespace(
            source="Reuters",
            title="US Gulf Coast refinery fire halts gasoline shipments",
            content="Story 2.",
            published_date=now - timedelta(minutes=20),
        ),
    ]
    info_d = service._compute_symbol_freshness_and_context(
        posts=unknown_mixed, now=now, prior_run_ts=None
    )
    assert info_d["source_count"] == 1


def test_exact_2h_boundary_is_not_counted_as_fresh():
    now = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
    exact_2h = SimpleNamespace(
        source="Reuters",
        title="OPEC+ ministers conclude crude oil supply review",
        content="Exact 2h boundary article.",
        published_date=now - timedelta(hours=2),
    )

    service = _make_service()
    info = service._compute_symbol_freshness_and_context(
        posts=[exact_2h],
        now=now,
        prior_run_ts=None,
    )
    assert info["source_count"] == 0
    assert info["has_fresh_news"] is False
    assert info["earliest_unpublished_article_ts"] is None
    assert "[PRIOR]" in info["prompt_text"]
    assert "[FRESH / NEW]" not in info["prompt_text"]
