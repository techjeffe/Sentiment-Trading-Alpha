"""
Pure replay logic for the archive seeder (issue #117 Part B).

No network, no Ollama, no yfinance: everything here works on plain arrays so each
defect fix can be unit-tested with small synthetic bars (see tests/test_replay_validity.py).

Conventions
- Bars are hourly, tz-aware (America/New_York). Entry is at the OPEN of the entry bar.
- `market_sessions` is the sorted union of trading dates across ALL symbols (and the
  benchmark), so a symbol that has not listed yet cannot make a far-away bar look "next".
- pnl_pct is leveraged return on capital; costs are charged per round trip on the
  leveraged notional (cost_rt_pct * leverage).
"""

from __future__ import annotations

import bisect
import math
import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

import numpy as np

NY = ZoneInfo("America/New_York")

# label -> ("h", hours) calendar hours inside/adjacent sessions, or ("s", sessions) trading sessions.
HORIZONS: Dict[str, Tuple[str, int]] = {
    "1h": ("h", 1), "4h": ("h", 4), "1d": ("s", 1), "3d": ("s", 3), "1w": ("s", 5),
}
# Sessions spanned by each horizon, used as the Newey-West lag on day-level series.
HORIZON_LAG_DAYS = {"1h": 1, "4h": 1, "1d": 1, "3d": 3, "1w": 5}


# ───────────────────────────── bars ─────────────────────────────

class Bars:
    """Hourly bars as arrays. ts are tz-aware datetimes sorted ascending."""

    def __init__(self, ts: Sequence[datetime], o, h, l, c):
        self.ts: List[datetime] = list(ts)
        self.o = np.asarray(o, dtype=float)
        self.h = np.asarray(h, dtype=float)
        self.l = np.asarray(l, dtype=float)
        self.c = np.asarray(c, dtype=float)
        self.dates: List[date] = [t.astimezone(NY).date() for t in self.ts]

    @classmethod
    def from_df(cls, df) -> "Bars":
        return cls(list(df.index.to_pydatetime()), df["Open"].values, df["High"].values,
                   df["Low"].values, df["Close"].values)

    def __len__(self) -> int:
        return len(self.ts)

    def idx_at_or_after(self, t: datetime) -> int:
        return bisect.bisect_left(self.ts, t)


def market_sessions(all_bars: Iterable[Bars]) -> List[date]:
    out = set()
    for b in all_bars:
        out.update(b.dates)
    return sorted(out)


def _allowed_session_dates(decision_date: date, sessions: List[date]) -> set:
    """Sessions an entry bar may fall in: the decision's own session, or the next one."""
    i = bisect.bisect_left(sessions, decision_date)
    if i >= len(sessions):
        return set()
    first = sessions[i]
    allowed = {first}
    if first == decision_date and i + 1 < len(sessions):
        allowed.add(sessions[i + 1])
    return allowed


def entry_index(bars: Bars, decision_ts: datetime, sessions: List[date]) -> Optional[int]:
    """Index of the bar we would enter on, or None if there is no bar in the same/next session.

    Defect fixed: first_bar_at_or_after could return a bar days later (e.g. a symbol before
    its listing date), pricing a decision at a first-ever bar.
    """
    i = bars.idx_at_or_after(decision_ts)
    if i >= len(bars):
        return None
    if bars.dates[i] not in _allowed_session_dates(decision_ts.astimezone(NY).date(), sessions):
        return None
    return i


def forward_returns(bars: Bars, sessions: List[date], entry_idx: int,
                    horizons: Dict[str, Tuple[str, int]] = HORIZONS) -> Dict[str, Optional[float]]:
    """% return from the entry open to the open of the target bar.

    Hour horizons (1h, 4h): first bar at/after entry+hours, same or next session only.
    Session horizons (1d, 3d, 1w): the bar N trading sessions later at the same time of day
    (first bar at/after the entry clock time). Defect fixed: "3d" used 72 calendar hours,
    which is 1-3 sessions depending on weekends.
    """
    entry_ts, entry_px = bars.ts[entry_idx], float(bars.o[entry_idx])
    entry_local = entry_ts.astimezone(NY)
    out: Dict[str, Optional[float]] = {}
    for label, (kind, n) in horizons.items():
        j: Optional[int] = None
        if entry_px <= 0:
            out[label] = None
            continue
        if kind == "h":
            k = bars.idx_at_or_after(entry_ts + timedelta(hours=n))
            if k < len(bars) and bars.dates[k] in _allowed_session_dates(entry_local.date(), sessions):
                j = k
        else:
            si = bisect.bisect_left(sessions, entry_local.date())
            if si + n < len(sessions):
                target = sessions[si + n]
                anchor = datetime.combine(target, entry_local.timetz().replace(tzinfo=None), tzinfo=NY)
                k = bars.idx_at_or_after(anchor)
                if k < len(bars) and bars.dates[k] == target:
                    j = k
        out[label] = None if j is None else (float(bars.o[j]) - entry_px) / entry_px * 100.0
    return out


