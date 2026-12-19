"""Local (Ollama) models must be listed even when the saved backend is cloud (#109)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parents[1]))

from routers import config as cfg


def _config(backend):
    return SimpleNamespace(
        inference_backend=backend,
        ollama_url="http://host.docker.internal:11434/api/generate",
        openai_base_url="https://openrouter.ai/api",
        cloud_provider="openrouter",
    )


def test_ollama_models_listed_when_saved_backend_is_openai(monkeypatch):
    seen = {}

    def fake_status(timeout=3, ollama_url=None):
        seen["url"] = ollama_url
        return {"available_models": ["llama3.2:3b", "qwen3:9b"]}

    monkeypatch.setattr(cfg, "get_ollama_status", fake_status)
    monkeypatch.setattr(cfg, "get_cloud_api_key", lambda p: "")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    out = cfg._fetch_models_from_backends(_config("openai"))
    assert out["local_models"] == ["llama3.2:3b", "qwen3:9b"]
    assert seen["url"] == "http://host.docker.internal:11434/api/generate"


def test_unreachable_ollama_gives_empty_not_error(monkeypatch):
    def boom(**kw):
        raise ConnectionError("down")

    monkeypatch.setattr(cfg, "get_ollama_status", boom)
    monkeypatch.setattr(cfg, "get_cloud_api_key", lambda p: "")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert cfg._fetch_models_from_backends(_config("openai"))["local_models"] == []
