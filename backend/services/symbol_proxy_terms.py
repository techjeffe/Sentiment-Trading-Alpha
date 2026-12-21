from __future__ import annotations

from datetime import datetime, timedelta, timezone
import asyncio
import os
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from services.sentiment.engine import SentimentEngine, _keyword_trace_cache, engine_overrides_from_config
from services.sentiment.prompts import TICKER_PROXY_MAP

PROXY_TERMS_TTL_DAYS = 30


def _normalize_terms(terms: List[str]) -> List[str]:
    normalized: List[str] = []
    for term in terms:
        value = str(term or "").strip().lower()
        if not any(ch.isalnum() for ch in value):
            continue  # placeholder junk such as "..." must never be stored as a term (#139)
        if value and value not in normalized:
            normalized.append(value)
        if len(normalized) >= 50:
            break
    return normalized


PROXY_TERMS_SCHEMA_VERSION = 2


def _meta_for(config: Any, sym: str) -> Dict[str, Any]:
    meta = dict(getattr(config, "symbol_proxy_terms_meta", {}) or {})
    entry = meta.get(sym)
    return dict(entry) if isinstance(entry, dict) else {}


async def resolve_symbol_identity(config: Any, sym: str) -> Dict[str, str]:
    """Company name + one-line description for a ticker.

    Order: user alias (symbol_company_aliases) -> identity cached in symbol_proxy_terms_meta
    -> ticker_info lookup (network, off the event loop). Returns empty strings when nothing
    resolves; callers then use strict ticker matching and never ask the model to guess.
    """
    from services.ticker_info import get_business_description, get_company_name

    aliases = dict(getattr(config, "symbol_company_aliases", {}) or {})
    meta = _meta_for(config, sym)
    name = str(aliases.get(sym) or meta.get("company_name") or "").strip()
    desc = str(meta.get("description") or "").strip()
    if not name:
        name = str(await asyncio.to_thread(get_company_name, sym) or "").strip()
    if name and not desc:
        desc = str(await asyncio.to_thread(get_business_description, sym) or "").strip()
    return {"company_name": name, "description": desc}


def build_symbol_identity_map(config: Any, symbols: List[str]) -> Dict[str, Dict[str, Any]]:
    """Per-symbol identity info for Stage 1/2 from stored config only (no network)."""
    aliases = dict(getattr(config, "symbol_company_aliases", {}) or {})
    out: Dict[str, Dict[str, Any]] = {}
    for raw in symbols:
        sym = str(raw or "").upper().strip()
        if not sym:
            continue
        meta = _meta_for(config, sym)
        out[sym] = {
            "company_name": str(aliases.get(sym) or meta.get("company_name") or "").strip(),
            "description": str(meta.get("description") or "").strip(),
            "identity_terms": [str(t).lower() for t in (meta.get("identity_terms") or []) if str(t).strip()],
        }
    return out


