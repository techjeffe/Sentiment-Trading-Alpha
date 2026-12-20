"""Regression tests for archive-replay validity (issue #117 Part B). Synthetic bars only."""

from __future__ import annotations

import random
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[1] / "scripts"))

import replay_lib as rl  # noqa: E402
from replay_lib import NY, Bars  # noqa: E402


def mk_bars(days, hours=(10, 11, 12, 13, 14, 15), px=100.0, spec=None):
    """Hourly bars on the given dates. spec: {(date, hour): (o,h,l,c)} overrides flat bars at px."""
    ts, o, h, l, c = [], [], [], [], []
    for d in days:
        for hr in hours:
            t = datetime(d.year, d.month, d.day, hr, 0, tzinfo=NY)
            ov, hv, lv, cv = (spec or {}).get((d, hr), (px, px, px, px))
            ts.append(t); o.append(ov); h.append(hv); l.append(lv); c.append(cv)
    return Bars(ts, o, h, l, c)


MON, TUE, WED, THU, FRI = (date(2026, 6, 15 + i) for i in range(5))
NEXT_MON = date(2026, 6, 22)
SESS = [MON, TUE, WED, THU, FRI, NEXT_MON, date(2026, 6, 23), date(2026, 6, 24)]


def at(d, hr):
    return datetime(d.year, d.month, d.day, hr, 0, tzinfo=NY)


# ── pre-listing prices ──
def test_pre_listing_decision_is_skipped():
    spcx = mk_bars([FRI, NEXT_MON])           # first-ever bar is Friday
    assert rl.entry_index(spcx, at(MON, 10), SESS) is None   # old code priced this at Friday's open
    assert rl.entry_index(spcx, at(TUE, 14), SESS) is None


def test_entry_allowed_same_or_next_session():
    b = mk_bars([FRI, NEXT_MON])
    assert rl.entry_index(b, at(FRI, 10), SESS) == 0                    # same session
    assert rl.entry_index(b, at(THU, 14), SESS) == 0                    # next session (Fri)
    assert rl.entry_index(b, at(date(2026, 6, 20), 10), SESS) is not None  # Saturday -> Monday
    assert rl.entry_index(b, at(WED, 10), SESS) is None                 # two sessions early


# ── horizons use sessions ──
def test_session_horizons_cross_weekend():
    # price = 100 on Fri, 110 on Mon (next session), 130 on following Mon
    spec = {}
    for hr in (10, 11, 12, 13, 14, 15):
        spec[(NEXT_MON, hr)] = (110, 110, 110, 110)
        spec[(date(2026, 6, 23), hr)] = (120, 120, 120, 120)
        spec[(date(2026, 6, 24), hr)] = (130, 130, 130, 130)
    b = mk_bars([THU, FRI, NEXT_MON, date(2026, 6, 23), date(2026, 6, 24)], spec=spec)
    sessions = rl.market_sessions([b])
    i = rl.entry_index(b, at(FRI, 10), sessions)
    f = rl.forward_returns(b, sessions, i)
    assert f["1d"] == pytest.approx(10.0)    # next SESSION (Mon), not Sat/Sun calendar hours
    assert f["3d"] == pytest.approx(30.0)    # 3 sessions later (Wed 24th), not 72 calendar hours
    assert f["1w"] is None                   # 5 sessions later has no data


def test_hour_horizon_not_priced_across_far_gap():
    b = mk_bars([MON, FRI])
    sessions = [MON, TUE, WED, THU, FRI]
    i = rl.entry_index(b, at(MON, 15), sessions)
    assert rl.forward_returns(b, sessions, i)["4h"] is None   # next bar is Friday, not same/next session


