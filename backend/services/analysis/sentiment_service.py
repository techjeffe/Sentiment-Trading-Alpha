"""
SentimentService — two-stage sentiment analysis pipeline.

Encapsulates _analyze_sentiment and all context-building helpers from the
original router.  Wraps SentimentEngine (from services.sentiment.engine)
and delegates Ollama calls to that class.

Data Scoping Note:
  - web_context_by_symbol is computed per-request via fetch_recent_symbol_web_context.
  - The aggregated news context is built from the current post batch only.
"""

from __future__ import annotations

import asyncio
from collections import deque
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from typing import Callable, Awaitable as AwaitableType
from sqlalchemy.orm import Session

from config.logic_loader import LOGIC
from config.market_constants import SYMBOL_RELEVANCE_TERMS
from schemas.analysis import ModelInputDebug, ModelInputArticle
from services.data_ingestion.market_validation import MarketValidationClient
from services.data_ingestion.yfinance_client import PriceClient
from services.ollama import get_ollama_status
from services.sentiment.article_filters import filter_commentary_posts
from services.sentiment.engine import SentimentEngine, SentimentAnalysisResponse
from services.sentiment.prompts import (
    BUILTIN_IDENTITY_TERMS,
    INDEX_ETF_SYMBOLS,
    classify_post_for_symbol,
    exposure_hint_from_matches,
    format_stage2_proxy_appendix,
    format_symbol_specialist_context_prompt,
    expand_proxy_terms_for_matching,
    matches_proxy_terms,
    normalize_text_for_matching,
    post_has_explicit_non_macro_flag,
    post_matches_symbol_proxy_terms,
    term_matches_blob,
)
from services.web_research import fetch_recent_symbol_web_context


_FRESH_NEWS_WINDOW = timedelta(hours=2)
_PRIOR_NEWS_WINDOW = timedelta(hours=6)
_INDEX_FALLBACK_SYMBOLS = {"SPY", "QQQ"}

_WIRE_PREFIX_RE = re.compile(
    r"^\s*(?:(?:update|wrapup|rpt|corrected|exclusive|breaking)\s*\d*\s*[:\-–—]+\s*)+",
    re.IGNORECASE,
)
_WIRE_SUFFIX_RE = re.compile(
    r"\s*(?:[-–—|]\s*(?:reuters|bloomberg|cnbc|ap|associated press|wsj|wall street journal|financial times|ft|marketwatch|yahoo finance|barron'?s|seeking alpha|benzinga|investing\.com|dow jones|afp|upi)|\(\s*(?:ap|reuters|bloomberg|afp|dow jones)\s*\))\s*$",
    re.IGNORECASE,
)
_TITLE_STOPWORDS = {
    "the", "a", "an", "to", "of", "in", "on", "for", "with", "at", "by", "from",
    "as", "is", "are", "was", "were", "be", "been", "being", "and", "or", "but",
    "over", "after", "amid", "into", "says", "said", "report", "reports",
    "reporting", "update", "new", "via",
}
_ENTITY_UPPER_STOPWORDS = {
    "THE", "AND", "FOR", "ARE", "WAS", "WERE", "WITH", "FROM", "THAT", "THIS",
    "INTO", "OVER", "AMID", "SAYS", "SAID", "NEW",
}
_EXPLICIT_MACRO_CATEGORIES = {
    "macro", "macro_data", "macro_policy", "policy", "monetary_policy",
    "fiscal", "trade_policy", "central_banks", "economic", "bonds", "regulation",
}
_EXPLICIT_MACRO_TAGS = {
    "macro", "macro_policy", "policy", "monetary_policy", "fiscal", "trade_policy",
    "central_bank", "central_banks", "federal reserve", "fed", "fomc", "cpi",
    "ppi", "inflation", "interest rate", "interest rates", "rate cut", "rate hike",
    "tariff", "tariffs", "trade war", "gdp", "recession", "treasury", "payrolls",
    "jobs report", "unemployment", "ecb",
}
_EXPLICIT_MACRO_SOURCES = {
    "federal reserve", "ecb press releases", "bls", "fred",
    "treasurydirect", "treasury", "bureau of labor statistics",
}


def _post_attr(post: Any, key: str, default: Any = None) -> Any:
    if isinstance(post, dict):
        return post.get(key, default)
    return getattr(post, key, default)