async def generate_proxy_terms_for_symbol(
    *,
    symbol: str,
    model_name: str,
    force_refresh: bool = False,
    company_name: str = "",
    description: str = "",
    engine_overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """
    Generate identity + context terms for one symbol using existing Stage 1 logic.
    `terms` is the CONTEXT list (what app_config.symbol_proxy_terms stores);
    `identity_terms` is stored in symbol_proxy_terms_meta.
    """
    sym = str(symbol or "").upper().strip()
    if not sym:
        return {"symbol": "", "terms": [], "identity_terms": [], "trace": {"mode": "invalid", "error": "empty symbol"}}

    engine = SentimentEngine(model_name=model_name, overrides=engine_overrides or None)

    if force_refresh:
        # Bypass in-memory cache to force a fresh LLM generation/fallback pass.
        try:
            from services.sentiment import engine as engine_module
            engine_module._keyword_cache.pop(sym, None)
            engine_module._keyword_trace_cache.pop(sym, None)
        except Exception:
            pass

    result = await engine._generate_symbol_terms(
        sym, model_name, company_name=company_name, description=description
    )
    trace = dict(_keyword_trace_cache.get(sym) or {})

    # Built-ins are static and should not be persisted in config.
    if sym in TICKER_PROXY_MAP:
        return {"symbol": sym, "terms": [], "identity_terms": [], "trace": trace}

    context_terms = _normalize_terms(list(result.get("context_terms") or []))
    identity_terms = _normalize_terms(list(result.get("identity_terms") or []))

    # #128: demote generic category phrases ("memory chips") that rarely co-occur with the company.
    demoted_identity: List[Dict[str, Any]] = []
    if identity_terms and company_name:
        try:
            from config.logic_loader import LOGIC
            from services.sentiment.identity_validation import load_archive_texts, validate_identity_terms

            vcfg = dict((LOGIC.get("entity_linking") or {}).get("identity_validation") or {})
            if bool(vcfg.get("enabled", True)):
                texts = await asyncio.to_thread(load_archive_texts, int(vcfg.get("corpus_sample", 15000)))
                identity_terms, demoted_identity = validate_identity_terms(identity_terms, company_name, texts, vcfg)
                if demoted_identity:
                    context_terms = _normalize_terms(context_terms + [d["term"] for d in demoted_identity])
                    trace["demoted_identity_terms"] = demoted_identity
                    if os.getenv("VERBOSE"):
                        print(f"[identity-validation] {sym}: demoted {[(d['term'], d['ratio']) for d in demoted_identity]}")
        except Exception as exc:  # validation is best-effort; never block term generation
            trace["identity_validation_error"] = str(exc)[:200]

    # Only a real LLM generation is worth persisting; strict/fallback modes carry no terms.
    return {
        "symbol": sym,
        "terms": context_terms,
        "identity_terms": identity_terms,
        "mode": result.get("mode"),
        "trace": trace,
    }


async def ensure_symbol_proxy_terms_fresh(
    *,
    db: Session,
    config: Any,
    symbols: List[str],
    model_name: str,
    max_age_days: int = PROXY_TERMS_TTL_DAYS,
    force: bool = False,
) -> Dict[str, List[str]]:
    """
    Persisted-cache gate for Stage 1 proxy terms.

    For each custom symbol (built-ins in TICKER_PROXY_MAP are skipped — they use
    static terms), reuse the DB-persisted terms unless they're missing, stale
    (older than `max_age_days`), or `force` is set. Regenerated terms are
    written back to app_config.symbol_proxy_terms / symbol_proxy_terms_generated_at
    so the next call is a pure cache hit — no LLM call needed until the TTL expires.
    """
    symbol_proxy_terms: Dict[str, List[str]] = dict(getattr(config, "symbol_proxy_terms", {}) or {})
    generated_at_map: Dict[str, str] = dict(getattr(config, "symbol_proxy_terms_generated_at", {}) or {})
    meta_map: Dict[str, Dict[str, Any]] = {
        str(k).upper(): dict(v) for k, v in (getattr(config, "symbol_proxy_terms_meta", {}) or {}).items()
        if isinstance(v, dict)
    }
    now = datetime.now(timezone.utc)
    changed = False
    engine_overrides = engine_overrides_from_config(config)

    for raw_symbol in symbols:
        sym = str(raw_symbol or "").upper().strip()
        if not sym or sym in TICKER_PROXY_MAP:
            continue

        existing_terms = _normalize_terms(list(symbol_proxy_terms.get(sym) or []))
        generated_at_raw = generated_at_map.get(sym)

        stale = force or not existing_terms
        # User-entered terms are never regenerated by the TTL (only by an explicit force).
        manual = (meta_map.get(sym) or {}).get("source") == "manual"
        if manual and not force:
            stale = False
        if not stale:
            if not generated_at_raw:
                # Terms exist from before this TTL tracking existed — trust them
                # and start the 30-day clock now instead of forcing a regeneration.
                generated_at_map[sym] = now.isoformat()
                changed = True
            else:
                try:
                    generated_at = datetime.fromisoformat(generated_at_raw)
                    if generated_at.tzinfo is None:
                        generated_at = generated_at.replace(tzinfo=timezone.utc)
                    stale = (now - generated_at) > timedelta(days=max_age_days)
                except ValueError:
                    stale = True

        if not stale or not model_name:
            continue

        identity = await resolve_symbol_identity(config, sym)
        if not identity["company_name"]:
            print(f"[proxy-terms] {sym}: no company name resolved; skipping generation, strict ticker matching applies")
            continue
        result = await generate_proxy_terms_for_symbol(
            symbol=sym,
            model_name=model_name,
            force_refresh=force,
            company_name=identity["company_name"],
            description=identity["description"],
            engine_overrides=engine_overrides,
        )
        terms = list(result.get("terms") or [])
        identity_terms = list(result.get("identity_terms") or [])
        if terms or identity_terms:
            symbol_proxy_terms[sym] = terms
            generated_at_map[sym] = now.isoformat()
            meta_map[sym] = {
                **meta_map.get(sym, {}),
                "schema_version": PROXY_TERMS_SCHEMA_VERSION,
                "source": "generated",
                "company_name": identity["company_name"],
                "description": identity["description"],
                "identity_terms": identity_terms,
            }
            changed = True

    if changed:
        config.symbol_proxy_terms = symbol_proxy_terms
        config.symbol_proxy_terms_generated_at = generated_at_map
        config.symbol_proxy_terms_meta = meta_map
        db.add(config)
        db.commit()

    return symbol_proxy_terms
