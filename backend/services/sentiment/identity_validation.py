"""
Archive co-occurrence check for model-proposed identity terms (issue #128).

The model sometimes proposes generic category phrases as IDENTITY terms ("memory chips",
"met coal", "bedding products"). A real identity term for company X appears mostly in
articles that also name X ("falcon 9" next to "spacex"); a category phrase appears in many
articles that never mention X. We measure that on the stored archive and demote the
failures to context terms.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from services.sentiment.prompts import (
    GENERIC_IDENTITY_WORDS,
    _COMPANY_SUFFIXES,
    company_name_terms,
    normalize_text_for_matching,
)

DEFAULTS: Dict[str, Any] = {"enabled": True, "min_support": 8, "min_cooccurrence_ratio": 0.5, "corpus_sample": 15000}


def _cfg(cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out = dict(DEFAULTS)
    out.update({k: v for k, v in (cfg or {}).items() if v is not None})
    return out


def _anchors(company_name: str) -> List[str]:
    """Company-name variants plus each distinctive word (5+ letters) of the name."""
    anchors = list(company_name_terms(company_name))
    for tok in normalize_text_for_matching(company_name).split():
        if len(tok) >= 5 and tok not in _COMPANY_SUFFIXES and tok not in GENERIC_IDENTITY_WORDS:
            anchors.append(tok)
    return list(dict.fromkeys(anchors))


def _has(term: str, text: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])", text))


def validate_identity_terms(
    terms: Iterable[str],
    company_name: str,
    texts: Iterable[str],
    cfg: Optional[Dict[str, Any]] = None,
) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Return (kept_terms, demoted) where demoted = [{term, support, with_company, ratio}].

    A term is kept when disabled, when it contains a company-name variant, when the archive
    has too little support (< min_support articles) to judge, or when at least
    min_cooccurrence_ratio of the articles containing it also contain a company-name variant.
    """
    c = _cfg(cfg)
    ordered = list(dict.fromkeys(normalize_text_for_matching(t) for t in terms if normalize_text_for_matching(t)))
    if not c["enabled"] or not company_name:
        return ordered, []
    anchors = _anchors(company_name)
    if not anchors:
        return ordered, []
    # Brand names that extend a name token ("spacex" for "Space Exploration...") are anchors too,
    # otherwise "falcon 9" could not co-occur with the only name articles actually use.
    name_tokens = [a for a in anchors if " " not in a and len(a) >= 5]
    for t in ordered:
        if " " not in t and any(t.startswith(a) and t != a for a in name_tokens):
            anchors.append(t)
    corpus = [normalize_text_for_matching(t) for t in texts]
    kept: List[str] = []
    demoted: List[Dict[str, Any]] = []
    for term in ordered:
        if any(a in term or term in a for a in anchors):
            kept.append(term)
            continue
        hits = [t for t in corpus if _has(term, t)]
        support = len(hits)
        if support < int(c["min_support"]):
            kept.append(term)  # too rare to matter and too rare to judge
            continue
        with_company = sum(1 for t in hits if any(_has(a, t) for a in anchors))
        ratio = with_company / support
        if ratio < float(c["min_cooccurrence_ratio"]):
            demoted.append({"term": term, "support": support, "with_company": with_company, "ratio": round(ratio, 3)})
        else:
            kept.append(term)
    return kept, demoted


def load_archive_texts(limit: int = 15000) -> List[str]:
    """Most recent archive titles + summaries (bounded; read-only)."""
    from database import SessionLocal
    from database.models import ScrapedArticle

    db = SessionLocal()
    try:
        rows = (
            db.query(ScrapedArticle.title, ScrapedArticle.summary)
            .order_by(ScrapedArticle.published_at.desc())
            .limit(int(limit))
            .all()
        )
        return [f"{t or ''} {s or ''}" for t, s in rows]
    finally:
        db.close()
