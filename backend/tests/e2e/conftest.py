"""
Shared E2E test infrastructure for Sentiment-Trading-Alpha (Issue #41).

Provides:
- Pytest marker registration via ``pytest_configure`` (never touches ``backend/pytest.ini``).
- Autouse hermetic state isolation (module caches, PaperTrade class restoration,
  in-memory keyring, offline URL validation guard, no-op Telegram snapshot delivery).
- Per-test isolated dual SQLite databases (Main DB + DecisionLog DB) patched across
  both FastAPI ``dependency_overrides`` and direct ``SessionLocal`` /
  ``DecisionLogSessionLocal`` module bindings.
- ``e2e_app_client`` FastAPI ``TestClient`` with rate limiter disabled.
- Deterministic fake transports/responders:
  - ``fake_http`` (requests.Session & requests.get/post for Ollama, vLLM, OpenAI/omlx,
    RSS/Atom feeds, and Google News web research)
  - ``fake_alpaca`` (httpx.MockTransport + httpx module wrappers for ``/v1beta1/news``
    and ``/v2/*`` orders/positions/account) & ``fake_alpaca_broker``
  - ``fake_yfinance`` & ``make_intraday_5m_df``
  - ``paper_trading_open_session``
- Deterministic data factories: ``seed_app_config``, ``make_paper_trade``,
  ``make_scraped_article``, ``make_price_history``, ``make_decision_log_entry``,
  ``make_post``, ``make_rss_xml``, ``make_atom_xml``, ``make_google_news_rss_xml``.
"""

from __future__ import annotations

import ipaddress
import json
import sys
import types
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
import numpy as np
import pandas as pd
import pytest
import requests
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

# Ensure ``backend/`` is on sys.path regardless of pytest invocation cwd
_BACKEND_DIR = Path(__file__).resolve().parents[2]
_REPO_ROOT = _BACKEND_DIR.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from database.models import (  # noqa: E402
    AnalysisResult,
    AppConfig,
    Base,
    DecisionLogBase,
    DecisionLogRun,
    DecisionLogSymbol,
    PaperTrade,
    PriceHistory,
    ScrapedArticle,
    Trade,
    TradeSnapshot,
)


def pytest_configure(config: pytest.Config) -> None:
    """Register E2E markers cleanly without editing backend/pytest.ini."""
    markers = [
        "e2e: Opaque-box end-to-end test suite",
        "tier1: Tier 1 isolated happy-path feature tests (F1-F20)",
        "tier2: Tier 2 boundary, corner-case, and error-handling tests (F1-F20)",
        "tier3: Tier 3 pairwise cross-feature interaction tests",
        "tier4: Tier 4 full real-world multi-feature application scenarios",
        "feature(name): Associate test with Issue #41 feature ID (e.g., F1..F20)",
        "live_paper: Tests hitting live/paper Alpaca endpoints (excluded offline)",
    ]
    for marker in markers:
        config.addinivalue_line("markers", marker)


# ── XML / Feed Helpers ────────────────────────────────────────────────────────


def make_rss_xml(
    items: List[Dict[str, Any]],
    *,
    channel_title: str = "Test Financial Feed",
    channel_link: str = "https://feeds.example.com/",
) -> str:
    """Build deterministic RSS 2.0 XML."""
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0">',
        "<channel>",
        f"<title>{_xml_escape(channel_title)}</title>",
        f"<link>{_xml_escape(channel_link)}</link>",
        "<description>Synthetic E2E RSS feed</description>",
    ]
    for item in items:
        parts.append("<item>")
        parts.append(f"<title>{_xml_escape(item.get('title', ''))}</title>")
        if item.get("link") is not None:
            parts.append(f"<link>{_xml_escape(item['link'])}</link>")
        if item.get("description") is not None:
            parts.append(f"<description>{_xml_escape(item['description'])}</description>")
        if item.get("pubDate") is not None:
            parts.append(f"<pubDate>{_xml_escape(item['pubDate'])}</pubDate>")
        if item.get("source") is not None:
            parts.append(f"<source>{_xml_escape(item['source'])}</source>")
        parts.append("</item>")
    parts.extend(["</channel>", "</rss>"])
    return "\n".join(parts)


def make_atom_xml(
    entries: List[Dict[str, Any]],
    *,
    feed_title: str = "BLS Economic Releases",
    feed_id: str = "https://www.bls.gov/feed/bls_latest.rss",
) -> str:
    """Build deterministic Atom 1.0 XML (supports <content> and <updated>)."""
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        f"<title>{_xml_escape(feed_title)}</title>",
        f"<id>{_xml_escape(feed_id)}</id>",
    ]
    for entry in entries:
        parts.append("<entry>")
        parts.append(f"<title>{_xml_escape(entry.get('title', ''))}</title>")
        href = entry.get("link", "https://www.bls.gov/news.release/cpi.htm")
        parts.append(f'<link href="{_xml_escape(href)}" />')
        if entry.get("updated"):
            parts.append(f"<updated>{_xml_escape(entry['updated'])}</updated>")
        if entry.get("published"):
            parts.append(f"<published>{_xml_escape(entry['published'])}</published>")
        if entry.get("summary") is not None:
            parts.append(f"<summary>{_xml_escape(entry['summary'])}</summary>")
        if entry.get("content") is not None:
            ctype = entry.get("content_type", "html")
            parts.append(f'<content type="{_xml_escape(ctype)}">{_xml_escape(entry["content"])}</content>')
        parts.append("</entry>")
    parts.append("</feed>")
    return "\n".join(parts)


def make_google_news_rss_xml(items: List[Dict[str, Any]]) -> str:
    """Build deterministic Google News RSS search XML for web_research tests."""
    now_str = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    normalized = []
    for item in items:
        row = dict(item)
        row.setdefault("pubDate", now_str)
        row.setdefault("source", "Reuters")
        row.setdefault("description", row.get("title", ""))
        normalized.append(row)
    return make_rss_xml(normalized, channel_title="Google News Search", channel_link="https://news.google.com/")