# ── exits ──
def test_stop_fills_at_gap_open_not_stop_level():
    # long 1x, stop 2%: entry 100, next bar opens 90 (gap through 98)
    spec = {(MON, 11): (90, 91, 89, 90)}
    b = mk_bars([MON], spec=spec)
    xi, pnl, reason, px = rl.simulate_exit(b, 0, 1, 1.0, 5, 2.0, 0)
    assert reason == "stop" and xi == 1
    assert px == 90 and pnl == pytest.approx(-10.0)          # old code: -2.0


def test_stop_without_gap_fills_at_stop_level():
    spec = {(MON, 11): (99.5, 100, 97, 98)}
    b = mk_bars([MON], spec=spec)
    _, pnl, reason, px = rl.simulate_exit(b, 0, 1, 1.0, 5, 2.0, 0)
    assert reason == "stop" and px == pytest.approx(98.0) and pnl == pytest.approx(-2.0)


def test_short_stop_gap():
    spec = {(MON, 11): (110, 111, 109, 110)}
    b = mk_bars([MON], spec=spec)
    _, pnl, reason, px = rl.simulate_exit(b, 0, -1, 1.0, 5, 2.0, 0)
    assert reason == "stop" and px == 110 and pnl == pytest.approx(-10.0)


def test_entry_bar_high_low_are_included():
    # entry bar itself trades down through the stop after the open
    spec = {(MON, 10): (100, 100.5, 95, 99)}
    b = mk_bars([MON], spec=spec)
    xi, pnl, reason, _ = rl.simulate_exit(b, 0, 1, 1.0, 5, 2.0, 0)
    assert xi == 0 and reason == "stop" and pnl == pytest.approx(-2.0)   # old code skipped the entry bar


def test_entry_bar_take_profit():
    spec = {(MON, 10): (100, 104, 99.9, 103)}
    b = mk_bars([MON], spec=spec)
    xi, pnl, reason, _ = rl.simulate_exit(b, 0, 1, 1.0, 5, 0, 3.0)
    assert xi == 0 and reason == "take_profit" and pnl == pytest.approx(3.0)


def test_leveraged_stop_is_in_capital_terms():
    spec = {(MON, 11): (100, 100, 99, 99.5)}   # -1% underlying
    b = mk_bars([MON], spec=spec)
    _, pnl, reason, _ = rl.simulate_exit(b, 0, 1, 2.0, 5, 2.0, 0)   # 2x, stop 2% of capital == 1% move
    assert reason == "stop" and pnl == pytest.approx(-2.0)


# ── ledger: flips and chronology ──
def _dec(led, b, step, hr, action, d=MON, hold=48, stop=0, tp=0):
    i = rl.entry_index(b, at(d, hr), rl.market_sessions([b]))
    return led.on_decision("AAA", step, b, i, action, "1x", hold, stop, tp, 0.5, 0.6)


def test_flip_rewrites_existing_trade_without_double_count():
    spec = {(TUE, 10): (105, 105, 105, 105), (TUE, 11): (105, 105, 105, 105)}
    b = mk_bars([MON, TUE, WED], spec=spec)
    led = rl.Ledger()
    ev1 = _dec(led, b, "s1", 10, "BUY", MON)
    assert [e[0] for e in ev1] == ["insert"]
    ev2 = _dec(led, b, "s2", 10, "SELL", TUE)
    ops = [e[0] for e in ev2]
    assert ops == ["update", "insert"]
    first = ev2[0][1]
    assert first is led.trades[0] and first["exit_reason"] == "flip"
    assert first["pnl_pct"] == pytest.approx(5.0)
    assert len(led.trades) == 2                      # one row per trade, not three
    # net P&L of the long is counted once
    assert sum(t["pnl_pct"] for t in led.trades if t["direction"] == "LONG") == pytest.approx(5.0)


def test_same_direction_decision_does_not_stack():
    b = mk_bars([MON, TUE])
    led = rl.Ledger()
    _dec(led, b, "s1", 10, "BUY", MON)
    assert _dec(led, b, "s2", 14, "BUY", MON) == []
    assert len(led.trades) == 1


