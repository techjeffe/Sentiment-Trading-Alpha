"""
Lightweight local-first security helpers.
"""

from __future__ import annotations

import os
import secrets
from typing import Optional

from fastapi import Header, HTTPException, status


class AdminTokenNotConfiguredError(RuntimeError):
    """Raised when ADMIN_API_TOKEN is not set but is required."""


def require_admin_token(x_admin_token: Optional[str] = Header(default=None)) -> None:
    """
    Require a shared admin token for sensitive routes.

    Fails closed: if ADMIN_API_TOKEN is unset, requests are rejected (503)
    unless ADMIN_AUTH_DISABLED is explicitly set to a truthy value (intended
    for tests / throwaway local dev only).
    """
    expected = os.getenv("ADMIN_API_TOKEN", "").strip()
    if not expected:
        if os.getenv("ADMIN_AUTH_DISABLED", "").strip().lower() in {"1", "true", "yes"}:
            return
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ADMIN_API_TOKEN is not configured; refusing to serve protected routes",
        )

    provided = (x_admin_token or "").strip()
    if not provided or not secrets.compare_digest(provided, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid admin token",
        )
