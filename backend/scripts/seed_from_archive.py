"""
Archive-seeded calibration (issue #116).

Replays the stored `scraped_articles` archive through the SAME sentiment
(Stage 1 + Stage 2) and signal code used live, on a LOCAL Ollama model only,
and simulates the resulting trades against historical 1h price bars so we can
calibrate per-symbol entry thresholds without waiting ~90 days.

Decisions-only: one decision per symbol per trading day at --decision-time ET,
using only articles published before that moment. No position-management
replay, no Alpaca dispatch, and the LIVE database is opened read-only.
Results go to a separate sqlite file (archive_seed.db at the repo root).

Usage (from repo root):
  python backend/scripts/seed_from_archive.py run     --start 2026-06-01 --end 2026-09-09
  python backend/scripts/seed_from_archive.py report  [--apply]
  python backend/scripts/seed_from_archive.py run --dry-run --limit-days 1   # estimate only

Set VERBOSE=1 for per-step detail.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import os
import sqlite3
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

sys.path.append(str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[2]
LIVE_DB = ROOT / "trading_system.db"
SEED_DB = Path(os.environ.get("ARCHIVE_SEED_DB") or (ROOT / "archive_seed.db"))
NY = ZoneInfo("America/New_York")
VERBOSE = os.environ.get("VERBOSE", "") not in ("", "0")
REQUIRED_MODEL = "0xroyce/plutus"
FORWARD_HORIZONS = {"1h": 1, "4h": 4, "1d": 24, "3d": 72, "1w": 168}


def lean_of(text: Any) -> int:
    """+1 bullish / -1 bearish / 0 neutral, from the specialist's own words."""
    t = str(text or "").lower()
    bull = any(k in t for k in ("bullish", "beneficiary", "positive for", "rally"))
    bear = any(k in t for k in ("bearish", "headwind", "negative for", "sell-off", "pressure on"))
    return 1 if bull and not bear else -1 if bear and not bull else 0


def vlog(msg: str) -> None:
    if VERBOSE:
        print(f"[seed] {msg}", flush=True)


# ──────────────────────────── storage ────────────────────────────

