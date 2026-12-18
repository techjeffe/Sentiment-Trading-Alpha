"""Admin auth must fail closed and cover previously-open routers."""
import pytest
from fastapi import HTTPException

from security import require_admin_token


def test_unset_token_fails_closed(monkeypatch):
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    monkeypatch.delenv("ADMIN_AUTH_DISABLED", raising=False)
    with pytest.raises(HTTPException) as exc:
        require_admin_token(None)
    assert exc.value.status_code == 503


def test_explicit_opt_out(monkeypatch):
    monkeypatch.delenv("ADMIN_API_TOKEN", raising=False)
    monkeypatch.setenv("ADMIN_AUTH_DISABLED", "true")
    assert require_admin_token(None) is None


def test_token_enforced(monkeypatch):
    monkeypatch.setenv("ADMIN_API_TOKEN", "s3cret")
    with pytest.raises(HTTPException) as exc:
        require_admin_token("wrong")
    assert exc.value.status_code == 401
    assert require_admin_token("s3cret") is None


@pytest.mark.parametrize("mod", ["edgar", "feedback", "news", "alpha", "news_sources", "trade_list", "discovery"])
def test_router_level_dependency(mod):
    import importlib
    router = importlib.import_module(f"routers.{mod}").router
    assert any(d.dependency is require_admin_token for d in router.dependencies)
