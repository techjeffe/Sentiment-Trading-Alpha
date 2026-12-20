"""
Ticker → company name resolution with a small in-process cache.

Used by the trade list so users see "Taiwan Semiconductor Manufacturing" next
to "TSM" without clicking anywhere. Falls back to the symbol itself when
neither the DB nor yfinance knows the name.
"""

import threading
from typing import Optional

_cache: dict = {}
_cache_lock = threading.Lock()


def get_company_name(symbol: str) -> Optional[str]:
    """Return the company name for a symbol, or None if it can't be resolved.

    Failures are NOT cached or persisted by callers, so a transient yfinance
    error/rate-limit is retried later instead of storing the ticker as the name.
    """
    sym = str(symbol or "").upper().strip()
    if not sym:
        return None
    with _cache_lock:
        if sym in _cache:
            return _cache[sym]
    name = _fetch(sym)
    if name:
        with _cache_lock:
            _cache[sym] = name
    return name


_profile_cache: dict = {}


def get_business_description(symbol: str) -> Optional[str]:
    """One-line business description (first sentence of the yfinance summary), or None."""
    sym = str(symbol or "").upper().strip()
    if not sym:
        return None
    with _cache_lock:
        if sym in _profile_cache:
            return _profile_cache[sym]
    desc: Optional[str] = None
    try:
        import yfinance as yf
        summary = str((yf.Ticker(sym).info or {}).get("longBusinessSummary") or "").strip()
        if summary:
            first = summary.split(". ")[0].strip()
            desc = (first if first.endswith(".") else first + ".")[:240]
    except Exception:
        desc = None
    if desc:
        with _cache_lock:
            _profile_cache[sym] = desc
    return desc


def _fetch(symbol: str) -> Optional[str]:
    try:
        import yfinance as yf
        info = yf.Ticker(symbol).info or {}
        name = str(info.get("longName") or info.get("shortName") or "").strip()
        if name:
            return name
    except Exception:
        pass
    return None