def _xml_escape(val: Any) -> str:
    return (
        str(val or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _format_rfc2822(dt: datetime) -> str:
    dt_utc = dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return dt_utc.strftime("%a, %d %b %Y %H:%M:%S +0000")


# ── Synthetic OHLCV & Post Builders ───────────────────────────────────────────


def make_intraday_5m_df(
    *,
    bars: int = 78,
    base_price: float = 100.0,
    trend_per_bar: float = 0.0,
    oscillation: float = 0.0,
    breakout_bars: int = 0,
    breakout_delta: float = 0.0,
    base_volume: int = 10_000,
    last_bar_volume_mult: float = 1.0,
    atr_spread: float = 0.40,
    end_ts: Optional[datetime] = None,
    tz: str = "America/New_York",
) -> pd.DataFrame:
    """
    Generate deterministic 5-minute OHLCV DataFrame with tz-aware DatetimeIndex.

    Supports exact control over:
    - steady-state intraday ATR (via ``atr_spread``)
    - VWAP & pre-news price (via ``trend_per_bar``, ``oscillation``, ``breakout_bars``, ``breakout_delta``)
    - RSI_5m (positive ``oscillation`` adds realistic alternating up/down bars for
      neutral RSI; positive ``breakout_delta`` over last ``breakout_bars`` drives RSI > 78;
      negative ``breakout_delta`` drives RSI < 22)
    - ``vol_ratio_5m`` (via ``last_bar_volume_mult``)
    """
    from zoneinfo import ZoneInfo

    if end_ts is None:
        end_ts = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    if end_ts.tzinfo is None:
        end_ts = end_ts.replace(tzinfo=timezone.utc)
    end_local = end_ts.astimezone(ZoneInfo(tz))

    idx = pd.date_range(end=end_local, periods=bars, freq="5min")
    rows: List[Dict[str, Any]] = []
    price = float(base_price)
    breakout_start = max(0, bars - max(0, int(breakout_bars)))

    for i in range(bars):
        delta = float(trend_per_bar)
        if oscillation:
            delta += float(oscillation) if (i % 2 == 0) else -float(oscillation)
        if breakout_bars > 0 and i >= breakout_start:
            delta += float(breakout_delta)
        open_px = price
        close_px = max(0.01, price + delta)
        half_spread = float(atr_spread) / 2.0
        high_px = max(open_px, close_px) + half_spread
        low_px = max(0.01, min(open_px, close_px) - half_spread)
        vol = int(base_volume * (last_bar_volume_mult if i == bars - 1 else 1.0))
        rows.append(
            {
                "Open": round(open_px, 4),
                "High": round(high_px, 4),
                "Low": round(low_px, 4),
                "Close": round(close_px, 4),
                "Volume": vol,
            }
        )
        price = close_px

    return pd.DataFrame(rows, index=idx)


def make_post(
    title: str,
    *,
    summary: str = "",
    content: str = "",
    source: str = "Reuters",
    published_date: Optional[datetime] = None,
    url: Optional[str] = None,
    keywords: Optional[List[str]] = None,
) -> Any:
    """Create a post object compatible with SentimentService & RSSFeedParser NewsArticle."""
    from services.data_ingestion.parser import NewsArticle

    pub = published_date or (datetime.now(timezone.utc) - timedelta(minutes=15))
    if pub.tzinfo is None:
        pub = pub.replace(tzinfo=timezone.utc)
    return NewsArticle(
        title=title,
        link=url or f"https://news.example.com/article/{uuid.uuid4().hex[:10]}",
        source=source,
        author=None,
        published_date=pub,
        summary=summary or title,
        content=content or summary or title,
        keywords=list(keywords or []),
    )


# ── DB Data Factory Helpers ───────────────────────────────────────────────────


def seed_app_config(db: Session, **overrides: Any) -> AppConfig:
    """Create or update singleton AppConfig(id=1) with offline-safe defaults."""
    defaults: Dict[str, Any] = dict(
        id=1,
        auto_run_enabled=False,
        auto_run_interval_minutes=30,
        tracked_symbols=["USO", "IBIT", "QQQ", "SPY"],
        custom_symbols=[],
        max_posts=50,
        include_backtest=False,
        lookback_days=14,
        symbol_prompt_overrides={},
        symbol_company_aliases={},
        display_timezone="America/New_York",
        enabled_rss_feeds=[],
        custom_rss_feeds=[],
        custom_rss_feed_labels={},
        rss_article_detail_mode="normal",
        rss_article_limits={"light": 5, "normal": 15, "detailed": 25},
        data_ingestion_interval_seconds=900,
        snapshot_retention_limit=12,
        extraction_model="qwen2.5:7b",
        reasoning_model="qwen2.5:14b",
        risk_profile="moderate",
        web_research_enabled=False,
        allow_extended_hours_trading=True,
        remote_snapshot_enabled=False,
        remote_snapshot_mode="telegram",
        remote_snapshot_min_pnl_change_usd=5.0,
        remote_snapshot_heartbeat_minutes=360,
        remote_snapshot_interval_minutes=360,
        remote_snapshot_send_on_position_change=True,
        remote_snapshot_include_closed_trades=False,
        remote_snapshot_max_recommendations=4,
        paper_trade_amount=1000.0,
        stop_loss_pct=2.0,
        take_profit_pct=3.0,
        reentry_cooldown_minutes=0,
        entry_confirmation_runs_required=1,
        reentry_no_flip_minutes=0,
        same_day_no_rebuy_minutes=0,
        trailing_warmup_minutes=0,
        trailing_min_favorable_move_pct=1.0,
        accumulate_on_confirmation_enabled=True,
        accumulate_max_multiplier=5.0,
        alpaca_execution_mode="off",
        alpaca_live_trading_enabled=False,
        alpaca_allow_short_selling=False,
        alpaca_fixed_order_size=False,
        alpaca_paper_trade_amount_usd=1000.0,
        alpaca_live_trade_amount_usd=1000.0,
        alpaca_order_type="market",
        alpaca_limit_slippage_pct=0.002,
        inference_backend="ollama",
        red_team_enabled=False,
    )
    defaults.update(overrides)
    existing = db.query(AppConfig).filter(AppConfig.id == 1).first()
    if existing is None:
        cfg = AppConfig(**defaults)
        db.add(cfg)
    else:
        for k, v in defaults.items():
            if k != "id" and hasattr(existing, k):
                setattr(existing, k, v)
        cfg = existing
    db.commit()
    db.refresh(cfg)
    return cfg


def make_paper_trade(db: Session, **overrides: Any) -> PaperTrade:
    """Insert and return a valid PaperTrade row."""
    now = datetime.now(timezone.utc)
    entry_price = float(overrides.get("entry_price", 100.0))
    amount = float(overrides.get("amount", 1000.0))
    shares = float(overrides.get("shares", round(amount / max(entry_price, 0.01), 6)))
    payload: Dict[str, Any] = dict(
        underlying="QQQ",
        execution_ticker=overrides.get("underlying", "QQQ"),
        signal_type="LONG",
        leverage="1x",
        market_session="open",
        amount=amount,
        shares=shares,
        entry_price=entry_price,
        entered_at=now - timedelta(hours=2),
        analysis_request_id=f"req-{uuid.uuid4().hex[:8]}",
        conviction_level="MEDIUM",
        trading_type="SWING",
        holding_period_hours=4,
        holding_window_until=now + timedelta(hours=4),
        original_amount=amount,
        ramp_stage="full",
        ramp_promotion_count=0,
    )
    payload.update(overrides)
    row = PaperTrade(**payload)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def make_scraped_article(db: Session, **overrides: Any) -> ScrapedArticle:
    """Insert and return a unique ScrapedArticle row."""
    now = datetime.now(timezone.utc)
    uid = uuid.uuid4().hex[:12]
    payload: Dict[str, Any] = dict(
        source="Reuters",
        url=f"https://news.example.com/{uid}",
        title="OPEC+ signals crude output cut supporting USO oil futures",
        summary="OPEC+ ministers announced supply curbs impacting WTI crude and USO.",
        full_content="OPEC+ ministers confirmed supply curbs of 1M bpd effective immediately.",
        published_at=now - timedelta(minutes=15),
        discovered_at=now - timedelta(minutes=14),
        processed=False,
        fast_lane_triggered=False,
    )
    payload.update(overrides)
    row = ScrapedArticle(**payload)
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def make_price_history(
    db: Session,
    symbol: str,
    bars: Optional[List[Dict[str, Any]]] = None,
    *,
    days: int = 45,
    start_price: float = 100.0,
    daily_step: float = 0.25,
    start_date: Optional[datetime] = None,
) -> List[PriceHistory]:
    """Insert PriceHistory daily OHLCV rows for a symbol."""
    sym = str(symbol).upper().strip()
    if bars is None:
        base_dt = start_date or (datetime.now(timezone.utc) - timedelta(days=days + 2))
        bars = []
        px = float(start_price)
        for i in range(days):
            dt = base_dt + timedelta(days=i)
            o = round(px, 4)
            c = round(max(1.0, px + daily_step), 4)
            h = round(max(o, c) * 1.008, 4)
            l = round(min(o, c) * 0.992, 4)
            bars.append(
                {
                    "date": dt.strftime("%Y-%m-%d"),
                    "open": o,
                    "high": h,
                    "low": l,
                    "close": c,
                    "adj_close": c,
                    "volume": 1_000_000,
                }
            )
            px = c

    inserted: List[PriceHistory] = []
    for bar in bars:
        row = PriceHistory(
            symbol=sym,
            date=bar["date"],
            open=bar.get("open"),
            high=bar.get("high"),
            low=bar.get("low"),
            close=bar.get("close"),
            adj_close=bar.get("adj_close", bar.get("close")),
            volume=bar.get("volume", 1_000_000),
            source=bar.get("source", "yfinance"),
        )
        db.add(row)
        inserted.append(row)
    db.commit()
    return inserted


def make_decision_log_entry(
    dl_db: Session,
    main_db: Optional[Session] = None,
    *,
    run_id: Optional[str] = None,
    started_at: Optional[datetime] = None,
    symbol: str = "USO",
    blended_directional_score: float = 0.6,
    blended_confidence_score: float = 0.75,
    event_type: str = "geopolitical",
    final_signal_type: str = "LONG",
    raw_return_pct: Optional[float] = None,
    horizon: str = "1d",
    entry_price: float = 100.0,
    create_trade_snapshot: bool = False,
) -> Tuple[DecisionLogRun, DecisionLogSymbol]:
    """Insert a DecisionLogRun + DecisionLogSymbol (and optional Trade/TradeSnapshot)."""
    rid = run_id or f"run-{uuid.uuid4().hex[:12]}"
    ts = started_at or datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)

    run = DecisionLogRun(
        run_id=rid,
        started_at=ts,
        completed_at=ts + timedelta(seconds=2),
        trigger_source="e2e_test",
    )
    sym_row = DecisionLogSymbol(
        run_id=rid,
        symbol=str(symbol).upper(),
        raw_directional_score=blended_directional_score,
        raw_confidence_score=blended_confidence_score,
        blended_directional_score=blended_directional_score,
        blended_confidence_score=blended_confidence_score,
        event_type=event_type,
        final_signal_type=final_signal_type,
        final_conviction="MEDIUM",
        final_trading_type="SWING",
    )
    dl_db.add(run)
    dl_db.add(sym_row)
    dl_db.commit()

    if create_trade_snapshot and main_db is not None and raw_return_pct is not None:
        ar = AnalysisResult(
            request_id=rid,
            timestamp=ts,
            sentiment_data={},
            signal={"signal_type": final_signal_type},
        )
        main_db.add(ar)
        main_db.flush()
        horizon_mins = {"1h": 60, "4h": 240, "1d": 1440, "3d": 4320, "1w": 10080}.get(horizon, 1440)
        trade = Trade(
            analysis_id=ar.id,
            request_id=rid,
            symbol=str(symbol).upper(),
            underlying_symbol=str(symbol).upper(),
            action="BUY" if final_signal_type == "LONG" else "SELL",
            leverage="1x",
            signal_type=final_signal_type,
            confidence_score=blended_confidence_score,
            recommended_at=ts,
            entry_price=entry_price,
            entry_price_timestamp=ts,
        )
        main_db.add(trade)
        main_db.flush()
        snap = TradeSnapshot(
            trade_id=trade.id,
            horizon_label=horizon,
            horizon_minutes=horizon_mins,
            target_timestamp=ts + timedelta(minutes=horizon_mins),
            observed_price=entry_price * (1.0 + raw_return_pct / 100.0),
            observed_at=ts + timedelta(minutes=horizon_mins),
            source_interval="15m",
            raw_return_pct=raw_return_pct,
            leveraged_return_pct=raw_return_pct,
        )
        main_db.add(snap)
        main_db.commit()

    return run, sym_row


# ── Fake HTTP Router (LLM + RSS/Atom + Web Research) ──────────────────────────


@dataclass
class RecordedHTTPRequest:
    method: str
    url: str
    headers: Dict[str, str]
    json_body: Any = None
    data: Any = None


class FakeHTTPRouter:
    """Deterministic HTTP responder for requests.Session & requests.get/post."""

    def __init__(self) -> None:
        self.requests: List[RecordedHTTPRequest] = []
        self._url_routes: Dict[str, Callable[[str, Dict[str, str]], Tuple[int, str, Dict[str, str]]]] = {}
        self.stage2_payload_by_symbol: Dict[str, Dict[str, Any]] = {}
        self.default_stage2_payload: Dict[str, Any] = {
            "event_type": "geopolitical",
            "confirmed": True,
            "bluster_count": 0,
            "substance_count": 3,
            "exposure_type": "DIRECT",
            "symbol_relevance": {
                "USO": {
                    "relevant": True,
                    "direction": "bullish",
                    "mechanism": "Supply disruption tightens crude balances",
                }
            },
            "source_count": 2,
            "trading_type": "SWING",
        }
        self.keyword_terms_by_symbol: Dict[str, List[str]] = {}
        self.red_team_payload: Dict[str, Any] = {
            "summary": "Red-team review completed",
            "portfolio_risks": ["Headline reversal risk", "Volatility spike"],
            "source_bias_penalty_applied": False,
            "symbol_reviews": [],
        }

    def register_url(
        self,
        url_or_prefix: str,
        body: str,
        *,
        status_code: int = 200,
        headers: Optional[Dict[str, str]] = None,
    ) -> None:
        resp_headers = dict(headers or {"Content-Type": "application/xml"})
        self._url_routes[url_or_prefix] = lambda _u, _h: (status_code, body, resp_headers)

    def register_handler(
        self,
        url_or_prefix: str,
        handler: Callable[[str, Dict[str, str]], Tuple[int, str, Dict[str, str]]],
    ) -> None:
        self._url_routes[url_or_prefix] = handler

    def _build_response(self, url: str, status_code: int, text: str, headers: Optional[Dict[str, str]] = None) -> requests.Response:
        resp = requests.Response()
        resp.status_code = status_code
        resp.url = url
        resp._content = text.encode("utf-8")
        resp.encoding = "utf-8"
        for k, v in (headers or {}).items():
            resp.headers[k] = v
        return resp

    def _resolve_llm_json(self, prompt_text: str) -> Dict[str, Any]:
        lower = prompt_text.lower()
        # Red-Team review prompt
        if "red-team" in lower or "symbol_reviews" in lower or "adversarial" in lower:
            return dict(self.red_team_payload)

        # Stage 2 specialist prompt contains event_type / symbol_relevance / entity mapping context
        is_stage2 = (
            "event_type" in lower
            or "symbol_relevance" in lower
            or "entity mapping context" in lower
            or "now fill in the json schema above" in lower
        )
        # Stage 1 keyword generation prompt (only when not a Stage 2 prompt)
        if not is_stage2 and (
            '"terms"' in prompt_text or "search keywords" in lower or "proxy terms" in lower
        ):
            for sym, terms in self.keyword_terms_by_symbol.items():
                if sym.lower() in lower:
                    return {"terms": terms}
            return {"terms": ["crude", "opec", "oil", "barrel"]}

        # Stage 2 specialist prompt: Pass 1 checks explicit symbol headers across ALL
        # registered symbols before Pass 2 checks weak body substrings.
        for sym, payload in self.stage2_payload_by_symbol.items():
            sym_l = sym.lower()
            if (
                f"specialist symbol: {sym_l}" in lower
                or f"target symbol: {sym_l}" in lower
                or f"fact extraction for {sym_l} " in lower
                or f"specialist analysis for {sym_l} " in lower
            ):
                return dict(payload)

        for sym, payload in self.stage2_payload_by_symbol.items():
            sym_l = sym.lower()
            if (
                f"for {sym_l}" in lower
                or f'"{sym_l}"' in lower
                or f" {sym_l} " in lower
                or f"to {sym_l}" in lower
            ):
                return dict(payload)
        return dict(self.default_stage2_payload)

    def handle(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        json_body: Any = None,
        data: Any = None,
    ) -> requests.Response:
        hdrs = {str(k): str(v) for k, v in (headers or {}).items()}
        self.requests.append(
            RecordedHTTPRequest(
                method=method.upper(),
                url=url,
                headers=hdrs,
                json_body=json_body,
                data=data,
            )
        )

        # Exact or prefix URL routes first
        if url in self._url_routes:
            code, body, r_hdrs = self._url_routes[url](url, hdrs)
            return self._build_response(url, code, body, r_hdrs)
        for prefix, fn in self._url_routes.items():
            if url.startswith(prefix):
                code, body, r_hdrs = fn(url, hdrs)
                return self._build_response(url, code, body, r_hdrs)

        # LLM endpoints
        if method.upper() == "POST" and (
            url.endswith("/api/generate")
            or url.endswith("/v1/completions")
            or url.endswith("/v1/chat/completions")
            or "/chat/completions" in url
        ):
            prompt = ""
            if isinstance(json_body, dict):
                if "prompt" in json_body:
                    prompt = str(json_body["prompt"])
                elif "messages" in json_body and isinstance(json_body["messages"], list):
                    prompt = "\n".join(str(m.get("content", "")) for m in json_body["messages"])
            payload = self._resolve_llm_json(prompt)
            content_str = json.dumps(payload)
            if url.endswith("/api/generate"):
                return self._build_response(
                    url, 200, json.dumps({"response": content_str}), {"Content-Type": "application/json"}
                )
            if url.endswith("/v1/completions"):
                return self._build_response(
                    url,
                    200,
                    json.dumps({"choices": [{"text": content_str}]}),
                    {"Content-Type": "application/json"},
                )
            return self._build_response(
                url,
                200,
                json.dumps(
                    {
                        "choices": [{"message": {"content": content_str}}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 60},
                    }
                ),
                {"Content-Type": "application/json"},
            )

        # Ollama / OpenAI health/models endpoints
        if url.endswith("/api/tags"):
            return self._build_response(url, 200, json.dumps({"models": [{"name": "qwen2.5:14b"}]}))
        if url.endswith("/v1/models"):
            return self._build_response(url, 200, json.dumps({"data": [{"id": "gpt-4o-mini"}]}))

        # Default fallback for unmocked Google News / article fetches
        if "news.google.com/rss/search" in url:
            empty_xml = make_google_news_rss_xml([])
            return self._build_response(url, 200, empty_xml, {"Content-Type": "application/xml"})

        return self._build_response(url, 404, "", {"Content-Type": "text/plain"})


# ── Fake Alpaca Transport & Broker ────────────────────────────────────────────


@dataclass
class RecordedAlpacaRequest:
    method: str
    url: str
    headers: Dict[str, str]
    params: Dict[str, List[str]]
    json_body: Any = None


class FakeAlpacaTransport:
    """Deterministic httpx.MockTransport + wrapper for Alpaca Trading & News APIs."""

    def __init__(self) -> None:
        self.requests: List[RecordedAlpacaRequest] = []
        self.news_pages: Dict[Optional[str], Dict[str, Any]] = {}
        self.orders: List[Dict[str, Any]] = []
        self.positions: Dict[str, Dict[str, Any]] = {}
        self.account: Dict[str, Any] = {
            "id": "acct-e2e-paper",
            "status": "ACTIVE",
            "buying_power": "100000.00",
            "equity": "100000.00",
            "last_equity": "100000.00",
            "cash": "100000.00",
            "shorting_enabled": True,
        }
        self._order_seq = 0

    def set_news_pages(self, pages: Dict[Optional[str], Dict[str, Any]]) -> None:
        """Register paginated /v1beta1/news responses keyed by page_token (None for page 1)."""
        self.news_pages = dict(pages)

    def handle_httpx_request(self, request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        parsed = urlparse(url_str)
        params = parse_qs(parsed.query)
        headers = {k.lower(): v for k, v in request.headers.items()}
        body = None
        if request.content:
            try:
                body = json.loads(request.content.decode("utf-8"))
            except Exception:
                body = request.content.decode("utf-8", errors="ignore")

        self.requests.append(
            RecordedAlpacaRequest(
                method=request.method.upper(),
                url=url_str,
                headers=headers,
                params=params,
                json_body=body,
            )
        )

        # Alpaca News API: /v1beta1/news
        if "/v1beta1/news" in parsed.path:
            page_token = (params.get("page_token") or [None])[0]
            page = self.news_pages.get(page_token, {"news": [], "next_page_token": None})
            return httpx.Response(200, json=page, request=request)

        # Alpaca Trading API: /v2/account
        if parsed.path.endswith("/v2/account"):
            return httpx.Response(200, json=self.account, request=request)

        # /v2/orders
        if parsed.path.endswith("/v2/orders") and request.method.upper() == "POST":
            self._order_seq += 1
            oid = f"alp-ord-{self._order_seq}"
            order_resp = {
                "id": oid,
                "client_order_id": (body or {}).get("client_order_id") or f"cid-{oid}",
                "symbol": (body or {}).get("symbol", ""),
                "side": (body or {}).get("side", "buy"),
                "qty": (body or {}).get("qty"),
                "notional": (body or {}).get("notional"),
                "type": (body or {}).get("type", "market"),
                "order_class": (body or {}).get("order_class", "simple"),
                "stop_loss": (body or {}).get("stop_loss"),
                "take_profit": (body or {}).get("take_profit"),
                "status": "filled",
                "filled_qty": (body or {}).get("qty") or "1",
                "filled_avg_price": "100.00",
                "extended_hours": bool((body or {}).get("extended_hours", False)),
                "submitted_at": datetime.now(timezone.utc).isoformat(),
                "filled_at": datetime.now(timezone.utc).isoformat(),
            }
            self.orders.append(order_resp)
            return httpx.Response(200, json=order_resp, request=request)

        if parsed.path.endswith("/v2/orders") and request.method.upper() == "GET":
            return httpx.Response(200, json=list(self.orders), request=request)

        if parsed.path.endswith("/v2/orders") and request.method.upper() == "DELETE":
            return httpx.Response(200, json=[], request=request)

        if "/v2/orders/" in parsed.path and request.method.upper() == "DELETE":
            return httpx.Response(204, request=request)

        if "/v2/orders/" in parsed.path and request.method.upper() == "GET":
            oid = parsed.path.rsplit("/", 1)[-1]
            for o in self.orders:
                if o["id"] == oid:
                    return httpx.Response(200, json=o, request=request)
            return httpx.Response(404, json={"message": "order not found"}, request=request)

        # /v2/positions
        if parsed.path.endswith("/v2/positions") and request.method.upper() == "GET":
            return httpx.Response(200, json=list(self.positions.values()), request=request)

        if "/v2/positions/" in parsed.path:
            sym = parsed.path.rsplit("/", 1)[-1].upper()
            if request.method.upper() == "GET":
                if sym in self.positions:
                    return httpx.Response(200, json=self.positions[sym], request=request)
                return httpx.Response(404, json={"message": f"position not found for {sym}"}, request=request)
            if request.method.upper() == "DELETE":
                pos = self.positions.pop(sym, None)
                return httpx.Response(200, json={"symbol": sym, "status": "closed", "had_position": pos is not None}, request=request)

        return httpx.Response(404, json={"message": f"unhandled route {parsed.path}"}, request=request)


class FakeAlpacaBroker:
    """In-memory AlpacaBroker stub for direct unit/integration E2E checks."""

    def __init__(self, mode: str = "paper") -> None:
        self.mode = mode
        self.placed_orders: List[Dict[str, Any]] = []
        self.closed_positions: List[str] = []
        self.cancelled_orders: List[str] = []
        self.positions: Dict[str, Dict[str, Any]] = {}
        self.account: Dict[str, Any] = {
            "status": "ACTIVE",
            "buying_power": "100000.00",
            "equity": "100000.00",
            "cash": "100000.00",
            "shorting_enabled": False,
        }
        self._seq = 0

    def get_account(self) -> Dict[str, Any]:
        return dict(self.account)

    def get_positions(self) -> List[Dict[str, Any]]:
        return list(self.positions.values())

    def get_position(self, symbol: str) -> Dict[str, Any]:
        sym = symbol.upper()
        if sym not in self.positions:
            raise httpx.HTTPStatusError(
                f"404 for {sym}",
                request=httpx.Request("GET", f"https://paper-api.alpaca.markets/v2/positions/{sym}"),
                response=httpx.Response(404),
            )
        return dict(self.positions[sym])

    def get_pending_orders(self) -> List[Dict[str, Any]]:
        return []

    def cancel_order(self, order_id: str) -> None:
        self.cancelled_orders.append(order_id)

    def close_position(self, symbol: str) -> Dict[str, Any]:
        sym = symbol.upper()
        self.closed_positions.append(sym)
        self.positions.pop(sym, None)
        return {"symbol": sym, "status": "closed"}

    def place_order(self, **kwargs: Any) -> Dict[str, Any]:
        self._seq += 1
        oid = f"fake-alpaca-{self._seq}"
        record = {"id": oid, **kwargs}
        self.placed_orders.append(record)
        sym = str(kwargs.get("symbol", "")).upper()
        qty = float(kwargs.get("qty") or 1.0)
        self.positions[sym] = {"symbol": sym, "qty": str(qty), "side": "long"}
        return {
            "id": oid,
            "client_order_id": kwargs.get("client_order_id") or f"cid-{oid}",
            "symbol": sym,
            "side": kwargs.get("side", "buy"),
            "qty": str(qty),
            "notional": str(kwargs.get("notional")) if kwargs.get("notional") is not None else None,
            "status": "filled",
            "filled_qty": str(qty),
            "filled_avg_price": "100.00",
            "order_class": kwargs.get("order_class") or "simple",
            "stop_loss": kwargs.get("stop_loss"),
            "take_profit": kwargs.get("take_profit"),
        }


# ── Fake yfinance Ticker Registry ─────────────────────────────────────────────


class FakeYFinanceRegistry:
    """Deterministic yf.Ticker replacement backed by per-symbol OHLCV DataFrames."""

    def __init__(self) -> None:
        self.frames: Dict[Tuple[str, str], pd.DataFrame] = {}
        self.news_by_symbol: Dict[str, List[Dict[str, Any]]] = {}
        self.fast_info_by_symbol: Dict[str, Dict[str, Any]] = {}

    def register_df(self, symbol: str, interval: str, df: pd.DataFrame) -> None:
        self.frames[(str(symbol).upper(), str(interval))] = df

    def register_news(self, symbol: str, items: List[Dict[str, Any]]) -> None:
        self.news_by_symbol[str(symbol).upper()] = list(items)

    def make_ticker(self, symbol: str) -> Any:
        sym = str(symbol).upper()
        registry = self

        class _FastInfo(dict):
            def __getattr__(self, name: str) -> Any:
                if name in self:
                    return self[name]
                raise AttributeError(name)

        class _Ticker:
            def __init__(self) -> None:
                self.ticker = sym
                self.news = registry.news_by_symbol.get(sym, [])
                overrides = dict(registry.fast_info_by_symbol.get(sym, {}))
                df_any = (
                    registry.frames.get((sym, "5m"))
                    if (sym, "5m") in registry.frames
                    else registry.frames.get((sym, "1d"))
                )
                if df_any is not None and not df_any.empty:
                    last_close = float(df_any["Close"].iloc[-1])
                    prev_close = float(df_any["Close"].iloc[-2]) if len(df_any) >= 2 else last_close
                    defaults: Dict[str, Any] = {
                        "last_price": last_close,
                        "previous_close": prev_close,
                        "day_high": float(df_any["High"].max()),
                        "day_low": float(df_any["Low"].min()),
                    }
                else:
                    fallback_px = float(overrides.get("last_price") or overrides.get("previous_close") or 100.0)
                    defaults = {
                        "last_price": fallback_px,
                        "previous_close": float(overrides.get("previous_close") or fallback_px),
                        "day_high": round(fallback_px * 1.01, 4),
                        "day_low": round(fallback_px * 0.99, 4),
                    }
                defaults.update(overrides)
                self.fast_info = _FastInfo(defaults)

            def history(self, period: str = "1d", interval: str = "1d", start: Any = None, end: Any = None, **_kw: Any) -> pd.DataFrame:
                if (sym, interval) in registry.frames:
                    df = registry.frames[(sym, interval)].copy()
                elif (sym, "5m") in registry.frames and interval in {"1m", "5m", "15m"}:
                    df = registry.frames[(sym, "5m")].copy()
                elif (sym, "1d") in registry.frames:
                    df = registry.frames[(sym, "1d")].copy()
                else:
                    # Deterministic default daily series (>= 45 rows for technicals)
                    idx = pd.date_range(end=datetime.now(timezone.utc), periods=60, freq="1D")
                    closes = np.linspace(95.0, 105.0, 60)
                    df = pd.DataFrame(
                        {
                            "Open": closes - 0.3,
                            "High": closes + 0.6,
                            "Low": closes - 0.6,
                            "Close": closes,
                            "Volume": np.full(60, 1_000_000),
                        },
                        index=idx,
                    )
                return df

        return _Ticker()


# ── Autouse Isolation Fixture ─────────────────────────────────────────────────


def _clear_all_module_caches() -> None:
    """Safely clear all process-wide mutable caches before & after each test."""
    try:
        import services.paper_trading as pt

        for attr in (
            "_cron_overlap_keys",
            "_cron_overlap_underlying_keys",
            "_last_order_times",
            "_opening_range_cache",
            "_confirmation_streaks",
            "_churn_overrides",
        ):
            obj = getattr(pt, attr, None)
            if isinstance(obj, dict):
                obj.clear()
        if hasattr(pt, "_churn_blocked") and isinstance(pt._churn_blocked, dict):
            for k in list(pt._churn_blocked.keys()):
                pt._churn_blocked[k] = 0
    except ImportError:
        pass

    try:
        import services.sentiment.engine as se_mod
        from services.sentiment.engine import SentimentEngine

        SentimentEngine._cache.clear()
        SentimentEngine.INFERENCE_BACKEND = "ollama"
        for attr in ("_keyword_cache", "_keyword_trace_cache", "_large_model_re_cache"):
            obj = getattr(se_mod, attr, None)
            if isinstance(obj, dict):
                obj.clear()
    except ImportError:
        pass

    try:
        from services.data_ingestion.market_validation import MarketValidationClient

        MarketValidationClient._cache.clear()
    except ImportError:
        pass

    try:
        import services.web_research as wr

        if hasattr(wr, "_cache") and isinstance(wr._cache, dict):
            wr._cache.clear()
    except ImportError:
        pass

    try:
        import services.risk_policy_runtime as rpr

        if hasattr(rpr, "_INTRADAY_CACHE") and isinstance(rpr._INTRADAY_CACHE, dict):
            rpr._INTRADAY_CACHE.clear()
    except ImportError:
        pass

    try:
        import services.regime as regime_mod

        if hasattr(regime_mod, "_RULE_OVERRIDES") and isinstance(regime_mod._RULE_OVERRIDES, dict):
            regime_mod._RULE_OVERRIDES.clear()
    except ImportError:
        pass


@pytest.fixture(autouse=True)
def _e2e_isolation(monkeypatch: pytest.MonkeyPatch) -> Generator[Dict[str, str], None, None]:
    """
    Ensure every E2E test starts and ends with clean module caches, real PaperTrade
    class, in-memory keyring, offline URL validation, and disabled remote snapshots.
    """
    _clear_all_module_caches()

    # Restore real PaperTrade class on database.models and services.paper_trading
    import database.models as dm_mod
    from database.models import PaperTrade as RealPaperTrade

    dm_mod.PaperTrade = RealPaperTrade
    try:
        import services.paper_trading as pt_mod

        pt_mod.PaperTrade = RealPaperTrade
    except ImportError:
        pass

    # In-memory keyring store so macOS Keychain is never touched
    fake_keyring_store: Dict[Tuple[str, str], str] = {}

    class _FakeKeyringModule:
        @staticmethod
        def get_password(service: str, key: str) -> Optional[str]:
            return fake_keyring_store.get((service, key))

        @staticmethod
        def set_password(service: str, key: str, value: str) -> None:
            fake_keyring_store[(service, key)] = str(value)

        @staticmethod
        def delete_password(service: str, key: str) -> None:
            fake_keyring_store.pop((service, key), None)

    try:
        import keyring as real_keyring

        monkeypatch.setattr(real_keyring, "get_password", _FakeKeyringModule.get_password)
        monkeypatch.setattr(real_keyring, "set_password", _FakeKeyringModule.set_password)
        monkeypatch.setattr(real_keyring, "delete_password", _FakeKeyringModule.delete_password)
    except ImportError:
        pass

    try:
        import services.secret_store as secret_store_mod

        monkeypatch.setattr(secret_store_mod, "_get_keyring_module", lambda: _FakeKeyringModule)
    except ImportError:
        pass

    # Clear Alpaca/OpenAI env vars so tests control credentials deterministically
    for env_key in (
        "ALPACA_PAPER_API_KEY",
        "ALPACA_PAPER_SECRET_KEY",
        "ALPACA_LIVE_API_KEY",
        "ALPACA_LIVE_SECRET_KEY",
        "ALPACA_API_KEY",
        "ALPACA_SECRET_KEY",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
        "INFERENCE_BACKEND",
        "ADMIN_API_TOKEN",
    ):
        monkeypatch.delenv(env_key, raising=False)

    # Patch _is_private_url so offline tests never hit DNS on test domains
    def _offline_is_private_url(url: str) -> bool:
        host = (urlparse(str(url)).hostname or "").lower()
        if not host:
            return False
        if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
            return True
        try:
            ip = ipaddress.ip_address(host)
            return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved
        except ValueError:
            return False

    try:
        import services.app_config as app_cfg_mod

        monkeypatch.setattr(app_cfg_mod, "_is_private_url", _offline_is_private_url)
    except ImportError:
        pass

    try:
        import services.openai_client as openai_client_mod

        monkeypatch.setattr(openai_client_mod, "_is_private_url", _offline_is_private_url)
    except ImportError:
        pass

    # Disable background Telegram remote snapshot delivery
    recorded_snapshots: List[str] = []

    def _noop_snapshot(request_id: str = "") -> None:
        recorded_snapshots.append(str(request_id))

    try:
        import services.remote_snapshot as rs_mod

        monkeypatch.setattr(rs_mod, "trigger_remote_snapshot_delivery", _noop_snapshot)
    except ImportError:
        pass
    try:
        import services.analysis.persistence_service as ps_mod

        if hasattr(ps_mod, "trigger_remote_snapshot_delivery"):
            monkeypatch.setattr(ps_mod, "trigger_remote_snapshot_delivery", _noop_snapshot)
    except ImportError:
        pass

    yield fake_keyring_store
    _clear_all_module_caches()


@pytest.fixture()
def fake_keyring(_e2e_isolation: Dict[Tuple[str, str], str]) -> Dict[Tuple[str, str], str]:
    """Expose the per-test in-memory keyring dict."""
    return _e2e_isolation


# ── Dual SQLite Database Fixtures ─────────────────────────────────────────────


@pytest.fixture()
def e2e_dbs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Tuple[Session, Session], None, None]:
    """
    Create isolated per-test Main DB and DecisionLog DB SQLite files and patch all
    engine/session bindings across database.engine, routers, and services.
    """
    main_db_path = tmp_path / "e2e_main.db"
    dl_db_path = tmp_path / "e2e_dl.db"

    main_engine = create_engine(
        f"sqlite:///{main_db_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    dl_engine = create_engine(
        f"sqlite:///{dl_db_path.as_posix()}",
        connect_args={"check_same_thread": False},
    )

    Base.metadata.create_all(bind=main_engine)
    DecisionLogBase.metadata.create_all(bind=dl_engine)

    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=main_engine, expire_on_commit=False)
    TestDLSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=dl_engine, expire_on_commit=False)

    import importlib

    importlib.import_module("database.engine")
    db_eng = sys.modules["database.engine"]
    db_pkg = sys.modules.get("database")

    monkeypatch.setattr(db_eng, "ROOT_DB_PATH", main_db_path, raising=False)
    monkeypatch.setattr(db_eng, "DECISION_LOG_PATH", dl_db_path, raising=False)
    monkeypatch.setattr(db_eng, "engine", main_engine, raising=False)
    monkeypatch.setattr(db_eng, "SessionLocal", TestSessionLocal, raising=False)
    monkeypatch.setattr(db_eng, "_decision_log_engine", dl_engine, raising=False)
    monkeypatch.setattr(db_eng, "DecisionLogSessionLocal", TestDLSessionLocal, raising=False)
    if db_pkg is not None:
        monkeypatch.setattr(db_pkg, "engine", main_engine, raising=False)
        monkeypatch.setattr(db_pkg, "SessionLocal", TestSessionLocal, raising=False)

    # Patch already-imported SessionLocal / DecisionLogSessionLocal module references
    session_local_targets = [
        "main",
        "routers.trade_list",
        "routers.config",
        "routers.discovery",
        "routers.analysis",
        "services.analysis.persistence_service",
        "services.data_ingestion.worker",
        "services.data_ingestion.edgar_worker",
        "services.audit_log",
        "services.remote_snapshot",
    ]
    dl_session_targets = [
        "services.decision_logger",
        "services.analysis.persistence_service",
        "services.analysis.pipeline_service",
        "routers.analysis",
    ]

    import importlib

    for mod_name in session_local_targets:
        try:
            mod = importlib.import_module(mod_name)
            if hasattr(mod, "SessionLocal"):
                monkeypatch.setattr(mod, "SessionLocal", TestSessionLocal, raising=False)
        except Exception:
            pass

    for mod_name in dl_session_targets:
        try:
            mod = importlib.import_module(mod_name)
            if hasattr(mod, "DecisionLogSessionLocal"):
                monkeypatch.setattr(mod, "DecisionLogSessionLocal", TestDLSessionLocal, raising=False)
            if hasattr(mod, "_decision_log_engine"):
                monkeypatch.setattr(mod, "_decision_log_engine", dl_engine, raising=False)
            if hasattr(mod, "DECISION_LOG_PATH"):
                monkeypatch.setattr(mod, "DECISION_LOG_PATH", dl_db_path, raising=False)
        except Exception:
            pass

    main_session = TestSessionLocal()
    dl_session = TestDLSessionLocal()
    # Expose sessionmakers for e2e_app_client
    main_session._test_sessionmaker = TestSessionLocal  # type: ignore[attr-defined]
    dl_session._test_sessionmaker = TestDLSessionLocal  # type: ignore[attr-defined]
    try:
        yield main_session, dl_session
    finally:
        dl_session.close()
        main_session.close()
        dl_engine.dispose()
        main_engine.dispose()


