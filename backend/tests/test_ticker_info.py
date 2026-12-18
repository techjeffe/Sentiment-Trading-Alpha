"""get_company_name must not turn a transient lookup failure into a stored name."""

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services import ticker_info


def test_failed_lookup_returns_none_and_is_not_cached(monkeypatch):
    ticker_info._cache.clear()
    calls = {"n": 0}

    def flaky(symbol):
        calls["n"] += 1
        return None if calls["n"] == 1 else "Acme Corp"

    monkeypatch.setattr(ticker_info, "_fetch", flaky)
    assert ticker_info.get_company_name("ACME") is None      # failure: no name, not cached
    assert ticker_info.get_company_name("ACME") == "Acme Corp"  # retried, now resolved
    assert ticker_info.get_company_name("ACME") == "Acme Corp"  # cached
    assert calls["n"] == 2
