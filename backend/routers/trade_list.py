"""
Trade List API Router
Manages the user's trading opportunity watchlist.
Allows adding discovered opportunities to a trade list for tracking.
"""

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Body
from pydantic import BaseModel
from datetime import datetime, timedelta, timezone
import asyncio
import json
import os
import sys
from pathlib import Path

# Add backend to path
backend_dir = Path(__file__).parent.parent
sys.path.insert(0, str(backend_dir))

from security import require_admin_token
from database.engine import SessionLocal
from database.models import TradingOpportunity, ScrapedArticle, SecFiling, InsiderSignal, PriceHistory

def _expiry_cutoff() -> Optional[datetime]:
    """Naive-UTC cutoff before which a watchlist row is expired (None = never expire).

    Driven by logic_config.json data_retention.trade_list_days. Freshness is the
    later of analyzed_at / added_at, so re-analyzing an item keeps it alive.
    """
    from config.logic_loader import get_logic_config
    days = (get_logic_config().get("data_retention") or {}).get("trade_list_days", 7)
    try:
        days = float(days)
    except (TypeError, ValueError):
        days = 7
    if days <= 0:
        return None
    return datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=days)


def _not_expired():
    """SQL clause: non-watchlist rows always pass; watchlist rows must be fresh."""
    from sqlalchemy import or_, true
    cutoff = _expiry_cutoff()
    if cutoff is None:
        return true()
    return or_(TradingOpportunity.status != "watchlist", _last_touched() >= cutoff)


def _last_touched():
    from sqlalchemy import func
    return func.coalesce(TradingOpportunity.analyzed_at, TradingOpportunity.added_at)


router = APIRouter(prefix="/trade-list", tags=["trade-list"], dependencies=[Depends(require_admin_token)])


# Human-readable metadata for each signal source type. Used by the
# "Sources" detail modal so users understand what contributed to a score.
SOURCE_METADATA = {
    "NEWS": {
        "label": "News Articles",
        "description": "Scraped news articles (RSS feeds) that mention this symbol.",
    },
    "SEC_INSIDER": {
        "label": "SEC Insider Trading",
        "description": "Material open-market stock purchases by C-suite executives and directors (Form 4), sourced from OpenInsider.",
    },
    "SEC_FILING": {
        "label": "SEC Filings",
        "description": "Official SEC EDGAR filings (10-K, 10-Q, 8-K, etc.).",
    },
    "REDDIT": {
        "label": "Reddit",
        "description": "Posts from financial subreddits (e.g., r/wallstreetbets).",
    },
    "TWITTER": {
        "label": "Twitter / X",
        "description": "Posts from Twitter / X.",
    },
    "STOCKTWITS": {
        "label": "StockTwits",
        "description": "Posts from StockTwits.",
    },
    "OPTIONS_FLOW": {
        "label": "Options Flow",
        "description": "Unusual options activity (net premium, call/put ratio).",
    },
    "VOLUME_SPIKE": {
        "label": "Volume Spike",
        "description": "Abnormal trading volume relative to the recent average.",
    },
    "CONGRESS": {
        "label": "Congressional Trading",
        "description": "Disclosed trades by members of Congress.",
    },
    "POLYMARKET": {
        "label": "Polymarket",
        "description": "Prediction-market odds.",
    },
}


def _source_meta(name: str) -> dict:
    """Build the metadata dict (label/description/weight) for a source name."""
    from services.analysis.signal_aggregator import SOURCE_WEIGHTS
    meta = SOURCE_METADATA.get(name, {
        "label": name.replace("_", " ").title(),
        "description": "Signal source.",
    })
    return {
        "name": name,
        "label": meta["label"],
        "description": meta["description"],
        "weight": SOURCE_WEIGHTS.get(name, 1),
    }


def _coerce_sources(raw) -> List[str]:
    """Defensively coerce the stored `sources` JSON field into a list of strings."""
    if raw is None:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return [raw] if raw else []
    if isinstance(raw, (list, tuple)):
        return [str(s) for s in raw if s]
    return []


class AddToTradeListRequest(BaseModel):
    """Request model for adding an opportunity to the trade list."""
    symbol: str
    score: int
    sentiment: str
    reasoning: str
    source_count: int
    signal_count: int
    is_pump_and_dump: bool = False
    flags: List[str] = []
    sources: List[str] = []


class TradingOpportunityResponse(BaseModel):
    """Response model for trading opportunities."""
    id: int
    symbol: str
    company_name: Optional[str] = None
    score: int
    sentiment: str
    reasoning: str
    source_count: int
    signal_count: int
    is_pump_and_dump: bool
    flags: List[str]
    sources: List[str]
    max_insider_value: Optional[float] = None
    added_at: datetime
    analyzed_at: Optional[datetime] = None
    status: str
    notes: Optional[str] = None
    
    class Config:
        from_attributes = True


