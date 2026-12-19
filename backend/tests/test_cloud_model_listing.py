"""Cloud model listing must work independent of the local inference backend (#56)."""
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import requests

from services import openai_client
from routers import config as config_router


def _resp(status=200, payload=None):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload or {}
    if status >= 400:
        r.raise_for_status.side_effect = requests.exceptions.HTTPError(response=r)
    return r


def setup_function(_):
    openai_client._MODEL_LIST_CACHE.clear()


def test_list_models_sorted_and_cached():
    payload = {"data": [{"id": "b/model"}, {"id": "a/model"}]}
    with patch.object(openai_client.requests, "get", return_value=_resp(200, payload)) as get:
        first = openai_client.list_openai_models("k", "https://openrouter.ai/api")
        second = openai_client.list_openai_models("k", "https://openrouter.ai/api")
    assert first == {"models": ["a/model", "b/model"], "error": ""}
    assert second == first
    assert get.call_count == 1
    assert get.call_args[0][0] == "https://openrouter.ai/api/v1/models"


def test_list_models_auth_error_is_reported_not_swallowed():
    with patch.object(openai_client.requests, "get", return_value=_resp(401)):
        out = openai_client.list_openai_models("secret-key", "https://openrouter.ai/api")
    assert out["models"] == []
    assert "Authentication failed" in out["error"]
    assert "secret-key" not in out["error"]


def test_cloud_models_fetched_when_backend_is_ollama():
    cfg = SimpleNamespace(
        inference_backend="ollama", cloud_provider="openrouter",
        openai_base_url="https://openrouter.ai/api", ollama_url="",
    )
    with patch.object(config_router, "get_ollama_status", return_value={"available_models": ["local-a"]}), \
         patch.object(config_router, "get_cloud_api_key", return_value="or-key") as key, \
         patch.object(config_router, "list_openai_models", return_value={"models": ["x/y"], "error": ""}):
        out = config_router._fetch_models_from_backends(cfg)
    key.assert_called_with("openrouter")
    assert out["local_models"] == ["local-a"]
    assert out["cloud_models"] == ["x/y"]
    assert out["cloud_error"] == ""


def test_cloud_error_surfaced_with_provider():
    cfg = SimpleNamespace(
        inference_backend="ollama", cloud_provider="openrouter",
        openai_base_url="https://openrouter.ai/api", ollama_url="",
    )
    with patch.object(config_router, "get_ollama_status", return_value={"available_models": []}), \
         patch.object(config_router, "get_cloud_api_key", return_value="or-key"), \
         patch.object(config_router, "list_openai_models", return_value={"models": [], "error": "Authentication failed (HTTP 401)"}):
        out = config_router._fetch_models_from_backends(cfg)
    assert out["cloud_models"] == []
    assert out["cloud_error"].startswith("openrouter:")