def simulate_exit(bars: Bars, entry_idx: int, direction: int, lev: float, hold_hours: float,
                  stop_pct: float, tp_pct: float) -> Tuple[int, float, str, float]:
    """Walk bars from the entry bar. Returns (exit_idx, pnl_pct_on_capital, reason, exit_price).

    Fixes vs #116:
    - the entry bar's own high/low now count (the old walk started after it);
    - a bar that OPENS beyond the stop fills at that open, not at the stop level;
    - stop is checked before take-profit within a bar (conservative, unchanged).
    TP still fills at the TP level (no gap benefit assumed).
    """
    entry_px = float(bars.o[entry_idx])
    deadline = bars.ts[entry_idx] + timedelta(hours=hold_hours)
    lev = lev if lev > 0 else 1.0
    stop_px = entry_px * (1 - direction * stop_pct / 100.0 / lev) if stop_pct > 0 else None
    tp_px = entry_px * (1 + direction * tp_pct / 100.0 / lev) if tp_pct > 0 else None

    def pnl_at(px: float) -> float:
        return (px - entry_px) / entry_px * 100.0 * direction * lev

    last = entry_idx
    for i in range(entry_idx, len(bars)):
        o, hi, lo = float(bars.o[i]), float(bars.h[i]), float(bars.l[i])
        if stop_px is not None:
            if i > entry_idx and ((direction > 0 and o <= stop_px) or (direction < 0 and o >= stop_px)):
                return i, pnl_at(o), "stop", o  # gapped through the stop
            if (direction > 0 and lo <= stop_px) or (direction < 0 and hi >= stop_px):
                return i, pnl_at(stop_px), "stop", stop_px
        if tp_px is not None and ((direction > 0 and hi >= tp_px) or (direction < 0 and lo <= tp_px)):
            return i, pnl_at(tp_px), "take_profit", tp_px
        last = i
        if bars.ts[i] >= deadline:
            c = float(bars.c[i])
            return i, pnl_at(c), "time", c
    c = float(bars.c[last])
    return last, pnl_at(c), "data_end", c


# ─────────────────────────── position book ───────────────────────────

def _lev_of(text: Any) -> float:
    s = str(text or "1x").lower().replace("x", "").strip()
    try:
        v = float(s)
        return v if v > 0 else 1.0
    except ValueError:
        return 1.0


class Ledger:
    """One position per underlying, processed in chronological order across ALL decision times.

    A flip rewrites the EXISTING trade's exit (reason 'flip') instead of writing a second row
    on top of the simulated exit that was already recorded at entry (double count in #116).
    """

    def __init__(self) -> None:
        self.open: Dict[str, Dict[str, Any]] = {}
        self.trades: List[Dict[str, Any]] = []

    def restore(self, rows: Iterable[Dict[str, Any]], now: datetime) -> int:
        """Re-open trades from a previous (resumed) run that were still open at `now`."""
        n = 0
        for r in rows:
            exit_ts = r["exit_ts"]
            if exit_ts > now and r.get("exit_reason") != "flip":
                self.open[r["symbol"]] = dict(r)
                n += 1
        return n

    def on_decision(self, sym: str, step_key: str, bars: Bars, entry_idx: int, action: str, lev_text: str,
                    hold_hours: float, stop_pct: float, tp_pct: float, score: float, conf: float
                    ) -> List[Tuple[str, Dict[str, Any]]]:
        """Returns [("update", trade)] for a flipped trade and/or [("insert", trade)] for a new one."""
        ts = bars.ts[entry_idx]
        px = float(bars.o[entry_idx])
        cur = self.open.get(sym)
        if cur and cur["exit_ts"] <= ts:
            self.open.pop(sym, None)
            cur = None
        if action not in ("BUY", "SELL"):
            return []
        direction = 1 if action == "BUY" else -1
        events: List[Tuple[str, Dict[str, Any]]] = []
        if cur and cur["dir"] == direction:
            return []
        if cur:
            pnl = (px - cur["entry_price"]) / cur["entry_price"] * 100.0 * cur["dir"] * cur["lev"]
            cur.update(exit_ts=ts, exited_at=ts.isoformat(), exit_price=px, pnl_pct=pnl, pnl_usd=pnl,
                       exit_reason="flip")
            events.append(("update", cur))
            self.open.pop(sym, None)
        lev = _lev_of(lev_text)
        xi, pnl, reason, exit_px = simulate_exit(bars, entry_idx, direction, lev, hold_hours, stop_pct, tp_pct)
        trade = {
            "step_ts": step_key, "symbol": sym, "direction": "LONG" if direction > 0 else "SHORT",
            "leverage": f"{lev:g}x", "entered_at": ts.isoformat(), "exited_at": bars.ts[xi].isoformat(),
            "entry_price": px, "exit_price": exit_px, "pnl_pct": pnl, "pnl_usd": pnl,
            "exit_reason": reason, "directional": float(score), "confidence": float(conf),
            "dir": direction, "lev": lev, "exit_ts": bars.ts[xi],
        }
        self.open[sym] = trade
        self.trades.append(trade)
        events.append(("insert", trade))
        return events


