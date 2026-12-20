"""
Evergreen opinion / "theory" article filter (issue #122).

Price predictions, "Is X a buy?", "X vs. Y" comparisons and similar pieces name a company
but contain no event to trade on. They are dropped, by title, before entity matching and
analysis. Patterns live in logic_config.json (`article_filters.exclude_commentary`); the
defaults below apply only if the config block is missing.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

DEFAULT_COMMENTARY_PATTERNS: List[str] = [
    r"\bprice prediction\b",
    r"\bis [\w.&' -]{1,40}? (stock |shares )?(a|an) (good )?(buy|sell|bargain|value)\b",
    r"\bshould you (buy|sell|invest|own|hold)\b",
    r"\bbuy,? sell,? or hold\b",
    r"\b(buy|hold)( and hold)? forever\b",
    r"\bvs\.?\s.*\b(which|better|winner|metric)\b",
    r"\bbetter (buy|stock|investment|ai stock)\b",
    r"\bhistory says\b",
    r"\bwhat happens to .{1,40} in (january|february|march|april|may|june|july|august|september|october|november|december)\b",
    r"\bstocks?\b.*\bcan (outperform|beat the market|soar|double|triple)\b",
    r"\bstocks? to (buy|own|hold)\b",
    r"\bstack up\b",
    r"\bthe (bull|bear)? ?case for\b",
]

_compiled_cache: Dict[Tuple[str, ...], List[Tuple[str, "re.Pattern[str]"]]] = {}


def _compile(patterns: List[str]) -> List[Tuple[str, "re.Pattern[str]"]]:
    key = tuple(patterns)
    if key not in _compiled_cache:
        out = []
        for p in patterns:
            try:
                out.append((p, re.compile(p, re.IGNORECASE)))
            except re.error:
                continue  # a bad user pattern must never break analysis
        _compiled_cache[key] = out
    return _compiled_cache[key]


def commentary_pattern_hit(title: str, patterns: Optional[List[str]] = None) -> Optional[str]:
    """The first pattern the title matches, or None."""
    t = str(title or "")
    for raw, rx in _compile(list(patterns if patterns is not None else DEFAULT_COMMENTARY_PATTERNS)):
        if rx.search(t):
            return raw
    return None


def filter_commentary_posts(posts: List[Any], cfg: Optional[Dict[str, Any]] = None) -> Tuple[List[Any], Dict[str, Any]]:
    """Drop commentary posts. cfg = logic_config article_filters.exclude_commentary (None -> defaults)."""
    cfg = cfg if cfg is not None else {}
    info: Dict[str, Any] = {"enabled": bool(cfg.get("enabled", True)), "excluded": 0, "by_pattern": {}, "titles": []}
    if not info["enabled"]:
        return list(posts), info
    patterns = cfg.get("title_patterns")
    kept: List[Any] = []
    for p in posts:
        hit = commentary_pattern_hit(getattr(p, "title", ""), patterns)
        if hit is None:
            kept.append(p)
            continue
        info["excluded"] += 1
        info["by_pattern"][hit] = info["by_pattern"].get(hit, 0) + 1
        if len(info["titles"]) < 10:
            info["titles"].append(str(getattr(p, "title", ""))[:120])
    return kept, info


# ── Issue #124: demote market wraps / list pieces / passing mentions from DIRECT ──
# A company named in a roundup is not what the article is about. These patterns run on the
# title only; they are config-driven (logic_config.json `entity_linking.direct_demotion`).
DEFAULT_WRAP_TITLE_PATTERNS: List[str] = [
    r"\bstocks? live\b",
    r"\bstock market today\b",
    r"\bstocks? (trade|trades|trading) (up|down|higher|lower)\b",
    r"\bmovers?\b",
    r"\bwhat (you need )?to (know|watch)\b",
    r"\bto watch (this|the rest|next|today|tomorrow)\b",
    r"\bresearch reports?\b",
    r"\bfocus list\b",
    r"\bbreakout watch\b",
    r"^stocks?\s+(rally|rallies|slide|slip|fall|drop|jump|surge|climb|sink|tumble|gain|mixed|higher|lower)\b",
    # three or more names in a comma/and/& list: "Tesla, Bank of America & Merck"
    r"\b[A-Z][\w.&'-]*(?: [A-Z][\w.&'-]*)*, [A-Z][\w.&'-]*(?: [A-Z][\w.&'-]*)*,? (?:and|&) [A-Z]",
    r"\b[A-Z][\w.&'-]*(?: [A-Z][\w.&'-]*)*, [A-Z][\w.&'-]*(?: [A-Z][\w.&'-]*)*, [A-Z]",
]


def wrap_title_hit(title: str, cfg: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """First wrap/list pattern the (case-sensitive-aware) title matches, or None.

    Patterns are compiled IGNORECASE except the capitalised-name list patterns, which need
    case; those are marked by containing '[A-Z]' and compiled case-sensitively.
    """
    cfg = cfg or {}
    if not bool(cfg.get("enabled", True)):
        return None
    patterns = cfg.get("wrap_title_patterns")
    t = str(title or "")
    for raw in (patterns if patterns is not None else DEFAULT_WRAP_TITLE_PATTERNS):
        try:
            flags = 0 if "[A-Z]" in raw else re.IGNORECASE
            if re.search(raw, t, flags):
                return raw
        except re.error:
            continue  # a bad user pattern must never break analysis
    return None