@pytest.fixture()
def main_db(e2e_dbs: Tuple[Session, Session]) -> Session:
    return e2e_dbs[0]


@pytest.fixture()
def dl_db(e2e_dbs: Tuple[Session, Session]) -> Session:
    return e2e_dbs[1]


# ── FastAPI TestClient Fixture ────────────────────────────────────────────────


@pytest.fixture()
def e2e_app_client(
    e2e_dbs: Tuple[Session, Session],
) -> Generator[TestClient, None, None]:
    """FastAPI TestClient with isolated Main/DecisionLog DB overrides & rate limiter off."""
    from database.engine import get_db, get_decision_log_db
    from main import app

    main_session, dl_session = e2e_dbs
    TestSessionLocal = main_session._test_sessionmaker  # type: ignore[attr-defined]
    TestDLSessionLocal = dl_session._test_sessionmaker  # type: ignore[attr-defined]

    def _override_get_db() -> Generator[Session, None, None]:
        s = TestSessionLocal()
        try:
            yield s
        finally:
            s.close()

    def _override_get_dl_db() -> Generator[Session, None, None]:
        s = TestDLSessionLocal()
        try:
            yield s
        finally:
            s.close()

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_decision_log_db] = _override_get_dl_db

    limiter = getattr(app.state, "limiter", None)
    prev_limiter_enabled = getattr(limiter, "enabled", True) if limiter is not None else None
    if limiter is not None:
        limiter.enabled = False

    client = TestClient(app, raise_server_exceptions=False)
    try:
        yield client
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_decision_log_db, None)
        if limiter is not None and prev_limiter_enabled is not None:
            limiter.enabled = prev_limiter_enabled