# ───────────────────────────── beta / adjustment ─────────────────────────────

def beta_asof(sym_close: Sequence[Tuple[date, float]], bench_close: Sequence[Tuple[date, float]],
              asof: date, window: int = 60, min_obs: int = 20) -> Optional[float]:
    """OLS beta of daily returns vs benchmark using ONLY closes dated strictly before `asof`."""
    s = {d: c for d, c in sym_close if d < asof}
    b = {d: c for d, c in bench_close if d < asof}
    days = sorted(set(s) & set(b))[-(window + 1):]
    if len(days) < min_obs + 1:
        return None
    rs = [s[days[i]] / s[days[i - 1]] - 1.0 for i in range(1, len(days))]
    rb = [b[days[i]] / b[days[i - 1]] - 1.0 for i in range(1, len(days))]
    mb = sum(rb) / len(rb)
    var = sum((x - mb) ** 2 for x in rb)
    if var <= 0:
        return None
    ms = sum(rs) / len(rs)
    return sum((x - mb) * (y - ms) for x, y in zip(rb, rs)) / var


def adjust_returns(ret: Optional[float], bench_ret: Optional[float], beta: Optional[float]) -> Optional[float]:
    if ret is None or bench_ret is None or beta is None:
        return None
    return ret - beta * bench_ret


# ───────────────────────────── statistics ─────────────────────────────

def nw_tstat(xs: Sequence[float], lag: int = 1) -> Optional[float]:
    """t-statistic of the mean with Newey-West (Bartlett) standard error."""
    n = len(xs)
    if n < 5:
        return None
    m = sum(xs) / n
    d = [x - m for x in xs]
    lag = max(0, min(lag, n - 2))
    lrv = sum(v * v for v in d) / n
    for k in range(1, lag + 1):
        w = 1.0 - k / (lag + 1.0)
        lrv += 2.0 * w * sum(d[i] * d[i - k] for i in range(k, n)) / n
    if lrv <= 0:
        return None
    return m / math.sqrt(lrv / n)


def day_clustered_tstat(values: Sequence[float], days: Sequence[Any]) -> Optional[float]:
    """t-stat of the mean when observations cluster by day: average within day, then t over days."""
    by: Dict[Any, List[float]] = {}
    for v, d in zip(values, days):
        by.setdefault(d, []).append(v)
    means = [sum(v) / len(v) for v in by.values()]
    n = len(means)
    if n < 3:
        return None
    m = sum(means) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in means) / (n - 1))
    return None if sd == 0 else m / (sd / math.sqrt(n))


def _rank(vals: Sequence[float]) -> List[float]:
    order = sorted(range(len(vals)), key=lambda i: vals[i])
    ranks = [0.0] * len(vals)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and vals[order[j + 1]] == vals[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2.0 + 1.0
        i = j + 1
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> Optional[float]:
    if len(xs) < 3:
        return None
    rx, ry = _rank(xs), _rank(ys)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    sx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    sy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if sx == 0 or sy == 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(rx, ry)) / (sx * sy)


def xs_rank_ic_by_day(obs: Sequence[Tuple[Any, Any, float, Optional[float]]], min_names: int = 5
                      ) -> Tuple[List[float], List[Any]]:
    """True cross-sectional rank IC.

    obs = (day, step_key, score, forward_return). One Spearman per step_key across symbols,
    then averaged within day. Returns (daily IC series, days). Replaces the per-symbol
    time-series correlation in the #116 report.
    """
    by_step: Dict[Any, Tuple[Any, List[float], List[float]]] = {}
    for day, step, score, ret in obs:
        if ret is None:
            continue
        e = by_step.setdefault(step, (day, [], []))
        e[1].append(score)
        e[2].append(ret)
    per_day: Dict[Any, List[float]] = {}
    for day, sc, rt in by_step.values():
        if len(sc) < min_names:
            continue
        ic = spearman(sc, rt)
        if ic is not None:
            per_day.setdefault(day, []).append(ic)
    days = sorted(per_day)
    return [sum(per_day[d]) / len(per_day[d]) for d in days], days


