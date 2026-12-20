"""
Archive-seeded calibration (issue #116).

Replays the stored `scraped_articles` archive through the SAME sentiment
(Stage 1 + Stage 2) and signal code used live, on a LOCAL Ollama model only,
and simulates the resulting trades against historical 1h price bars so we can
calibrate per-symbol entry thresholds without waiting ~90 days.

One decision per symbol per decision time (--decision-time accepts a comma list, e.g.
10:00,14:00). Slots are processed in CHRONOLOGICAL order across all times so position state is
shared (issue #117 Part B). Only articles discovered AND published before the decision are used.
No Alpaca dispatch, and the LIVE database is opened read-only.
Results go to a separate sqlite file (archive_seed.db at the repo root).

Usage (from repo root):
  python backend/scripts/seed_from_archive.py run     --start 2026-06-01 --end 2026-09-09
  python backend/scripts/seed_from_archive.py report  [--apply]
  python backend/scripts/seed_from_archive.py resimulate --out fixed.db   # re-price an existing seed DB, no LLM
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
sys.path.append(str(Path(__file__).resolve().parent))
import replay_lib as rl  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
LIVE_DB = Path(os.environ.get("ARCHIVE_LIVE_DB") or (ROOT / "trading_system.db"))  # opened read-only
SEED_DB = Path(os.environ.get("ARCHIVE_SEED_DB") or (ROOT / "archive_seed.db"))
NY = ZoneInfo("America/New_York")
VERBOSE = os.environ.get("VERBOSE", "") not in ("", "0")
REQUIRED_MODEL = "0xroyce/plutus"
HORIZON_LABELS = list(rl.HORIZONS)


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

_DECISION_EXTRA_COLS = ["beta REAL"] + [f"qfwd_{h} REAL" for h in rl.HORIZONS]


def seed_conn(path: Optional[Path] = None) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path or SEED_DB))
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
    # Additive migration so older seed DBs keep working (benchmark beta + benchmark forward returns).
    have = {r[1] for r in conn.execute("PRAGMA table_info(decisions)")}
    for coldef in _DECISION_EXTRA_COLS:
        if coldef.split()[0] not in have:
            conn.execute(f"ALTER TABLE decisions ADD COLUMN {coldef}")
    dup = conn.execute("SELECT COUNT(*) FROM (SELECT 1 FROM sim_trades GROUP BY step_ts, symbol HAVING COUNT(*) > 1)").fetchone()[0]
    if not dup:  # one trade per decision; legacy DBs with duplicates (old flip rows) skip the index
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_sim_trades_step_sym ON sim_trades(step_ts, symbol)")
    conn.commit()
    return conn


_TRADE_COLS = ["step_ts", "symbol", "direction", "leverage", "entered_at", "exited_at", "entry_price",
               "exit_price", "pnl_pct", "pnl_usd", "exit_reason", "directional", "confidence"]


def write_trade_event(conn: sqlite3.Connection, op: str, t: Dict[str, Any]) -> None:
    if op == "insert":
        conn.execute(f"INSERT OR REPLACE INTO sim_trades ({','.join(_TRADE_COLS)}) VALUES ({','.join('?' * len(_TRADE_COLS))})",
                     [t[c] for c in _TRADE_COLS])
    else:  # a flip rewrites the existing trade (never a second row)
        conn.execute("UPDATE sim_trades SET exited_at=?, exit_price=?, pnl_pct=?, pnl_usd=?, exit_reason=? "
                     "WHERE step_ts=? AND symbol=?",
                     (t["exited_at"], t["exit_price"], t["pnl_pct"], t["pnl_usd"], t["exit_reason"], t["step_ts"], t["symbol"]))


def upsert_decision(conn: sqlite3.Connection, row: Dict[str, Any]) -> None:
    cols = list(row)
    conn.execute(f"INSERT OR REPLACE INTO decisions ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
                 [row[c] for c in cols])


def restore_open_trades(conn: sqlite3.Connection) -> List[Dict[str, Any]]:
    out = []
    for r in conn.execute("SELECT step_ts,symbol,direction,leverage,entered_at,exited_at,entry_price,exit_reason FROM sim_trades"):
        out.append({"step_ts": r[0], "symbol": r[1], "dir": 1 if r[2] == "LONG" else -1,
                    "lev": rl._lev_of(r[3]), "entered_at": r[4], "exited_at": r[5], "entry_price": r[6],
                    "exit_reason": r[7], "exit_ts": datetime.fromisoformat(r[5])})
    return out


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
    """1h bars (yfinance reaches ~730d) plus daily bars for ATR% and beta. `b` is the array view."""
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
                start=(start - timedelta(days=100)).isoformat(),
                end=(end + timedelta(days=12)).isoformat(),
                interval="1d", auto_adjust=True,
            )
            if h is None or h.empty:
                print(f"[seed] WARNING: no 1h bars for {sym}")
                continue
            h.index = h.index.tz_convert(NY)
            d.index = d.index.tz_localize(None) if d.index.tz is None else d.index.tz_convert(NY).tz_localize(None)
            bars[sym] = {"h": h, "d": d, "b": rl.Bars.from_df(h),
                         "close": [(i.date(), float(c)) for i, c in zip(d.index, d["Close"])]}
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


def decision_market_fields(sym: str, now_ny: datetime, bars: Dict[str, Any], bench: str, sessions: List[date],
                           beta_window: int) -> Optional[Dict[str, Any]]:
    """Entry bar, forward returns and benchmark fields for one decision. None = skip (no valid entry bar)."""
    b = bars[sym]["b"]
    idx = rl.entry_index(b, now_ny, sessions)
    if idx is None:
        return None
    fwd = rl.forward_returns(b, sessions, idx)
    out: Dict[str, Any] = {"idx": idx, "fwd": fwd, "beta": None, "qfwd": {h: None for h in rl.HORIZONS}}
    if bench in bars and sym != bench:
        qb = bars[bench]["b"]
        qi = rl.entry_index(qb, now_ny, sessions)
        if qi is not None:
            out["qfwd"] = rl.forward_returns(qb, sessions, qi)
        out["beta"] = rl.beta_asof(bars[sym]["close"], bars[bench]["close"], now_ny.date(), window=beta_window)
    elif sym == bench:
        out["beta"] = 1.0
        out["qfwd"] = dict(fwd)
    return out


# ──────────────────────────── articles ───────────────────────────

def load_articles(start: datetime, end: datetime, db_path: Optional[Path] = None) -> List[Any]:
    """Articles PUBLISHED in (start, end] that had also been DISCOVERED by `end`.

    Defect fixed: discovered_at was set to published_at, so articles the system had not yet
    found at decision time (5% overall, 29% in the last 2h) leaked into the replay. A NULL
    discovered_at falls back to published_at.
    """
    conn = sqlite3.connect(f"file:{Path(db_path or LIVE_DB).as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, source, url, title, summary, full_content, published_at, discovered_at FROM scraped_articles "
        "WHERE published_at > ? AND published_at <= ? AND COALESCE(discovered_at, published_at) <= ? "
        "ORDER BY published_at DESC",
        (rl._fmt_db(start), rl._fmt_db(end), rl._fmt_db(end)),
    ).fetchall()
    conn.close()

    def _ts(v: Any) -> datetime:
        return datetime.fromisoformat(str(v).replace(" ", "T")).replace(tzinfo=timezone.utc)

    posts = []
    for r in rows:
        pub = _ts(r["published_at"])
        disc = _ts(r["discovered_at"]) if r["discovered_at"] else pub
        posts.append(SimpleNamespace(
            id=r["id"], source=r["source"], feed_name=r["source"], author=None,
            title=r["title"] or "", summary=r["summary"] or "",
            content=r["full_content"] or r["summary"] or r["title"] or "",
            keywords=[], published_date=pub, discovered_at=disc, url=r["url"],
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


def _replay_cfg(LOGIC: Dict[str, Any]) -> Dict[str, Any]:
    c = dict(LOGIC.get("archive_replay") or {})
    c.setdefault("benchmark", "QQQ")
    c.setdefault("beta_window_sessions", 60)
    c.setdefault("cost_round_trip_pct", {"default": 0.10, "by_symbol": {}})
    c.setdefault("placebo", {})
    return c


def cost_for(cfg: Dict[str, Any], sym: str) -> float:
    cc = cfg.get("cost_round_trip_pct") or {}
    return float((cc.get("by_symbol") or {}).get(sym, cc.get("default", 0.10)))


def _slot_times(spec: str) -> List[tuple]:
    return sorted({tuple(int(x) for x in t.strip().split(":")) for t in spec.split(",") if t.strip()})


async def run(args: argparse.Namespace) -> None:
    from config.logic_loader import LOGIC
    from services.analysis.sentiment_service import SentimentService
    from services.analysis.signal_service import SignalService
    from services.sentiment.engine import SentimentEngine

    cfg = live_app_config()
    rcfg = _replay_cfg(LOGIC)
    bench = str(rcfg["benchmark"]).upper()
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
    times = _slot_times(args.decision_time)
    # All decision times for all days, in chronological order (shared position state).
    slots = sorted((datetime(d.year, d.month, d.day, hh, mm, tzinfo=NY), d, k) for d in days for k, (hh, mm) in enumerate(times))
    print(f"[seed] model={model} symbols={symbols} days={len(days)} slots={len(slots)} ({days[0]}..{days[-1]})", flush=True)

    conn = seed_conn()
    done = {r[0] for r in conn.execute("SELECT step_ts FROM steps")} if args.resume else set()
    bars = load_bars(sorted(set(symbols) | {bench}), days[0], days[-1])
    symbols = [s for s in symbols if s in bars]
    sessions = rl.market_sessions(b["b"] for b in bars.values())
    ledger = rl.Ledger()
    next_slot = next((s[0] for s in slots if s[0].astimezone(timezone.utc).isoformat() not in done), None)
    if args.resume and next_slot is not None:
        n_open = ledger.restore(restore_open_trades(conn), next_slot)
        if n_open:
            print(f"[seed] resumed with {n_open} open position(s) restored", flush=True)
    # Part A entity linking: resolve company identity once, and start with NO stored terms. The copy of
    # symbol_proxy_terms in the archive DB predates #117 and targets the wrong companies; identity and
    # context terms are regenerated from the company name by the local model (cached in the LLM cache).
    from services.symbol_proxy_terms import resolve_symbol_identity
    _idcfg = SimpleNamespace(symbol_company_aliases=cfg.get("symbol_company_aliases") or {}, symbol_proxy_terms_meta={})
    identity_by_symbol: Dict[str, Dict[str, Any]] = {}
    for _s in symbols:
        _id = await resolve_symbol_identity(_idcfg, _s)
        identity_by_symbol[_s] = {**_id, "identity_terms": []}
        print(f"[seed] identity {_s}: {_id['company_name'] or '(unresolved -> strict ticker matching)'}", flush=True)
    proxy_terms: Dict[str, List[str]] = {}
    sentiment = SentimentService(price_cache=None, logic_config=LOGIC)
    signal = SignalService(logic_config=LOGIC)
    risk_profile = str(cfg.get("risk_profile") or "standard")
    t0 = time.time()
    first_of_day: Dict[date, datetime] = {}
    for now_ny, d, _k in slots:
        first_of_day.setdefault(d, now_ny)

    for i, (now_ny, day, _k) in enumerate(slots):
        now_utc = now_ny.astimezone(timezone.utc)
        step_key = now_utc.isoformat()
        monday_first = day.weekday() == 0 and first_of_day[day] == now_ny
        window_start = now_utc - timedelta(hours=72 if monday_first else 24)
        if step_key in done:
            continue
        # Skip holidays: no bars on this day for any symbol.
        if day not in sessions:
            vlog(f"{day}: no market data (holiday?) — skipped")
            continue
        posts = load_articles(window_start, now_utc)
        step_t = time.time()
        print(f"[seed] {i + 1}/{len(slots)} {now_ny:%Y-%m-%d %H:%M} articles={len(posts)}", flush=True)
        if args.dry_run:
            continue
        if len(posts) < args.min_articles:
            print(f"[seed]   only {len(posts)} articles (< {args.min_articles}) — coverage gap, step recorded empty", flush=True)
            conn.execute("INSERT OR REPLACE INTO steps VALUES (?,?,?,?)", (step_key, datetime.now(timezone.utc).isoformat(), len(posts), 0.0))
            conn.commit()
            continue

        price_context: Dict[str, Any] = {}
        quotes: Dict[str, Dict[str, Any]] = {}
        mkt: Dict[str, Dict[str, Any]] = {}
        for sym in symbols:
            f = decision_market_fields(sym, now_ny, bars, bench, sessions, int(rcfg["beta_window_sessions"]))
            if f is None:
                vlog(f"{sym}: no entry bar in same/next session at {now_ny:%Y-%m-%d %H:%M} — decision skipped")
                continue
            b = bars[sym]["b"]
            px = float(b.o[f["idx"]])
            atr = atr_pct_asof(bars[sym]["d"], now_ny)
            price_context[f"{sym.lower()}_price"] = px
            price_context[f"technical_indicators_{sym.lower()}"] = {"atr_14_pct": atr}
            quotes[sym] = {"symbol": sym, "current_price": px, "previous_close": px, "session": "open",
                           "timestamp": b.ts[f["idx"]], "is_stale": False}
            f.update(px=px, atr=atr)
            mkt[sym] = f
        active = [s for s in symbols if s in mkt]

        results: Dict[str, Dict[str, Any]] = {}
        counts: Dict[str, int] = {}
        if posts and active:
            try:
                results, trace = await sentiment.analyze_sentiment(
                    posts=posts, symbols=active, price_context=price_context,
                    prompt_overrides=cfg.get("symbol_prompt_overrides") or {},
                    model_name=model, extraction_model=model, reasoning_model=model,
                    symbol_proxy_terms_by_symbol=proxy_terms, symbol_identity_by_symbol=identity_by_symbol, now_ts=now_utc,
                )
                # Real matched-article count (was always 0: the key it read is not in this trace).
                _det = (((trace.get("stage_metrics") or {}).get("stage2") or {}).get("details") or {})
                counts = {s: int((_det.get("posts_by_symbol_counts") or {}).get(s, 0) or 0) for s in active}
            except Exception as exc:
                print(f"[seed] {now_ny}: sentiment failed ({exc}) — step skipped", flush=True)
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
        tp_pct = float(getattr(sig, "take_profit_pct", 0) or LOGIC.get("take_profit_pct", 3.0))

        for sym in active:
            r = results.get(sym) or {}
            f = mkt[sym]
            px, atr = f["px"], f["atr"]
            rec = recs.get(sym)
            action = str((rec or {}).get("action") or "")
            lev = str((rec or {}).get("leverage") or "1x")
            if _ad.get("enabled") and atr > 0:  # live uses ATR-based stops, not the flat %
                stop_pct = min(float(_ad.get("max_stop_pct", 5.0)), max(float(_ad.get("min_stop_pct", 1.0)), float(_ad.get("atr_multiplier", 1.5)) * atr))
            else:
                stop_pct = stop_pct_fixed
            size = float((rec or {}).get("size_pct") or 0)
            fwd, q = f["fwd"], f["qfwd"]
            upsert_decision(conn, {
                "step_ts": step_key, "symbol": sym, "n_posts": counts.get(sym, 0),
                "directional": float(r.get("directional_score") or 0.0), "confidence": float(r.get("confidence") or 0.0),
                "specialist_signal": str(r.get("signal_type") or "HOLD"), "action": action, "leverage": lev,
                "size_pct": size, "holding_hours": hold_hours, "stop_pct": stop_pct, "tp_pct": tp_pct,
                "entry_price": px, "atr_pct": atr,
                **{f"fwd_{h}": fwd[h] for h in rl.HORIZONS},
                "reasoning": str(r.get("reasoning") or "")[:600], "fresh": int(bool(r.get("has_fresh_news"))),
                "source_count": int(r.get("source_count") or 0), "lean": lean_of(r.get("reasoning")),
                "policy": float(r.get("policy_score") or 0.0), "bluster": float(r.get("bluster_score") or 0.0),
                "beta": f["beta"], **{f"qfwd_{h}": q[h] for h in rl.HORIZONS},
            })
            for op, t in ledger.on_decision(sym, step_key, bars[sym]["b"], f["idx"], action, lev, hold_hours,
                                            stop_pct, tp_pct, float(r.get("directional_score") or 0.0),
                                            float(r.get("confidence") or 0.0)):
                write_trade_event(conn, op, t)
        conn.execute("INSERT OR REPLACE INTO steps VALUES (?,?,?,?)",
                     (step_key, datetime.now(timezone.utc).isoformat(), len(posts), time.time() - step_t))
        conn.commit()
        elapsed = time.time() - t0
        remaining = len(slots) - (i + 1)
        print(f"[seed]   step took {time.time() - step_t:.0f}s; ~{elapsed / (i + 1) * remaining / 3600:.1f}h remaining; cache {getattr(SentimentEngine, '_seed_cache_stats', {})}", flush=True)
    conn.close()
    print("[seed] run complete", flush=True)


def resimulate(args: argparse.Namespace) -> None:
    """Re-price an existing seed DB with the corrected market logic. NO LLM, NO article reload.

    Keeps each decision's stored score/action/leverage/hold/stop/tp, then redoes: entry-bar validity
    (pre-listing), session-based forward returns, benchmark beta + forward returns, and the trade
    simulation in chronological order with one shared ledger. Article-availability (look-ahead) and
    n_posts can only be fixed by a fresh `run`, so those fields are carried over unchanged.
    """
    from config.logic_loader import LOGIC
    rcfg = _replay_cfg(LOGIC)
    bench = str(rcfg["benchmark"]).upper()
    src = sqlite3.connect(f"file:{Path(args.src or SEED_DB).resolve().as_posix()}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    rows = [dict(r) for r in src.execute("SELECT * FROM decisions ORDER BY step_ts, symbol")]
    steps = [tuple(r) for r in src.execute("SELECT * FROM steps")]
    src.close()
    if not rows:
        raise SystemExit("no decisions to resimulate")
    out_path = Path(args.out)
    if out_path.exists():
        raise SystemExit(f"{out_path} already exists; refusing to overwrite")
    syms = sorted({r["symbol"] for r in rows})
    first = datetime.fromisoformat(rows[0]["step_ts"]).astimezone(NY).date()
    last = datetime.fromisoformat(rows[-1]["step_ts"]).astimezone(NY).date()
    bars = load_bars(sorted(set(syms) | {bench}), first, last)
    sessions = rl.market_sessions(b["b"] for b in bars.values())
    dst = seed_conn(out_path)
    for st in steps:
        dst.execute("INSERT OR REPLACE INTO steps VALUES (?,?,?,?)", st)
    ledger = rl.Ledger()
    skipped = 0
    for r in rows:
        sym = r["symbol"]
        if sym not in bars:
            skipped += 1
            continue
        now_ny = datetime.fromisoformat(r["step_ts"]).astimezone(NY)
        f = decision_market_fields(sym, now_ny, bars, bench, sessions, int(rcfg["beta_window_sessions"]))
        if f is None:
            skipped += 1
            continue
        b = bars[sym]["b"]
        new = dict(r)
        new.update(entry_price=float(b.o[f["idx"]]), beta=f["beta"],
                   **{f"fwd_{h}": f["fwd"][h] for h in rl.HORIZONS}, **{f"qfwd_{h}": f["qfwd"][h] for h in rl.HORIZONS})
        action = str(r["action"] or "")
        lev_text = str(r["leverage"] or "1x")
        if getattr(args, "policy", "stored") == "lean":
            # Denser-signal test: trade every Bullish/Bearish lean at 1x, ignoring the entry gate.
            # Same exits, costs and placebos; for analysis only, never written back to live config.
            action = "BUY" if (r["lean"] or 0) > 0 else "SELL" if (r["lean"] or 0) < 0 else ""
            lev_text = "1x"
            new["action"], new["leverage"] = action, lev_text
        upsert_decision(dst, new)
        for op, t in ledger.on_decision(sym, r["step_ts"], b, f["idx"], action, lev_text,
                                        float(r["holding_hours"] or 12), float(r["stop_pct"] or 0), float(r["tp_pct"] or 0),
                                        float(r["directional"] or 0), float(r["confidence"] or 0)):
            write_trade_event(dst, op, t)
    dst.commit()
    n_dec = dst.execute("SELECT COUNT(*) FROM decisions").fetchone()[0]
    n_tr = dst.execute("SELECT COUNT(*) FROM sim_trades").fetchone()[0]
    dst.close()
    print(f"[resimulate] {len(rows)} decisions in, {n_dec} out ({skipped} skipped: no valid entry bar), {n_tr} trades -> {out_path}")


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


def _ny_day(step_ts: str) -> date:
    return datetime.fromisoformat(step_ts).astimezone(NY).date()


def _slot(step_ts: str) -> str:
    return datetime.fromisoformat(step_ts).astimezone(NY).strftime("%H:%M")


def sig_score(d: Dict[str, Any]) -> float:
    """The signal being tested: the live directional score, else lean x confidence (plutus returns 0 on HOLD)."""
    s = float(d.get("directional") or 0.0)
    return s if abs(s) > 0 else float(d.get("lean") or 0) * float(d.get("confidence") or 0.0)


def _fmt(v: Any, spec: str = "6.2f") -> str:
    return f"{'n/a':>{spec.split('.')[0]}}" if v is None else format(v, spec)


def placebo_report(decs: List[Dict[str, Any]], trades: List[Dict[str, Any]], rcfg: Dict[str, Any],
                   bars: Dict[str, Any]) -> Dict[str, Any]:
    """Run the three placebos. Returns {'lines': [...], 'fail': [reasons], 'ran': bool}."""
    pc = rcfg.get("placebo") or {}
    n_draw = int(pc.get("random_entry_draws", 1000))
    n_perm = int(pc.get("shuffle_permutations", 200))
    n_big = int(pc.get("shuffle_escalation_permutations", 1000))
    fail: List[str] = []
    lines: List[str] = []
    sessions = rl.market_sessions(b["b"] for b in bars.values()) if bars else []

    # 1) Long everything: same exits, every decision, one shared ledger.
    led = rl.Ledger()
    for d in decs:
        sym = d["symbol"]
        if sym not in bars:
            continue
        now_ny = datetime.fromisoformat(d["step_ts"]).astimezone(NY)
        idx = rl.entry_index(bars[sym]["b"], now_ny, sessions)
        if idx is None:
            continue
        led.on_decision(sym, d["step_ts"], bars[sym]["b"], idx, "BUY", d.get("leverage") or "1x",
                        float(d["holding_hours"] or 12), float(d["stop_pct"] or 0), float(d["tp_pct"] or 0), 0.0, 0.0)
    la = {m: rl.trade_stats([rl.net_pnl(t["pnl_pct"], t["lev"], cost_for(rcfg, t["symbol"]), m) for t in led.trades]) for m in (1.0, 2.0)}
    lines.append(f"Long everything (same exits)      n={la[1.0]['n']:4d}  net avg {la[1.0]['avg']:6.2f}% PF {_fmt(la[1.0]['pf'], '4.2f')}  | 2x costs avg {la[2.0]['avg']:6.2f}% PF {_fmt(la[2.0]['pf'], '4.2f')}")

    # 2) Random entry: same symbol mix and exit rules, random entry bar.
    by_step = {(d["step_ts"], d["symbol"]): d for d in decs}
    rt = []
    first_ts = datetime.fromisoformat(decs[0]["step_ts"]).astimezone(NY)
    last_ts = datetime.fromisoformat(decs[-1]["step_ts"]).astimezone(NY)
    for t in trades:
        d = by_step.get((t["step_ts"], t["symbol"]))
        if not d or t["symbol"] not in bars:
            continue
        b = bars[t["symbol"]]["b"]
        rt.append({"symbol": t["symbol"], "dir": 1 if t["direction"] == "LONG" else -1, "lev": rl._lev_of(t["leverage"]),
                   "hold": float(d["holding_hours"] or 12), "stop": float(d["stop_pct"] or 0), "tp": float(d["tp_pct"] or 0),
                   "entry_lo": b.idx_at_or_after(first_ts), "entry_hi": b.idx_at_or_after(last_ts)})
    real_net = [rl.net_pnl(t["pnl_pct"], rl._lev_of(t["leverage"]), cost_for(rcfg, t["symbol"])) for t in trades]
    real_avg = (sum(real_net) / len(real_net)) if real_net else None
    if rt and real_avg is not None:
        rp = rl.random_entry_placebo(rt, {s: bars[s]["b"] for s in bars}, n_draw, cost_for(rcfg, "*"))
        pct = rl.percentile_of(rp["draws"], real_avg)
        lines.append(f"Random entry ({rp['n_draws']} draws)        mean {rp['mean']:6.2f}%  p95 {rp['p95']:6.2f}%  | real {real_avg:6.2f}% beats {_fmt(None if pct is None else pct * 100, '4.0f')}% of draws")
        if pct is None or pct < 0.95:
            fail.append(f"real trades do not beat random-entry placebo (beats {0 if pct is None else pct * 100:.0f}% of draws, need 95%)")
    else:
        lines.append("Random entry: no trades to test")
        fail.append("random-entry placebo could not run (no trades)")
    if la[1.0]["n"] and real_avg is not None and real_avg <= la[1.0]["avg"]:
        fail.append(f"real trades ({real_avg:.2f}%) do not beat long-everything ({la[1.0]['avg']:.2f}%)")

    # 3) Shuffled scores: permute cross-sections across days; |t| must stay < 2 at every horizon.
    scores: Dict[Any, Dict[str, float]] = {}
    for d in decs:
        scores.setdefault((_ny_day(d["step_ts"]), _slot(d["step_ts"])), {})[d["symbol"]] = sig_score(d)
    lines.append("Shuffled scores (cross-sectional rank IC, Newey-West t):")
    for h in rl.HORIZONS:
        rets: Dict[Any, Dict[str, Optional[float]]] = {}
        for d in decs:
            rets.setdefault((_ny_day(d["step_ts"]), _slot(d["step_ts"])), {})[d["symbol"]] = d[f"fwd_{h}"]
        res = rl.shuffle_placebo(scores, rets, h, n_perm)
        note = ""
        if res["first_t"] is not None and abs(res["first_t"]) >= 2.0:
            big = rl.shuffle_placebo(scores, rets, h, n_big)
            rr = big["reject_rate"]
            note = f"  |t|>=2 on first draw -> {big['n_perm']} perms: {rr * 100:.0f}% reject"
            if rr is not None and rr > 0.10:
                fail.append(f"shuffled-score placebo rejects at {rr * 100:.0f}% of permutations at {h} (possible leak)")
        lines.append(f"   {h:>3}: real t {_fmt(res['real_t'], '6.2f')} | shuffled first-draw t {_fmt(res['first_t'], '6.2f')} "
                     f"| reject rate {_fmt(None if res['reject_rate'] is None else res['reject_rate'] * 100, '4.0f')}% over {res['n_perm']} perms{note}")
    return {"lines": lines, "fail": fail, "ran": True}


def report(args: argparse.Namespace) -> None:
    from config.logic_loader import LOGIC
    from services.feedback_analysis import compute_auto_by_symbol

    rcfg = _replay_cfg(LOGIC)
    conn = seed_conn()
    conn.row_factory = sqlite3.Row
    n_steps = conn.execute("SELECT COUNT(*) FROM steps").fetchone()[0]
    decs = [dict(r) for r in conn.execute("SELECT * FROM decisions ORDER BY step_ts, symbol")]
    trades = [dict(r) for r in conn.execute("SELECT * FROM sim_trades ORDER BY step_ts")]
    print(f"\n=== Archive seed report: {n_steps} steps, {len(decs)} decisions, {len(trades)} simulated trades ===")
    if not decs:
        print("No data yet — run the seeder first.")
        return
    print("DEVELOPMENT DATA: this window has been examined many times; nothing here is out-of-sample evidence.")

    # ── Signal quality by horizon (base rate beside every hit rate)
    print("\nSignal quality by horizon (lean = specialist's Bullish/Bearish words; IC = mean daily cross-sectional rank IC)")
    print(f"{'hor':>4} {'n':>5} {'base%':>6} | {'calls':>5} {'bull%':>5} {'hit%':>5} {'follow%':>8} {'adj%':>7} | {'IC dir':>7} {'t(NW)':>6} | {'IC l*c':>7} {'t(NW)':>6}")
    for h in rl.HORIZONS:
        col = f"fwd_{h}"
        allr = [d[col] for d in decs]
        br = rl.base_rate(allr)
        calls = [d for d in decs if d["lean"] and d[col] is not None]
        hit = (sum(1 for d in calls if d["lean"] * d[col] > 0) / len(calls)) if calls else None
        bull = (sum(1 for d in calls if d["lean"] > 0) / len(calls)) if calls else None
        follow = (sum(d["lean"] * d[col] for d in calls) / len(calls)) if calls else None
        adj = [rl.adjust_returns(d[col], d.get(f"qfwd_{h}"), d.get("beta")) for d in calls]
        adjv = [d["lean"] * a for d, a in zip(calls, adj) if a is not None]
        adj_follow = (sum(adjv) / len(adjv)) if adjv else None
        lag = rl.HORIZON_LAG_DAYS[h]
        s1, days1 = rl.xs_rank_ic_by_day([(_ny_day(d["step_ts"]), d["step_ts"], sig_score(d), d[col]) for d in decs])
        s2, _ = rl.xs_rank_ic_by_day([(_ny_day(d["step_ts"]), d["step_ts"], float(d["lean"] or 0) * float(d["confidence"] or 0), d[col]) for d in decs])
        m1 = (sum(s1) / len(s1)) if s1 else None
        m2 = (sum(s2) / len(s2)) if s2 else None
        print(f"{h:>4} {sum(1 for r in allr if r is not None):5d} {_fmt(None if br is None else br * 100, '6.1f')} | "
              f"{len(calls):5d} {_fmt(None if bull is None else bull * 100, '5.0f')} {_fmt(None if hit is None else hit * 100, '5.1f')} "
              f"{_fmt(follow, '8.3f')} {_fmt(adj_follow, '7.3f')} | {_fmt(m1, '7.3f')} {_fmt(rl.nw_tstat(s1, lag), '6.2f')} | {_fmt(m2, '7.3f')} {_fmt(rl.nw_tstat(s2, lag), '6.2f')}")
    print("   base% = share of ALL decisions with a positive forward return (what a always-bullish model hits).")
    print("   adj% = follow return minus beta x QQQ return, beta estimated on sessions strictly before each decision.")

    # ── Trades: net of costs, day-clustered t
    print("\nSimulated trades (net of round-trip costs; t is day-clustered by entry day)")
    lev_of = {t["id"]: rl._lev_of(t["leverage"]) for t in trades}
    for mult in (1.0, 2.0):
        net = [rl.net_pnl(t["pnl_pct"], lev_of[t["id"]], cost_for(rcfg, t["symbol"]), mult) for t in trades]
        st = rl.trade_stats(net)
        tt = rl.day_clustered_tstat(net, [t["entered_at"][:10] for t in trades])
        print(f"  costs {mult:.0f}x: n={st['n']} avg {st['avg']:.2f}% win {st['win'] * 100:.0f}% PF {_fmt(st['pf'], '4.2f')} total {st['total']:.1f}% t={_fmt(tt, '5.2f')}")
    by_reason: Dict[str, int] = {}
    for t in trades:
        by_reason[t["exit_reason"]] = by_reason.get(t["exit_reason"], 0) + 1
    print("  exit reasons:", by_reason)
    for dname in ("LONG", "SHORT"):
        print(f"  {dname}:", rl.trade_stats([t["pnl_pct"] for t in trades if t["direction"] == dname]))

    # ── Placebos
    print("\nPlacebos")
    fail: List[str] = []
    try:
        d0 = _ny_day(decs[0]["step_ts"])
        d1 = _ny_day(decs[-1]["step_ts"])
        bars = load_bars(sorted({d["symbol"] for d in decs}), d0, d1)
        pr = placebo_report(decs, trades, rcfg, bars)
        for ln in pr["lines"]:
            print("  " + ln)
        fail = pr["fail"]
    except Exception as exc:  # no prices -> placebos cannot pass
        print(f"  placebos could not run: {exc}")
        fail = [f"placebos could not run ({exc})"]
    print("  PLACEBO VERDICT:", "PASS" if not fail else "FAIL")
    for f_ in fail:
        print("   -", f_)

    # ── Threshold sweep (informational; #116). Tuning is out of scope for #117.
    et = LOGIC.get("entry_thresholds", {})
    normal = float(et.get("normal", 0.42))
    short_mult = float(et.get("short_multiplier", 1.0))
    auto_cfg = dict(et.get("by_symbol_auto") or {})
    cur_map = {str(k).upper(): float(v) for k, v in (et.get("by_symbol") or {}).items()}
    cut = decs[int(len(decs) * 0.7)]["step_ts"] if len(decs) > 10 else decs[-1]["step_ts"]
    syms = sorted({d["symbol"] for d in decs})
    proposals: Dict[str, float] = {}
    sym_stats: Dict[str, Dict[str, Any]] = {}
    for s in syms:
        rows = [d for d in decs if d["symbol"] == s]
        st = [t for t in trades if t["symbol"] == s]
        ts_ = stats([t["pnl_pct"] for t in st])
        sym_stats[s] = {"trades": ts_["n"], "total_pnl": sum(t["pnl_usd"] for t in st), "profit_factor": ts_["pf"]}
        train = [(d["directional"], d["fwd_1d"]) for d in rows if d["step_ts"] < cut]
        test = [(d["directional"], d["fwd_1d"]) for d in rows if d["step_ts"] >= cut]
        best_thr, best_avg = None, -1e9
        for thr in [0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65]:
            r = sweep(train, thr, short_mult, "1d")
            if len(r) >= 5 and sum(r) / len(r) > best_avg:
                best_thr, best_avg = thr, sum(r) / len(r)
        cur_thr = cur_map.get(s, normal)
        if best_thr is not None:
            tr = sweep(test, best_thr, short_mult, "1d")
            base = sweep(test, cur_thr, short_mult, "1d")
            if len(tr) >= 3 and len(base) >= 3 and sum(tr) / len(tr) > sum(base) / len(base) + 0.15 and best_thr != cur_thr:
                proposals[s] = best_thr
    rule = compute_auto_by_symbol(sym_stats, auto_cfg, normal, current_map=cur_map)
    print("\n#114 rule over seeded trades would set by_symbol:", json.dumps(rule, sort_keys=True))
    print("Held-out sweep proposals (informational):", json.dumps(proposals, sort_keys=True))
    print("\nCAVEATS: results use today's scores/thresholds on development data; look-ahead in article availability is only")
    print("fixed for runs made with this version (use `resimulate` to re-price older DBs; their article windows are unchanged).")
    if args.apply:
        if fail:
            print("\nREFUSING --apply: a placebo failed. Nothing was written.")
            conn.close()
            raise SystemExit(2)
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
    r.add_argument("--decision-time", default="10:00", help="ET, HH:MM; comma list for several slots per day (processed chronologically)")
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
    rs = sub.add_parser("resimulate", help="re-price an existing seed DB with the corrected market logic (no LLM)")
    rs.add_argument("--src", default="", help="seed DB to read (default: ARCHIVE_SEED_DB / archive_seed.db)")
    rs.add_argument("--policy", choices=["stored", "lean"], default="stored",
                    help="stored = keep each decision's recorded action; lean = trade every Bullish/Bearish lean at 1x (analysis only)")
    rs.add_argument("--out", required=True, help="new seed DB to write (must not exist)")
    rp = sub.add_parser("report")
    rp.add_argument("--apply", action="store_true", help="write proposals to logic_config.json (explicit confirm)")
    args = p.parse_args()
    if args.cmd == "run":
        asyncio.run(run(args))
    elif args.cmd == "resimulate":
        resimulate(args)
    elif args.cmd == "compare":
        compare(args)
    else:
        report(args)


if __name__ == "__main__":
    main()
