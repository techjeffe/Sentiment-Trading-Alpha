"""Local servers (vllm/omlx) must be serialized by the parallel-slots semaphore; cloud openai must not."""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.sentiment.engine import SentimentEngine  # noqa: E402


def _max_concurrent(backend: str, slots: int) -> int:
    SentimentEngine.configure_parallelism(slots)
    # fresh semaphore per event loop (each asyncio.run here is its own loop)
    SentimentEngine._ollama_semaphore = asyncio.Semaphore(slots)
    eng = SentimentEngine(model_name="m")
    eng.inference_backend = backend
    state = {"now": 0, "max": 0}
    lock = threading.Lock()

    def fake_sync(prompt, model_override=None, force_json=False, max_tokens=None, response_schema=None):
        with lock:
            state["now"] += 1
            state["max"] = max(state["max"], state["now"])
        time.sleep(0.15)
        with lock:
            state["now"] -= 1
        return {"response": "{}"}

    eng._call_ollama_sync = fake_sync

    async def go():
        await asyncio.gather(*[eng._call_ollama("p") for _ in range(4)])

    asyncio.run(go())
    return state["max"]


def test_vllm_is_serialized_with_one_slot():
    assert _max_concurrent("vllm", 1) == 1


def test_omlx_is_serialized_with_one_slot():
    assert _max_concurrent("omlx", 1) == 1


def test_more_slots_allow_more_concurrency():
    assert _max_concurrent("vllm", 3) >= 2


def test_openai_cloud_stays_concurrent():
    assert _max_concurrent("openai", 1) >= 2
    SentimentEngine.configure_parallelism(1)