# ── Fake External I/O Fixtures ────────────────────────────────────────────────


@pytest.fixture()
def fake_http(monkeypatch: pytest.MonkeyPatch) -> FakeHTTPRouter:
    """Intercept requests.Session.get/post and requests.get/post deterministically."""
    router = FakeHTTPRouter()

    def _append_params(url: str, params: Any) -> str:
        if not params:
            return url
        qs = urlencode(params, doseq=True) if isinstance(params, dict) else str(params)
        if not qs:
            return url
        sep = "&" if "?" in url else "?"
        return f"{url}{sep}{qs}"

    def _session_get(self_session: requests.Session, url: str, **kwargs: Any) -> requests.Response:
        merged_headers = dict(getattr(self_session, "headers", {}) or {})
        merged_headers.update(kwargs.get("headers") or {})
        return router.handle("GET", _append_params(url, kwargs.get("params")), headers=merged_headers)

    def _session_post(self_session: requests.Session, url: str, **kwargs: Any) -> requests.Response:
        merged_headers = dict(getattr(self_session, "headers", {}) or {})
        merged_headers.update(kwargs.get("headers") or {})
        return router.handle(
            "POST",
            _append_params(url, kwargs.get("params")),
            headers=merged_headers,
            json_body=kwargs.get("json"),
            data=kwargs.get("data"),
        )

    def _top_get(url: str, **kwargs: Any) -> requests.Response:
        return router.handle("GET", _append_params(url, kwargs.get("params")), headers=kwargs.get("headers") or {})

    def _top_post(url: str, **kwargs: Any) -> requests.Response:
        return router.handle(
            "POST",
            _append_params(url, kwargs.get("params")),
            headers=kwargs.get("headers") or {},
            json_body=kwargs.get("json"),
            data=kwargs.get("data"),
        )

    monkeypatch.setattr(requests.Session, "get", _session_get)
    monkeypatch.setattr(requests.Session, "post", _session_post)
    monkeypatch.setattr(requests, "get", _top_get)
    monkeypatch.setattr(requests, "post", _top_post)
    return router


