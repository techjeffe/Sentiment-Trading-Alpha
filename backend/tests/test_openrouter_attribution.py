"""OpenRouter app-attribution headers (#101)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.openai_client import _auth_headers


def test_openrouter_gets_app_attribution():
    h = _auth_headers("k", "https://openrouter.ai/api", json_body=True)
    assert h["X-Title"] == "Sentiment Trading Alpha"
    assert h["HTTP-Referer"].startswith("https://")
    assert h["Authorization"] == "Bearer k"
    assert h["Content-Type"] == "application/json"


def test_other_providers_do_not_get_attribution():
    h = _auth_headers("k", "https://api.openai.com")
    assert "X-Title" not in h and "HTTP-Referer" not in h


def test_lookalike_host_is_not_openrouter():
    h = _auth_headers("k", "https://openrouter.ai.evil.example")
    assert "X-Title" not in h