@router.post("/add", response_model=TradingOpportunityResponse)
async def add_to_trade_list(request: AddToTradeListRequest):
    """
    Add a discovered opportunity to the trade list.
    
    This allows users to save interesting opportunities for later analysis
    and potential trading.
    """
    db = SessionLocal()
    try:
        # Check if already in trade list
        existing = db.query(TradingOpportunity).filter(
            TradingOpportunity.symbol == request.symbol,
            TradingOpportunity.status == "watchlist"
        ).first()
        
        if existing:
            cutoff = _expiry_cutoff()
            last = existing.analyzed_at or existing.added_at
            if cutoff is not None and last is not None and last.replace(tzinfo=None) < cutoff:
                # Expired watchlist row: replace it rather than blocking the re-add.
                db.delete(existing)
                db.flush()
            else:
                raise HTTPException(
                    status_code=400,
                    detail=f"{request.symbol} is already in your trade list"
                )
        
        # Create new trading opportunity
        opportunity = TradingOpportunity(
            symbol=request.symbol,
            score=request.score,
            sentiment=request.sentiment,
            reasoning=request.reasoning,
            source_count=request.source_count,
            signal_count=request.signal_count,
            is_pump_and_dump=request.is_pump_and_dump,
            flags=request.flags,
            sources=request.sources,
            status="watchlist"
        )
        
        db.add(opportunity)
        db.commit()
        db.refresh(opportunity)
        
        return opportunity
        
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Failed to add to trade list: {str(e)}"
        )
    finally:
        db.close()


@router.get("/", response_model=List[TradingOpportunityResponse])
async def get_trade_list(
    status: str = Query(default="watchlist", description="Filter by status"),
    min_score: int = Query(default=0, ge=0, le=100),
    limit: int = Query(default=50, ge=1, le=100)
):
    """
    Get the current trade list.
    
    Returns opportunities that have been added to the watchlist.
    """
    db = SessionLocal()
    try:
        query = db.query(TradingOpportunity).filter(
            TradingOpportunity.status == status,
            TradingOpportunity.score >= min_score
        )
        # Only the watchlist expires; trading/closed rows are historical records.
        cutoff = _expiry_cutoff()
        if status == "watchlist" and cutoff is not None:
            query = query.filter(_last_touched() >= cutoff)
        query = query.order_by(
            TradingOpportunity.score.desc(),
            TradingOpportunity.added_at.desc()
        ).limit(limit)

        opportunities = query.all()

        # Hydrate company names for rows that predate the column (or that
        # discovery couldn't resolve). Insider signals are the dominant source
        # for these opportunities, so check them first; yfinance is the fallback.
        from services.ticker_info import get_company_name
        yf_lookups = 0
        for opp in opportunities:
            if not opp.company_name:
                insider = db.query(InsiderSignal).filter(
                    InsiderSignal.symbol == opp.symbol
                ).first()
                if insider and insider.company_name:
                    opp.company_name = insider.company_name
                elif yf_lookups < 10:  # cap network lookups per page load
                    yf_lookups += 1
                    name = await asyncio.to_thread(get_company_name, opp.symbol)
                    if name:  # never persist a failed lookup
                        opp.company_name = name
                db.add(opp)
        db.commit()

        # Surface the largest insider buy size so the card can show it and the
        # size tier that drove the score. Computed on read — the column doesn't
        # need to be persisted.
        symbols = [o.symbol for o in opportunities if o.symbol]
        max_insider_by_symbol: dict = {}
        if symbols:
            from sqlalchemy import func
            rows = db.query(
                InsiderSignal.symbol,
                func.max(InsiderSignal.value),
            ).filter(InsiderSignal.symbol.in_(symbols)).group_by(InsiderSignal.symbol).all()
            max_insider_by_symbol = {sym: value for sym, value in rows if value is not None}
        for opp in opportunities:
            opp.max_insider_value = max_insider_by_symbol.get(opp.symbol)

        return opportunities

    finally:
        db.close()