@pytest.fixture()
def fake_alpaca(monkeypatch: pytest.MonkeyPatch) -> FakeAlpacaTransport:
    """Intercept httpx calls to Alpaca Trading & News APIs using httpx.MockTransport."""
    transport_state = FakeAlpacaTransport()
    mock_transport = httpx.MockTransport(transport_state.handle_httpx_request)

    _OrigClient = httpx.Client
    _OrigAsyncClient = httpx.AsyncClient

    class _PatchedClient(_OrigClient):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs.setdefault("transport", mock_transport)
            super().__init__(*args, **kwargs)

    class _PatchedAsyncClient(_OrigAsyncClient):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs.setdefault("transport", mock_transport)
            super().__init__(*args, **kwargs)

    def _httpx_req(method: str, url: str, **kwargs: Any) -> httpx.Response:
        with _OrigClient(transport=mock_transport) as c:
            return c.request(
                method,
                url,
                headers=kwargs.get("headers"),
                params=kwargs.get("params"),
                json=kwargs.get("json"),
                data=kwargs.get("data"),
            )

    monkeypatch.setattr(httpx, "Client", _PatchedClient)
    monkeypatch.setattr(httpx, "AsyncClient", _PatchedAsyncClient)
    monkeypatch.setattr(httpx, "get", lambda url, **kw: _httpx_req("GET", url, **kw))
    monkeypatch.setattr(httpx, "post", lambda url, **kw: _httpx_req("POST", url, **kw))
    monkeypatch.setattr(httpx, "delete", lambda url, **kw: _httpx_req("DELETE", url, **kw))
    monkeypatch.setattr(httpx, "patch", lambda url, **kw: _httpx_req("PATCH", url, **kw))
    return transport_state