def seed_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(SEED_DB))
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS decisions (
            step_ts TEXT NOT NULL, symbol TEXT NOT NULL,
            n_posts INTEGER, directional REAL, confidence REAL,
            specialist_signal TEXT, action TEXT, leverage TEXT, size_pct REAL,
            holding_hours REAL, stop_pct REAL, tp_pct REAL,
            entry_price REAL, atr_pct REAL,
            fwd_1h REAL, fwd_4h REAL, fwd_1d REAL, fwd_3d REAL, fwd_1w REAL,
            reasoning TEXT, fresh INTEGER, source_count INTEGER,
            lean INTEGER, policy REAL, bluster REAL,
            PRIMARY KEY (step_ts, symbol)
        );
        CREATE TABLE IF NOT EXISTS sim_trades (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            step_ts TEXT, symbol TEXT, direction TEXT, leverage TEXT,
            entered_at TEXT, exited_at TEXT, entry_price REAL, exit_price REAL,
            pnl_pct REAL, pnl_usd REAL, exit_reason TEXT, directional REAL,
            confidence REAL
        );
        CREATE TABLE IF NOT EXISTS steps (step_ts TEXT PRIMARY KEY, done_at TEXT, n_articles INTEGER, seconds REAL);
        """
    )
    return conn


# ─────────────────────────── LLM response cache ───────────────────────────
# Model output is the slow part. Caching it means a scoring/config change replays in
# seconds instead of hours: same model + same prompt -> same stored response.

def llm_cache_path() -> Path:
    env = os.environ.get("ARCHIVE_SEED_LLM_CACHE")
    return Path(env) if env else SEED_DB.with_name("archive_seed_llmcache.db")


def install_llm_cache(engine_cls: Any, model: str) -> None:
    if os.environ.get("ARCHIVE_SEED_NO_CACHE"):
        return
    conn = sqlite3.connect(str(llm_cache_path()), check_same_thread=False)
    conn.execute("CREATE TABLE IF NOT EXISTS llm_cache (k TEXT PRIMARY KEY, model TEXT, response TEXT)")
    conn.commit()
    orig = engine_cls._call_ollama_sync
    stats = {"hit": 0, "miss": 0}

    def cached(self, prompt, model_override=None, force_json=False, max_tokens=None, response_schema=None):
        key = hashlib.sha256(json.dumps(
            [model, model_override, prompt, bool(force_json), max_tokens, response_schema],
            sort_keys=True, default=str).encode("utf-8")).hexdigest()
        row = conn.execute("SELECT response FROM llm_cache WHERE k=?", (key,)).fetchone()
        if row:
            stats["hit"] += 1
            return json.loads(row[0])
        result = orig(self, prompt, model_override, force_json, max_tokens, response_schema)
        try:
            if isinstance(result, dict) and result.get("response"):
                conn.execute("INSERT OR REPLACE INTO llm_cache VALUES (?,?,?)", (key, model, json.dumps(result)))
                conn.commit()
        except Exception:
            pass
        stats["miss"] += 1
        return result

    engine_cls._call_ollama_sync = cached
    engine_cls._seed_cache_stats = stats
    print(f"[seed] LLM cache: {llm_cache_path()}", flush=True)


# ──────────────────────────── prices ─────────────────────────────

def load_bars(symbols: List[str], start: date, end: date) -> Dict[str, Any]:
    """1h bars (yfinance reaches ~730d) plus daily bars for ATR%."""
    import yfinance as yf

    bars: Dict[str, Any] = {}
    for sym in symbols:
        try:
            h = yf.Ticker(sym).history(
                start=(start - timedelta(days=1)).isoformat(),
                end=(end + timedelta(days=12)).isoformat(),
                interval="1h", auto_adjust=True,
            )
            d = yf.Ticker(sym).history(
                start=(start - timedelta(days=40)).isoformat(),
                end=(end + timedelta(days=12)).isoformat(),
                interval="1d", auto_adjust=True,
            )
            if h is None or h.empty:
                print(f"[seed] WARNING: no 1h bars for {sym}")
                continue
            h.index = h.index.tz_convert(NY)
            d.index = d.index.tz_localize(None) if d.index.tz is None else d.index.tz_convert(NY).tz_localize(None)
            bars[sym] = {"h": h, "d": d}
            vlog(f"bars {sym}: {len(h)} hourly, {len(d)} daily")
        except Exception as exc:
            print(f"[seed] WARNING: price load failed for {sym}: {exc}")
    return bars


def atr_pct_asof(daily, asof: datetime) -> float:
    d = daily[daily.index < asof.astimezone(NY).replace(tzinfo=None)].tail(15)
    if len(d) < 6:
        return 0.0
    prev_close = d["Close"].shift(1)
    tr = (d["High"] - d["Low"]).combine((d["High"] - prev_close).abs(), max).combine((d["Low"] - prev_close).abs(), max)
    atr = tr.dropna().tail(14).mean()
    last = float(d["Close"].iloc[-1])
    return float(atr / last * 100.0) if last > 0 else 0.0


def first_bar_at_or_after(hourly, ts: datetime):
    after = hourly[hourly.index >= ts.astimezone(NY)]
    return (after.index[0], after.iloc[0]) if len(after) else (None, None)


def forward_returns(hourly, entry_ts, entry_px: float) -> Dict[str, Optional[float]]:
    out: Dict[str, Optional[float]] = {}
    for label, hrs in FORWARD_HORIZONS.items():
        ts, row = first_bar_at_or_after(hourly, entry_ts + timedelta(hours=hrs))
        out[label] = ((float(row["Open"]) - entry_px) / entry_px * 100.0) if row is not None and entry_px > 0 else None
    return out


def simulate_exit(hourly, entry_ts, entry_px: float, direction: int, lev: float,
                  hold_hours: float, stop_pct: float, tp_pct: float):
    """Walk 1h bars from entry. Leveraged P&L; stop checked before TP within a bar."""
    deadline = entry_ts + timedelta(hours=hold_hours)
    bars = hourly[hourly.index > entry_ts]
    last_px, last_ts = entry_px, entry_ts
    for ts, row in bars.iterrows():
        hi, lo = float(row["High"]), float(row["Low"])
        worst = ((lo - entry_px) / entry_px * 100.0 * direction * lev) if direction > 0 else ((hi - entry_px) / entry_px * 100.0 * direction * lev)
        best = ((hi - entry_px) / entry_px * 100.0 * direction * lev) if direction > 0 else ((lo - entry_px) / entry_px * 100.0 * direction * lev)
        if stop_pct > 0 and worst <= -stop_pct:
            return ts, -stop_pct, "stop"
        if tp_pct > 0 and best >= tp_pct:
            return ts, tp_pct, "take_profit"
        last_px, last_ts = float(row["Close"]), ts
        if ts >= deadline:
            return ts, (last_px - entry_px) / entry_px * 100.0 * direction * lev, "time"
    return last_ts, (last_px - entry_px) / entry_px * 100.0 * direction * lev, "data_end"


# ──────────────────────────── articles ───────────────────────────

def load_articles(start: datetime, end: datetime) -> List[Any]:
    conn = sqlite3.connect(f"file:{LIVE_DB.as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, source, url, title, summary, full_content, published_at FROM scraped_articles "
        "WHERE published_at > ? AND published_at <= ? ORDER BY published_at DESC",
        (start.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
         end.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
    ).fetchall()
    conn.close()
    posts = []
    for r in rows:
        pub = datetime.fromisoformat(str(r["published_at"]).replace(" ", "T")).replace(tzinfo=timezone.utc)
        posts.append(SimpleNamespace(
            id=r["id"], source=r["source"], feed_name=r["source"], author=None,
            title=r["title"] or "", summary=r["summary"] or "",
            content=r["full_content"] or r["summary"] or r["title"] or "",
            keywords=[], published_date=pub, discovered_at=pub, url=r["url"],
            fast_lane_triggered=False,
        ))
    return posts


def live_app_config() -> Dict[str, Any]:
    conn = sqlite3.connect(f"file:{LIVE_DB.as_posix()}?mode=ro", uri=True)
    cur = conn.execute("SELECT * FROM app_config LIMIT 1")
    cols = [d[0] for d in cur.description]
    row = dict(zip(cols, cur.fetchone()))
    conn.close()
    for k, v in list(row.items()):
        if isinstance(v, str) and v[:1] in "[{":
            try:
                row[k] = json.loads(v)
            except ValueError:
                pass
    return row


# ──────────────────────────── preflight ──────────────────────────

def preflight(cfg: Dict[str, Any], model_override: str = "") -> str:
    import urllib.request

    backend = str(cfg.get("inference_backend") or "ollama")
    if backend != "ollama":
        raise SystemExit(f"Refusing to run: inference_backend={backend!r}. Replay is local Ollama only (zero cost).")
    models = {model_override} if model_override else ({str(cfg.get("extraction_model") or ""), str(cfg.get("reasoning_model") or "")} - {""})
    if not models or (not model_override and any(REQUIRED_MODEL not in m for m in models)):
        raise SystemExit(f"Refusing to run: configured models {models} are not {REQUIRED_MODEL}.")
    try:
        with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=5) as resp:
            have = [m["name"] for m in json.load(resp)["models"]]
    except Exception as exc:
        raise SystemExit(f"Ollama is not reachable on :11434 ({exc}). Start it with `ollama serve`.")
    model = sorted(models)[0]
    if model not in have:
        raise SystemExit(f"Model {model} is not pulled in Ollama (have: {have}).")
    return model


# ──────────────────────────── run ────────────────────────────────

def trading_days(start: date, end: date) -> List[date]:
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


async def run(args: argparse.Namespace) -> None:
    from config.logic_loader import LOGIC
    from services.analysis.sentiment_service import SentimentService
    from services.analysis.signal_service import SignalService
    from services.sentiment.engine import SentimentEngine

    cfg = live_app_config()
    symbols = [s.strip().upper() for s in (args.symbols.split(",") if args.symbols else cfg["tracked_symbols"]) if s.strip()]
    model = preflight(cfg, args.model)
    SentimentEngine.configure_parallelism(1)
    SentimentEngine.set_backend("ollama")
    if args.soft_directional:
        # In-memory override only; logic_config.json on disk is never touched.
        _sd = LOGIC.setdefault("sentiment_scoring", {}).setdefault("soft_directional", {})
        _sd["enabled"] = True
        print(f"[seed] soft_directional ON (min_magnitude={_sd.get('min_magnitude', 0.05)})", flush=True)
    install_llm_cache(SentimentEngine, model)

    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    days = trading_days(start, end)
    if args.stride > 1:
        days = days[args.offset::args.stride]
    if args.limit_days:
        days = days[: args.limit_days]
    hh, mm = (int(x) for x in args.decision_time.split(":"))
    print(f"[seed] model={model} symbols={symbols} days={len(days)} ({days[0]}..{days[-1]})", flush=True)

    conn = seed_conn()
    done = {r[0] for r in conn.execute("SELECT step_ts FROM steps")} if args.resume else set()
    bars = load_bars(symbols, days[0], days[-1])
    symbols = [s for s in symbols if s in bars]
    proxy_terms = {str(k).upper(): list(v or []) for k, v in (cfg.get("symbol_proxy_terms") or {}).items()}
    sentiment = SentimentService(price_cache=None, logic_config=LOGIC)
    signal = SignalService(logic_config=LOGIC)
    risk_profile = str(cfg.get("risk_profile") or "standard")
    open_pos: Dict[str, Dict[str, Any]] = {}
    prev_ts: Optional[datetime] = None
    t0 = time.time()

    for i, day in enumerate(days):
        now_ny = datetime(day.year, day.month, day.day, hh, mm, tzinfo=NY)
        now_utc = now_ny.astimezone(timezone.utc)
        step_key = now_utc.isoformat()
        window_start = now_utc - timedelta(hours=72 if day.weekday() == 0 else 24)
        if step_key in done:
            continue
        # Skip holidays: no bars on this day for any symbol.
        if not any(len(b["h"][b["h"].index.date == day]) for b in bars.values()):
            vlog(f"{day}: no market data (holiday?) — skipped")
            continue
        posts = load_articles(window_start, now_utc)
        step_t = time.time()
        print(f"[seed] {i + 1}/{len(days)} {day} articles={len(posts)}", flush=True)
        if args.dry_run:
            continue
        if len(posts) < args.min_articles:
            print(f"[seed]   only {len(posts)} articles (< {args.min_articles}) — coverage gap, step recorded empty", flush=True)
            conn.execute("INSERT OR REPLACE INTO steps VALUES (?,?,?,?)", (step_key, datetime.now(timezone.utc).isoformat(), len(posts), 0.0))
            conn.commit()
            continue

        price_context: Dict[str, Any] = {}
        quotes: Dict[str, Dict[str, Any]] = {}
        entries: Dict[str, tuple] = {}
        for sym in symbols:
            ts, row = first_bar_at_or_after(bars[sym]["h"], now_ny)
            if row is None:
                continue
            px = float(row["Open"])
            atr = atr_pct_asof(bars[sym]["d"], now_ny)
            price_context[f"{sym.lower()}_price"] = px
            price_context[f"technical_indicators_{sym.lower()}"] = {"atr_14_pct": atr}
            quotes[sym] = {"symbol": sym, "current_price": px, "previous_close": px, "session": "open",
                           "timestamp": ts, "is_stale": False}
            entries[sym] = (ts, px, atr)
        active = [s for s in symbols if s in entries]

        results: Dict[str, Dict[str, Any]] = {}
        counts: Dict[str, int] = {}
        if posts and active:
            try:
                results, trace = await sentiment.analyze_sentiment(
                    posts=posts, symbols=active, price_context=price_context,
                    prompt_overrides=cfg.get("symbol_prompt_overrides") or {},
                    model_name=model, extraction_model=model, reasoning_model=model,
                    symbol_proxy_terms_by_symbol=proxy_terms, now_ts=now_utc,
                )
                counts = {s: int((trace.get("per_symbol_article_counts") or {}).get(s, 0) or 0) for s in active}
            except Exception as exc:
                print(f"[seed] {day}: sentiment failed ({exc}) — step skipped", flush=True)
                continue
        if not results:
            conn.execute("INSERT OR REPLACE INTO steps VALUES (?,?,?,?)",
                         (step_key, datetime.now(timezone.utc).isoformat(), len(posts), time.time() - step_t))
            conn.commit()
            continue

        sig = signal.generate_trading_signal(
            sentiment_results=results, quotes_by_symbol=quotes, risk_profile=risk_profile,
            price_context=price_context,
        )
        recs = {str(r.get("underlying_symbol") or "").upper(): r for r in (getattr(sig, "recommendations", None) or [])}
        hold_hours = float(getattr(sig, "holding_period_hours", 0) or 12)
        stop_pct_fixed = float(getattr(sig, "stop_loss_pct", 0) or LOGIC.get("stop_loss_pct", 2.0))
        _ad = LOGIC.get("adaptive_stops") or {}
        stop_pct = stop_pct_fixed
        tp_pct = float(getattr(sig, "take_profit_pct", 0) or LOGIC.get("take_profit_pct", 3.0))

        for sym in active:
            r = results.get(sym) or {}
            ts, px, atr = entries[sym]
            fwd = forward_returns(bars[sym]["h"], ts, px)
            rec = recs.get(sym)
            action = str((rec or {}).get("action") or "")
            lev = str((rec or {}).get("leverage") or "1x")
            if _ad.get("enabled") and atr > 0:  # live uses ATR-based stops, not the flat %
                stop_pct = min(float(_ad.get("max_stop_pct", 5.0)), max(float(_ad.get("min_stop_pct", 1.0)), float(_ad.get("atr_multiplier", 1.5)) * atr))
            else:
                stop_pct = stop_pct_fixed
            size = float((rec or {}).get("size_pct") or 0)
            conn.execute(
                "INSERT OR REPLACE INTO decisions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (step_key, sym, counts.get(sym, 0), float(r.get("directional_score") or 0.0),
                 float(r.get("confidence") or 0.0), str(r.get("signal_type") or "HOLD"), action, lev, size,
                 hold_hours, stop_pct, tp_pct, px, atr,
                 fwd["1h"], fwd["4h"], fwd["1d"], fwd["3d"], fwd["1w"],
                 str(r.get("reasoning") or "")[:600], int(bool(r.get("has_fresh_news"))), int(r.get("source_count") or 0),
                 lean_of(r.get("reasoning")), float(r.get("policy_score") or 0.0), float(r.get("bluster_score") or 0.0)),
            )
            # Position bookkeeping: one position per underlying.
            cur = open_pos.get(sym)
            if cur and cur["exit_ts"] <= ts:
                cur = open_pos.pop(sym)
            if action in ("BUY", "SELL"):
                direction = 1 if action == "BUY" else -1
                if cur and cur["dir"] == direction:
                    continue  # already in that direction
                if cur:  # flip: close at current price
                    pnl = (px - cur["px"]) / cur["px"] * 100.0 * cur["dir"] * cur["lev"]
                    conn.execute(
                        "INSERT INTO sim_trades (step_ts,symbol,direction,leverage,entered_at,exited_at,entry_price,exit_price,pnl_pct,pnl_usd,exit_reason,directional,confidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (cur["step"], sym, "LONG" if cur["dir"] > 0 else "SHORT", f'{cur["lev"]:g}x', cur["entered"],
                         ts.isoformat(), cur["px"], px, pnl, 100.0 * pnl / 100.0, "flip", cur["score"], cur["conf"]))
                    open_pos.pop(sym, None)
                levf = float(lev.lower().replace("x", "")) if lev.lower().replace("x", "").replace(".", "").isdigit() else 1.0
                ex_ts, pnl, reason = simulate_exit(bars[sym]["h"], ts, px, direction, levf, hold_hours, stop_pct, tp_pct)
                exit_px = px * (1 + direction * pnl / 100.0 / levf)
                conn.execute(
                    "INSERT INTO sim_trades (step_ts,symbol,direction,leverage,entered_at,exited_at,entry_price,exit_price,pnl_pct,pnl_usd,exit_reason,directional,confidence) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (step_key, sym, "LONG" if direction > 0 else "SHORT", f"{levf:g}x", ts.isoformat(), ex_ts.isoformat(),
                     px, exit_px, pnl, 100.0 * pnl / 100.0, reason, float(r.get("directional_score") or 0.0),
                     float(r.get("confidence") or 0.0)))
                open_pos[sym] = {"dir": direction, "lev": levf, "px": px, "exit_ts": ex_ts, "step": step_key,
                                 "entered": ts.isoformat(), "score": float(r.get("directional_score") or 0.0),
                                 "conf": float(r.get("confidence") or 0.0)}
        conn.execute("INSERT OR REPLACE INTO steps VALUES (?,?,?,?)",
                     (step_key, datetime.now(timezone.utc).isoformat(), len(posts), time.time() - step_t))
        conn.commit()
        elapsed = time.time() - t0
        remaining = len(days) - (i + 1)
        print(f"[seed]   step took {time.time() - step_t:.0f}s; ~{elapsed / (i + 1) * remaining / 3600:.1f}h remaining; cache {getattr(SentimentEngine, '_seed_cache_stats', {})}", flush=True)
    conn.close()
    print("[seed] run complete", flush=True)


# ──────────────────────────── report ─────────────────────────────

def corr(xs: List[float], ys: List[float]) -> Optional[float]:
    n = len(xs)
    if n < 8:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    return None if sx == 0 or sy == 0 else sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def sweep(rows, thr: float, short_mult: float, horizon: str):
    """Counterfactual: enter when score clears the gate; return list of directional % returns."""
    out = []
    for score, ret in rows:
        if ret is None:
            continue
        if score >= thr:
            out.append(ret)
        elif score <= -thr * short_mult:
            out.append(-ret)
    return out


def stats(rets: List[float]) -> Dict[str, Any]:
    if not rets:
        return {"n": 0, "avg": 0.0, "win": 0.0, "pf": None, "total": 0.0}
    wins = sum(r for r in rets if r > 0)
    losses = sum(-r for r in rets if r < 0)
    return {"n": len(rets), "avg": sum(rets) / len(rets), "win": sum(1 for r in rets if r > 0) / len(rets),
            "pf": (wins / losses) if losses > 0 else None, "total": sum(rets)}


def report(args: argparse.Namespace) -> None:
    from config.logic_loader import LOGIC
    from services.feedback_analysis import compute_auto_by_symbol

    conn = seed_conn()
    n_steps = conn.execute("SELECT COUNT(*) FROM steps").fetchone()[0]
    decs = conn.execute("SELECT step_ts,symbol,directional,confidence,action,fwd_4h,fwd_1d,fwd_3d,fwd_1w,n_posts,lean FROM decisions ORDER BY step_ts").fetchall()
    trades = conn.execute("SELECT symbol,direction,pnl_pct,pnl_usd,exit_reason,step_ts FROM sim_trades ORDER BY step_ts").fetchall()
    print(f"\n=== Archive seed report: {n_steps} steps, {len(decs)} decisions, {len(trades)} simulated trades ===")
    if not decs:
        print("No data yet — run the seeder first.")
        return

    et = LOGIC.get("entry_thresholds", {})
    normal = float(et.get("normal", 0.42))
    short_mult = float(et.get("short_multiplier", 1.0))
    auto_cfg = dict(et.get("by_symbol_auto") or {})
    cur_map = {str(k).upper(): float(v) for k, v in (et.get("by_symbol") or {}).items()}
    cut = decs[int(len(decs) * 0.7)][0] if len(decs) > 10 else decs[-1][0]

    syms = sorted({d[1] for d in decs})
    print(f"\nTrain/test split at {cut} (calibrate on earlier 70%, check on later 30%)")
    print(f"\n{'SYM':6} {'dec':>4} {'news':>5} {'IC1d':>6} {'IC3d':>6} | {'trades':>6} {'win%':>5} {'avg%':>6} {'PF':>5} | cur_thr  best_thr(train) test_avg%  verdict")
    proposals: Dict[str, float] = {}
    sym_stats: Dict[str, Dict[str, Any]] = {}
    for s in syms:
        rows = [d for d in decs if d[1] == s]
        ic1 = corr([d[2] for d in rows if d[6] is not None], [d[6] for d in rows if d[6] is not None])
        ic3 = corr([d[2] for d in rows if d[7] is not None], [d[7] for d in rows if d[7] is not None])
        news_days = sum(1 for d in rows if abs(d[2] or 0) > 0)
        st = [t for t in trades if t[0] == s]
        pnls = [t[2] for t in st]
        ts_ = stats(pnls)
        sym_stats[s] = {"trades": ts_["n"], "total_pnl": sum(t[3] for t in st), "profit_factor": ts_["pf"]}
        train = [(d[2], d[6]) for d in rows if d[0] < cut]
        test = [(d[2], d[6]) for d in rows if d[0] >= cut]
        best_thr, best_avg = None, -1e9
        for thr in [0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65]:
            r = sweep(train, thr, short_mult, "1d")
            if len(r) >= 5 and sum(r) / len(r) > best_avg:
                best_thr, best_avg = thr, sum(r) / len(r)
        cur_thr = cur_map.get(s, normal)
        test_avg = None
        if best_thr is not None:
            tr = sweep(test, best_thr, short_mult, "1d")
            test_avg = (sum(tr) / len(tr)) if len(tr) >= 3 else None
        base = sweep(test, cur_thr, short_mult, "1d")
        base_avg = (sum(base) / len(base)) if len(base) >= 3 else None
        verdict = "insufficient data"
        if test_avg is not None and base_avg is not None:
            verdict = "adopt sweep thr" if test_avg > base_avg + 0.15 and best_thr != cur_thr else "keep current"
            if verdict == "adopt sweep thr" and best_thr is not None:
                proposals[s] = best_thr
        fmt = lambda v: "  n/a" if v is None else f"{v:5.2f}"
        print(f"{s:6} {len(rows):4d} {news_days:5d} {fmt(ic1):>6} {fmt(ic3):>6} | {ts_['n']:6d} {ts_['win'] * 100:5.0f} {ts_['avg']:6.2f} {fmt(ts_['pf']):>5} | "
              f"{cur_thr:7.2f}  {('%.2f' % best_thr) if best_thr else '  n/a':>15} {fmt(test_avg):>10}  {verdict}")

    # ── Lean: the specialist's own Bullish/Bearish words x confidence. Live does NOT trade on this
    # (plutus returns directional_score=0 on HOLD), but it shows whether the model's view has edge.
    print("\nModel lean (Bullish/Bearish words x confidence; informational, not the live gate)")
    print(f"{'SYM':6} {'calls':>5} {'hit1d%':>7} {'hit3d%':>7} {'avg1d%':>7} {'avg3d%':>7} {'IC1d':>6} {'IC3d':>6}")
    pooled1, pooled3 = [], []
    for s in syms + ["ALL"]:
        rows = [d for d in decs if (s == "ALL" or d[1] == s) and d[10]]
        r1 = [(d[10], d[6]) for d in rows if d[6] is not None]
        r3 = [(d[10], d[7]) for d in rows if d[7] is not None]
        if s == "ALL":
            r1, r3 = pooled1, pooled3
        else:
            pooled1 += r1
            pooled3 += r3
        if not r1:
            continue
        f = lambda v: "  n/a" if v is None else f"{v:5.2f}"
        h1 = 100 * sum(1 for l, r in r1 if l * r > 0) / len(r1)
        h3 = 100 * sum(1 for l, r in r3 if l * r > 0) / max(1, len(r3))
        a1 = sum(l * r for l, r in r1) / len(r1)
        a3 = sum(l * r for l, r in r3) / max(1, len(r3))
        c1 = corr([l * (d[3] or 0) for l, d in zip([x[0] for x in r1], [d for d in rows if d[6] is not None])], [r for _, r in r1]) if s != "ALL" else None
        c3 = corr([l * (d[3] or 0) for l, d in zip([x[0] for x in r3], [d for d in rows if d[7] is not None])], [r for _, r in r3]) if s != "ALL" else None
        print(f"{s:6} {len(r1):5d} {h1:7.0f} {h3:7.0f} {a1:7.2f} {a3:7.2f} {f(c1):>6} {f(c3):>6}")

    print("\nAll simulated trades:", stats([t[2] for t in trades]))
    by_reason: Dict[str, int] = {}
    for t in trades:
        by_reason[t[4]] = by_reason.get(t[4], 0) + 1
    print("Exit reasons:", by_reason)
    for d in ("LONG", "SHORT"):
        print(f"{d}:", stats([t[2] for t in trades if t[1] == d]))

    # Existing #114 rule on the seeded trades, with an explicit window (not trailing-90d).
    rule = compute_auto_by_symbol(sym_stats, auto_cfg, normal, current_map=cur_map)
    print("\n#114 rule over seeded trades (explicit window) would set by_symbol:", json.dumps(rule, indent=1, sort_keys=True))
    print("Held-out sweep proposals (adopt only if test beats current):", json.dumps(proposals, sort_keys=True))
    print("\nCAVEAT: scores/thresholds in force during the run are today's; held-out split limits (but does not eliminate) overfit.")
    if args.apply:
        from services.feedback_analysis import _logic_config_path
        path = _logic_config_path()
        file_cfg = json.loads(Path(path).read_text(encoding="utf-8"))
        new_map = dict(file_cfg["entry_thresholds"].get("by_symbol") or {})
        new_map.update(rule)
        new_map.update(proposals)
        file_cfg["entry_thresholds"]["by_symbol"] = new_map
        Path(path).write_text(json.dumps(file_cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"APPLIED by_symbol -> {path}: {new_map}")
    conn.close()


def compare(args: argparse.Namespace) -> None:
    """Side-by-side model comparison over separate seed DBs (name=path ...)."""
    out: Dict[str, Dict[str, Any]] = {}
    for spec in args.dbs:
        name, _, path = spec.partition("=")
        if not Path(path).exists():
            print(f"[compare] {name}: {path} does not exist yet — skipped")
            continue
        c = sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True)
        try:
            rows = c.execute("SELECT symbol,directional,confidence,lean,fwd_1d,fwd_3d FROM decisions").fetchall()
        except sqlite3.OperationalError:
            rows = []
        if not rows:
            print(f"[compare] {name}: no decisions yet — skipped")
            c.close()
            continue
        trades = [t[0] for t in c.execute("SELECT pnl_pct FROM sim_trades")]
        leaned = [r for r in rows if r[3] and r[4] is not None]
        l3 = [r for r in rows if r[3] and r[5] is not None]
        st = stats(trades)
        out[name] = {
            "decisions": len(rows),
            "|dir|>0": sum(1 for r in rows if abs(r[1] or 0) > 0),
            "distinct scores": len({round(r[1] or 0, 2) for r in rows}),
            "bull": sum(1 for r in rows if r[3] == 1), "bear": sum(1 for r in rows if r[3] == -1),
            "calls": len(leaned),
            "hit1d%": 100 * sum(1 for r in leaned if r[3] * r[4] > 0) / max(1, len(leaned)),
            "hit3d%": 100 * sum(1 for r in l3 if r[3] * r[5] > 0) / max(1, len(l3)),
            "follow1d%": sum(r[3] * r[4] for r in leaned) / max(1, len(leaned)),
            "follow3d%": sum(r[3] * r[5] for r in l3) / max(1, len(l3)),
            "IC1d(dir)": corr([r[1] for r in rows if r[4] is not None], [r[4] for r in rows if r[4] is not None]),
            "IC1d(lean*conf)": corr([r[3] * (r[2] or 0) for r in leaned], [r[4] for r in leaned]),
            "trades": st["n"], "win%": 100 * st["win"], "avg%": st["avg"], "PF": st["pf"], "total%": st["total"],
            "avg_conf": sum((r[2] or 0) for r in rows) / max(1, len(rows)),
        }
        c.close()
    if not out:
        print("[compare] nothing to compare yet")
        return
    names = list(out)
    print(f"\n{'metric':18}" + "".join(f"{n:>16}" for n in names))
    for k in next(iter(out.values())):
        cells = []
        for n in names:
            v = out[n][k]
            cells.append(f"{'n/a':>16}" if v is None else (f"{v:16d}" if isinstance(v, int) else f"{v:16.3f}"))
        print(f"{k:18}" + "".join(cells))


def main() -> None:
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--start", default="2026-06-01")
    r.add_argument("--end", default="2026-09-09")
    r.add_argument("--symbols", default="")
    r.add_argument("--decision-time", default="10:00", help="ET, HH:MM")
    r.add_argument("--limit-days", type=int, default=0)
    r.add_argument("--stride", type=int, default=1, help="take every Nth trading day (interleaved passes)")
    r.add_argument("--offset", type=int, default=0)
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--soft-directional", action="store_true",
                   help="enable sentiment_scoring.soft_directional for this run (in memory only)")
    r.add_argument("--model", default="", help="local Ollama model to use instead of the configured one (comparison runs)")
    r.add_argument("--min-articles", type=int, default=50, help="skip days with fewer archived articles (ingestion gaps)")
    r.add_argument("--resume", action="store_true", default=True)
    cp = sub.add_parser("compare")
    cp.add_argument("dbs", nargs="+", help="name=path/to/db ...")
    rp = sub.add_parser("report")
    rp.add_argument("--apply", action="store_true", help="write proposals to logic_config.json (explicit confirm)")
    args = p.parse_args()
    if args.cmd == "run":
        asyncio.run(run(args))
    elif args.cmd == "compare":
        compare(args)
    else:
        report(args)


if __name__ == "__main__":
    main()