def test_position_reopens_after_exit():
    b = mk_bars([MON, TUE])
    led = rl.Ledger()
    _dec(led, b, "s1", 10, "BUY", MON, hold=2)      # exits ~12:00
    assert [e[0] for e in _dec(led, b, "s2", 14, "BUY", MON)] == ["insert"]


def test_restore_open_positions_blocks_overlap_on_resume():
    b = mk_bars([MON, TUE])
    first = rl.Ledger()
    _dec(first, b, "s1", 10, "BUY", MON, hold=48)
    saved = [dict(t) for t in first.trades]
    resumed = rl.Ledger()
    assert resumed.restore(saved, at(MON, 14)) == 1
    assert _dec(resumed, b, "s2", 14, "BUY", MON) == []     # was a second overlapping trade before
    assert len(resumed.trades) == 0


# ── look-ahead ──
def _article_db(path, rows):
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE scraped_articles (id INTEGER PRIMARY KEY, source TEXT, url TEXT, title TEXT, "
              "summary TEXT, full_content TEXT, published_at DATETIME, discovered_at DATETIME)")
    for r in rows:
        c.execute("INSERT INTO scraped_articles (id,source,url,title,summary,full_content,published_at,discovered_at) "
                  "VALUES (?,?,?,?,?,?,?,?)", r)
    c.commit()
    c.close()


def test_load_articles_excludes_not_yet_discovered(tmp_path):
    import seed_from_archive as sfa
    db = tmp_path / "live.db"
    _article_db(db, [
        (1, "s", "u1", "seen", "", "", "2026-06-15 13:00:00.000000", "2026-06-15 13:05:00.000000"),
        (2, "s", "u2", "late", "", "", "2026-06-15 13:50:00.000000", "2026-06-15 15:30:00.000000"),  # found after 14:00 UTC? decision 14:00
        (3, "s", "u3", "null", "", "", "2026-06-15 12:00:00.000000", None),
    ])
    start = datetime(2026, 6, 14, 14, 0, tzinfo=timezone.utc)
    end = datetime(2026, 6, 15, 14, 0, tzinfo=timezone.utc)
    posts = sfa.load_articles(start, end, db_path=db)
    ids = {p.id for p in posts}
    assert ids == {1, 3}                      # id 2 was published before decision time but not yet discovered
    by_id = {p.id: p for p in posts}
    assert by_id[1].discovered_at == datetime(2026, 6, 15, 13, 5, tzinfo=timezone.utc)   # real discovery time
    assert by_id[3].discovered_at == datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)   # NULL falls back to published


# ── statistics ──
def test_newey_west_tstat_inflates_se_for_autocorrelated_series():
    rng = random.Random(1)
    x, e = [], 0.0
    for _ in range(300):
        e = 0.8 * e + rng.gauss(0, 1)
        x.append(e + 0.2)
    t_plain = rl.nw_tstat(x, lag=0)
    t_nw = rl.nw_tstat(x, lag=5)
    assert abs(t_nw) < abs(t_plain)


def test_day_clustered_tstat_uses_days_not_observations():
    vals = [1.0, 1.1, 0.9, 1.0, -1.0, -1.1]
    days = ["a", "a", "a", "a", "b", "b"]
    t_clustered = rl.day_clustered_tstat(vals, days + [])  # only 2 days -> undefined
    assert t_clustered is None
    vals2 = [1, 1, 1, 1, 2, 2, 0, 0, 1, 1]
    days2 = ["a"] * 4 + ["b"] * 2 + ["c"] * 2 + ["d"] * 2
    assert rl.day_clustered_tstat(vals2, days2) is not None