def net_pnl(pnl_pct: float, leverage: float, cost_rt_pct: float, mult: float = 1.0) -> float:
    """Trade return after a round-trip cost charged on the leveraged notional."""
    return pnl_pct - cost_rt_pct * mult * (leverage if leverage > 0 else 1.0)


def trade_stats(rets: Sequence[float]) -> Dict[str, Any]:
    if not rets:
        return {"n": 0, "avg": 0.0, "win": 0.0, "pf": None, "total": 0.0}
    wins = sum(r for r in rets if r > 0)
    losses = sum(-r for r in rets if r < 0)
    return {"n": len(rets), "avg": sum(rets) / len(rets), "win": sum(1 for r in rets if r > 0) / len(rets),
            "pf": (wins / losses) if losses > 0 else None, "total": sum(rets)}


def base_rate(rets: Sequence[Optional[float]]) -> Optional[float]:
    v = [r for r in rets if r is not None]
    return None if not v else sum(1 for r in v if r > 0) / len(v)


# ───────────────────────────── placebos ─────────────────────────────

def shuffled_score_map(scores: Dict[Tuple[date, str], Dict[str, float]], rng: random.Random
                       ) -> Dict[Tuple[date, str], Dict[str, float]]:
    """Permute score cross-sections across days, keeping each (day, slot) cross-section intact.

    scores: (day, slot) -> {symbol: score}. The cross-section at (d, slot) is replaced by the one
    from (perm(d), slot) when that exists; otherwise the slot keeps its own (so it stays unshuffled
    only when no donor day has that slot, which the caller can count).
    """
    days = sorted({d for d, _ in scores})
    donors = days[:]
    rng.shuffle(donors)
    perm = dict(zip(days, donors))
    out: Dict[Tuple[date, str], Dict[str, float]] = {}
    for (d, slot), cs in scores.items():
        out[(d, slot)] = scores.get((perm[d], slot), cs)
    return out


def shuffle_placebo(scores: Dict[Tuple[date, str], Dict[str, float]],
                    rets: Dict[Tuple[date, str], Dict[str, Optional[float]]],
                    horizon: str, n_perm: int, seed: int = 117) -> Dict[str, Any]:
    """t-stat distribution of the daily cross-sectional rank IC under shuffled scores."""
    lag = HORIZON_LAG_DAYS.get(horizon, 1)

    def tstat(sc_map) -> Optional[float]:
        obs = []
        for (d, slot), rmap in rets.items():
            cs = sc_map.get((d, slot)) or {}
            for sym, r in rmap.items():
                if sym in cs:
                    obs.append((d, (d, slot), cs[sym], r))
        series, _ = xs_rank_ic_by_day(obs)
        return nw_tstat(series, lag)

    real = tstat(scores)
    rng = random.Random(seed)
    ts = [t for t in (tstat(shuffled_score_map(scores, rng)) for _ in range(n_perm)) if t is not None]
    return {"horizon": horizon, "real_t": real, "n_perm": len(ts),
            "first_t": ts[0] if ts else None,
            "reject_rate": (sum(1 for t in ts if abs(t) >= 2.0) / len(ts)) if ts else None}


def random_entry_placebo(trades: Sequence[Dict[str, Any]], bars_by_sym: Dict[str, Bars], n_draws: int,
                         cost_rt_pct: float, seed: int = 117) -> Dict[str, Any]:
    """Same symbol mix and exit rules, entry bar drawn at random from that symbol's bars.

    trades: dicts with symbol, dir, lev, hold, stop, tp, entry_lo/entry_hi (bar index range).
    Returns the distribution of mean net pnl across draws.
    """
    rng = random.Random(seed)
    means: List[float] = []
    for _ in range(n_draws):
        pn = []
        for t in trades:
            b = bars_by_sym.get(t["symbol"])
            if b is None:
                continue
            lo, hi = t["entry_lo"], min(t["entry_hi"], len(b) - 1)
            if hi < lo:
                continue
            i = rng.randint(lo, hi)
            _, p, _, _ = simulate_exit(b, i, t["dir"], t["lev"], t["hold"], t["stop"], t["tp"])
            pn.append(net_pnl(p, t["lev"], cost_rt_pct))
        if pn:
            means.append(sum(pn) / len(pn))
    means.sort()
    return {"n_draws": len(means), "mean": (sum(means) / len(means)) if means else None,
            "p95": means[int(0.95 * (len(means) - 1))] if means else None, "draws": means}


def percentile_of(draws: Sequence[float], value: float) -> Optional[float]:
    if not draws:
        return None
    return sum(1 for d in draws if d < value) / len(draws)


# ───────────────────────────── article availability ─────────────────────────────

def _fmt_db(ts: datetime) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")
