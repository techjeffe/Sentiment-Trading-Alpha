"""
PipelineService — orchestration layer for the analysis pipeline.

Encapsulates _run_analysis_pipeline from the original router.  This is the
main entry point that the refactored router calls.  All DI is explicit:
Session, PriceCacheService, and config are passed to the constructor.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from contextlib import aclosing
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from config.market_constants import SYMBOL_RELEVANCE_TERMS
from schemas.analysis import AnalysisRequest, AnalysisResponse, SentimentScore, TradingSignal, BacktestResults
from services.analysis.cache_service import PriceCacheService
from services.analysis.sentiment_service import SentimentService
from services.sentiment.engine import SentimentEngine, engine_overrides_from_config
from services.symbol_proxy_terms import build_symbol_identity_map, ensure_symbol_proxy_terms_fresh
from services.analysis.signal_service import SignalService
from services.analysis.market_data_service import MarketDataService
from services.analysis.materiality_service import MaterialityService
from services.analysis.hysteresis_service import HysteresisService
from services.analysis.persistence_service import PersistenceService
from services.analysis.rolling_sentiment import blend_with_history, load_recent_scores
from services.analysis.backtest_service import BacktestService
from services.regime import market_regime_from_price_context
from services.risk_policy_runtime import build_crazy_ramp_context
from database.models import ScrapedArticle
from services import llm_provenance

# Analysis lock lease duration (seconds). 10 minutes = 600 seconds.
# This is the maximum time a single pipeline run is allowed to hold the lock.
# If a run crashes or the process is killed, the lock auto-expires after this
# duration, allowing the next run to proceed.
ANALYSIS_LOCK_LEASE_SECONDS = 600

# How often (in seconds) to refresh the lock lease while a long-running
# pipeline is still active.  Refresh at half the lease duration so there is
# ample time for retries if a DB write fails temporarily.
ANALYSIS_LOCK_REFRESH_INTERVAL_SECONDS = 240


class PipelineService:
    """Orchestrates the full analysis pipeline: ingest → snapshot → sentiment → signal → persist."""

    def __init__(
        self,
        db: Session,
        price_cache: PriceCacheService,
        logic_config: dict[str, Any],
        continuous_entry_enabled: Optional[bool] = None,
        regime_adaptation_enabled: Optional[bool] = None,
        hold_decay_enabled: Optional[bool] = None,
        request_id: Optional[str] = None,
    ) -> None:
        self._db = db
        self._price_cache = price_cache
        self._L = logic_config

        # Refresh Admin execution-rules overrides (regime_filter, derisk,
        # cooldown, run-length, ic_scaling) so a UI save applies this run.
        from services.regime import refresh_rule_overrides
        refresh_rule_overrides(db)

        # Compose child services (dependency tree: unidirectional)
        self._sentiment = SentimentService(price_cache=price_cache, logic_config=logic_config)
        self._market = MarketDataService(price_cache=price_cache, logic_config=logic_config)
        self._signal = SignalService(
            logic_config=logic_config,
            continuous_entry_enabled=continuous_entry_enabled,
            regime_adaptation_enabled=regime_adaptation_enabled,
            hold_decay_enabled=hold_decay_enabled,
        )
        self._materiality = MaterialityService(logic_config=logic_config)
        self._hysteresis = HysteresisService(logic_config=logic_config)
        self._persistence = PersistenceService(logic_config=logic_config)
        self._backtest = BacktestService(logic_config=logic_config)

        # Pipeline state
        self.request_id: str = request_id or ""
        self.symbols: List[str] = []
        self.model_name: str = ""
        self.timestamp: str = ""
        self.analysis_id: str = ""
        
        # FIX: Set inference_backend so _resolve_active_model_name() works
        # Read from config first (set via Admin UI), fall back to env var for Docker
        # This allows both local and cloud LLMs to be configured simultaneously
        from services.app_config import get_or_create_app_config
        _config = get_or_create_app_config(db)
        config_backend = getattr(_config, "inference_backend", None) or "ollama"
        env_backend = os.getenv("INFERENCE_BACKEND", "").strip().lower()
        self.inference_backend = env_backend if env_backend else config_backend

    # ── Public API ───────────────────────────────────────────────────

    async def run(
        self,
        request: AnalysisRequest,
        db: Session,
        config: Any,
        prompt_overrides: Optional[Dict[str, str]] = None,
        article_ids: Optional[List[int]] = None,
        trigger_source: str = "api",
    ) -> AnalysisResponse:
        """
        Run the full analysis pipeline synchronously (for non-streaming callers).
        This delegates to the async generator but collects all output.
        """
        response = None
        terminal_error: Optional[str] = None
        async with aclosing(
            self.run_stream(
                request,
                db,
                config,
                prompt_overrides,
                article_ids=article_ids,
                trigger_source=trigger_source,
            )
        ) as stream:
            async for chunk in stream:
                # Parse the SSE result to extract the final response
                if isinstance(chunk, dict) and chunk.get("type") == "final_response":
                    response = chunk.get("response")
                elif isinstance(chunk, dict) and chunk.get("type") == "error":
                    terminal_error = str(chunk.get("detail") or chunk.get("message") or "Pipeline error")
                    break
                elif isinstance(chunk, dict) and chunk.get("type") == "materiality_blocked":
                    terminal_error = str(chunk.get("reason") or "Materiality gate blocked analysis")
                    break
        if terminal_error:
            raise HTTPException(status_code=400, detail=terminal_error)
        if response is None:
            raise HTTPException(status_code=500, detail="Pipeline failed to produce a response")
        return response  # type: ignore[return-value]

    async def run_stream(
        self,
        request: AnalysisRequest,
        db: Session,
        config: Any,
        prompt_overrides: Optional[Dict[str, str]] = None,
        article_ids: Optional[List[int]] = None,
        trigger_source: str = "api",
    ) -> AsyncGenerator[Any, None]:
        """Run the full analysis pipeline as an async stream, yielding SSE events."""
        started_at = time.time()
        llm_provenance.start()
        # ── Request setup ───────────────────────────────────────────────
        if not self.request_id:
            self.request_id = str(uuid.uuid4())
        self.symbols = list({s.upper() for s in (request.symbols or [])})
        if not self.symbols:
            self.symbols = self._get_default_symbols()
        # Scheduler/CLI callers never go through the router, so make sure the
        # engine class-level backend reflects the admin-configured backend.
        self.inference_backend = str(getattr(config, "inference_backend", None) or self.inference_backend or "ollama")
        SentimentEngine.set_backend(self.inference_backend)
        self.model_name = self._resolve_active_model_name(config)
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self._run_started = time.time()

        # ── Decision Log: run start ──────────────────────────────────────
        try:
            from database.engine import DecisionLogSessionLocal
            from services.decision_logger import logger as dl
            ddb = DecisionLogSessionLocal()
            try:
                dl.log_run_start(
                    ddb,
                    run_id=self.request_id,
                    trigger_source=trigger_source,
                    extraction_model=str(getattr(config, "extraction_model", "") or "").strip() or None,
                    reasoning_model=str(getattr(config, "reasoning_model", "") or "").strip() or None,
                    config_snapshot={
                        "entry_threshold": getattr(config, "entry_threshold", None),
                        "inference_backend": getattr(config, "inference_backend", "ollama"),
                        "risk_profile": getattr(config, "risk_profile", "moderate"),
                    },
                )
                ddb.commit()
            except Exception as dl_exc:
                ddb.rollback()
                print(f"[decision-log] run start error: {dl_exc}")
            finally:
                ddb.close()
        except Exception as dl_exc:
            print(f"[decision-log] run start error (non-fatal): {dl_exc}")

        # ── Lock (DB-backed lease with auto-expiry) ──────────────────────
        lock_acquired = False
        try:
            analysis_id = await self._acquire_lock(db, self.request_id)
            self.analysis_id = analysis_id
            lock_acquired = True

            # Start a background task to refresh the lock lease periodically
            # so long-running pipelines don't lose their lease.
            lock_refresh_task = asyncio.create_task(
                self._refresh_lock_loop(db, self.request_id)
            )

            # ── Apply defaults ───────────────────────────────────────────────
            _ = self._apply_request_defaults(request, config)
            stage_metrics: Dict[str, Dict[str, Any]] = {}

            # ── Stage 1: Data ingestion ───────────────────────────────────────
            ingest_started_at = time.time()
            posts, ingestion_trace = await self._market.ingest_data(
                db,
                request,
                config,
                article_ids=article_ids,
                trigger_source=trigger_source,
            )
            stage_metrics["ingest"] = {
                "status": "completed",
                "model_name": "",
                "duration_ms": (time.time() - ingest_started_at) * 1000,
                "item_count": len(posts),
                "details": {
                    "selected_article_ids": list(ingestion_trace.get("selected_article_ids") or []),
                    "usable_article_ids": list(ingestion_trace.get("usable_article_ids") or []),
                },
            }
            if not posts:
                yield {"type": "error", "stage": "ingestion", "detail": "No usable articles found"}
                return

            # ── Market snapshot ───────────────────────────────────────────────
            snapshot_started_at = time.time()
            price_context, quotes_by_symbol, market_validation = await self._market.get_market_snapshot(
                self.symbols,
            )
            # Collect price keys (e.g. "uso_price", "spy_price") for stage_metrics
            _price_keys = [k for k in price_context if k.endswith("_price")]
            stage_metrics["snapshot"] = {
                "status": "completed",
                "model_name": "",
                "duration_ms": (time.time() - snapshot_started_at) * 1000,
                "item_count": len(_price_keys),
                "details": {
                    "prices_available": [k.replace("_price", "").upper() for k in _price_keys],
                },
            }

            # ── Stage 2: Sentiment analysis ──────────────────────────────────
            sentiment_started_at = time.time()
            extraction_model = str(getattr(config, "extraction_model", "") or "").strip()
            symbol_proxy_terms_by_symbol = await ensure_symbol_proxy_terms_fresh(
                db=db,
                config=config,
                symbols=self.symbols,
                model_name=extraction_model or self.model_name,
            )
            reasoning_model = str(getattr(config, "reasoning_model", "") or "").strip()

            # ── Stage 1.75: Web research (optional) ──────────────────────────
            web_context_by_symbol: Dict[str, str] = {}
            web_items_by_symbol: Dict[str, List[Dict[str, str]]] = {}
            if bool(getattr(config, "web_research_enabled", False)):
                try:
                    web_context_by_symbol, web_items_by_symbol = await self._sentiment.get_symbol_web_research(
                        symbols=self.symbols,
                        enabled=True,
                        max_items_per_symbol=int(getattr(config, "web_research_max_items", 10) or 10),
                        max_age_days=int(getattr(config, "web_research_max_age_days", 5) or 5),
                        symbol_company_aliases=dict(getattr(config, "symbol_company_aliases", {}) or {}),
                    )
                except Exception as web_exc:
                    print(f"[pipeline] web research failed (non-fatal): {web_exc}")

            # ── Previous state (hysteresis + signal decay inputs) ────────────
            previous_state = self._hysteresis.latest_previous_analysis_state(db)
            previous_signal: Optional[TradingSignal] = None
            signal_age_hours = 0.0
            if previous_state:
                prev_response = previous_state.get("response") or {}
                prev_payload = (
                    prev_response.get("blue_team_signal") or prev_response.get("trading_signal")
                    if isinstance(prev_response, dict) else None
                )
                if isinstance(prev_payload, dict):
                    try:
                        previous_signal = TradingSignal.model_validate(prev_payload)
                    except Exception:
                        previous_signal = None
                _prev_ts = getattr(previous_state.get("analysis"), "timestamp", None)
                if _prev_ts is not None:
                    if _prev_ts.tzinfo is None:
                        _prev_ts = _prev_ts.replace(tzinfo=timezone.utc)
                    signal_age_hours = max(
                        0.0, (datetime.now(timezone.utc) - _prev_ts).total_seconds() / 3600.0
                    )

            sentiment_results, sentiment_trace = await self._sentiment.analyze_sentiment(
                posts=posts,
                symbols=self.symbols,
                price_context=price_context,
                prompt_overrides=prompt_overrides,
                model_name=self.model_name,
                extraction_model=extraction_model or None,
                reasoning_model=reasoning_model or None,
                web_context_by_symbol=web_context_by_symbol,
                symbol_proxy_terms_by_symbol=symbol_proxy_terms_by_symbol,
                symbol_identity_by_symbol=build_symbol_identity_map(config, self.symbols),
                openai_base_url=getattr(config, "openai_base_url", None),
                openai_model=getattr(config, "openai_model", None),
                cloud_provider=getattr(config, "cloud_provider", None),
            )

            # ── Rolling sentiment smoothing ──────────────────────────────────
            raw_sentiment_results = {k: dict(v) for k, v in sentiment_results.items()}
            sentiment_results = self._apply_rolling_sentiment(db, sentiment_results)
            # Merge stage_metrics from sentiment trace (contains stage1/stage2 details)
            trace_stage_metrics = sentiment_trace.get("stage_metrics", {})
            if trace_stage_metrics:
                for key, value in trace_stage_metrics.items():
                    if key in stage_metrics:
                        # Merge details if both exist
                        if isinstance(stage_metrics[key], dict) and isinstance(value, dict):
                            stage_metrics[key].update(value)
                    else:
                        stage_metrics[key] = value
            
            stage_metrics["sentiment"] = {
                "status": "completed",
                "model_name": self.model_name,
                "duration_ms": (time.time() - sentiment_started_at) * 1000,
                "item_count": len(sentiment_results),
                "details": {
                    "used_two_stage": bool(sentiment_trace.get("used_two_stage", False)),
                    "pipeline_models": sentiment_trace.get("pipeline_models", {}),
                },
            }

            # ── Stage 3: Signal generation ───────────────────────────────────
            signal_started_at = time.time()
            # Inject technical indicators from price_context so they're available
            # for regime adaptation, ATR-based leverage capping, etc.
            price_context = self._market.inject_technical_context(
                price_context, self.symbols, db,
            )
            risk_profile = str(getattr(config, "risk_profile", None) or "moderate")
            use_closed_market_hysteresis = bool(
                previous_state and self._hysteresis.is_closed_market_session(quotes_by_symbol)
            )
            blue_team_signal = self._signal.generate_trading_signal(
                sentiment_results=sentiment_results,
                quotes_by_symbol=quotes_by_symbol,
                risk_profile=risk_profile,
                previous_signal=previous_signal,
                stability_mode="closed_market_hysteresis" if use_closed_market_hysteresis else "normal",
                price_context=price_context,
                signal_age_hours=signal_age_hours,
                crazy_ramp_context=await build_crazy_ramp_context(
                    symbols=self.symbols,
                    risk_profile=risk_profile,
                    risk_policy=dict(getattr(config, "risk_policy", {}) or {}),
                    price_context=price_context,
                ),
            )
            consensus_signal = blue_team_signal
            stage_metrics["signal"] = {
                "status": "completed",
                "model_name": "",
                "duration_ms": (time.time() - signal_started_at) * 1000,
                "item_count": len(consensus_signal) if isinstance(consensus_signal, dict) else 0,
                "details": {},
            }

            # ── Stage 4: Materiality gate ────────────────────────────────────
            materiality_started_at = time.time()
            is_material = self._materiality.material_change_gate(
                db=db,
                symbols=self.symbols,
                posts_count=len(posts),
                sentiment_results=sentiment_results,
                price_context=price_context,
                quotes_by_symbol=quotes_by_symbol,
                previous_state=previous_state,
                candidate_signal=blue_team_signal,
                per_symbol_counts=ingestion_trace.get("per_symbol_article_counts"),
            )
            materiality_details: Dict[str, Any] = {"checked": True, "blocked": not is_material}
            stage_metrics["materiality"] = {
                "status": "completed",
                "model_name": "",
                "duration_ms": (time.time() - materiality_started_at) * 1000,
                "item_count": 0,
                "details": {
                    "is_material": is_material,
                    "gate_checked": materiality_details.get("checked", False),
                    "gate_blocked": materiality_details.get("blocked", False),
                    "gate_reason": materiality_details.get("reason"),
                    "rolling_baseline": materiality_details.get("rolling_baseline"),
                },
            }

            # Materiality gate blocked: keep the previous signal (hysteresis).
            if not is_material and previous_signal is not None:
                blue_team_signal = previous_signal
                consensus_signal = previous_signal

            # ── Stage 4b: Red-team review + consensus ────────────────────────
            red_team_review = None
            red_team_debug = None
            if bool(getattr(config, "red_team_enabled", True)):
                red_team_started_at = time.time()
                red_model = reasoning_model or self.model_name
                try:
                    red_context = self._signal.build_red_team_context(
                        symbols=self.symbols,
                        posts=posts,
                        sentiment_results=sentiment_results,
                        trading_signal=blue_team_signal,
                        price_context=price_context,
                        quotes_by_symbol=quotes_by_symbol,
                        market_validation=market_validation or {},
                    )
                    red_team_review, red_team_debug = await asyncio.to_thread(
                        self._signal.run_red_team_review,
                        model_name=red_model,
                        context={"raw_context": json.dumps(red_context, ensure_ascii=True, default=str, indent=2)},
                        engine_overrides=engine_overrides_from_config(config),
                    )
                    consensus_signal = self._signal.build_consensus_trading_signal(
                        blue_team_signal=blue_team_signal,
                        red_team_review=red_team_review,
                        quotes_by_symbol=quotes_by_symbol,
                        risk_profile=risk_profile,
                        regime=market_regime_from_price_context(price_context),
                    )
                    if red_team_debug and red_team_review:
                        red_team_debug.signal_changes = self._signal.build_red_team_signal_changes(
                            blue_team_signal, consensus_signal, red_team_review,
                        )
                    stage_metrics["red_team"] = {
                        "status": "completed",
                        "model_name": red_model,
                        "duration_ms": (time.time() - red_team_started_at) * 1000,
                        "item_count": len(self.symbols),
                        "details": {"reviewed_symbols": len(self.symbols)},
                    }
                except Exception as rt_exc:
                    print(f"[red-team] stage FAILED (non-fatal, keeping blue-team signal): {rt_exc}")
                    consensus_signal = blue_team_signal
                    stage_metrics["red_team"] = {
                        "status": "skipped",
                        "model_name": red_model,
                        "duration_ms": (time.time() - red_team_started_at) * 1000,
                        "item_count": 0,
                        "details": {"error": str(rt_exc)},
                    }
            else:
                stage_metrics["red_team"] = {
                    "status": "skipped",
                    "model_name": "",
                    "duration_ms": 0.0,
                    "item_count": 0,
                    "details": {"reason": "disabled in config"},
                }

            # ── Build the AnalysisResponse (needed before persistence/backtest) ──
            # Map sentiment result keys to SentimentScore field names
            sentiment_scores = {}
            for sym, result in sentiment_results.items():
                sentiment_scores[sym] = SentimentScore(
                    market_bluster=float(result.get("bluster_score", 0.0) or 0.0),
                    policy_change=float(result.get("policy_score", 0.0) or 0.0),
                    confidence=float(result.get("confidence", 0.0) or 0.0),
                    reasoning=str(result.get("reasoning", "") or ""),
                    exposure_type=(str(result.get("exposure_type") or "").upper() or None),
                )
            # Build model_inputs for debug visibility into what was sent to the model
            model_inputs = self._sentiment.build_model_input_debug(
                posts=posts,
                price_context=price_context,
                market_validation=market_validation,
                symbols=self.symbols,
                prompt_overrides=prompt_overrides,
                web_context_by_symbol=web_context_by_symbol,
                web_items_by_symbol=web_items_by_symbol,
            )
            response = AnalysisResponse(
                request_id=self.request_id,
                timestamp=self.timestamp,
                symbols_analyzed=list(sentiment_results.keys()),
                posts_scraped=len(posts),
                sentiment_scores=sentiment_scores,
                trading_signal=consensus_signal,
                blue_team_signal=blue_team_signal,
                red_team_review=red_team_review,
                red_team_debug=red_team_debug,
                stage_metrics=stage_metrics,
                market_validation=market_validation,
                model_inputs=model_inputs,
            )

            # ── Stage 5: Backtest ────────────────────────────────────────────
            backtest_started_at = time.time()
            from database.engine import DecisionLogSessionLocal as _DLS

            _bt_dl = _DLS()
            try:
                bt_results = await self._backtest.run_backtest(
                    symbols=self.symbols,
                    sentiment_results=sentiment_results,
                    lookback_days=getattr(request, "lookback_days", 14) or 14,
                    risk_profile=str(getattr(config, "risk_profile", None) or "standard"),
                    db=db,
                    dl_db=_bt_dl,
                )
            finally:
                _bt_dl.close()
            # Convert raw dict to Pydantic model so downstream consumers
            # (e.g. PersistenceService._save_analysis_result) can access
            # attributes like .total_return instead of ["total_return"]
            response.backtest_results = BacktestResults(**bt_results) if bt_results else None
            stage_metrics["backtest"] = {
                "status": "completed",
                "model_name": "",
                "duration_ms": (time.time() - backtest_started_at) * 1000,
                "item_count": 1 if bt_results else 0,
                "details": {},
            }

            # ── Stage 6: Persistence ─────────────────────────────────────────
            persistence_started_at = time.time()
            if is_material:
                self._persistence.save_analysis_result(
                    db=db,
                    request_id=self.request_id,
                    response=response,
                    quotes_by_symbol=quotes_by_symbol,
                    posts=posts,
                    model_name=self.model_name,
                    prompt_overrides=prompt_overrides,
                    sentiment_results=sentiment_results,
                    per_symbol_counts=ingestion_trace.get("per_symbol_article_counts"),
                    price_context=price_context,
                    extraction_model=str(getattr(config, "extraction_model", "") or "").strip() or "",
                    reasoning_model=str(getattr(config, "reasoning_model", "") or "").strip() or "",
                    risk_profile=str(getattr(config, "risk_profile", None) or "moderate"),
                    trigger_source=trigger_source,
                )
            else:
                # Keep previous signal when materiality gate blocks
                previous_state = self._hysteresis.latest_previous_analysis_state(db)
                if previous_state:
                    materiality_details["kept_previous_signal"] = True
                    print(f"[pipeline] Materiality gate BLOCKED — keeping previous signal")
                else:
                    print(f"[pipeline] Materiality gate: is_material={is_material}, has_previous_state={previous_state is not None}")
            stage_metrics["persistence"] = {
                "status": "completed",
                "model_name": "",
                "duration_ms": (time.time() - persistence_started_at) * 1000,
                "item_count": 0,
                "details": {
                    "is_material": is_material,
                    "kept_previous_signal": materiality_details.get("kept_previous_signal", False),
                },
            }

            # ── Decision Log: run complete ───────────────────────────────────
            try:
                from database.engine import DecisionLogSessionLocal
                from services.decision_logger import logger as dl

                ddb = DecisionLogSessionLocal()
                try:
                    # Run-level logging
                    dl.log_run_complete(
                        ddb,
                        run_id=self.request_id,
                        total_articles_considered=len(posts) if posts else None,
                        total_articles_used=len(sentiment_results) if sentiment_results else None,
                        duration_ms=int((time.time() - self._run_started) * 1000) if hasattr(self, '_run_started') else None,
                    )

                    # Per-symbol logging
                    _stage1_trace = (sentiment_trace or {}).get("stage1", {})
                    _kw_attr_by_sym = _stage1_trace.get("keyword_attribution_by_symbol", {})
                    try:
                        from services.paper_trading import _entry_threshold_for_session, market_status
                        _entry_threshold_used = _entry_threshold_for_session(
                            market_status(getattr(config, "allow_extended_hours_trading", True))["status"],
                            config,
                        )
                    except Exception:
                        _entry_threshold_used = None
                    _reviews_by_sym = {
                        str(r.symbol or "").upper(): r
                        for r in (getattr(red_team_review, "symbol_reviews", None) or [])
                    }
                    for sym, result in (sentiment_results or {}).items():
                        _raw = raw_sentiment_results.get(sym) or result
                        raw_scores = {
                            "bluster": _raw.get("bluster_score"),
                            "policy": _raw.get("policy_score"),
                            "confidence": _raw.get("confidence"),
                            "directional": _raw.get("directional_score"),
                        }
                        # Bug fix: decay is applied to the runtime signal but was
                        # never reflected in the log. Compute + record the true
                        # blended scores and factors (was: raw_scores passed as
                        # blended_scores with decay_info=None).
                        _decay = self._compute_decay_metrics(sym, age_hours=signal_age_hours)
                        _df = _decay.get("decay_factor") or 1.0
                        _hf = _decay.get("hold_decay_factor") or _df
                        blended_scores = {
                            "bluster": result.get("bluster_score"),
                            "policy": result.get("policy_score"),
                            "confidence": result.get("confidence"),
                            "directional": (
                                result["directional_score"] * _df
                                if result.get("directional_score") is not None else None
                            ),
                        }
                        _review = _reviews_by_sym.get(str(sym).upper())
                        _red_info = None
                        _red_out = None
                        if _review is not None:
                            _blue_action = str(_review.current_recommendation or "").upper()
                            _red_info = {
                                "disagreed": bool(_blue_action and _review.adjusted_signal != _blue_action),
                                "confidence_delta": float(_review.adjusted_confidence or 0.0),
                                "resolved_to": _review.adjusted_signal,
                            }
                            _red_out = _review.model_dump(mode="json")
                        signal_dict = consensus_signal.model_dump(mode="json") if consensus_signal else {}
                        parsed_payload = result.get("parsed_payload") or {}
                        dl.log_symbol_scores(
                            ddb,
                            run_id=self.request_id,
                            symbol=sym,
                            blue_team_output=parsed_payload,
                            raw_scores=raw_scores,
                            decay_info=_decay,
                            blended_scores=blended_scores,
                            red_team_output=_red_out,
                            red_team_info=_red_info,
                            final_signal={
                                "type": signal_dict.get("signal_type"),
                                "conviction": signal_dict.get("conviction_level"),
                                "trading_type": signal_dict.get("trading_type"),
                                "holding_window_hours": signal_dict.get("holding_period_hours"),
                                "urgency": signal_dict.get("urgency"),
                                "stop_loss_pct": signal_dict.get("stop_loss_pct"),
                                "take_profit_pct": signal_dict.get("take_profit_pct"),
                                "data_gap_hold": signal_dict.get("data_gap_hold"),
                            },
                            entry_threshold_used=_entry_threshold_used,
                            materiality_info={
                                "checked": stage_metrics.get("materiality", {}).get("gate_checked", False),
                                "blocked": stage_metrics.get("materiality", {}).get("gate_blocked", False),
                                "reason": stage_metrics.get("materiality", {}).get("gate_reason"),
                                "rolling_baseline": stage_metrics.get("materiality", {}).get("rolling_baseline"),
                            },
                            event_type=str(parsed_payload.get("event_type") or "").strip() or None,
                            keyword_attribution=_kw_attr_by_sym.get(sym),
                        )
                    ddb.commit()
                except Exception as dl_exc:
                    ddb.rollback()
                    print(f"[decision-log] symbol logging error: {dl_exc}")
                finally:
                    ddb.close()
            except Exception as dl_exc:
                print(f"[decision-log] pipeline logging error (non-fatal): {dl_exc}")

            yield {"type": "final_response", "response": response}
        finally:
            # Cancel the lock refresh task if it's still running
            if lock_acquired:
                try:
                    lock_refresh_task.cancel()
                    try:
                        await asyncio.wait_for(lock_refresh_task, timeout=5)
                    except (asyncio.CancelledError, asyncio.TimeoutError):
                        pass
                except (NameError, UnboundLocalError):
                    pass  # lock_refresh_task was never assigned

            # Always release the DB-backed lease when the pipeline finishes
            # (success, error, or early return via generator close).
            if lock_acquired:
                try:
                    from services.app_config import release_analysis_lock
                    release_analysis_lock(db, self.request_id)
                    print(f"[pipeline] Lock released: {self.request_id}")
                except Exception as exc:
                    print(f"[pipeline] Error releasing analysis lock: {exc}")

    # ── Helpers (private) ───────────────────────────────────────────────

    def _compute_decay_metrics(self, symbol: str, age_hours: Optional[float] = None) -> dict:
        """Compute the decay half-lives + factor + hold factor for a symbol.

        Mirrors SignalService._compute_decay_factor / _compute_hold_decay_factor
        so the decision log records the TRUE blended/decayed values instead of
        the raw model scores (bug fix: blended_scores was passing raw_scores).
        Uses signal age from the previous analysis timestamp (same source the
        router passes into generate_trading_signal).
        """
        decay_cfg = self._L.get("signal_decay") or {}
        enabled = decay_cfg.get("enabled", True)
        if age_hours is not None:
            age_hours = max(0.0, float(age_hours))
        else:
            age_hours = 0.0
        try:
            if age_hours:
                raise StopIteration  # caller supplied the age
            prev = self._hysteresis.latest_previous_analysis_state(self._db)
            _prev_analysis = (prev or {}).get("analysis")
            _prev_ts = getattr(_prev_analysis, "timestamp", None) if _prev_analysis else None
            if _prev_ts is not None:
                if _prev_ts.tzinfo is None:
                    _prev_ts = _prev_ts.replace(tzinfo=timezone.utc)
                age_hours = (datetime.now(timezone.utc) - _prev_ts).total_seconds() / 3600.0
        except StopIteration:
            pass
        except Exception:
            age_hours = 0.0

        half_lives = decay_cfg.get("symbol_half_lives", {})
        half_life = float(half_lives.get(str(symbol).upper(), decay_cfg.get("default_half_life_hours", 3.0)))
        hold_half_life = float(
            (decay_cfg.get("symbol_hold_half_lives") or {}).get(
                str(symbol).upper(), decay_cfg.get("default_hold_half_life_hours", 6.0)
            )
        )
        min_factor = float(decay_cfg.get("min_decay_factor", 0.10))

        def _f(h: float) -> float:
            if not enabled or age_hours <= 0.0:
                return 1.0
            return max(min_factor, 0.5 ** (age_hours / h))

        entry_f = _f(half_life)
        hold_f = _f(hold_half_life) if hold_half_life > 0 else entry_f
        return {
            "half_life": half_life if enabled else None,
            "hold_half_life": hold_half_life if enabled else None,
            "decay_factor": entry_f if enabled else None,
            "hold_decay_factor": hold_f if enabled else None,
            "age_hours": age_hours,
        }

    def _apply_rolling_sentiment(
        self, db: Session, sentiment_results: Dict[str, Dict[str, Any]]
    ) -> Dict[str, Dict[str, Any]]:
        """Blend current per-symbol scores with recent runs (time-decayed).

        Symbols the model classified as UNRELATED are left untouched so history
        cannot manufacture a signal for a symbol with no matching news.
        """
        try:
            cfg = self._L.get("rolling_sentiment") or {}
            if cfg.get("enabled", True) is False:
                return sentiment_results
            history = load_recent_scores(db, self.symbols, max_age_hours=float(cfg.get("max_age_hours", 2.0)))
            if not history:
                return sentiment_results
            current: Dict[str, Dict[str, Any]] = {}
            for sym, res in sentiment_results.items():
                if str(res.get("exposure_type", "")).upper() == "UNRELATED":
                    continue
                current[sym] = {
                    "market_bluster": res.get("bluster_score", 0.0),
                    "policy_change": res.get("policy_score", 0.0),
                    "confidence": res.get("confidence", 0.0),
                    "directional_score": res.get("directional_score", 0.0),
                }
            if not current:
                return sentiment_results
            blended = blend_with_history(
                current, history, half_life_hours=float(cfg.get("half_life_hours", 0.33)),
            )
            out = {k: dict(v) for k, v in sentiment_results.items()}
            for sym in current:
                b = blended.get(sym)
                if not b:
                    continue
                out[sym]["bluster_score"] = b["market_bluster"]
                out[sym]["policy_score"] = b["policy_change"]
                out[sym]["confidence"] = b["confidence"]
                out[sym]["directional_score"] = b["directional_score"]
            return out
        except Exception as exc:
            print(f"[pipeline] rolling sentiment blend failed (non-fatal): {exc}")
            return sentiment_results

    def _get_default_symbols(self) -> List[str]:
        """Return the default symbol list when no symbols are explicitly provided."""
        return ["USO", "IBIT", "QQQ", "SPY"]

    def _resolve_active_model_name(self, config: Any) -> str:
        # Prefer the current two-stage config fields; keep legacy support.
        reasoning_model = str(getattr(config, "reasoning_model", "") or "").strip()
        extraction_model = str(getattr(config, "extraction_model", "") or "").strip()
        legacy_model = str(getattr(config, "analysis_model", "") or "").strip()
        env_model = str(os.getenv("OLLAMA_MODEL", "") or "").strip()
        # NEW: Also check backend-specific model env vars
        if self.inference_backend == "openai":
            openai_model = str(os.getenv("OPENAI_MODEL", "") or "").strip()
            return reasoning_model or extraction_model or legacy_model or openai_model or env_model or "unknown"
        elif self.inference_backend == "vllm":
            vllm_model = str(os.getenv("VLLM_MODEL", "") or "").strip()
            return reasoning_model or extraction_model or legacy_model or vllm_model or env_model or "unknown"
        else:
            # For o llama: use OLLAMA_MODEL env var or config
            return reasoning_model or extraction_model or legacy_model or env_model or "unknown"

    def _apply_request_defaults(self, request: AnalysisRequest, config: Any) -> AnalysisRequest:
        return request

    def _coerce_to_json_compatible(self, result: Dict[str, Any]) -> Dict[str, Any]:
        return {
            key: str(value) if isinstance(value, (set, frozenset)) else value
            for key, value in result.items()
        }

    async def _acquire_lock(self, db: Session, request_id: str) -> str:
        """Acquire a DB-backed analysis lease with auto-expiry.

        Uses the existing analysis_lock columns in app_config to provide a
        distributed lease that survives process restarts.  If a previous run
        crashed without releasing its lease, the lease will have expired after
        ANALYSIS_LOCK_LEASE_SECONDS and this call will succeed.
        """
        from services.app_config import try_acquire_analysis_lock

        # Try to acquire the lock with retries (handle transient conflicts)
        max_retries = 3
        retry_delay = 2  # seconds
        
        for attempt in range(max_retries):
            acquired = try_acquire_analysis_lock(
                db,
                request_id,
                lease_seconds=ANALYSIS_LOCK_LEASE_SECONDS,
            )
            if acquired:
                print(f"[pipeline] Lock acquired: {request_id}")
                analysis_id = str(uuid.uuid4())
                return analysis_id
            
            if attempt < max_retries - 1:
                print(f"[pipeline] Lock acquisition failed (attempt {attempt + 1}/{max_retries}), retrying in {retry_delay}s...")
                await asyncio.sleep(retry_delay)
        
        # Failed after all retries
        raise RuntimeError(
            f"Analysis already in progress (lock held by another request). "
            f"Request {request_id} rejected to prevent concurrent pipeline runs."
        )

    async def _refresh_lock_loop(self, db: Session, request_id: str) -> None:
        """Periodically refresh the DB-backed lease while the pipeline runs.

        This runs as a background asyncio task and is cancelled when the
        pipeline finishes (success or error).
        """
        from services.app_config import refresh_analysis_lock

        while True:
            try:
                await asyncio.sleep(ANALYSIS_LOCK_REFRESH_INTERVAL_SECONDS)
                refresh_analysis_lock(
                    db,
                    request_id,
                    lease_seconds=ANALYSIS_LOCK_LEASE_SECONDS,
                )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                print(f"[pipeline] Lock refresh error (non-fatal): {exc}")

    def _mark_scraped_articles_processed(self, db: Session, article_ids: List[int]) -> None:
        """Mark selected queued articles as processed."""
        if not article_ids:
            return
        (
            db.query(ScrapedArticle)
            .filter(ScrapedArticle.id.in_(article_ids))
            .update({ScrapedArticle.processed: True}, synchronize_session=False)
        )
        db.commit()