@router.get("/{opportunity_id}/sources")
async def get_opportunity_sources(opportunity_id: int, db=None):
    """
    Get a detailed per-source breakdown for a trading opportunity.

    For each source that contributed to this opportunity, returns:
    - A human-readable label, description, and scoring weight
    - The actual items (articles / filings) that contributed, reconstructed
      from the database where possible

    This powers the "Sources" detail modal on the trade-list page.

    db is optional and injected for testability; when omitted a session is
    created for the duration of the call.
    """
    own_session = db is None
    if db is None:
        db = SessionLocal()
    try:
        opportunity = db.query(TradingOpportunity).filter(
            TradingOpportunity.id == opportunity_id
        ).first()

        if not opportunity:
            raise HTTPException(status_code=404, detail="Opportunity not found")

        symbol = (opportunity.symbol or "").upper()
        source_names = _coerce_sources(opportunity.sources)

        # Reconstruct NEWS items: articles that mention the symbol and were
        # present when this opportunity was discovered.  Mirroring the discovery
        # pipeline (newest 100 at discovery time), we anchor the window to
        # opportunity.added_at instead of the *current* newest rows — otherwise a
        # NEWS-backed entry opened more than 100 articles ago would report 0
        # evidence for a score that still says NEWS contributed.
        news_items: List[dict] = []
        if "NEWS" in source_names:
            from services.data_ingestion.ticker_extractor import extract_tickers_from_article
            # >= allows for the server_default=func.now() timestamp jitter and a
            # row that lands in the same instant the opportunity was created.
            cutoff = opportunity.added_at
            q = db.query(ScrapedArticle)
            if cutoff is not None:
                q = q.filter(ScrapedArticle.discovered_at <= cutoff)
            articles = q.order_by(
                ScrapedArticle.discovered_at.desc()
            ).limit(100).all()
            for a in articles:
                title = a.title or ""
                content = a.full_content or a.summary or ""
                tickers = extract_tickers_from_article(title, content)
                if symbol in tickers:
                    news_items.append({
                        "title": title,
                        "url": a.url,
                        "published_at": a.published_at.isoformat() if a.published_at else None,
                        "source_label": a.source or "RSS",
                        "summary": (a.summary or "")[:300],
                    })

        # Reconstruct SEC items: recent SEC filings for the symbol.
        sec_items: List[dict] = []
        if "SEC_FILING" in source_names:
            filings = db.query(SecFiling).filter(
                SecFiling.symbol == symbol
            ).order_by(SecFiling.filing_date.desc()).limit(20).all()
            for f in filings:
                sec_items.append({
                    "title": f"{f.form_type} filing ({f.filing_date.strftime('%Y-%m-%d') if f.filing_date else 'N/A'})",
                    "url": f.primary_document_url,
                    "published_at": f.filing_date.isoformat() if f.filing_date else None,
                    "source_label": "SEC EDGAR",
                    "summary": (f.llm_summary or "")[:300],
                    "form_type": f.form_type,
                })

        # Reconstruct SEC_INSIDER items: persisted insider (OpenInsider) buys.
        insider_items: List[dict] = []
        if "SEC_INSIDER" in source_names:
            signals = db.query(InsiderSignal).filter(
                InsiderSignal.symbol == symbol
            ).order_by(InsiderSignal.trade_date.desc()).limit(20).all()
            for s in signals:
                value_str = f"${s.value:,.0f}" if s.value is not None else "n/a"
                qty_str = f"{s.qty:,}" if s.qty is not None else "n/a"
                price_str = f"${s.price:.2f}" if s.price is not None else "n/a"
                summary = f"{s.insider_title or 'Insider'} purchased {qty_str} shares at {price_str} ({value_str} total)"
                if s.trade_date:
                    summary += f" on {s.trade_date}"
                insider_items.append({
                    "title": f"Insider Purchase: {s.insider_name} ({s.insider_title})",
                    "url": s.source_link or s.url,
                    "published_at": s.filing_date or s.trade_date,
                    "source_label": "SEC Insider (OpenInsider)",
                    "summary": summary,
                    "insider_name": s.insider_name,
                    "value": s.value,
                })

        sources_out: List[dict] = []
        for name in source_names:
            meta = _source_meta(name)
            if name == "NEWS":
                items = news_items
            elif name == "SEC_INSIDER":
                # Stored insider buys (fetch from OpenInsider at discovery time).
                items = insider_items
            elif name == "SEC_FILING":
                items = sec_items
            else:
                items = []
            meta["items_found"] = len(items)
            meta["items"] = items[:10]
            sources_out.append(meta)

        return {
            "symbol": symbol,
            "score": opportunity.score,
            "source_count": opportunity.source_count,
            "signal_count": opportunity.signal_count,
            "sources": sources_out,
        }

    finally:
        if own_session:
            db.close()


@router.post("/analyze-all")
async def analyze_all_opportunities():
    """
    Kick off background analysis of all watchlist + trading opportunities.

    Returns immediately; each symbol is analyzed sequentially in the
    background (the pipeline holds a global lock, so parallel runs aren't
    possible). Cards update as each symbol completes.
    """
    db = SessionLocal()
    try:
        ids = [
            o.id for o in db.query(TradingOpportunity).filter(
                TradingOpportunity.status.in_(["watchlist", "trading"]),
                _not_expired(),  # don't resurrect expired rows by re-analyzing them
            ).all()
        ]
    finally:
        db.close()

    if ids:
        asyncio.create_task(analyze_opportunities_in_background(ids))
    return {
        "started": True,
        "count": len(ids),
        "note": "Analysis running in background — cards update as each symbol completes",
    }


