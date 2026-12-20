"""The auto-run scheduler must record its own start/completion, or it re-runs every 60 s (#135)."""

from __future__ import annotations

import re
from pathlib import Path

SRC = (Path(__file__).resolve().parents[1] / "main.py").read_text(encoding="utf-8")


def _loop_source() -> str:
    start = SRC.index("async def _auto_analysis_scheduler_loop")
    end = SRC.index("async def _edgar_polling_scheduler_loop")
    return SRC[start:end]


def test_scheduler_marks_started_and_completed():
    body = _loop_source()
    assert "mark_analysis_started(db, request_id)" in body
    assert "mark_analysis_completed(db, request_id)" in body


def test_completion_is_recorded_in_a_finally_so_failures_back_off():
    body = _loop_source()
    m = re.search(r"finally:\s*#[^\n]*\n(?:\s*#[^\n]*\n)*\s*if _run_marked:\s*try:\s*from services\.app_config import mark_analysis_completed", body)
    assert m, "mark_analysis_completed must run in a finally guarded by _run_marked"
