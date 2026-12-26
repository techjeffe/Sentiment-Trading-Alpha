"""
Which LLM backend answered each call in an analysis run.

An OpenAI-compatible router can fail over to another machine or a hosted model
when the usual one is busy or offline. If it says who answered (``X-LLM-Backend``
and ``X-LLM-Model`` response headers), STA records it and, when the answer came
from somewhere other than a *primary* backend, only manages existing positions.

Off by default: with no headers, or no primary backends configured, nothing changes.
"""

from __future__ import annotations

import os
from collections import Counter
from contextvars import ContextVar
from typing import Any, List, Mapping, Optional, Set, Tuple

from config.logic_loader import LOGIC as _L

# A list shared by everything the run starts: asyncio tasks and to_thread calls
# copy the context, but they all append to the same list object.
_calls: ContextVar[Optional[List[Tuple[str, str]]]] = ContextVar("llm_calls", default=None)


def start() -> None:
    """Begin recording for the current analysis run."""
    _calls.set([])


def record(headers: Optional[Mapping[str, Any]]) -> None:
    """Note who answered one model call, if the server said."""
    calls = _calls.get()
    if calls is None or not headers:
        return
    backend = str(headers.get("x-llm-backend") or "").strip()
    if not backend:
        return
    model = str(headers.get("x-llm-model") or "").strip()
    print(f"[llm] answered by backend={backend} model={model or 'unknown'}")
    calls.append((backend, model))


def primary_backends() -> Set[str]:
    """``LLM_PRIMARY_BACKENDS`` (comma separated) wins over logic_config.json."""
    raw = os.getenv("LLM_PRIMARY_BACKENDS", "").strip()
    names = raw.split(",") if raw else (_L.get("llm_fallback") or {}).get("primary_backends") or []
    return {str(name).strip() for name in names if str(name).strip()}


def summary() -> List[Tuple[str, str, int, bool]]:
    """``(backend, model, calls, is_fallback)`` for every pair used in this run."""
    primary = primary_backends()
    return [
        (backend, model, count, bool(primary) and backend not in primary)
        for (backend, model), count in sorted(Counter(_calls.get() or []).items())
    ]
