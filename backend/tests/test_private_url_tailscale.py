"""http:// LLM endpoints on Tailscale/CGNAT addresses must be accepted (#137); public ones must not."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services import app_config, openai_client


@pytest.mark.parametrize("fn", [app_config._is_private_url, openai_client._is_private_url])
@pytest.mark.parametrize("url", [
    "http://100.106.251.76:11434/v1",
    "http://100.64.0.1:8080",
    "http://100.127.255.254:8080",
    "http://192.168.1.50:8000",
    "http://localhost:8080",
])
def test_private_and_tailscale_addresses_are_private(fn, url):
    assert fn(url) is True


@pytest.mark.parametrize("fn", [app_config._is_private_url, openai_client._is_private_url])
@pytest.mark.parametrize("url", ["http://8.8.8.8:8080", "http://100.128.0.1:8080", "http://100.63.255.255:8080"])
def test_public_addresses_are_not_private(fn, url):
    assert fn(url) is False


def test_validate_base_url_accepts_tailscale_http():
    assert openai_client._validate_base_url("http://100.106.251.76:11434/v1") == "http://100.106.251.76:11434"
    with pytest.raises(ValueError):
        openai_client._validate_base_url("http://8.8.8.8:8080/v1")