@pytest.fixture()
def fake_alpaca_broker() -> FakeAlpacaBroker:
    """Return an in-memory FakeAlpacaBroker for direct broker tests."""
    return FakeAlpacaBroker(mode="paper")


@pytest.fixture()
def fake_yfinance(monkeypatch: pytest.MonkeyPatch) -> FakeYFinanceRegistry:
    """Patch yfinance.Ticker across yfinance, yfinance_client, and parser."""
    registry = FakeYFinanceRegistry()
    import yfinance as yf

    monkeypatch.setattr(yf, "Ticker", registry.make_ticker)
    try:
        import services.data_ingestion.yfinance_client as yfc_mod

        monkeypatch.setattr(yfc_mod.yf, "Ticker", registry.make_ticker, raising=False)
    except ImportError:
        pass
    try:
        import services.data_ingestion.parser as parser_mod

        if getattr(parser_mod, "yf", None) is not None:
            monkeypatch.setattr(parser_mod.yf, "Ticker", registry.make_ticker, raising=False)
    except ImportError:
        pass
    return registry


@pytest.fixture()
def paper_trading_open_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub open regular market hours & isolate churn/ORB/expired-close side effects."""
    import services.alpaca_broker as ab
    import services.paper_trading as pt

    monkeypatch.setattr(
        pt,
        "market_status",
        lambda allow_extended_hours=True: {
            "status": "open",
            "label": "Market Open",
            "tradeable": True,
        },
    )
    monkeypatch.setattr(ab, "_is_regular_market_hours_now", lambda: True)
    monkeypatch.setattr(ab, "_is_extended_hours_now", lambda config=None: False)
    monkeypatch.setattr(pt, "close_expired_positions", lambda db, alpaca_pending=None: [])
    monkeypatch.setattr(pt, "_opening_range_block", lambda *args, **kwargs: None)
    monkeypatch.setattr(pt, "_overnight_derisk_blocks", lambda *args, **kwargs: False)
    monkeypatch.setattr(pt, "_new_entry_derisk_gate", lambda *args, **kwargs: False)