async def analyze_opportunities_in_background(opportunity_ids: List[int]) -> None:
    """Analyze opportunities sequentially in the background (own session each).

    Shared by the /analyze-all endpoint and the auto-discovery scheduler so
    newly found opportunities get analyzed without user action.
    """
    for opp_id in opportunity_ids:
        db = SessionLocal()
        try:
            opportunity = db.query(TradingOpportunity).filter(
                TradingOpportunity.id == opp_id
            ).first()
            if opportunity is None:
                continue
            result = await _analyze_opportunity(db, opportunity)
            status = "ok" if result.get("ok") else "failed"
            print(f"[trade-list] background analyze {opportunity.symbol}: {status}")
        except Exception as e:
            print(f"[trade-list] background analyze error for opp {opp_id}: {e}")
        finally:
            db.close()


@router.post("/{opportunity_id}/analyze")
async def analyze_opportunity(opportunity_id: int):
    """
    Pull fresh news for the opportunity's symbol and run the full backend
    sentiment analysis pipeline on it (the same analysis a tracked symbol gets).

    This can take a minute or two — the LLM stages run per symbol. The
    resulting analyst writeup, sentiment, and confidence are stored back on
    the opportunity so the trade list shows real reasoning, not the generic
    heuristic text from discovery.
    """
    db = SessionLocal()
    try:
        opportunity = db.query(TradingOpportunity).filter(
            TradingOpportunity.id == opportunity_id
        ).first()

        if not opportunity:
            raise HTTPException(status_code=404, detail="Opportunity not found")

        result = await _analyze_opportunity(db, opportunity)
        if not result.get("ok"):
            raise HTTPException(status_code=400, detail=result.get("error", "Analysis failed"))
        return result

    finally:
        db.close()


def _scoring_cfg() -> dict:
    """logic_config.json trade_list_scoring section (never hardcode thresholds)."""
    from config.logic_loader import get_logic_config
    return get_logic_config().get("trade_list_scoring") or {}