def test_cross_sectional_ic_is_per_timestamp_not_per_symbol():
    # Each step: scores perfectly rank returns -> IC=+1 per step, regardless of level shifts across days
    obs = []
    for k, d in enumerate([date(2026, 6, 15 + i) for i in range(5)]):
        for s, (sc, r) in enumerate([(0.1, 1.0 + k), (0.2, 2.0 + k), (0.3, 3.0 + k), (0.4, 4.0 + k), (0.5, 5.0 + k)]):
            obs.append((d, (d, "10:00"), sc, r))
    series, days = rl.xs_rank_ic_by_day(obs)
    assert len(series) == 5 and all(v == pytest.approx(1.0) for v in series)


def test_cross_sectional_ic_needs_enough_names():
    obs = [(MON, "s", 0.1, 1.0), (MON, "s", 0.2, 2.0)]
    series, _ = rl.xs_rank_ic_by_day(obs, min_names=5)
    assert series == []


def test_base_rate():
    assert rl.base_rate([1, -1, 2, None, -3]) == pytest.approx(0.5)


def test_costs_scale_with_leverage_and_multiplier():
    assert rl.net_pnl(1.0, 2.0, 0.10) == pytest.approx(0.8)
    assert rl.net_pnl(1.0, 2.0, 0.10, mult=2.0) == pytest.approx(0.6)


def test_beta_uses_only_prior_data():
    days = [date(2026, 5, 1) + timedelta(days=i) for i in range(80)]
    bench = [(d, 100 * (1.01 ** i)) for i, d in enumerate(days)]
    sym = [(d, 50 * (1.02 ** i) if i < 70 else 1.0) for i, d in enumerate(days)]   # garbage after day 70
    b1 = rl.beta_asof(sym, bench, days[60])
    b2 = rl.beta_asof(sym, bench, days[60])
    assert b1 == b2 and b1 is not None
    # Poisoning data on/after the decision date must not change beta
    sym_poison = [(d, c if i < 60 else 1e9) for i, (d, c) in enumerate(sym)]
    assert rl.beta_asof(sym_poison, bench, days[60]) == pytest.approx(b1)


def test_adjusted_return():
    assert rl.adjust_returns(3.0, 2.0, 1.5) == pytest.approx(0.0)
    assert rl.adjust_returns(3.0, None, 1.5) is None


# ── placebos ──
def test_shuffled_score_placebo_has_no_signal_even_when_real_signal_exists():
    rng = random.Random(7)
    syms = list("ABCDEFGH")
    scores, rets = {}, {}
    for k in range(60):
        d = date(2026, 3, 1) + timedelta(days=k)
        sc = {s: rng.gauss(0, 1) for s in syms}
        scores[(d, "10:00")] = sc
        rets[(d, "10:00")] = {s: 0.8 * sc[s] + rng.gauss(0, 1) for s in syms}   # genuine signal
    res = rl.shuffle_placebo(scores, rets, "1d", n_perm=200)
    assert res["real_t"] > 4                    # real signal is detected
    assert res["reject_rate"] < 0.15            # shuffling destroys it (nominal ~5%)


def test_shuffle_keeps_cross_section_intact():
    scores = {(date(2026, 3, 1 + i), "10:00"): {"A": float(i), "B": float(i) + 0.5} for i in range(10)}
    out = rl.shuffled_score_map(scores, random.Random(3))
    for cs in out.values():
        assert cs["B"] - cs["A"] == pytest.approx(0.5)     # a day's cross-section moves as a unit


def test_random_entry_placebo_is_reproducible_and_runs():
    b = mk_bars([MON, TUE, WED, THU, FRI])
    trades = [dict(symbol="AAA", dir=1, lev=1.0, hold=2, stop=2.0, tp=3.0, entry_lo=0, entry_hi=len(b) - 1)]
    r1 = rl.random_entry_placebo(trades, {"AAA": b}, 50, 0.1, seed=5)
    r2 = rl.random_entry_placebo(trades, {"AAA": b}, 50, 0.1, seed=5)
    assert r1["n_draws"] == 50 and r1["draws"] == r2["draws"]
    assert r1["mean"] == pytest.approx(-0.1)    # flat prices: only cost remains
