"""Status probe must only ever call the configured model (#105: aion-labs/aion-2.0)."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services import openai_client as oc


class _Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body or {}
        self.text = ""

    def json(self):
        return self._body

    def raise_for_status(self):
        pass


def _install(monkeypatch):
    posts = []
    monkeypatch.setattr(oc, "_validate_base_url", lambda u: u)
    monkeypatch.setattr(
        oc.requests, "get",
        lambda *a, **k: _Resp(200, {"data": [{"id": "aion-labs/aion-2.0"}, {"id": "z/other"}]}),
    )

    def fake_post(url, json=None, **k):
        posts.append(json["model"])
        return _Resp(200)

    monkeypatch.setattr(oc.requests, "post", fake_post)
    oc._INFERENCE_PROBE_CACHE.clear()
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    return posts


def test_probe_uses_configured_model_not_catalog_first(monkeypatch):
    posts = _install(monkeypatch)
    out = oc.get_openai_status("k1", "https://openrouter.ai/api", model="deepseek/mine")
    assert posts == ["deepseek/mine"]
    assert out["inference_tested"] is True


def test_no_configured_model_skips_probe(monkeypatch):
    posts = _install(monkeypatch)
    out = oc.get_openai_status("k2", "https://openrouter.ai/api")
    assert posts == []
    assert out["inference_tested"] is False and out["inference_error"] == ""


def test_probe_result_is_cached(monkeypatch):
    posts = _install(monkeypatch)
    for _ in range(3):
        oc.get_openai_status("k3", "https://openrouter.ai/api", model="deepseek/mine")
    assert posts == ["deepseek/mine"]  # one billable call, not three
