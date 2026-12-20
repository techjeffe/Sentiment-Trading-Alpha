"""vllm backend must request structured output in a form both vLLM and llama.cpp honour."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.sentiment.engine import SentimentEngine  # noqa: E402


def _post_payload(**kwargs):
    eng = SentimentEngine(model_name="m")
    resp = MagicMock()
    resp.json.return_value = {"choices": [{"text": "{}"}]}
    resp.raise_for_status.return_value = None
    eng.session = MagicMock()
    eng.session.post.return_value = resp
    eng._call_vllm_sync("p", **kwargs)
    return eng.session.post.call_args.kwargs["json"]


def test_schema_is_sent_as_guided_json_and_json_schema():
    schema = {"type": "object", "properties": {"a": {"type": "string"}}}
    p = _post_payload(response_schema=schema)
    assert p["guided_json"] == schema and p["json_schema"] == schema


def test_force_json_sends_generic_object_schema():
    p = _post_payload(force_json=True)
    assert p["response_format"] == {"type": "json_object"} and p["json_schema"] == {"type": "object"}


def test_plain_request_has_no_schema_fields():
    p = _post_payload()
    assert "json_schema" not in p and "guided_json" not in p and "response_format" not in p
