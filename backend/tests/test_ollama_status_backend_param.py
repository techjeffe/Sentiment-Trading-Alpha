"""/ollama/status tests the requested local backend, not the saved cloud one (#111)."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parents[1]))

from routers import analysis


def _run(backend, saved, monkeypatch):
    seen = {}
    monkeypatch.setattr(analysis, "get_or_create_app_config", lambda db: SimpleNamespace(inference_backend=saved))
    monkeypatch.setattr(analysis, "get_llm_backend_status", lambda backend, **k: seen.setdefault("b", backend) and {"reachable": True})
    asyncio.run(analysis.get_ollama_runtime_status(backend=backend, db=None))
    return seen["b"]


def test_requested_local_backend_wins_over_saved_cloud(monkeypatch):
    assert _run("ollama", "openai", monkeypatch) == "ollama"


def test_invalid_or_missing_backend_falls_back_to_saved(monkeypatch):
    assert _run(None, "openai", monkeypatch) == "openai"
    assert _run("http://evil.example", "ollama", monkeypatch) == "ollama"