def _age_hours(value, now: datetime) -> Optional[float]:
    """Hours between `value` (datetime or YYYY-MM-DD string) and now; None if unknown."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.strip()[:19])
        except ValueError:
            return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return max(0.0, (now - value).total_seconds() / 3600.0)


def _is_stale(age_hours: Optional[float], max_age_days) -> bool:
    """Unknown age is not punished; a non-positive window disables the check."""
    try:
        limit = float(max_age_days)
    except (TypeError, ValueError):
        return False
    return age_hours is not None and limit > 0 and age_hours > limit * 24.0


def apply_analysis_gate(
    score: int,
    *,
    exposure_type: Optional[str],
    signal_type: Optional[str],
    confidence: Optional[float],
    cfg: Optional[dict] = None,
) -> tuple:
    """Cap/scale an evidence rating by the verdict of the analysis that just ran.

    The evidence composite only counts what exists (articles, filings, insider
    buys); it cannot tell that the analysis found the items stale, unrelated, or
    low-confidence. Returns (gated_score, [reasons]).
    """
    gate = ((cfg if cfg is not None else _scoring_cfg()).get("analysis_gate") or {})
    if not gate.get("enabled", True):
        return int(score), []
    gated = float(score)
    reasons: list = []
    exposure = str(exposure_type or "").upper()
    signal = str(signal_type or "").upper()
    if exposure == "UNRELATED":
        cap = float(gate.get("unrelated_cap", 20))
        if gated > cap:
            gated = cap
            reasons.append(f"UNRELATED exposure -> cap {cap:g}")
    elif signal == "HOLD":
        cap = float(gate.get("hold_cap", 40))
        if gated > cap:
            gated = cap
            reasons.append(f"HOLD verdict -> cap {cap:g}")
    if confidence is not None:
        thr = float(gate.get("low_confidence_threshold", 0.35))
        if float(confidence) < thr:
            mult = float(gate.get("low_confidence_multiplier", 0.5))
            gated *= mult
            reasons.append(f"confidence {float(confidence):.0%} < {thr:.0%} -> x{mult:g}")
    return max(0, min(100, round(gated))), reasons


def _rebuild_composite_score(db, symbol: str, max_articles: int = 100) -> Optional[int]:
    """Rebuild a 0-100 evidence-composite rating for one symbol.

    Combines persisted SEC insider buys (the catalyst anchor) with the
    external corroboration that survives in this system: news articles that
    mention the symbol, SEC filings, and an on-market volume spike (latest
    bar > 1.5x its 20-day average). All are scored through the same
    aggregate_signals + default_score pipeline the discovery flow uses.
    Ratings therefore stay per-symbol differentiated instead of being
    replaced by the LLM sentiment confidence, which saturates (~0.86 for any
    DIRECT-coverage symbol) and collapses every card to the same number.

    Options flow and congressional trades have weights in the scorer but no
    collectors or storage in this system, so they cannot be reconstructed
    here — they are the known gap documented in the docstring.

    Evidence older than logic_config.json trade_list_scoring.evidence_max_age_days
    no longer counts as corroboration or catalyst, and surviving news carries its
    real age (not a fixed 24h). If evidence exists but all of it is stale the
    rating is trade_list_scoring.all_stale_score.

    Returns None when no evidence is recoverable for the symbol.
    """
    try:
        from services.analysis.signal_aggregator import aggregate_signals
        from services.data_ingestion.reddit_client import RawSignal
        from services.scoring.advanced_scorer import default_score

        cfg = _scoring_cfg()
        max_age = cfg.get("evidence_max_age_days") or {}
        now = datetime.now(timezone.utc)
        found_any = False
        stale_dropped = 0

        signals = []
        for insider in db.query(InsiderSignal).filter(InsiderSignal.symbol == symbol).all():
            found_any = True
            if _is_stale(_age_hours(insider.trade_date or insider.filing_date, now), max_age.get("insider", 30)):
                stale_dropped += 1
                continue
            signals.append(RawSignal(
                symbol=symbol,
                source="SEC_INSIDER",
                title="Insider Purchase",
                purchase_value=insider.value,
            ))

        # SEC filings corroborate the catalyst — a form 4/8-K/earnings doc is
        # hard evidence the name is moving for a reason, not just chatter.
        # Capped at the 10 most recent so a long filing tail can't drown the
        # score's source mix.
        filings = db.query(SecFiling).filter(SecFiling.symbol == symbol).order_by(
            SecFiling.filing_date.desc()
        ).limit(10).all()
        for filing in filings:
            found_any = True
            if _is_stale(_age_hours(filing.filing_date, now), max_age.get("filing", 14)):
                stale_dropped += 1
                continue
            signals.append(RawSignal(
                symbol=symbol,
                source="SEC_FILING",
                title=f"{filing.form_type or 'SEC'} filing",
                body=(filing.llm_summary or "")[:300],
            ))

        # Volume spike: latest bar vs its 20-day average, mirroring the
        # yfinance "ELEVATED" label (>1.5x). Free signal — the math already
        # lives in the pipeline's price context; we just surface it as a
        # scored source instead of leaving it as a prompt-only string.
        price_rows = db.query(PriceHistory).filter(
            PriceHistory.symbol == symbol
        ).order_by(PriceHistory.date.desc()).limit(21).all()
        price_rows = list(reversed(price_rows))
        if len(price_rows) >= 21:
            volumes = [r.volume for r in price_rows]
            avg_vol_20 = sum(volumes[-21:-1]) / 20.0
            if avg_vol_20 > 0 and volumes[-1] / avg_vol_20 > 1.5:
                signals.append(RawSignal(
                    symbol=symbol,
                    source="VOLUME_SPIKE",
                    title=f"Volume {volumes[-1] / avg_vol_20:.1f}x 20-day average",
                ))

        from services.data_ingestion.ticker_extractor import extract_tickers_from_article
        news_seen: set = set()
        for article in db.query(ScrapedArticle).order_by(
            ScrapedArticle.discovered_at.desc()
        ).limit(max_articles).all():
            title = article.title or ""
            content = article.full_content or article.summary or ""
            if symbol in extract_tickers_from_article(title, content):
                # One signal per distinct story — a headline syndicated across
                # several feeds shouldn't inflate the corroboration count.
                key = article.url or title[:80]
                if key in news_seen:
                    continue
                news_seen.add(key)
                found_any = True
                news_age = _age_hours(article.published_at or article.discovered_at, now)
                if _is_stale(news_age, max_age.get("news", 7)):
                    stale_dropped += 1
                    continue
                signals.append(RawSignal(
                    symbol=symbol,
                    source="NEWS",
                    title=title[:200],
                    upvotes=1,
                    post_age=news_age if news_age is not None else 24,
                ))

        if not found_any:
            return None
        if not signals:
            stale_score = int(cfg.get("all_stale_score", 15))
            if os.getenv("VERBOSE"):
                print(f"[trade-list] {symbol}: all {stale_dropped} evidence items stale -> score {stale_score}")
            return stale_score
        agg = aggregate_signals(signals)[0]
        result = default_score(agg).score
        if os.getenv("VERBOSE"):
            print(f"[trade-list] {symbol}: evidence score {result} ({len(signals)} fresh, {stale_dropped} stale dropped)")
        return result
    except Exception as exc:
        print(f"[trade-list] composite score rebuild error for {symbol}: {exc}")
        return None


async def _analyze_opportunity(db, opportunity) -> dict:
    """Pull news + run the full pipeline for one opportunity, persist results.

    Returns a dict with ok/error so callers (single endpoint, background
    analyze-all) can handle failures without aborting a batch.
    """
    symbol = (opportunity.symbol or "").upper().strip()
    if not symbol:
        return {"ok": False, "error": "Opportunity has no symbol"}

    # 1. Pull fresh news for this symbol into the article queue (mirrors
    #    the pre-ingest step of the analysis stream: RSS feeds + Yahoo
    #    Finance news for the symbol, stored via the worker's upsert).
    try:
        await _pull_news_for_symbol(db, symbol)
    except Exception as e:
        print(f"[trade-list] news pull error for {symbol}: {e}")

    # 2. Run the full analysis pipeline on the symbol.
    from routers.analysis import run_analysis_for_pending_articles
    response = await run_analysis_for_pending_articles(
        db=db,
        symbols=[symbol],
        trigger_source="trade_list",
    )

    if response is None:
        return {"ok": False, "error": f"Analysis for {symbol} did not produce a result"}

    # 3. Extract the per-symbol writeup + signal and persist them.
    from datetime import datetime, timezone
    score = (response.sentiment_scores or {}).get(symbol)
    reasoning = ""
    confidence = 0.0
    if score is not None:
        reasoning = str(getattr(score, "reasoning", "") or "").strip()
        confidence = float(getattr(score, "confidence", 0.0) or 0.0)

    signal = getattr(response, "trading_signal", None)
    signal_type = str(getattr(signal, "signal_type", "HOLD") or "HOLD")
    rec = None
    for r in (getattr(signal, "recommendations", None) or []):
        if str(r.get("underlying_symbol") or r.get("symbol") or "").upper() == symbol:
            rec = r
            break
    action = str((rec or {}).get("action") or signal_type or "HOLD")

    if reasoning:
        opportunity.reasoning = reasoning
    # Keep the column's bullish/bearish/neutral vocabulary (discovery and
    # default_score write the same values); map the trade action onto it.
    _act = action.strip().upper()
    if _act in ("BUY", "LONG", "COVER"):
        opportunity.sentiment = "bullish"
    elif _act in ("SELL", "SHORT"):
        opportunity.sentiment = "bearish"
    else:
        opportunity.sentiment = "neutral"
    # Rating = per-symbol evidence composite (insider buys + external news
    # corroboration): NEVER the raw sentiment confidence, which saturates
    # (~0.86 for any DIRECT-coverage symbol) and would flatten every card to
    # the same number. The confidence is still surfaced in the response below.
    composite = _rebuild_composite_score(db, symbol)
    if composite is not None:
        gated, gate_reasons = apply_analysis_gate(
            composite,
            exposure_type=getattr(score, "exposure_type", None) if score is not None else None,
            signal_type=action,
            confidence=confidence if score is not None else None,
        )
        if os.getenv("VERBOSE"):
            print(
                f"[trade-list] {symbol}: evidence {composite} -> rating {gated} "
                f"({'; '.join(gate_reasons) or 'no gate applied'})"
            )
        opportunity.score = gated
    opportunity.analyzed_at = datetime.now(timezone.utc)
    db.commit()

    return {
        "ok": True,
        "symbol": symbol,
        "company_name": opportunity.company_name,
        "reasoning": reasoning or opportunity.reasoning,
        "sentiment": action.lower(),
        "signal_type": action,
        "confidence": round(confidence, 2),
        "score": opportunity.score,
        "analyzed_at": opportunity.analyzed_at.isoformat() if opportunity.analyzed_at else None,
        "posts_scraped": int(getattr(response, "posts_scraped", 0) or 0),
    }


async def _pull_news_for_symbol(db, symbol: str) -> int:
    """Fetch RSS + Yahoo Finance news for one symbol and store it in the queue.

    Returns the number of articles stored. Mirrors the analysis stream's
    pre-ingest step so the pipeline has fresh material for the symbol.
    """
    import asyncio
    from services.app_config import get_or_create_app_config, build_enabled_rss_feed_map, build_enabled_rss_feed_labels
    from services.data_ingestion.parser import RSSFeedParser
    from services.data_ingestion.worker import (
        _upsert_scraped_article,
        _utc_now,
        _coerce_utc,
        check_fast_lane,
        fetch_article_text,
    )

    config = get_or_create_app_config(db)
    merged_feeds = build_enabled_rss_feed_map(config)
    merged_labels = build_enabled_rss_feed_labels(config)
    parser = RSSFeedParser(feeds=merged_feeds, feed_labels=merged_labels)

    articles = await asyncio.to_thread(parser.parse_feeds)
    yahoo_articles = await asyncio.to_thread(parser.fetch_yahoo_finance_news, [symbol])
    articles.extend(yahoo_articles)

    stored = 0
    for article in articles:
        link = str(article.link or "").strip()
        if not link:
            continue
        fallback = " ".join(
            p for p in [article.summary or "", article.content or "", article.title or ""] if p
        )
        try:
            full_content = await fetch_article_text(link, fallback_text=fallback)
        except Exception:
            full_content = fallback
        summary_blob = " ".join([article.title or "", article.summary or "", full_content or ""])
        fast_hit = check_fast_lane(summary_blob)
        row, is_new = _upsert_scraped_article(db, article, full_content, fast_hit)
        db.commit()
        if is_new:
            stored += 1

    print(f"[trade-list] news pull for {symbol}: {stored} new articles stored")
    return stored


@router.delete("/{opportunity_id}")
async def remove_from_trade_list(opportunity_id: int):
    """
    Remove an opportunity from the trade list.
    """
    db = SessionLocal()
    try:
        opportunity = db.query(TradingOpportunity).filter(
            TradingOpportunity.id == opportunity_id
        ).first()
        
        if not opportunity:
            raise HTTPException(
                status_code=404,
                detail="Opportunity not found"
            )
        
        db.delete(opportunity)
        db.commit()
        
        return {"message": "Opportunity removed from trade list"}
        
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail=f"Failed to remove from trade list: {str(e)}"
        )
    finally:
        db.close()


async def _run_engine_for_started_symbol(symbol: str) -> None:
    """Run the trading engine over the tracked-symbol set after "Start Trading".

    Start Trading adds the symbol to tracked_symbols; this immediately runs the
    same pipeline the auto-scheduler runs (full tracked set, so hysteresis and
    portfolio-scope run queries stay consistent) so the new symbol gets a
    signal, and downstream paper/live evaluation sees it, without waiting for
    the next interval. Skips quietly if another analysis holds the lock.
    """
    db = SessionLocal()
    try:
        from services.app_config import get_or_create_app_config
        from routers.analysis import run_analysis_for_pending_articles

        config = get_or_create_app_config(db)
        symbols = [str(x).upper().strip() for x in (config.tracked_symbols or []) if str(x).strip()]
        if symbol.upper() not in symbols:
            symbols.append(symbol.upper())
        print(f"[trade-list] Start Trading {symbol}: running engine analysis on {len(symbols)} tracked symbols")
        result = await run_analysis_for_pending_articles(
            db=db,
            symbols=symbols,
            trigger_source="start_trading",
        )
        outcome = "completed" if result is not None else "skipped (analysis busy or failed)"
        print(f"[trade-list] Start Trading {symbol}: engine analysis {outcome}")
    except Exception as exc:
        print(f"[trade-list] Start Trading {symbol}: engine analysis error: {exc}")
    finally:
        db.close()


@router.put("/{opportunity_id}/status")
async def update_status(
    opportunity_id: int,
    body: dict = Body(...)
):
    """
    Update the status of a trading opportunity.
    
    Status can be: watchlist, trading, closed
    When status is changed to 'trading', the symbol is also added to tracked_symbols.
    """
    status = body.get("status")
    if not status:
        raise HTTPException(
            status_code=400,
            detail="Status field is required in request body"
        )
    
    if status not in ["watchlist", "trading", "closed"]:
        raise HTTPException(
            status_code=400,
            detail="Status must be: watchlist, trading, or closed"
        )
    
    db = SessionLocal()
    try:
        opportunity = db.query(TradingOpportunity).filter(
            TradingOpportunity.id == opportunity_id
        ).first()
        
        if not opportunity:
            raise HTTPException(
                status_code=404,
                detail=f"Opportunity with ID {opportunity_id} not found"
            )
        
        old_status = opportunity.status
        
        # Check if changing to 'trading' and symbol already has a 'trading' entry
        if status == "trading" and old_status != "trading":
            existing_trading = db.query(TradingOpportunity).filter(
                TradingOpportunity.symbol == opportunity.symbol,
                TradingOpportunity.status == "trading",
                TradingOpportunity.id != opportunity_id
            ).first()
            
            if existing_trading:
                # Update the existing trading entry instead of creating a duplicate
                existing_trading.score = opportunity.score
                existing_trading.sentiment = opportunity.sentiment
                existing_trading.reasoning = opportunity.reasoning
                existing_trading.source_count = opportunity.source_count
                existing_trading.signal_count = opportunity.signal_count
                existing_trading.is_pump_and_dump = opportunity.is_pump_and_dump
                existing_trading.flags = opportunity.flags
                existing_trading.sources = opportunity.sources
                
                # Delete the new entry since we're merging into the existing one
                db.delete(opportunity)
                db.commit()
                
                return {
                    "message": f"Updated existing trading entry for {opportunity.symbol} (merged from duplicate)",
                    "symbol_added_to_tracked": False,
                    "merged": True
                }
        
        opportunity.status = status
        
        # If changing to 'trading', add symbol to tracked_symbols
        if status == "trading" and old_status != "trading":
            try:
                from services.app_config import get_or_create_app_config
                config = get_or_create_app_config(db)
                tracked_symbols = list(config.tracked_symbols or ["USO", "IBIT", "QQQ", "SPY"])
                custom_symbols = list(config.custom_symbols or [])
                
                symbol_added = False
                if opportunity.symbol not in tracked_symbols:
                    tracked_symbols.append(opportunity.symbol)
                    config.tracked_symbols = tracked_symbols
                    symbol_added = True
                
                if opportunity.symbol not in custom_symbols:
                    custom_symbols.append(opportunity.symbol)
                    config.custom_symbols = custom_symbols
                    symbol_added = True
                
                if symbol_added:
                    db.commit()
                    print(f"Added {opportunity.symbol} to tracked_symbols and custom_symbols")
                    
                    # Pull price history for new symbol
                    try:
                        from services.data_ingestion.yfinance_client import PriceClient
                        client = PriceClient()
                        client.pull_and_store_history(symbols=[opportunity.symbol], db=db, delay_seconds=1.0)
                        print(f"Pulled price history for {opportunity.symbol}")
                    except Exception as e:
                        print(f"Price history pull error for {opportunity.symbol}: {e}")
                    
                    # Generate symbol keywords/proxy terms if model is configured
                    model_name = str(getattr(config, "extraction_model", "") or "").strip()
                    if model_name:
                        try:
                            from services.symbol_proxy_terms import ensure_symbol_proxy_terms_fresh
                            await ensure_symbol_proxy_terms_fresh(
                                db=db,
                                config=config,
                                symbols=[opportunity.symbol],
                                model_name=model_name,
                                force=True,
                            )
                            print(f"Generated proxy terms for {opportunity.symbol}")
                        except Exception as e:
                            print(f"Symbol keyword generation error for {opportunity.symbol}: {e}")
                            import traceback
                            print(traceback.format_exc())
                    
                    # Record audit event
                    try:
                        from services.audit_log import record_audit_event
                        record_audit_event(
                            action="add_tracked_symbol_from_trade_list",
                            resource="trade_list",
                            detail=f"Added {opportunity.symbol} to tracked symbols from trade list",
                            event_metadata={"symbol": opportunity.symbol, "opportunity_id": opportunity_id},
                        )
                    except Exception as e:
                        print(f"Audit log error: {e}")
            except Exception as e:
                print(f"Warning: Could not add {opportunity.symbol} to tracked symbols: {e}")
                import traceback
                print(traceback.format_exc())
        
        db.commit()

        started = status == "trading" and old_status != "trading"
        if started:
            # Hand the new symbol to the trading engine now instead of waiting
            # for the next scheduled run (which could be up to the auto-run
            # interval away). Runs in the background: analysis takes minutes.
            asyncio.create_task(_run_engine_for_started_symbol(opportunity.symbol))

        return {
            "message": f"Status updated to {status}",
            "symbol_added_to_tracked": started,
            "engine_analysis_queued": started,
        }
        
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        import traceback
        print(f"Error updating trade list status: {e}")
        print(traceback.format_exc())
        raise HTTPException(
            status_code=500,
            detail=f"Failed to update status: {str(e)}"
        )
    finally:
        db.close()


@router.get("/summary")
async def get_trade_list_summary():
    """
    Get a summary of the trade list.
    
    Returns counts by status and average scores.
    """
    db = SessionLocal()
    try:
        from sqlalchemy import func
        
        # Get counts by status
        status_counts = db.query(
            TradingOpportunity.status,
            func.count(TradingOpportunity.id).label('count')
        ).filter(_not_expired()).group_by(TradingOpportunity.status).all()
        
        # Get average score
        avg_score = db.query(
            func.avg(TradingOpportunity.score)
        ).filter(
            TradingOpportunity.status == "watchlist",
            _not_expired(),
        ).scalar()
        
        # Get top opportunities
        top_opportunities = db.query(TradingOpportunity).filter(
            TradingOpportunity.status == "watchlist",
            _not_expired(),
        ).order_by(
            TradingOpportunity.score.desc()
        ).limit(5).all()
        
        return {
            "status_counts": {row.status: row.count for row in status_counts},
            "average_score": round(avg_score or 0, 2),
            "total_opportunities": sum(row.count for row in status_counts),
            "top_opportunities": [
                {
                    "symbol": opp.symbol,
                    "score": opp.score,
                    "sentiment": opp.sentiment
                }
                for opp in top_opportunities
            ]
        }
        
    finally:
        db.close()
