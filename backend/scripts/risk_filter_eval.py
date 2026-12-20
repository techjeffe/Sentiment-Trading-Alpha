"""
Risk-filter test (issue #121): does skipping flagged decisions improve a long-everything baseline,
versus skipping the same number of trades at random?

The filter list and thresholds are pre-registered in the issue (comment on #121) and are fixed here.
Reads seed DBs from seed_from_archive.py (read-only). Analysis only; never touches live config.

  python backend/scripts/risk_filter_eval.py --db plutus=archive_seed_117b.db --db qwen=archive_seed_117b_qwen.db
"""

from __future__ import annotations

import argparse
import math
import os
import random
import re
import sqlite3
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

sys.path.append(str(Path(__file__).resolve().parent))
sys.path.append(str(Path(__file__).resolve().parents[1]))
import replay_lib as rl  # noqa: E402

# Pre-registered filters: name -> predicate(decision) == True means SKIP the decision.
FILTERS: Dict[str, Callable[[Dict[str, Any]], bool]] = {
    "bearish_lean": lambda d: (d.get("lean") or 0) < 0,
    "high_bluster": lambda d: float(d.get("bluster") or 0.0) >= 0.5,
    "earnings_event": lambda d: bool(re.search(r"\bearnings\b", str(d.get("reasoning") or ""), re.I)),
    "policy_event": lambda d: bool(re.search(r"\b(regulatory|monetary|trade policy|fiscal|geopolitical)\b", str(d.get("reasoning") or ""), re.I)),
    "no_matched_news": lambda d: int(d.get("n_posts") or 0) == 0,
}
SPLIT = "2026-08-01"  # Jun-Jul vs Aug-Sep


def max_drawdown(pnls: Sequence[float]) -> float:
    """Largest peak-to-trough fall of the equal-weight cumulative pnl (percentage points), trades in entry order."""
    peak = cum = worst = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        worst = max(worst, peak - cum)
    return worst


def summarize(pnls: Sequence[float]) -> Dict[str, Any]:
    st = rl.trade_stats(list(pnls))
    st["mdd"] = max_drawdown(pnls)
    return st


def random_filter_percentile(pnls: Sequence[float], keep_mask: Sequence[bool], n_draws: int, seed: int = 121
                             ) -> Optional[float]:
    """Share of random filters (skipping the same NUMBER of trades) whose kept-average is below the real one."""
    n = len(pnls)
    skip = sum(1 for k in keep_mask if not k)
    kept = [p for p, k in zip(pnls, keep_mask) if k]
    if n == 0 or skip == 0 or not kept:
        return None
    real = sum(kept) / len(kept)
    rng = random.Random(seed)
    idx = list(range(n))
    below = 0
    for _ in range(n_draws):
        drop = set(rng.sample(idx, skip))
        s = c = 0
        for i in idx:
            if i not in drop:
                s += pnls[i]
                c += 1
        if s / c < real:
            below += 1
    return below / n_draws


def evaluate_filter(trades: List[Dict[str, Any]], decisions: Dict[Tuple[str, str], Dict[str, Any]],
                    pred: Callable[[Dict[str, Any]], bool], n_draws: int = 1000) -> Dict[str, Any]:
    pnls = [t["pnl_pct"] for t in trades]
    keep = [not pred(decisions.get((t["step_ts"], t["symbol"]), {})) for t in trades]
    kept = [p for p, k in zip(pnls, keep) if k]
    return {"n": len(pnls), "skipped": keep.count(False), "base": summarize(pnls), "kept": summarize(kept),
            "pct": random_filter_percentile(pnls, keep, n_draws)}


def baseline_trades(decs: List[Dict[str, Any]], bars: Dict[str, Any]) -> List[Dict[str, Any]]:
    sessions = rl.market_sessions(b["b"] for b in bars.values())
    led = rl.Ledger()
    for d in decs:
        sym = d["symbol"]
        if sym not in bars:
            continue
        now_ny = datetime.fromisoformat(d["step_ts"]).astimezone(rl.NY)
        idx = rl.entry_index(bars[sym]["b"], now_ny, sessions)
        if idx is None:
            continue
        led.on_decision(sym, d["step_ts"], bars[sym]["b"], idx, "BUY", "1x", float(d["holding_hours"] or 12),
                        float(d["stop_pct"] or 0), float(d["tp_pct"] or 0), 0.0, 0.0)
    return led.trades


def main() -> None:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", action="append", required=True, help="name=path to a seed DB (repeatable)")
    ap.add_argument("--draws", type=int, default=1000)
    args = ap.parse_args()
    import seed_from_archive as sfa

    results: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for spec in args.db:
        name, _, path = spec.partition("=")
        c = sqlite3.connect(f"file:{Path(path).resolve().as_posix()}?mode=ro", uri=True)
        c.row_factory = sqlite3.Row
        decs = [dict(r) for r in c.execute("SELECT * FROM decisions ORDER BY step_ts, symbol")]
        c.close()
        d0 = datetime.fromisoformat(decs[0]["step_ts"]).astimezone(rl.NY).date()
        d1 = datetime.fromisoformat(decs[-1]["step_ts"]).astimezone(rl.NY).date()
        bars = sfa.load_bars(sorted({d["symbol"] for d in decs}), d0, d1)
        trades = baseline_trades(decs, bars)
        dmap = {(d["step_ts"], d["symbol"]): d for d in decs}
        print(f"\n=== {name}: {len(decs)} decisions, {len(trades)} baseline long trades (zero cost)")
        halves = {"all": trades,
                  "Jun-Jul": [t for t in trades if t["step_ts"][:10] < SPLIT],
                  "Aug-Sep": [t for t in trades if t["step_ts"][:10] >= SPLIT]}
        for hname, ts in halves.items():
            b = summarize([t["pnl_pct"] for t in ts])
            print(f"  [{hname}] baseline n={b['n']} avg {b['avg']:.3f}% PF {b['pf'] and round(b['pf'], 2)} maxDD {b['mdd']:.1f}pp")
        for fname, pred in FILTERS.items():
            row = {}
            for hname, ts in halves.items():
                if ts:
                    row[hname] = evaluate_filter(ts, dmap, pred, args.draws)
            results.setdefault(name, {})[fname] = row
            for hname, r in row.items():
                k, b = r["kept"], r["base"]
                pct = "n/a" if r["pct"] is None else f"{r['pct'] * 100:.0f}%"
                print(f"  {fname:16} [{hname:7}] skipped {r['skipped']:4d}/{r['n']:4d} | kept avg {k['avg']:+.3f}% (base {b['avg']:+.3f}%) "
                      f"PF {k['pf'] and round(k['pf'], 2)} vs {b['pf'] and round(b['pf'], 2)} | maxDD {k['mdd']:.1f} vs {b['mdd']:.1f} | beats {pct} of random filters")
    # Verdict per the pre-registration: >= 99th percentile in ALL models, both halves, same sign of improvement.
    print("\nVERDICT (pre-registered: beats random-filter 99th percentile in every model, both halves, kept avg > baseline avg)")
    for fname in FILTERS:
        ok = True
        for name, byf in results.items():
            for hname in ("Jun-Jul", "Aug-Sep"):
                r = byf[fname].get(hname)
                if not r or r["pct"] is None or r["pct"] < 0.99 or r["kept"]["avg"] <= r["base"]["avg"]:
                    ok = False
        print(f"  {fname:16} {'LEAD' if ok else 'no'}")


if __name__ == "__main__":
    main()
