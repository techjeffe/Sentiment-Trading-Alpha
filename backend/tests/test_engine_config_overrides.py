"""Bare SentimentEngines (term generation, red team) must honour admin LLM settings (#139)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.sentiment.engine import SentimentEngine, engine_overrides_from_config  # noqa: E402
from services import symbol_proxy_terms as spt  # noqa: E402


def _cfg(**kw):
    base = dict(inference_backend="omlx", ollama_url="", vllm_url="http://h:8082",
                openai_base_url="http://mac:8000/v1", openai_model="", cloud_provider="custom")
    base.update(kw)
    return SimpleNamespace(**base)


def test_overrides_come_from_config_and_pin_backend():
    SentimentEngine.set_backend("ollama")
    o = engine_overrides_from_config(_cfg())
    assert o == {"vllm_url": "http://h:8082", "openai_base_url": "http://mac:8000/v1", "cloud_provider": "custom"}
    assert SentimentEngine.INFERENCE_BACKEND == "omlx"


def test_engine_uses_overridden_base_url():
    SentimentEngine.set_backend("omlx")
    eng = SentimentEngine(model_name="m", overrides=engine_overrides_from_config(_cfg()))
    assert eng.OPENAI_BASE_URL == "http://mac:8000/v1"


def test_none_config_is_empty():
    assert engine_overrides_from_config(None) == {}


def test_placeholder_terms_are_rejected():
    assert spt._normalize_terms(["...", "  ", "--", "Inhibrx", "inhibrx", "alpha-1"]) == ["inhibrx", "alpha-1"]


def test_generate_passes_overrides_to_engine(monkeypatch):
    seen = {}

    class FakeEngine:
        def __init__(self, model_name=None, overrides=None, **kw):
            seen["overrides"] = overrides

        async def _generate_symbol_terms(self, sym, model, company_name="", description=""):
            return {"identity_terms": ["inhibrx"], "context_terms": ["biologic"], "mode": "llm"}

    monkeypatch.setattr(spt, "SentimentEngine", FakeEngine)
    monkeypatch.setattr(spt, "TICKER_PROXY_MAP", {})
    r = asyncio.run(spt.generate_proxy_terms_for_symbol(
        symbol="INBX", model_name="m", company_name="Inhibrx Biosciences, Inc.",
        engine_overrides={"openai_base_url": "http://mac:8000/v1"},
    ))
    assert seen["overrides"] == {"openai_base_url": "http://mac:8000/v1"}
    assert r["terms"] == ["biologic"]
