"""Env vars seed settings; Admin UI values win (#107)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.app_config import _apply_env_overrides


class _Db:
    def add(self, *_): pass
    def commit(self): pass
    def refresh(self, *_): pass


def _cfg(**kw):
    base = dict(
        inference_backend="ollama",
        cloud_provider="openrouter",
        openai_base_url="https://api.openai.com/v1",
        openai_model="gpt-4o-mini",
        ollama_url="http://localhost:11434/api/generate",
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _env(monkeypatch):
    monkeypatch.setenv("OPENAI_MODEL", "deepseek/env-model")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://openrouter.ai/api/v1")
    monkeypatch.setenv("OLLAMA_URL", "http://host.docker.internal:11434/api/generate")
    monkeypatch.setenv("INFERENCE_BACKEND", "openai")


def test_env_seeds_defaults(monkeypatch):
    _env(monkeypatch)
    c = _cfg()
    assert _apply_env_overrides(c, _Db()) is True
    assert c.openai_model == "deepseek/env-model"
    assert "openrouter.ai" in c.openai_base_url
    assert c.ollama_url == "http://host.docker.internal:11434/api/generate"
    assert c.inference_backend == "openai"


def test_ui_saved_values_win_over_env(monkeypatch):
    _env(monkeypatch)
    c = _cfg(
        inference_backend="vllm",
        openai_model="anthropic/claude-mine",
        openai_base_url="https://example.com/v1",
        ollama_url="http://10.0.0.5:11434/api/generate",
    )
    assert _apply_env_overrides(c, _Db()) is False
    assert c.openai_model == "anthropic/claude-mine"
    assert c.openai_base_url == "https://example.com/v1"
    assert c.ollama_url == "http://10.0.0.5:11434/api/generate"
    assert c.inference_backend == "vllm"


def test_no_env_changes_nothing(monkeypatch):
    for k in ("OPENAI_MODEL", "OPENAI_BASE_URL", "OLLAMA_URL", "INFERENCE_BACKEND"):
        monkeypatch.delenv(k, raising=False)
    c = _cfg()
    assert _apply_env_overrides(c, _Db()) is False
