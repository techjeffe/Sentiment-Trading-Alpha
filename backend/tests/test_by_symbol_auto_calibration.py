"""Tests for issue #114 follow-up: automatic by_symbol entry-threshold
calibration from trailing realized paper-trade results."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

sys.path.append(str(Path(__file__).resolve().parents[1]))

from config.logic_loader import LOGIC as _L
from database.models import AppConfig, Base, PaperTrade
from services.feedback_analysis import (
    compute_auto_by_symbol,
    update_symbol_entry_thresholds,
)

AUTO = {"enabled": True, "min_trades": 20, "window_days": 90, "step": 0.05,
        "max_threshold": 0.65, "relax_profit_factor": 1.25}


def _stats(trades, wins_pnl, losses_pnl):
    return {
        "trades": trades,
        "total_pnl": wins_pnl - losses_pnl,
        "profit_factor": round(wins_pnl / losses_pnl, 3) if losses_pnl > 0 else None,
    }


# ── Pure rule ──────────────────────────────────────────────────────────────


def test_negative_edge_symbol_raises_threshold():
    stats = {"SPCX": _stats(30, 5.0, 25.0)}  # pf 0.2, negative total
    out = compute_auto_by_symbol(stats, AUTO, 0.42, current_map={})
    assert out["SPCX"] == pytest.approx(0.47)


def test_strong_symbol_steps_down_to_normal_and_is_dropped():
    stats = {"SPY": _stats(40, 30.0, 10.0)}  # pf 3.0
    out = compute_auto_by_symbol(stats, AUTO, 0.42, current_map={"SPY": 0.47})
    assert "SPY" not in out  # 0.47 - 0.05 = 0.42 == normal -> key dropped


def test_middle_band_keeps_current_value():
    stats = {"QQQ": _stats(21, 11.0, 10.0)}  # pf 1.1, positive total -> middle band
    out = compute_auto_by_symbol(stats, AUTO, 0.42, current_map={"QQQ": 0.5})
    assert out["QQQ"] == pytest.approx(0.5)


def test_zero_total_pnl_counts_as_negative_edge():
    stats = {"QQQ": _stats(30, 12.0, 12.0)}  # pf 1.0, total 0
    out = compute_auto_by_symbol(stats, AUTO, 0.42, current_map={"QQQ": 0.5})
    assert out["QQQ"] == pytest.approx(0.55)


def test_min_trades_gate_prevents_calibration():
    stats = {"NEW": _stats(5, 10.0, 0.0)}
    out = compute_auto_by_symbol(stats, AUTO, 0.42, current_map={})
    assert "NEW" not in out


def test_cap_at_max_threshold():
    stats = {"BAD": _stats(25, 0.0, 10.0)}  # pf 0
    out = compute_auto_by_symbol(stats, AUTO, 0.42, current_map={"BAD": 0.63})
    assert out["BAD"] == pytest.approx(0.65)


# ── End-to-end: DB stats -> LOGIC mutation -> persisted file ──────────────


@pytest.fixture()
def db_session():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    try:
        yield session
    finally:
        session.close()


def _seed_trades(db, symbol, n_wins, win_pnl, n_losses, loss_pnl, days_ago=10):
    now = datetime.now(timezone.utc)
    for i in range(n_wins):
        db.add(PaperTrade(
            underlying=symbol, execution_ticker=symbol, signal_type="LONG", leverage="1x",
            amount=100.0, shares=1.0, entry_price=100.0, exit_price=100.0 + win_pnl / n_wins if n_wins else 100.0,
            entered_at=now - timedelta(days=days_ago), exited_at=now - timedelta(days=days_ago),
            realized_pnl=win_pnl / n_wins if n_wins else 0.0,
        ))
    for i in range(n_losses):
        db.add(PaperTrade(
            underlying=symbol, execution_ticker=symbol, signal_type="LONG", leverage="1x",
            amount=100.0, shares=1.0, entry_price=100.0, exit_price=100.0,
            entered_at=now - timedelta(days=days_ago), exited_at=now - timedelta(days=days_ago),
            realized_pnl=-(loss_pnl / n_losses) if n_losses else 0.0,
        ))


def test_update_symbol_entry_thresholds_end_to_end(db_session, tmp_path):
    _seed_trades(db_session, "SPCX", 5, 2.0, 25, 20.0)   # negative edge
    _seed_trades(db_session, "SPY", 30, 25.0, 5, 5.0)    # pf 5.0 -> relax
    db_session.commit()

    cfg_file = tmp_path / "logic_config.json"
    cfg_file.write_text(json.dumps({"entry_thresholds": {"normal": 0.42, "by_symbol": {}, "by_symbol_auto": AUTO}}), encoding="utf-8")

    # Patch the in-memory singleton for the duration of the test.
    orig_auto = _L["entry_thresholds"].get("by_symbol_auto")
    orig_map = dict(_L["entry_thresholds"].get("by_symbol") or {})
    _L["entry_thresholds"]["by_symbol_auto"] = AUTO
    _L["entry_thresholds"]["by_symbol"] = {}  # start from an empty calibration
    try:
        result = update_symbol_entry_thresholds(db_session, config_path=cfg_file)
        assert result["enabled"] is True
        assert result["updated"].get("SPCX") == pytest.approx(0.47)
        assert "SPY" not in result["updated"]

        # In-memory LOGIC mutated (live servers see it immediately).
        assert _L["entry_thresholds"]["by_symbol"].get("SPCX") == pytest.approx(0.47)

        # Persisted to disk for restarts.
        persisted = json.loads(cfg_file.read_text(encoding="utf-8"))
        assert persisted["entry_thresholds"]["by_symbol"].get("SPCX") == pytest.approx(0.47)
    finally:
        _L["entry_thresholds"]["by_symbol_auto"] = orig_auto
        _L["entry_thresholds"]["by_symbol"] = orig_map


def test_symbols_without_fresh_evidence_keep_their_seeds(db_session, tmp_path):
    """Regression: an empty 90d window must NOT wipe hand-seeded overrides."""
    _seed_trades(db_session, "SPCX", 5, 2.0, 25, 20.0)  # only SPCX has fresh evidence
    db_session.commit()
    cfg_file = tmp_path / "logic_config.json"
    cfg_file.write_text(json.dumps({"entry_thresholds": {"normal": 0.42, "by_symbol": {}, "by_symbol_auto": AUTO}}), encoding="utf-8")

    orig_auto = _L["entry_thresholds"].get("by_symbol_auto")
    orig_map = dict(_L["entry_thresholds"].get("by_symbol") or {})
    _L["entry_thresholds"]["by_symbol_auto"] = AUTO
    _L["entry_thresholds"]["by_symbol"] = {"QQQ": 0.45, "NVDA": 0.45}  # stale-evidence seeds
    try:
        result = update_symbol_entry_thresholds(db_session, config_path=cfg_file)
        # Stale seeds survive; only the symbol with fresh evidence is calibrated.
        assert _L["entry_thresholds"]["by_symbol"].get("QQQ") == 0.45
        assert _L["entry_thresholds"]["by_symbol"].get("NVDA") == 0.45
        assert _L["entry_thresholds"]["by_symbol"].get("SPCX") == pytest.approx(0.47)
        assert result["removed"] == []
    finally:
        _L["entry_thresholds"]["by_symbol_auto"] = orig_auto
        _L["entry_thresholds"]["by_symbol"] = orig_map


def test_disabled_auto_is_noop(db_session, tmp_path):
    _seed_trades(db_session, "SPCX", 0, 0.0, 25, 25.0)
    db_session.commit()
    cfg_file = tmp_path / "logic_config.json"
    cfg_file.write_text(json.dumps({"entry_thresholds": {"normal": 0.42, "by_symbol": {}, "by_symbol_auto": {**AUTO, "enabled": False}}}), encoding="utf-8")

    orig_auto = _L["entry_thresholds"].get("by_symbol_auto")
    orig_map = dict(_L["entry_thresholds"].get("by_symbol") or {})
    _L["entry_thresholds"]["by_symbol_auto"] = {**AUTO, "enabled": False}
    try:
        result = update_symbol_entry_thresholds(db_session, config_path=cfg_file)
        assert result["enabled"] is False
        assert result["updated"] == {}
    finally:
        _L["entry_thresholds"]["by_symbol_auto"] = orig_auto
        _L["entry_thresholds"]["by_symbol"] = orig_map