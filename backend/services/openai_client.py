"""
OpenAI / OpenAI-compatible cloud LLM client.
Wraps the OpenAI Chat Completions API (and any OpenAI-compatible provider)
into the same {"response": "..."} envelope expected by the SentimentEngine.

Supports:
  - JSON Schema via response_format (OpenAI structured outputs)
  - force_json via response_format: {"type": "json_object"}
  - Private IP address detection for local servers (allows HTTP for LAN, requires HTTPS for public)
  - Thread-safe (stateless, no shared mutable state)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import requests

from services import llm_provenance


def _is_private_url(url: str) -> bool:
    """Check if a URL resolves to a private/reserved IP address range."""
    import ipaddress
    import socket
    parsed = urlparse(url)
    host = parsed.hostname
    if not host:
        return False
    if host in {"localhost", "127.0.0.1", "::1", "0.0.0.0"}:
        return True
    _PRIVATE_NETWORKS = [
        ipaddress.ip_network("127.0.0.0/8"),
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("172.16.0.0/12"),
        ipaddress.ip_network("192.168.0.0/16"),
        ipaddress.ip_network("169.254.0.0/16"),
        ipaddress.ip_network("100.64.0.0/10"),  # CGNAT / Tailscale
        ipaddress.ip_network("::1/128"),
        ipaddress.ip_network("fc00::/7"),
        ipaddress.ip_network("fe80::/10"),
    ]
    try:
        addr = socket.getaddrinfo(host, 80, socket.AF_INET, socket.SOCK_STREAM)
        for _, _, _, _, sockaddr in addr:
            ip = ipaddress.ip_address(sockaddr[0])
            for net in _PRIVATE_NETWORKS:
                if ip in net:
                    return True
    except Exception:
        return True  # conservative: block if resolution fails
    return False


def _validate_base_url(base_url: str) -> str:
    """Validate and normalize the base URL for an OpenAI-compatible API.

    - Must be http:// (private IPs only) or https:// (all)
    - Must not point to a private IP when using http://
    - Trailing /v1/completions, /v1/chat/completions are stripped
    """
    url = str(base_url or "").strip().rstrip("/")
    if not url:
        raise ValueError("OpenAI base URL is required")

    # Strip common path suffixes so the user can paste the full endpoint
    for suffix in ("/v1/chat/completions", "/v1/completions", "/v1", "/chat/completions", "/completions"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    url = url.rstrip("/")

    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"OpenAI base URL must use http or https, got '{scheme}'")

    is_private = _is_private_url(url)
    if scheme == "http" and not is_private:
        raise ValueError(
            "http:// is only allowed for local/private endpoints "
            "(e.g. http://localhost:8080, http://192.168.1.50:8000). "
            "Use https:// for public cloud providers."
        )

    return url


APP_NAME = "Sentiment Trading Alpha"
APP_URL = "https://github.com/techjeffe/Sentiment-Trading-Alpha"


def _is_openrouter(base_url: str) -> bool:
    host = (urlparse(str(base_url or "")).hostname or "").lower()
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def _auth_headers(api_key: str, base_url: str, *, json_body: bool = False) -> Dict[str, str]:
    """Request headers; adds OpenRouter app attribution (HTTP-Referer / X-Title).

    OpenRouter uses these to show which app is spending tokens. They are only
    sent to openrouter.ai so other providers don't receive them.
    """
    headers = {"Authorization": f"Bearer {api_key}"}
    if json_body:
        headers["Content-Type"] = "application/json"
    if _is_openrouter(base_url):
        headers["HTTP-Referer"] = APP_URL
        headers["X-Title"] = APP_NAME
    return headers


def _clean_json_response(content: str) -> str:
    """Clean LLM response content to extract valid JSON.
    
    Strips markdown code blocks, explanatory text, and other non-JSON content
    that cloud models sometimes wrap around the JSON response.
    """
    if not content:
        return content
    
    # Strip markdown code blocks (```json ... ``` or ``` ... ```)
    content = re.sub(r'```(?:json)?\s*', '', content)
    content = re.sub(r'\s*```', '', content)
    
    # Try to extract JSON object by finding the outermost {}
    # This handles cases where the model adds text before/after JSON
    start_idx = content.find('{')
    end_idx = content.rfind('}')
    
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        content = content[start_idx:end_idx + 1]
    
    return content.strip()


def call_openai_chat_sync(
    prompt: str,
    model: str,
    api_key: str,
    base_url: str = "https://api.openai.com/v1",
    force_json: bool = False,
    response_schema: Optional[Dict[str, Any]] = None,
    max_tokens: int = 2048,
    temperature: float = 0.10,
    timeout: int = 180,
) -> Dict[str, Any]:
    """Call an OpenAI-compatible chat completions API and return the response.

    Returns the same ``{"response": "..."}`` envelope as Ollama's ``/api/generate``
    so that the existing ``_extract_json_value`` / ``_sanitize_json`` / ``_parse_response``
    pipeline works unchanged.

    Args:
        prompt: The raw prompt string (converted to chat messages internally).
        model: The model name (e.g. "gpt-4o-mini", "gpt-4o", "accounts/fireworks/models/...").
        api_key: Bearer token for the API.
        base_url: Root URL of the API (e.g. "https://api.openai.com/v1").
        force_json: If True, sets response_format to {"type": "json_object"}.
        response_schema: A JSON Schema dict. If provided, sets response_format to
            {"type": "json_schema", "json_schema": {"schema": ..., "name": "response"}}.
        max_tokens: Maximum tokens in the response.
        temperature: Sampling temperature.
        timeout: HTTP request timeout in seconds.

    Returns:
        {"response": "<text>"}
    """
    base_url = _validate_base_url(base_url)

    api_url = f"{base_url.rstrip('/')}/v1/chat/completions"

    # Convert the raw prompt string into a chat messages array.
    # The existing system sends a single prompt string that contains both
    # system-level instructions and the user input.
    messages = _build_chat_messages(prompt)

    headers = _auth_headers(api_key, base_url, json_body=True)

    session = requests.Session()

    # ── Try 1: send response_schema as json_schema (structured output) ────
    # Many providers (OpenRouter, Together, etc.) now support json_schema.
    # Constraining the output forces the model to engage with every field
    # rather than defaulting to the safest answer (noise/UNRELATED).
    if response_schema is not None:
        schema_payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "structured_response",
                    "strict": True,
                    "schema": response_schema,
                },
            },
        }
        print(f"OpenAI [{model}] → {api_url} (json_schema, max_tokens={max_tokens})")
        start_time = time.time()
        try:
            response = session.post(api_url, json=schema_payload, headers=headers, timeout=timeout)
            response.raise_for_status()
            data = response.json()
            latency = (time.time() - start_time) * 1000
            choices = data.get("choices", [])
            if choices:
                content = choices[0].get("message", {}).get("content", "")
                # Clean the response to extract valid JSON
                content = _clean_json_response(content)
                llm_provenance.record(response.headers)
                print(f"OpenAI [{model}] completed in {latency:.1f}ms (json_schema) (input={data.get('usage', {}).get('prompt_tokens', '?')}t output={data.get('usage', {}).get('completion_tokens', '?')}t)")
                return {"response": content}
        except requests.exceptions.HTTPError as e:
            status_code = getattr(getattr(e, "response", None), "status_code", None)
            # 400 / 422 = provider doesn't support json_schema; fall back to force_json
            if status_code in (400, 422):
                print(f"OpenAI [{model}] → json_schema not supported (HTTP {status_code}), falling back to force_json")
            else:
                # Re-raise non-schema errors (auth, not found, etc.)
                body_text = _extract_error_body(e)
                if status_code == 401:
                    raise Exception(
                        f"OpenAI API authentication failed. "
                        f"URL: {api_url}, Model: {model}. "
                        f"Check your API key and base URL in the admin LLM Configuration section."
                    )
                if status_code == 404:
                    raise Exception(f"OpenAI model not found: `{model}`. Verify the model name and base URL.")
                raise Exception(f"OpenAI API HTTP {status_code}: {body_text}")
        except Exception as e:
            print(f"OpenAI [{model}] → json_schema attempt failed ({e}), falling back to force_json")

    # ── Try 2 (fallback): force_json only ─────────────────────────────────
    payload: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "response_format": {"type": "json_object"} if force_json else None,
    }
    # Remove None keys
    payload = {k: v for k, v in payload.items() if v is not None}

    print(f"OpenAI [{model}] → {api_url} (force_json={force_json}, max_tokens={max_tokens})")

    start_time = time.time()
    try:
        response = session.post(api_url, json=payload, headers=headers, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        latency = (time.time() - start_time) * 1000

        choices = data.get("choices", [])
        if not choices:
            raise ValueError("OpenAI API returned empty choices array")
        llm_provenance.record(response.headers)

        message = choices[0].get("message", {})
        content = message.get("content", "")
        
        # Clean the response to extract valid JSON
        content = _clean_json_response(content)

        print(f"OpenAI [{model}] completed in {latency:.1f}ms (input={data.get('usage', {}).get('prompt_tokens', '?')}t output={data.get('usage', {}).get('completion_tokens', '?')}t)")

        return {"response": content}

    except requests.exceptions.Timeout:
        raise Exception("OpenAI API timeout")
    except requests.exceptions.ConnectionError:
        raise Exception("Cannot connect to OpenAI API. Is the base URL correct?")
    except requests.exceptions.HTTPError as e:
        status_code = getattr(getattr(e, "response", None), "status_code", None)
        body_text = _extract_error_body(e)
        if status_code == 401:
            raise Exception(
                f"OpenAI API authentication failed. "
                f"URL: {api_url}, Model: {model}. "
                f"Check your API key and base URL in the admin LLM Configuration section."
            )
        if status_code == 404:
            raise Exception(f"OpenAI model not found: `{model}`. Verify the model name and base URL.")
        raise Exception(f"OpenAI API HTTP {status_code}: {body_text}")
    except json.JSONDecodeError as e:
        raise Exception(f"Invalid JSON response from OpenAI: {e}")
    except Exception as e:
        raise Exception(f"OpenAI API error: {e}")


def _extract_error_body(e: requests.exceptions.HTTPError) -> str:
    """Extract error message text from an HTTPError response."""
    if e.response is not None:
        try:
            body_payload = e.response.json()
            return str(body_payload.get("error", {}).get("message", "") or body_payload)
        except Exception:
            return str(getattr(e.response, "text", "") or "")
    return str(e)


def _build_chat_messages(prompt: str) -> List[Dict[str, str]]:
    """Build chat messages with a system prompt enforcing JSON-only output.
    
    Adds a system message that instructs the model to return ONLY valid JSON,
    which helps cloud models that don't strictly honor response_format or
    tend to wrap JSON in markdown/explanation text.
    """
    text = str(prompt or "").strip()
    if not text:
        return [{"role": "user", "content": "Hello."}]
    
    # System message to enforce JSON-only output
    system_message = {
        "role": "system",
        "content": (
            "You are a strict JSON-only generator. You must respond with ONLY raw, valid JSON. "
            "Do not include markdown formatting, conversational text, introductory statements, "
            "or explanations. Start your response with { and end with }. "
            "If you cannot produce valid JSON, return an empty JSON object {}."
        )
    }
    
    user_message = {"role": "user", "content": text}
    return [system_message, user_message]


_MODEL_LIST_CACHE: Dict[Any, Any] = {}
_MODEL_LIST_TTL_SECONDS = 60.0


def list_openai_models(
    api_key: str,
    base_url: str = "https://api.openai.com/v1",
    timeout: int = 5,
    use_cache: bool = True,
) -> Dict[str, Any]:
    """List model IDs from an OpenAI-compatible /v1/models endpoint (no inference call).

    Returns {"models": [...], "error": ""}. Never raises; failures are reported in
    "error" with the API key redacted. Successful results are cached briefly so
    frequently polled endpoints don't hammer the provider.
    """
    import hashlib
    import time

    try:
        root = _validate_base_url(base_url)
    except ValueError as exc:
        return {"models": [], "error": str(exc)}

    cache_key = (root, hashlib.sha256(str(api_key).encode("utf-8")).hexdigest())
    now = time.monotonic()
    cached = _MODEL_LIST_CACHE.get(cache_key)
    if use_cache and cached and now - cached[0] < _MODEL_LIST_TTL_SECONDS:
        return {"models": list(cached[1]), "error": ""}

    def _redact(text: str) -> str:
        return str(text).replace(api_key, "***") if api_key else str(text)

    try:
        resp = requests.get(
            f"{root}/v1/models",
            headers=_auth_headers(api_key, root),
            timeout=timeout,
        )
        if resp.status_code in (401, 403):
            return {"models": [], "error": f"Authentication failed (HTTP {resp.status_code}) — check the API key for this provider."}
        resp.raise_for_status()
        models = sorted({
            str(m.get("id", "") or "").strip()
            for m in (resp.json().get("data") or [])
            if str(m.get("id", "") or "").strip()
        })
    except requests.exceptions.Timeout:
        return {"models": [], "error": f"Timed out contacting {root}"}
    except requests.exceptions.ConnectionError:
        return {"models": [], "error": f"Cannot connect to {root}"}
    except Exception as exc:
        return {"models": [], "error": _redact(f"Model list failed: {exc}")[:300]}

    if models:
        _MODEL_LIST_CACHE[cache_key] = (now, models)
        return {"models": models, "error": ""}
    return {"models": [], "error": f"{root} returned no models."}


# Inference-probe results, keyed (root, sha256(key), model). A probe is a real
# billable chat call, and status is polled by the UI, so don't repeat it.
_INFERENCE_PROBE_CACHE: Dict[Any, Any] = {}
_PROBE_OK_TTL_SECONDS = 600.0
_PROBE_FAIL_TTL_SECONDS = 60.0


def get_openai_status(
    api_key: str,
    base_url: str = "https://api.openai.com/v1",
    timeout: int = 3,
    model: str = "",
) -> Dict[str, Any]:
    """Check reachability and list available models from an OpenAI-compatible API.

    Returns the same shape as ``get_ollama_status()`` so the status endpoint
    can be generic.
    """
    base_url = _validate_base_url(base_url)
    models_url = f"{base_url.rstrip('/')}/v1/models"
    headers = _auth_headers(api_key, base_url)

    try:
        response = requests.get(models_url, headers=headers, timeout=timeout)
        response.raise_for_status()
        data = response.json()

        available_models: List[str] = []
        for entry in data.get("data", []):
            model_id = str(entry.get("id", "") or "").strip()
            if model_id:
                available_models.append(model_id)
        available_models.sort()

        # ── Verify actual inference capability ──────────────────────────
        # Listing models only requires a read-only key; chat completions
        # require a write-capable key. Probe with a 1-token prompt against the
        # CONFIGURED model only. Never pick a model from the provider's catalog:
        # that bills a model the app doesn't use (on OpenRouter the first model
        # alphabetically is aion-labs/aion-2.0). With no configured model the
        # probe is skipped. Results are cached so status polling costs nothing.
        inference_ok = False
        inference_error = ""
        probe_model = str(model or os.getenv("OPENAI_MODEL", "")).strip()
        if not probe_model:
            inference_error = ""  # skipped: nothing configured to test
        else:
            cache_key = (base_url.rstrip("/"), hashlib.sha256(str(api_key).encode("utf-8")).hexdigest(), probe_model)
            cached_probe = _INFERENCE_PROBE_CACHE.get(cache_key)
            now_probe = time.monotonic()
            if cached_probe and now_probe < cached_probe[0]:
                inference_ok, inference_error = cached_probe[1], cached_probe[2]
            else:
                chat_url = f"{base_url.rstrip('/')}/v1/chat/completions"
                try:
                    chat_resp = requests.post(
                        chat_url,
                        json={
                            "model": probe_model,
                            "messages": [{"role": "user", "content": "Hi"}],
                            "max_tokens": 1,
                        },
                        headers=headers,
                        timeout=timeout,
                    )
                    if chat_resp.status_code == 200:
                        inference_ok = True
                    elif chat_resp.status_code == 401:
                        inference_error = "Authentication failed — API key may be read-only or invalid for chat completions. Check your API key."
                    elif chat_resp.status_code == 404:
                        inference_error = f"Model '{probe_model}' not found for inference. Verify the model name."
                    else:
                        try:
                            err_body = chat_resp.json()
                            inference_error = str(err_body.get("error", {}).get("message", chat_resp.text[:200]))
                        except Exception:
                            inference_error = chat_resp.text[:200]
                except Exception as exc:
                    inference_error = str(exc)[:200]
                ttl = _PROBE_OK_TTL_SECONDS if inference_ok else _PROBE_FAIL_TTL_SECONDS
                _INFERENCE_PROBE_CACHE[cache_key] = (now_probe + ttl, inference_ok, inference_error)

        return {
            "reachable": True,
            "openai_root": base_url,
            "configured_model": os.getenv("OPENAI_MODEL", "").strip(),
            # The model we actually use, never catalog[0] (that is just the
            # alphabetically-first model, e.g. aion-labs/aion-2.0 on OpenRouter).
            "active_model": probe_model,
            "available_models": available_models,
            "running_models": [],
            "resolution": "connected" if available_models else "no_models",
            "api_key_configured": bool(api_key),
            "inference_tested": inference_ok,
            "inference_error": inference_error,
        }
    except requests.exceptions.Timeout:
        return {
            "reachable": False,
            "openai_root": base_url,
            "configured_model": os.getenv("OPENAI_MODEL", "").strip(),
            "active_model": "",
            "available_models": [],
            "running_models": [],
            "resolution": "unreachable",
            "api_key_configured": bool(api_key),
            "error": "Connection timed out",
        }
    except requests.exceptions.ConnectionError:
        return {
            "reachable": False,
            "openai_root": base_url,
            "configured_model": os.getenv("OPENAI_MODEL", "").strip(),
            "active_model": "",
            "available_models": [],
            "running_models": [],
            "resolution": "unreachable",
            "api_key_configured": bool(api_key),
            "error": "Cannot connect",
        }
    except requests.exceptions.HTTPError as e:
        status_code = getattr(getattr(e, "response", None), "status_code", None)
        error_text = ""
        if e.response is not None:
            try:
                error_text = str(e.response.json().get("error", {}).get("message", str(e.response.json())))
            except Exception:
                error_text = str(getattr(e.response, "text", "") or str(e))
        return {
            "reachable": False,
            "openai_root": base_url,
            "configured_model": os.getenv("OPENAI_MODEL", "").strip(),
            "active_model": "",
            "available_models": [],
            "running_models": [],
            "resolution": f"error_{status_code}",
            "api_key_configured": bool(api_key),
            "error": error_text,
        }
    except Exception as exc:
        return {
            "reachable": False,
            "openai_root": base_url,
            "configured_model": os.getenv("OPENAI_MODEL", "").strip(),
            "active_model": "",
            "available_models": [],
            "running_models": [],
            "resolution": "unreachable",
            "api_key_configured": bool(api_key),
            "error": str(exc),
        }