def _coerce_utc_ts(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    return None


def _extract_post_timestamp(post: Any) -> Optional[datetime]:
    for key in ("published_at", "published_date", "timestamp", "created_at", "discovered_at"):
        ts = _coerce_utc_ts(_post_attr(post, key, None))
        if ts is not None:
            return ts
    return None


def _extract_post_publisher(post: Any) -> str:
    for key in ("source", "feed_name", "author"):
        val = _post_attr(post, key, None)
        if val is not None and str(val).strip():
            return str(val).strip()
    return ""


def _canonicalize_publisher(publisher: str, fallback_token: str) -> str:
    cleaned = re.sub(r"\s+", " ", str(publisher or "").strip().lower())
    if not cleaned or cleaned in {"unknown", "unknown source", "n/a", "none"}:
        return fallback_token
    return cleaned


def _format_duration_delta(delta: timedelta) -> str:
    total_seconds = int(abs(delta.total_seconds()))
    minutes = total_seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    hours = total_seconds / 3600.0
    if hours < 48:
        return f"{hours:.1f}h"
    days = total_seconds / 86400.0
    return f"{days:.1f}d"


class SentimentService:
    """Encapsulates sentiment analysis pipeline and context builders."""

    def __init__(
        self,
        price_cache: Any,
        logic_config: dict[str, Any],
    ) -> None:
        self._price_cache = price_cache
        self._L = logic_config

    # ── Public API ───────────────────────────────────────────────────

    async def analyze_sentiment(
        self,
        posts: List[Any],
        symbols: List[str],
        price_context: Dict[str, Any],
        prompt_overrides: Optional[Dict[str, str]],
        model_name: Optional[str],
        extraction_model: Optional[str] = None,
        reasoning_model: Optional[str] = None,
        web_context_by_symbol: Optional[Dict[str, str]] = None,
        symbol_proxy_terms_by_symbol: Optional[Dict[str, List[str]]] = None,
        symbol_identity_by_symbol: Optional[Dict[str, Dict[str, Any]]] = None,
        openai_base_url: Optional[str] = None,
        openai_model: Optional[str] = None,
        ollama_url: Optional[str] = None,
        vllm_url: Optional[str] = None,
        cloud_provider: Optional[str] = None,
        *,
        db: Optional[Session] = None,
        prior_run_ts: Optional[datetime] = None,
        last_run_at: Optional[datetime] = None,
        now_ts: Optional[datetime] = None,
        on_symbol_complete: Optional[Callable[[str, int, int, str, float], AwaitableType[None]]] = None,
    ) -> tuple[Dict[str, Dict[str, Any]], Dict[str, Any]]:
        """
        Two-stage analysis pipeline.

        Stage 1 (extraction_model): classify articles for relevance and extract proxy terms.
        Stage 2 (reasoning_model):  per-symbol specialist analysis on filtered articles only.
        Falls back to single-stage (model_name) when orchestration models are not configured.
        """
        now = _coerce_utc_ts(now_ts) or datetime.now(timezone.utc)
        # Evergreen opinion/"theory" pieces (price predictions, "Is X a buy?") carry no event: drop them
        # before matching and analysis (issue #122). Patterns are in logic_config article_filters.
        posts, commentary_info = filter_commentary_posts(
            posts, (LOGIC.get("article_filters") or {}).get("exclude_commentary")
        )
        if commentary_info["excluded"] and os.getenv("VERBOSE"):
            print(f"[commentary] excluded {commentary_info['excluded']} article(s); patterns={commentary_info['by_pattern']}")
        effective_prior_ts = self._resolve_prior_run_ts(
            db=db,
            prior_run_ts=prior_run_ts,
            last_run_at=last_run_at,
        )

        # Forward admin DB config to the engine so it uses the admin-chosen
        # base URL, model, and API key instead of only env-var defaults.
        engine_overrides = {}
        if ollama_url:
            engine_overrides["ollama_url"] = ollama_url
        if vllm_url:
            engine_overrides["vllm_url"] = vllm_url
        if openai_base_url:
            engine_overrides["openai_base_url"] = openai_base_url
        if openai_model:
            engine_overrides["openai_model"] = openai_model
        if cloud_provider:
            engine_overrides["cloud_provider"] = cloud_provider
        engine = SentimentEngine(
            model_name=model_name,
            overrides=engine_overrides if engine_overrides else None,
        )
        engine.clear_cache()
        web_context_by_symbol = web_context_by_symbol or {}
        symbol_proxy_terms_by_symbol = {
            str(sym).upper(): list(terms or [])
            for sym, terms in (symbol_proxy_terms_by_symbol or {}).items()
        }

        # Validate non-empty input against raw posts (NOT Stage-1 filtered_posts)
        # so an empty Stage-1 match batch cleanly produces immediate HOLDs.
        raw_aggregated = self._build_aggregated_news_context(
            posts,
            now_ts=now,
            prior_run_ts=effective_prior_ts,
        )
        if not posts or not raw_aggregated.strip():
            raise ValueError("No post content available for sentiment analysis")

        identity_by_symbol: Dict[str, Dict[str, Any]] = {
            str(k).upper(): dict(v or {}) for k, v in (symbol_identity_by_symbol or {}).items()
        }
        # ── Stage 1: entity extraction (optional) ────────────────────────────────
        stage1_result: Optional[Dict[str, Any]] = None
        keyword_generation_trace_by_symbol: Dict[str, Any] = {}
        exposure_hints_by_symbol: Dict[str, str] = {}
        stage_metrics: Dict[str, Dict[str, Any]] = {}

        stage1_model = extraction_model or model_name
        print(f"[DEBUG] stage1_model='{stage1_model}', extraction_model='{extraction_model}', model_name='{model_name}'")
        if stage1_model:
            stage1_started = time.time()
            print(f"Stage 1: starting keyword gen for {len(symbols)} symbols (model={stage1_model})...")
            stage1_result = await engine.extract_relevant_articles(
                posts,
                symbols,
                stage1_model,
                persisted_proxy_terms_by_symbol=symbol_proxy_terms_by_symbol,
                company_names_by_symbol={s: i.get("company_name", "") for s, i in identity_by_symbol.items()},
                identity_terms_by_symbol={s: i.get("identity_terms", []) for s, i in identity_by_symbol.items()},
                descriptions_by_symbol={s: i.get("description", "") for s, i in identity_by_symbol.items()},
            )
            print(f"Stage 1: keyword gen complete — {len(stage1_result['filtered_posts'])}/{len(posts)} articles passed filter")
            print(f"[DEBUG] stage1_result keys: {list(stage1_result.keys()) if stage1_result else 'None'}")
            print(f"[DEBUG] posts_by_symbol counts: { {sym: len(p_list) for sym, p_list in stage1_result.get('posts_by_symbol', {}).items()} if stage1_result else 'N/A' }")
            stage1_duration_ms = (time.time() - stage1_started) * 1000
            analysis_posts = stage1_result["filtered_posts"]
            proxy_terms_by_symbol = stage1_result["proxy_terms_by_symbol"]
            exposure_hints_by_symbol = stage1_result.get("exposure_hints_by_symbol", {})
            keyword_generation_trace_by_symbol = stage1_result.get("keyword_generation_trace_by_symbol", {}) or {}
            keyword_attribution_by_symbol: Dict[str, Any] = stage1_result.get("keyword_attribution_by_symbol", {}) or {}
            posts_by_symbol: Dict[str, List[Any]] = stage1_result.get("posts_by_symbol") or {}
            stage_metrics["stage1"] = {
                "status": "completed",
                "model_name": stage1_model,
                "duration_ms": stage1_duration_ms,
                "item_count": len(analysis_posts),
                "input_articles": len(posts),
                "matched_articles": len(analysis_posts),
                "analyzed_symbols": len(symbols),
            }
        else:
            # Stage 1 skipped — still isolate per-symbol posts using proxy terms
            # so unrelated headlines never spill into non-matching symbols.
            proxy_terms_by_symbol = {}
            posts_by_symbol = {}
            matched_post_ids: set[int] = set()
            analysis_posts = []
            for sym in symbols:
                ident = identity_by_symbol.get(sym.upper(), {})
                company = str(ident.get("company_name") or "")
                raw_terms = list(
                    symbol_proxy_terms_by_symbol.get(sym.upper())
                    or SYMBOL_RELEVANCE_TERMS.get(sym.upper())
                    or []
                )
                proxy_terms_by_symbol[sym] = raw_terms
                strict = not company and sym.upper() not in BUILTIN_IDENTITY_TERMS
                sym_matched = []
                match_types: List[str] = []
                for p in posts:
                    cls = classify_post_for_symbol(
                        p, self._post_match_blob(p), sym,
                        company_name=company,
                        identity_terms=list(ident.get("identity_terms") or BUILTIN_IDENTITY_TERMS.get(sym.upper(), [])),
                        context_terms=raw_terms,
                        strict_ticker=strict,
                    )
                    if cls["match_type"] != "NONE":
                        sym_matched.append(p)
                        match_types.append(cls["match_type"])
                posts_by_symbol[sym] = sym_matched
                exposure_hints_by_symbol[sym] = exposure_hint_from_matches(match_types)
                for p in sym_matched:
                    if id(p) not in matched_post_ids:
                        matched_post_ids.add(id(p))
                        analysis_posts.append(p)
            keyword_generation_trace_by_symbol = {}
            keyword_attribution_by_symbol = {}
            stage_metrics["stage1"] = {
                "status": "skipped",
                "model_name": "",
                "duration_ms": 0.0,
                "item_count": len(analysis_posts),
                "reason": "no model available for stage 1",
                "input_articles": len(posts),
            }

        # Top matched identity/context terms per symbol, shown to Stage 2 as match evidence.
        match_hits_by_symbol: Dict[str, Dict[str, List[str]]] = {}
        for _sym, _details in ((stage1_result or {}).get("match_details_by_symbol") or {}).items():
            _counts: Dict[str, Dict[str, int]] = {"identity": {}, "context": {}}
            for _d in _details:
                for _t in _d.get("identity_hits", []):
                    _counts["identity"][_t] = _counts["identity"].get(_t, 0) + 1
                for _t in _d.get("context_hits", []):
                    _counts["context"][_t] = _counts["context"].get(_t, 0) + 1
            match_hits_by_symbol[_sym] = {
                kind: [t for t, _ in sorted(c.items(), key=lambda x: -x[1])[:8]] for kind, c in _counts.items()
            }

        aggregated = (
            self._build_aggregated_news_context(
                analysis_posts,
                now_ts=now,
                prior_run_ts=effective_prior_ts,
            )
            if analysis_posts
            else ""
        )

        print(f"[DEBUG] posts_by_symbol extracted: { {sym: len(p_list) for sym, p_list in posts_by_symbol.items()} if posts_by_symbol else 'empty dict' }")
        effective_reasoning_model = reasoning_model or model_name
        stage2_started = time.time()
        stage2_symbol_count = len(symbols)
        symbol_meta: Dict[str, Dict[str, Any]] = {}

        async def _analyze_symbol(symbol: str, index: int) -> SentimentAnalysisResponse:
            sym_posts = list(posts_by_symbol.get(symbol) or [])
            used_macro_fallback = False
            _B = "\033[94m"; _X = "\033[0m"
            print(f"Stage 2 [{index+1}/{stage2_symbol_count}]: analyzing {_B}{symbol}{_X}...")
            print(f"[DEBUG] Stage 2 {symbol}: sym_posts count={len(sym_posts)}, analysis_posts count={len(analysis_posts)}")

            # F10: Strict per-symbol isolation.
            # Non-index symbols immediately HOLD on 0 matched articles.
            # SPY/QQQ fall back ONLY to explicitly tagged macro/policy articles.
            if len(sym_posts) == 0:
                if symbol.upper() in _INDEX_FALLBACK_SYMBOLS:
                    macro_pool = posts
                    macro_posts = [
                        p for p in macro_pool
                        if self._is_explicit_macro_policy_article(p)
                    ]
                    if macro_posts:
                        sym_posts = macro_posts
                        used_macro_fallback = True

                if len(sym_posts) == 0:
                    msg = f"No {symbol}-relevant articles in current batch — holding until news arrives."
                    symbol_meta[symbol] = {
                        "source_count": 0,
                        "has_fresh_news": False,
                        "earliest_unpublished_article_ts": None,
                        "used_macro_fallback": False,
                    }
                    return SentimentAnalysisResponse(
                        request_id="",
                        timestamp=now,
                        is_bluster=False,
                        bluster_score=0.0,
                        bluster_indicators=[],
                        is_policy_change=False,
                        policy_score=0.0,
                        policy_indicators=[],
                        impact_severity="low",
                        confidence=0.05,
                        reasoning=msg,
                        directional_score=0.0,
                        signal_type="HOLD",
                        urgency="LOW",
                        entry_symbol=symbol,
                        analyst_writeup=msg,
                        has_fresh_news=False,
                        earliest_unpublished_article_ts=None,
                        parsed_payload={
                            "exposure_type": "UNRELATED",
                            "event_type": "noise",
                            "confirmed": False,
                            "source_count": 0,
                            "has_fresh_news": False,
                            "earliest_unpublished_article_ts": None,
                        },
                    )

            # F11: Cluster syndicated duplicates, compute unique fresh (<2h)
            # publisher count, recency-ordered prompt text, and fresh metadata.
            fresh_info = self._compute_symbol_freshness_and_context(
                posts=sym_posts,
                now=now,
                prior_run_ts=effective_prior_ts,
            )
            fresh_source_count = fresh_info["source_count"]
            has_fresh_news = fresh_info["has_fresh_news"]
            earliest_unpublished_ts = fresh_info["earliest_unpublished_article_ts"]
            cluster_summary = fresh_info["cluster_summary"]
            symbol_text = fresh_info["prompt_text"]

            symbol_meta[symbol] = {
                "source_count": fresh_source_count,
                "has_fresh_news": has_fresh_news,
                "earliest_unpublished_article_ts": earliest_unpublished_ts,
                "used_macro_fallback": used_macro_fallback,
            }

            # Extract per-symbol technical indicators for confidence modulation
            tech_indicators_key = f"technical_indicators_{symbol.lower()}"
            per_symbol_tech_indicators = price_context.get(tech_indicators_key) or {}
            result = await engine.analyze(
                text=symbol_text,
                text_source=f"aggregated_{symbol.lower()}",
                include_context=True,
                context_data={
                    **self._build_symbol_specific_price_context(price_context, symbol),
                    "source_count": fresh_source_count,
                    "cluster_summary": cluster_summary,
                    "has_fresh_news": has_fresh_news,
                    "earliest_unpublished_article_ts": earliest_unpublished_ts,
                    "technical_indicators": per_symbol_tech_indicators,
                },
                specialist_symbol=symbol,
                specialist_focus=self._symbol_specialist_focus(symbol, prompt_overrides),
                model_override=effective_reasoning_model,
                proxy_context=format_stage2_proxy_appendix(
                    symbol,
                    list(match_hits_by_symbol.get(symbol, {}).get("context") or proxy_terms_by_symbol.get(symbol, [])),
                    exposure_hints_by_symbol.get(symbol, ""),
                    company_name=str(identity_by_symbol.get(symbol.upper(), {}).get("company_name") or ""),
                    description=str(identity_by_symbol.get(symbol.upper(), {}).get("description") or ""),
                    identity_terms=list(match_hits_by_symbol.get(symbol, {}).get("identity") or []),
                ),
                web_research_context=web_context_by_symbol.get(symbol, ""),
            )
            _B = "\033[94m"; _R = "\033[91m"; _G = "\033[92m"; _Y = "\033[93m"; _X = "\033[0m"
            _sig = getattr(result, 'signal_type', '?')
            _sc = _R if _sig == "SHORT" else _G if _sig == "LONG" else _Y if _sig == "HOLD" else _X
            print(f"Stage 2 [{index+1}/{stage2_symbol_count}]: {_B}{symbol}{_X} done — signal={_sc}{_sig}{_X} score={getattr(result, 'confidence', 0.0):.2f}")
            return result

        async def _analyze_with_progress(symbol: str, index: int) -> SentimentAnalysisResponse:
            result = await _analyze_symbol(symbol, index)
            if on_symbol_complete is not None:
                try:
                    await on_symbol_complete(
                        symbol,
                        index + 1,
                        stage2_symbol_count,
                        getattr(result, 'signal_type', 'HOLD'),
                        getattr(result, 'confidence', 0.0),
                    )
                except Exception:
                    pass
            return result

        analyses = await asyncio.gather(*[_analyze_with_progress(symbol, i) for i, symbol in enumerate(symbols)])
        print(f"Stage 2: all symbols complete ({len(symbols)} symbols in {(time.time() - stage2_started)*1000:.0f}ms)")
        stage2_duration_ms = (time.time() - stage2_started) * 1000
        results: Dict[str, Dict[str, Any]] = {}

        for symbol, sentiment in zip(symbols, analyses):
            meta = symbol_meta.get(symbol, {})
            authoritative_source_count = int(meta.get("source_count", 0))
            has_fresh_news = bool(meta.get("has_fresh_news", False))
            earliest_unpublished_ts = meta.get("earliest_unpublished_article_ts")

            parsed_payload = dict(getattr(sentiment, "parsed_payload", {}) or {})
            parsed_payload["source_count"] = authoritative_source_count
            parsed_payload["has_fresh_news"] = has_fresh_news
            parsed_payload["earliest_unpublished_article_ts"] = earliest_unpublished_ts
            if hasattr(sentiment, "parsed_payload"):
                sentiment.parsed_payload = parsed_payload
            if hasattr(sentiment, "has_fresh_news"):
                sentiment.has_fresh_news = has_fresh_news
            if hasattr(sentiment, "earliest_unpublished_article_ts"):
                sentiment.earliest_unpublished_article_ts = earliest_unpublished_ts

            bluster_phrases = list(parsed_payload.get("bluster_phrases") or [])
            substance_phrases = list(parsed_payload.get("substance_phrases") or [])
            directional_score = self._coerce_score(
                getattr(sentiment, "directional_score", None),
                self._derive_directional_score(
                    signal_type=getattr(sentiment, "signal_type", None) or "",
                    policy_score=sentiment.policy_score,
                    bluster_score=sentiment.bluster_score,
                    raw_reasoning=sentiment.reasoning,
                ),
                -1.0,
                1.0,
            )
            results[symbol] = {
                'bluster_score': self._coerce_score(None, sentiment.bluster_score, -1.0, 1.0),
                'policy_score': self._coerce_score(None, sentiment.policy_score, 0.0, 1.0),
                'confidence': self._coerce_score(None, sentiment.confidence, 0.0, 1.0),
                'directional_score': directional_score,
                'signal_type': getattr(sentiment, "signal_type", "HOLD"),
                'urgency': getattr(sentiment, "urgency", "LOW"),
                'reasoning': (sentiment.analyst_writeup or sentiment.reasoning or '').strip(),
                'is_bluster': sentiment.is_bluster,
                'is_policy_change': sentiment.is_policy_change,
                'impact_severity': sentiment.impact_severity,
                'event_type': str(parsed_payload.get("event_type") or ""),
                'confirmed': bool(parsed_payload.get("confirmed", False)),
                'source_count': authoritative_source_count,
                'exposure_type': str(parsed_payload.get("exposure_type") or "").upper(),
                'transmission_path': str(parsed_payload.get("transmission_path") or ""),
                'bluster_phrases': bluster_phrases,
                'substance_phrases': substance_phrases,
                'has_fresh_news': has_fresh_news,
                'earliest_unpublished_article_ts': earliest_unpublished_ts,
                'parsed_payload': parsed_payload,
            }

        stage2_runs_by_symbol: Dict[str, Dict[str, Any]] = {}
        for symbol, sentiment in zip(symbols, analyses):
            parsed_payload = dict(getattr(sentiment, "parsed_payload", {}) or {})
            stage2_runs_by_symbol[symbol] = {
                "model": effective_reasoning_model or "",
                "prompt": getattr(sentiment, "prompt_used", "") or "",
                "raw_response": getattr(sentiment, "raw_model_response", "") or "",
                "parsed_payload": parsed_payload,
                "bluster_phrases": list(parsed_payload.get("bluster_phrases") or []),
                "substance_phrases": list(parsed_payload.get("substance_phrases") or []),
                "final_reasoning": results[symbol]["reasoning"],
                "signal_type": results[symbol]["signal_type"],
                "confidence": results[symbol]["confidence"],
                "source_count": results[symbol]["source_count"],
                "has_fresh_news": results[symbol]["has_fresh_news"],
                "earliest_unpublished_article_ts": results[symbol]["earliest_unpublished_article_ts"],
            }

        trace = {
            "used_two_stage": bool(stage1_model and effective_reasoning_model),
            "pipeline_models": {
                "analysis_model": model_name or "",
                "extraction_model": stage1_model or "",
                "reasoning_model": effective_reasoning_model or "",
            },
            "stage_metrics": {
                **stage_metrics,
                "stage2": {
                    "status": "completed",
                    "model_name": effective_reasoning_model or "",
                    "duration_ms": stage2_duration_ms,
                    "item_count": len(symbols),
                    "input_articles": len(analysis_posts),
                    "analyzed_symbols": len(symbols),
                    "details": {
                        "posts_by_symbol_counts": {
                            sym: len(posts_by_symbol.get(sym) or []) for sym in symbols
                        },
                        "exposure_hints_by_symbol": dict(exposure_hints_by_symbol),
                        "keyword_terms_by_symbol": {
                            sym: list((kw.get("terms") or [])[:10])
                            for sym, kw in keyword_generation_trace_by_symbol.items()
                        },
                        "source_count_by_symbol": {
                            sym: results[sym]["source_count"] for sym in symbols
                        },
                        "has_fresh_news_by_symbol": {
                            sym: results[sym]["has_fresh_news"] for sym in symbols
                        },
                        "earliest_unpublished_article_ts_by_symbol": {
                            sym: results[sym]["earliest_unpublished_article_ts"] for sym in symbols
                        },
                        "macro_fallback_symbols": sorted(
                            sym for sym, meta in symbol_meta.items() if meta.get("used_macro_fallback")
                        ),
                    },
                },
            },
            "aggregated_news_length": len(aggregated),
            "analysis_article_count": len(analysis_posts),
            "commentary_excluded": commentary_info,
            "stage1": {
                **self._build_stage1_trace(posts, analysis_posts, proxy_terms_by_symbol),
                "keyword_generation_trace_by_symbol": keyword_generation_trace_by_symbol,
                "keyword_attribution_by_symbol": keyword_attribution_by_symbol,
            },
            "stage2_runs_by_symbol": stage2_runs_by_symbol,
        }
        print(f"[DEBUG] FINAL trace posts_by_symbol_counts: {trace.get('stage_metrics', {}).get('stage2', {}).get('details', {}).get('posts_by_symbol_counts', {})}")

        return results, trace

    # ── Context Builders & Deduplication (private) ────────────────────

    def _resolve_prior_run_ts(
        self,
        db: Optional[Session] = None,
        prior_run_ts: Optional[datetime] = None,
        last_run_at: Optional[datetime] = None,
    ) -> Optional[datetime]:
        explicit = _coerce_utc_ts(prior_run_ts) or _coerce_utc_ts(last_run_at)
        if explicit is not None:
            return explicit
        if db is None:
            return None
        try:
            from database.models import AnalysisResult, AppConfig
            latest_row = (
                db.query(AnalysisResult.timestamp)
                .order_by(AnalysisResult.timestamp.desc())
                .first()
            )
            if latest_row and latest_row[0]:
                resolved = _coerce_utc_ts(latest_row[0])
                if resolved is not None:
                    return resolved
            cfg_row = db.query(AppConfig.last_analysis_completed_at).first()
            if cfg_row and cfg_row[0]:
                return _coerce_utc_ts(cfg_row[0])
        except Exception:
            return None
        return None

    def _post_match_blob(self, post: Any) -> str:
        title = str(_post_attr(post, "title", "") or "")
        summary = str(_post_attr(post, "summary", "") or "")
        content = str(_post_attr(post, "content", None) or _post_attr(post, "full_content", "") or "")
        keywords = _post_attr(post, "keywords", None) or []
        return normalize_text_for_matching(
            " ".join([title, summary, content, " ".join(str(k) for k in keywords)])
        )

    def _is_explicit_macro_policy_article(self, post: Any) -> bool:
        for neg_key in ("is_macro", "macro_policy", "is_macro_policy"):
            if _post_attr(post, neg_key, None) is False:
                return False
        event_type_val = str(_post_attr(post, "event_type", "") or "").strip().lower()
        exposure_val = str(_post_attr(post, "exposure_type", "") or "").strip().upper()
        if event_type_val in {"noise", "earnings", "sector_news"} or exposure_val == "UNRELATED":
            return False

        for pos_key in ("is_macro", "macro_policy", "is_macro_policy", "is_policy_change"):
            if _post_attr(post, pos_key, None) is True:
                return True

        for cat_key in ("category", "topic", "event_type", "section"):
            cat_val = str(_post_attr(post, cat_key, "") or "").strip().lower()
            if cat_val in _EXPLICIT_MACRO_CATEGORIES:
                return True

        for tag_key in ("tags", "keywords"):
            raw_tags = _post_attr(post, tag_key, None) or []
            if isinstance(raw_tags, str):
                raw_tags = [t.strip() for t in raw_tags.split(",") if t.strip()]
            for tag in raw_tags:
                if str(tag or "").strip().lower() in _EXPLICIT_MACRO_TAGS:
                    return True

        publisher = _extract_post_publisher(post).lower()
        if publisher in _EXPLICIT_MACRO_SOURCES:
            return True

        return False

    @staticmethod
    def _headline_signature(post: Any) -> Tuple[str, set[str], set[str], str]:
        raw_title = str(_post_attr(post, "title", "") or "").strip()
        cleaned = _WIRE_PREFIX_RE.sub("", raw_title)
        cleaned = _WIRE_SUFFIX_RE.sub("", cleaned).strip()

        upper_entities = {
            tok.lower()
            for tok in re.findall(r"\b[A-Z]{2,6}\b", cleaned)
            if tok not in _ENTITY_UPPER_STOPWORDS
        }
        numeric_entities = {
            tok.lower()
            for tok in re.findall(r"\b\d+(?:\.\d+)?(?:%|bps|mbpd|bpd|m|b|k|x)?\b", cleaned.lower())
        }
        entity_tokens = upper_entities | numeric_entities

        norm_title = normalize_text_for_matching(cleaned)
        content_tokens = {
            tok for tok in norm_title.split()
            if len(tok) >= 2 and tok not in _TITLE_STOPWORDS
        }

        summary = str(_post_attr(post, "summary", "") or "")
        content = str(_post_attr(post, "content", None) or _post_attr(post, "full_content", "") or "")
        url = str(_post_attr(post, "url", "") or "").strip().lower()
        fallback_text = normalize_text_for_matching((content or summary)[:160]) or url
        return norm_title, content_tokens, entity_tokens, fallback_text

    @staticmethod
    def _signatures_match(
        sig_a: Tuple[str, set[str], set[str], str],
        sig_b: Tuple[str, set[str], set[str], str],
    ) -> bool:
        norm_a, tok_a, ent_a, fb_a = sig_a
        norm_b, tok_b, ent_b, fb_b = sig_b
        if norm_a and norm_b:
            if norm_a == norm_b:
                return True
            if tok_a and tok_b:
                union_tok = len(tok_a | tok_b)
                inter_tok = len(tok_a & tok_b)
                tok_jaccard = inter_tok / union_tok if union_tok else 0.0
                if tok_jaccard >= 0.55:
                    return True
                if ent_a and ent_b:
                    union_ent = len(ent_a | ent_b)
                    inter_ent = len(ent_a & ent_b)
                    ent_jaccard = inter_ent / union_ent if union_ent else 0.0
                    if tok_jaccard >= 0.35 and ent_jaccard >= 0.50:
                        return True
                min_len = min(len(tok_a), len(tok_b))
                if min_len >= 4 and (inter_tok / min_len) >= 0.80:
                    if not (ent_a and ent_b) or len(ent_a & ent_b) >= 1:
                        return True
            return False
        return bool(fb_a and fb_b and fb_a == fb_b)

    def _cluster_posts(
        self,
        posts: List[Any],
        *,
        now: Optional[datetime] = None,
        prior_run_ts: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        if not posts:
            return []
        signatures = [self._headline_signature(p) for p in posts]
        n = len(posts)
        visited = [False] * n
        clusters: List[Dict[str, Any]] = []
        fresh_cutoff = (now - _FRESH_NEWS_WINDOW) if now is not None else None
        prior_cutoff = (now - _PRIOR_NEWS_WINDOW) if now is not None else None

        def _recency_tier(ts_val: Optional[datetime]) -> int:
            if now is None or ts_val is None or fresh_cutoff is None or prior_cutoff is None:
                return 0
            if ts_val > fresh_cutoff and (prior_run_ts is None or ts_val > prior_run_ts):
                return 2
            if ts_val >= prior_cutoff:
                return 1
            return 0

        for start in range(n):
            if visited[start]:
                continue
            visited[start] = True
            queue = [start]
            member_indices = [start]
            while queue:
                curr = queue.pop(0)
                for nxt in range(n):
                    if not visited[nxt] and self._signatures_match(signatures[curr], signatures[nxt]):
                        visited[nxt] = True
                        queue.append(nxt)
                        member_indices.append(nxt)

            cluster_idx = len(clusters)
            members = [posts[i] for i in member_indices]
            timestamps = [_extract_post_timestamp(p) for p in members]
            valid_ts = [ts for ts in timestamps if ts is not None]

            def _rep_rank(item: Any) -> Tuple[int, int, int, int, float]:
                pub = _extract_post_publisher(item)
                has_named_pub = 1 if (pub and pub.lower() not in {"unknown", "unknown source"}) else 0
                details = str(
                    _post_attr(item, "content", None)
                    or _post_attr(item, "full_content", None)
                    or _post_attr(item, "summary", "")
                    or ""
                ).strip()
                ts_val = _extract_post_timestamp(item)
                has_ts = 1 if ts_val is not None else 0
                recency_tier = _recency_tier(ts_val)
                ts_score = ts_val.timestamp() if ts_val is not None else 0.0
                return (has_ts, recency_tier, has_named_pub, len(details), ts_score)

            rep = max(members, key=_rep_rank)
            latest_ts = max(valid_ts) if valid_ts else None
            rep_ts = _extract_post_timestamp(rep) or latest_ts
            sort_ts = latest_ts or datetime.min.replace(tzinfo=timezone.utc)
            rep_pub_raw = _extract_post_publisher(rep)
            unique_pubs = {
                _canonicalize_publisher(_extract_post_publisher(m), f"__unknown_{cluster_idx}")
                for m in members
            }
            canonical_pub = _canonicalize_publisher(rep_pub_raw, f"__unknown_{cluster_idx}")
            if canonical_pub.startswith("__unknown_"):
                named = [p for p in unique_pubs if not p.startswith("__unknown_")]
                if named:
                    canonical_pub = sorted(named)[0]

            clusters.append({
                "representative": rep,
                "posts": members,
                "rep_ts": rep_ts,
                "latest_ts": latest_ts,
                "sort_ts": sort_ts,
                "canonical_publisher": canonical_pub,
                "unique_publishers": unique_pubs,
            })

        return clusters

    @staticmethod
    def _count_unique_cluster_publishers(clusters: List[Dict[str, Any]]) -> int:
        if not clusters:
            return 0
        adj: List[List[str]] = []
        for idx, cluster in enumerate(clusters):
            pubs = set(cluster.get("unique_publishers") or ())
            named = sorted(p for p in pubs if p and not p.startswith("__unknown_"))
            if named:
                adj.append(named)
            else:
                unknowns = sorted(p for p in pubs if p)
                adj.append(unknowns if unknowns else [f"__unknown_{idx}"])

        pub_to_cluster: Dict[str, int] = {}
        matched = 0
        for start in range(len(adj)):
            queue: deque[int] = deque([start])
            parent_cluster: Dict[int, Optional[int]] = {start: None}
            parent_pub: Dict[int, Optional[str]] = {start: None}
            visited_pubs: set[str] = set()
            found_pub: Optional[str] = None
            found_cluster: Optional[int] = None

            while queue and found_pub is None:
                c_idx = queue.popleft()
                for pub in adj[c_idx]:
                    if pub in visited_pubs:
                        continue
                    visited_pubs.add(pub)
                    owner = pub_to_cluster.get(pub)
                    if owner is None:
                        found_pub = pub
                        found_cluster = c_idx
                        break
                    if owner not in parent_cluster:
                        parent_cluster[owner] = c_idx
                        parent_pub[owner] = pub
                        queue.append(owner)

            if found_pub is not None and found_cluster is not None:
                curr_c: Optional[int] = found_cluster
                curr_p: Optional[str] = found_pub
                while curr_c is not None and curr_p is not None:
                    prev_p = parent_pub[curr_c]
                    pub_to_cluster[curr_p] = curr_c
                    curr_c = parent_cluster[curr_c]
                    curr_p = prev_p
                matched += 1
        return matched

    @staticmethod
    def _recency_profile(
        ts: Optional[datetime],
        now: datetime,
        prior_run_ts: Optional[datetime],
    ) -> Tuple[str, float, int, str]:
        if ts is None:
            return ("PRIOR", 0.50, 600, "published=unknown")

        fresh_cutoff = now - _FRESH_NEWS_WINDOW
        prior_cutoff = now - _PRIOR_NEWS_WINDOW
        age = max(timedelta(0), now - ts)
        age_str = _format_duration_delta(age)
        pub_iso = ts.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        delta_part = ""
        if prior_run_ts is not None:
            delta = ts - prior_run_ts
            sign = "+" if delta.total_seconds() >= 0 else "-"
            delta_part = f" | {sign}{_format_duration_delta(delta)} vs prior run"

        if ts > fresh_cutoff and (prior_run_ts is None or ts > prior_run_ts):
            tier, weight, budget = "FRESH / NEW", 1.00, 1500
        elif ts >= prior_cutoff:
            tier, weight, budget = "PRIOR", 0.40, 300
        else:
            tier, weight, budget = "STALE", 0.15, 120

        meta_str = f"published={pub_iso} | age={age_str}{delta_part}"
        return (tier, weight, budget, meta_str)

    def _compute_symbol_freshness_and_context(
        self,
        posts: List[Any],
        now: datetime,
        prior_run_ts: Optional[datetime],
    ) -> Dict[str, Any]:
        fresh_cutoff = now - _FRESH_NEWS_WINDOW
        fresh_posts: List[Any] = []
        unpublished_fresh_timestamps: List[datetime] = []

        for post in posts:
            ts = _extract_post_timestamp(post)
            if ts is not None and ts > fresh_cutoff:
                fresh_posts.append(post)
                processed_flag = _post_attr(post, "processed", None)
                if processed_flag is True:
                    continue
                if processed_flag is False:
                    unpublished_fresh_timestamps.append(ts)
                elif prior_run_ts is None or ts > prior_run_ts:
                    unpublished_fresh_timestamps.append(ts)

        fresh_clusters = self._cluster_posts(fresh_posts, now=now, prior_run_ts=prior_run_ts)
        fresh_source_count = self._count_unique_cluster_publishers(fresh_clusters)
        has_fresh_news = bool(unpublished_fresh_timestamps)
        earliest_unpublished_ts = (
            min(unpublished_fresh_timestamps).astimezone(timezone.utc).isoformat()
            if unpublished_fresh_timestamps
            else None
        )

        all_clusters = self._cluster_posts(posts, now=now, prior_run_ts=prior_run_ts)
        if fresh_source_count > 0:
            s_plural = "s" if fresh_source_count != 1 else ""
            c_plural = "s" if len(fresh_clusters) != 1 else ""
            cluster_summary = (
                f"{fresh_source_count} unique fresh (<2h) source{s_plural} "
                f"across {len(fresh_clusters)} story cluster{c_plural}"
            )
        else:
            c_plural = "s" if len(all_clusters) != 1 else ""
            cluster_summary = f"0 fresh (<2h) sources ({len(all_clusters)} stale cluster{c_plural})"

        prompt_text = self._format_clusters_context(
            all_clusters,
            now=now,
            prior_run_ts=prior_run_ts,
        )
        return {
            "source_count": fresh_source_count,
            "has_fresh_news": has_fresh_news,
            "earliest_unpublished_article_ts": earliest_unpublished_ts,
            "cluster_summary": cluster_summary,
            "prompt_text": prompt_text,
        }

    def _format_clusters_context(
        self,
        clusters: List[Dict[str, Any]],
        now: datetime,
        prior_run_ts: Optional[datetime],
        max_chars: int = 12000,
    ) -> str:
        if not clusters:
            return ""
        ordered = sorted(clusters, key=lambda c: c["sort_ts"], reverse=True)
        sections: List[str] = []
        total_len = 0

        for cluster in ordered:
            rep = cluster["representative"]
            source = _extract_post_publisher(rep) or "Unknown Source"
            other_count = max(0, len(cluster["posts"]) - 1)
            syndication_note = (
                f" (also carried by {other_count} other outlet{'s' if other_count != 1 else ''})"
                if other_count > 0
                else ""
            )
            title = str(_post_attr(rep, "title", "") or "").strip()
            summary = str(_post_attr(rep, "summary", "") or "").strip()
            content = str(_post_attr(rep, "content", None) or _post_attr(rep, "full_content", "") or "").strip()
            details = content or summary

            cluster_ts = cluster["latest_ts"] if "latest_ts" in cluster else cluster["rep_ts"]
            tier, weight, budget, meta_str = self._recency_profile(
                cluster_ts, now=now, prior_run_ts=prior_run_ts
            )
            if details and len(details) > budget:
                details = details[:budget].rstrip() + "..."

            lines: List[str] = []
            if title:
                lines.append(f"Source: {source}{syndication_note}")
                lines.append(f"Recency: [{tier}] | weight={weight:.2f} | {meta_str}")
                lines.append(f"Headline: {title}")
            elif details:
                lines.append(f"Source: {source}{syndication_note}")
                lines.append(f"Recency: [{tier}] | weight={weight:.2f} | {meta_str}")
            if details and details != title:
                lines.append(f"Details: {details}")

            if not lines:
                continue
            block = "\n".join(lines)
            sep_len = 2 if sections else 0
            if sections and total_len + sep_len + len(block) > max_chars:
                break
            sections.append(block)
            total_len += sep_len + len(block)

        return "\n\n".join(sections)[:max_chars]

    def _build_aggregated_news_context(
        self,
        posts: List[Any],
        *,
        now_ts: Optional[datetime] = None,
        prior_run_ts: Optional[datetime] = None,
    ) -> str:
        if not posts:
            return ""
        now = _coerce_utc_ts(now_ts) or datetime.now(timezone.utc)
        clusters = self._cluster_posts(posts, now=now, prior_run_ts=prior_run_ts)
        return self._format_clusters_context(clusters, now=now, prior_run_ts=prior_run_ts)

    def _build_symbol_specific_news_context(
        self,
        posts: List[Any],
        symbol: str,
        fallback: str,
        proxy_terms: Optional[List[str]] = None,
        *,
        now_ts: Optional[datetime] = None,
        prior_run_ts: Optional[datetime] = None,
    ) -> str:
        if not posts:
            return ""
        now = _coerce_utc_ts(now_ts) or datetime.now(timezone.utc)
        raw_terms = list(proxy_terms or []) or SYMBOL_RELEVANCE_TERMS.get(symbol.upper(), [])
        if not raw_terms:
            raw_terms = [symbol.lower()]
        terms = expand_proxy_terms_for_matching(raw_terms)
        matched = [
            p for p in posts
            if post_matches_symbol_proxy_terms(p, self._post_match_blob(p), symbol, terms)
        ]
        if not matched:
            if symbol.upper() in _INDEX_FALLBACK_SYMBOLS:
                matched = [p for p in posts if self._is_explicit_macro_policy_article(p)]
            if not matched:
                terms_preview = ", ".join(str(t) for t in raw_terms[:12]) or symbol
                return (
                    f"No article in this batch matched {symbol} proxy terms: {terms_preview}.\n"
                    f"Do NOT assume DIRECT exposure for {symbol}. "
                    f"Classify as UNRELATED / HOLD; no shared headlines are included."
                )
        return self._build_aggregated_news_context(
            matched,
            now_ts=now,
            prior_run_ts=prior_run_ts,
        )

    def _build_symbol_specific_price_context(self, price_context: Dict[str, Any], symbol: str) -> Dict[str, Any]:
        context = dict(price_context)
        context["active_symbol"] = symbol
        context["active_symbol_price"] = context.get(f"{symbol.lower()}_price", 0.0)
        market_validation = context.get("market_validation") or {}
        symbol_payload = market_validation.get(symbol, {})
        if symbol_payload:
            summary = str(symbol_payload.get("summary", "") or "").strip()
            status = str(symbol_payload.get("status", "unavailable")).upper()
            context["validation_context"] = f"{symbol} [{status}]: {summary}" if summary else ""
        tech_key = f"technical_context_{symbol.lower()}"
        if tech_key in price_context:
            context["technical_context"] = price_context[tech_key]
        return context

    def _coerce_score(self, value: Any, default: float, lower: float, upper: float) -> float:
        try:
            numeric = float(value)
        except (TypeError, ValueError):
            numeric = float(default)
        return max(lower, min(upper, numeric))

    def _derive_directional_score(
        self,
        signal_type: str,
        policy_score: float,
        bluster_score: float,
        raw_reasoning: str,
    ) -> float:
        normalized_signal = (signal_type or "").upper().strip()
        if normalized_signal == "LONG":
            return min(1.0, max(0.15, policy_score))
        if normalized_signal == "SHORT":
            # Same blend the engine uses (sentiment_scoring.short_directional_blend):
            # 40% bluster magnitude + 60% policy, so pure rhetoric can't produce
            # a full-magnitude SHORT.
            _blend = (self._L.get("sentiment_scoring", {}) or {}).get("short_directional_blend", {}) or {}
            _bw = float(_blend.get("bluster_weight", 0.4))
            _pw = float(_blend.get("policy_weight", 0.6))
            _short_mag = abs(bluster_score) * _bw + policy_score * _pw
            return max(-1.0, min(-0.15, -_short_mag))

        reasoning = (raw_reasoning or "").lower()
        positive_hints = ["bullish", "beneficiary", "re-rate higher", "rally", "positive for"]
        negative_hints = ["bearish", "headwind", "sell-off", "negative for", "pressure on"]
        if any(token in reasoning for token in positive_hints):
            return min(1.0, max(0.1, policy_score * 0.8))
        if any(token in reasoning for token in negative_hints):
            return max(-1.0, min(-0.1, -max(abs(bluster_score), policy_score * 0.8)))
        return 0.0

    def _symbol_specialist_focus(self, symbol: str, prompt_overrides: Optional[Dict[str, str]] = None) -> str:
        base_focus = self._get_symbol_specialist_focus_with_overrides(symbol, prompt_overrides)
        return base_focus

    def _get_symbol_specialist_focus_with_overrides(
        self, symbol: str, prompt_overrides: Optional[Dict[str, str]] = None
    ) -> str:
        base_focus = self._get_base_specialist_focus(symbol)
        override = ((prompt_overrides or {}).get(symbol) or "").strip()
        if override:
            return f"{base_focus}\n\nAdditional admin guidance for {symbol}:\n{override}"
        return base_focus

    def _get_base_specialist_focus(self, symbol: str) -> str:
        """Get the base specialist focus for a symbol. Falls back to generic if not configured."""
        # This would normally call get_symbol_specialist_focus from sentiment.prompts
        # For now, return a placeholder that the real implementation would override
        from services.sentiment.prompts import get_symbol_specialist_focus
        return get_symbol_specialist_focus(symbol)

    def _build_stage1_trace(
        self,
        posts: List[Any],
        filtered_posts: List[Any],
        proxy_terms_by_symbol: Dict[str, List[str]],
    ) -> Dict[str, Any]:
        filtered_ids = {id(post) for post in filtered_posts}
        article_rows: List[Dict[str, Any]] = []
        matched_count = 0

        for post in posts:
            blob = self._post_match_blob(post)
            matched_terms_by_symbol: Dict[str, List[str]] = {}
            matched_symbols: List[str] = []
            for sym, terms in (proxy_terms_by_symbol or {}).items():
                expanded = expand_proxy_terms_for_matching(terms)
                if sym.upper() in INDEX_ETF_SYMBOLS and post_has_explicit_non_macro_flag(post):
                    matched_terms = [sym.lower()] if term_matches_blob(sym.lower(), blob) else []
                else:
                    matched_terms = [t for t in expanded if term_matches_blob(t, blob)]
                if matched_terms:
                    matched_symbols.append(sym)
                    matched_terms_by_symbol[sym] = matched_terms[:8]
            if matched_symbols:
                matched_count += 1
            article_rows.append({
                **self._post_trace_summary(post),
                "selected_for_reasoning": id(post) in filtered_ids,
                "matched_symbols": matched_symbols,
                "matched_terms_by_symbol": matched_terms_by_symbol,
            })

        return {
            "proxy_terms_by_symbol": proxy_terms_by_symbol,
            "matched_article_count": matched_count,
            "filtered_article_count": len(filtered_posts),
            "used_keyword_matches": bool(matched_count),
            "articles": article_rows,
        }

    def _post_trace_summary(self, post: Any) -> Dict[str, Any]:
        return {
            "source": _extract_post_publisher(post) or "Unknown",
            "title": str(_post_attr(post, "title", "") or ""),
            "summary": str(_post_attr(post, "summary", "") or ""),
            "content": str(_post_attr(post, "content", None) or _post_attr(post, "full_content", "") or ""),
            "keywords": list(_post_attr(post, "keywords", None) or []),
        }

    async def get_symbol_web_research(
        self,
        symbols: List[str],
        enabled: bool,
        max_items_per_symbol: int,
        max_age_days: int,
        symbol_company_aliases: Optional[Dict[str, str]] = None,
    ) -> tuple[Dict[str, str], Dict[str, List[Dict[str, str]]]]:
        if not enabled:
            import logging
            logger = logging.getLogger(__name__)
            logger.info("Web research skipped — web_research_enabled is False in app config")
            return {}, {}

        results = await asyncio.gather(*[
            asyncio.to_thread(
                fetch_recent_symbol_web_context,
                symbol,
                company_alias=str(symbol_company_aliases.get(symbol, "") or "").strip(),
                max_items=max_items_per_symbol,
                max_age_days=max_age_days,
            )
            for symbol in symbols
        ], return_exceptions=True)

        web_context_by_symbol: Dict[str, str] = {}
        web_items_by_symbol: Dict[str, List[Dict[str, str]]] = {}
        for symbol, result in zip(symbols, results):
            if isinstance(result, Exception):
                web_context_by_symbol[symbol] = ""
                web_items_by_symbol[symbol] = []
                continue
            web_context_by_symbol[symbol] = str(result.get("summary", "") or "").strip()
            web_items_by_symbol[symbol] = list(result.get("items") or [])

        return web_context_by_symbol, web_items_by_symbol

    def build_model_input_debug(
        self,
        posts: List[Any],
        price_context: Dict[str, Any],
        market_validation: Dict[str, Dict[str, Any]],
        symbols: Optional[List[str]] = None,
        prompt_overrides: Optional[Dict[str, str]] = None,
        web_context_by_symbol: Optional[Dict[str, str]] = None,
        web_items_by_symbol: Optional[Dict[str, List[Dict[str, str]]]] = None,
    ) -> ModelInputDebug:
        validation_context = str(price_context.get("validation_context", "") or "")
        visible_price_context = {
            key: value
            for key, value in price_context.items()
            if key.endswith("_price")
        }
        articles: List[ModelInputArticle] = []
        for post in posts:
            source = _extract_post_publisher(post) or "Unknown Source"
            title = str(_post_attr(post, "title", "") or "").strip()
            description = str(_post_attr(post, "content", None) or _post_attr(post, "full_content", "") or "").strip()
            keywords = [
                str(keyword).strip()
                for keyword in (_post_attr(post, "keywords", None) or [])
                if str(keyword).strip()
            ]
            if not title and not description:
                continue
            articles.append(ModelInputArticle(
                source=str(source),
                title=title,
                description="" if description == title else description,
                content=description,
                keywords=keywords[:8],
            ))

        return ModelInputDebug(
            news_context=self._build_aggregated_news_context(posts),
            validation_context=validation_context,
            price_context=visible_price_context,
            articles=articles,
            per_symbol_prompts=self._build_per_symbol_prompts(
                posts, price_context, symbols or [], prompt_overrides,
                web_context_by_symbol=web_context_by_symbol,
            ),
            web_context_by_symbol=web_context_by_symbol or {},
            web_items_by_symbol=web_items_by_symbol or {},
        )

    def _build_per_symbol_prompts(
        self,
        posts: List[Any],
        price_context: Dict[str, Any],
        symbols: List[str],
        prompt_overrides: Optional[Dict[str, str]] = None,
        web_context_by_symbol: Optional[Dict[str, str]] = None,
    ) -> Dict[str, str]:
        aggregated = self._build_aggregated_news_context(posts)
        if not aggregated.strip():
            return {}

        prompts: Dict[str, str] = {}
        web_context_by_symbol = web_context_by_symbol or {}
        for symbol in symbols:
            symbol_context = self._build_symbol_specific_price_context(price_context, symbol)
            symbol_text = self._build_symbol_specific_news_context(posts, symbol, aggregated)
            validation_ctx = str(symbol_context.get("validation_context", "") or "")
            technical_ctx = str(symbol_context.get("technical_context", "") or "")
            combined_validation = "\n\n".join(filter(None, [validation_ctx, technical_ctx]))
            prompts[symbol] = format_symbol_specialist_context_prompt(
                symbol=symbol,
                specialist_focus=self._symbol_specialist_focus(symbol, prompt_overrides),
                text=symbol_text,
                date=datetime.now(timezone.utc).strftime("%Y-%m-%d"),
                active_symbol=str(symbol_context.get("active_symbol", symbol)),
                active_symbol_price=float(symbol_context.get("active_symbol_price", 0.0) or 0.0),
                uso_price=float(symbol_context.get("uso_price", 0.0) or 0.0),
                bito_price=float(symbol_context.get("bito_price", 0.0) or 0.0),
                qqq_price=float(symbol_context.get("qqq_price", 0.0) or 0.0),
                spy_price=float(symbol_context.get("spy_price", 0.0) or 0.0),
                recent_sentiment=str(symbol_context.get("recent_sentiment", "") or ""),
                validation_context=combined_validation,
                web_research_context=web_context_by_symbol.get(symbol, ""),
            )
        return prompts
