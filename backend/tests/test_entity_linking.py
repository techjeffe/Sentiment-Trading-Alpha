"""Regression tests for #117 Part A: article-to-symbol entity linking.

Covers: ambiguous tickers ("now", "net"), identity vs context matching,
match-type-based exposure hints, prompt hygiene, strict-ticker fallback, the
legacy proxy-term migration, and the by_symbol_auto switch.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.sentiment.engine import SentimentEngine, _keyword_cache, _keyword_trace_cache
from services.sentiment import prompts


def _post(title: str, summary: str = "", content: str = ""):
    return SimpleNamespace(title=title, summary=summary, content=content, keywords=[])


def _fresh_engine() -> SentimentEngine:
    engine = SentimentEngine(model_name="dummy")
    engine.clear_cache()
    _keyword_cache.clear()
    _keyword_trace_cache.clear()

    async def no_llm(*args, **kwargs):
        raise AssertionError("LLM must not be called in this test")

    engine._call_ollama = no_llm  # type: ignore[assignment]
    return engine


def _extract(posts, symbols, **kwargs):
    engine = kwargs.pop("engine", None) or _fresh_engine()
    return asyncio.run(
        engine.extract_relevant_articles(posts, symbols, "dummy", **kwargs)
    )


# The terms actually stored for these symbols before the fix (see issue #117).
LEGACY_BAD_TERMS = {
    "NET": ["net", "ticker", "hyperscalers", "foundries", "wafer shortage", "ai accelerator"],
    "NOW": ["now", "now stock", "nvidia", "intel", "amd", "hyperscalers", "foundries"],
    "SGI": ["ai chips", "foundries", "nvidia", "semiconductors", "hyperscalers"],
    "AMR": ["american airlines", "semiconductors", "nvidia", "foundries"],
    "MKC": ["markets", "meat", "hyperscalers", "nvidia", "semiconductors"],
}
COMPANY_NAMES = {
    "NET": "Cloudflare, Inc.",
    "NOW": "ServiceNow, Inc.",
    "SGI": "Somnigroup International Inc.",
    "AMR": "Alpha Metallurgical Resources, Inc.",
    "MKC": "McCormick & Company, Incorporated",
}


# ── Ambiguous tickers ────────────────────────────────────────────────────────
@pytest.mark.parametrize("with_company_and_bad_terms", [False, True])
def test_now_and_net_income_do_not_match_now_or_net(with_company_and_bad_terms):
    posts = [
        _post("Fed says rates will stay high for now"),
        _post("Acme Corp reports net income of $2B, net sales up 4%"),
        _post("Now is the time to buy the dip, analysts say"),
    ]
    kwargs = {}
    if with_company_and_bad_terms:
        kwargs = dict(
            persisted_proxy_terms_by_symbol={k: LEGACY_BAD_TERMS[k] for k in ("NOW", "NET")},
            company_names_by_symbol={k: COMPANY_NAMES[k] for k in ("NOW", "NET")},
        )
    result = _extract(posts, ["NOW", "NET"], **kwargs)
    for sym in ("NOW", "NET"):
        direct = [
            d for d in result["match_details_by_symbol"][sym] if d["match_type"] == "IDENTITY"
        ]
        assert direct == [], f"{sym} must not get an identity match from ordinary words"
    assert result["exposure_hints_by_symbol"]["NOW"] != "DIRECT"
    assert result["exposure_hints_by_symbol"]["NET"] != "DIRECT"
    # Legacy "now"/"net" terms must not even make it a context match.
    assert result["posts_by_symbol"]["NOW"] == []
    assert result["posts_by_symbol"]["NET"] == []


def test_ambiguous_ticker_matches_only_ticker_forms_or_company_name():
    names = {"NOW": "ServiceNow, Inc."}
    hits = {
        "ServiceNow raises full-year guidance": True,
        "Shares of ServiceNow (NYSE:NOW) rose 4%": True,
        "Why $NOW stock jumped today": True,
        "Software stocks: NASDAQ: NOW leads gains": True,
        "Software stocks fall, buy now or wait?": False,
        "NOW is the time for central banks to act": False,
    }
    for title, expected in hits.items():
        result = _extract([_post(title)], ["NOW"], company_names_by_symbol=names)
        got = bool(result["posts_by_symbol"]["NOW"])
        assert got is expected, title


def test_ticker_forms_are_checked_against_original_case_text():
    # No company name resolved -> strict ticker matching only.
    result = _extract(
        [_post("Cloudflare (NYSE:NET) wins a large contract"), _post("net profit rose, the net effect was small")],
        ["NET"],
    )
    assert len(result["posts_by_symbol"]["NET"]) == 1
    assert "NYSE:NET" in result["posts_by_symbol"]["NET"][0].title


# ── Identity vs context ──────────────────────────────────────────────────────
def test_nvidia_chip_article_is_not_direct_for_sgi_amr_mkc():
    posts = [_post("Nvidia unveils new AI chip as foundries and hyperscalers ramp semiconductor orders")]
    syms = ["SGI", "AMR", "MKC"]
    # (a) with the legacy bad terms still stored: at most a context match
    result = _extract(
        posts, syms,
        persisted_proxy_terms_by_symbol={s: LEGACY_BAD_TERMS[s] for s in syms},
        company_names_by_symbol={s: COMPANY_NAMES[s] for s in syms},
    )
    for sym in syms:
        assert result["exposure_hints_by_symbol"][sym] != "DIRECT", sym
        assert all(d["match_type"] != "IDENTITY" for d in result["match_details_by_symbol"][sym]), sym
    # (b) with no stored terms at all: not related whatsoever
    result = _extract(
        posts, syms, company_names_by_symbol={s: COMPANY_NAMES[s] for s in syms},
    )
    for sym in syms:
        assert result["posts_by_symbol"][sym] == [], sym
        assert result["exposure_hints_by_symbol"][sym] == "UNRELATED", sym


def test_article_naming_cloudflare_matches_net_as_direct():
    posts = [_post("Cloudflare launches new edge network product for AI inference")]
    result = _extract(
        posts, ["NET"],
        company_names_by_symbol={"NET": "Cloudflare, Inc."},
        persisted_proxy_terms_by_symbol={"NET": LEGACY_BAD_TERMS["NET"]},
    )
    assert len(result["posts_by_symbol"]["NET"]) == 1
    detail = result["match_details_by_symbol"]["NET"][0]
    assert detail["match_type"] == "IDENTITY"
    assert "cloudflare" in detail["identity_hits"]
    assert result["exposure_hints_by_symbol"]["NET"] == "DIRECT"


def test_exposure_hint_is_match_type_not_share_of_matches():
    # Old behaviour: 3/3 matched articles (100%) -> DIRECT. All three are context-only.
    posts = [_post(f"Foundries add capacity, semiconductor demand #{i}") for i in range(3)]
    result = _extract(
        posts, ["SGI"],
        persisted_proxy_terms_by_symbol={"SGI": ["foundries", "semiconductor"]},
        company_names_by_symbol={"SGI": COMPANY_NAMES["SGI"]},
    )
    assert len(result["posts_by_symbol"]["SGI"]) == 3
    assert result["exposure_hints_by_symbol"]["SGI"] == "INDIRECT"

    # One identity article among many context ones -> DIRECT (not diluted by share).
    posts.append(_post("Somnigroup International lifts mattress prices"))
    result = _extract(
        posts, ["SGI"],
        persisted_proxy_terms_by_symbol={"SGI": ["foundries", "semiconductor"]},
        company_names_by_symbol={"SGI": COMPANY_NAMES["SGI"]},
    )
    assert result["exposure_hints_by_symbol"]["SGI"] == "DIRECT"


def test_identity_terms_persisted_separately_from_context_terms():
    result = _extract(
        [_post("Tempur Pedic mattress sales climb"), _post("Foundries add capacity")],
        ["SGI"],
        company_names_by_symbol={"SGI": COMPANY_NAMES["SGI"]},
        identity_terms_by_symbol={"SGI": ["tempur pedic", "sealy posturepedic"]},
        persisted_proxy_terms_by_symbol={"SGI": ["foundries"]},
    )
    types = {d["match_type"] for d in result["match_details_by_symbol"]["SGI"]}
    assert types == {"IDENTITY", "CONTEXT"}


def test_no_company_name_logs_and_uses_strict_ticker_without_llm(capsys):
    engine = _fresh_engine()  # raises if the LLM is called
    result = _extract(
        [_post("Chip foundries add capacity"), _post("Shares of XYZQ (NASDAQ:XYZQ) surge")],
        ["XYZQ"],
        engine=engine,
        persisted_proxy_terms_by_symbol={"XYZQ": ["foundries"]},  # unprovenanced -> ignored
    )
    out = capsys.readouterr().out
    assert "XYZQ" in out and "strict ticker" in out.lower()
    assert len(result["posts_by_symbol"]["XYZQ"]) == 1
    assert result["keyword_generation_trace_by_symbol"]["XYZQ"]["mode"] == "strict_ticker"


def test_verbose_mode_shows_match_type_and_terms(capsys, monkeypatch):
    monkeypatch.setenv("VERBOSE", "1")
    _extract(
        [_post("Cloudflare outage hits thousands of sites")],
        ["NET"],
        company_names_by_symbol={"NET": "Cloudflare, Inc."},
    )
    out = capsys.readouterr().out
    assert "IDENTITY" in out and "cloudflare" in out


# ── Prompts ──────────────────────────────────────────────────────────────────
def test_keyword_prompt_includes_company_and_has_no_semiconductor_bias():
    prompt = prompts.format_keyword_generation_prompt(
        "MKC", company_name="McCormick & Company", description="Maker of spices and seasonings."
    )
    assert "McCormick & Company" in prompt
    assert "spices" in prompt
    lowered = prompt.lower()
    for banned in ("cast the net wide", "hyperscaler", "wafer shortage", "ai accelerator",
                   "gpu competition", "foundry capacity", "even when the company is not named"):
        assert banned not in lowered, banned
    assert "identity_terms" in prompt and "context_terms" in prompt


def test_stage2_context_allows_unrelated_and_drops_attribute_if_unnamed_rule():
    block = prompts.format_stage2_proxy_appendix(
        "AMR", ["coking coal"], "INDIRECT",
        company_name="Alpha Metallurgical Resources", description="Met coal producer.",
    )
    lowered = block.lower()
    assert "alpha metallurgical resources" in lowered
    assert "even if" not in lowered
    assert "attribute the sentiment" not in lowered
    assert "unrelated" in lowered


def test_generic_model_identity_terms_are_demoted_to_context():
    kept, demoted = prompts.split_generic_identity_terms(
        ["ai", "gpu", "NVIDIA Corporation", "geforce rtx", "cuda", "software", "virginia"], "NVIDIA Corporation"
    )
    assert kept == ["nvidia corporation", "geforce rtx"]  # multi-word brand or shares the company name
    assert set(demoted) == {"ai", "gpu", "software", "cuda", "virginia"}

    engine = _fresh_engine()

    async def fake_llm(*a, **k):
        return {"response": json.dumps({"identity_terms": ["ai", "cloudflare", "gpu"], "context_terms": ["cdn"]})}

    engine._call_ollama = fake_llm  # type: ignore[assignment]
    result = _extract([_post("AI chips and GPU demand surge")], ["NET"], engine=engine,
                      company_names_by_symbol={"NET": "Cloudflare, Inc."})
    assert result["identity_terms_by_symbol"]["NET"] == ["cloudflare"]
    # "ai"/"gpu" only reach CONTEXT, so the article cannot be DIRECT
    assert result["exposure_hints_by_symbol"]["NET"] == "INDIRECT"


# ── Static QQQ / builtin maps ────────────────────────────────────────────────
def test_builtin_map_has_identity_terms_and_qqq_generic_terms_are_context_only():
    ident = prompts.BUILTIN_IDENTITY_TERMS
    assert {"USO", "IBIT", "QQQ", "SPY"} <= set(ident)
    assert "oil" in ident["USO"] and "bitcoin" in ident["IBIT"]
    assert "ai" not in ident["QQQ"] and "interest rate" not in ident["QQQ"]
    # unaudited generic regulatory terms were dropped from QQQ's static list
    assert "antitrust" not in [t.lower() for t in prompts.TICKER_PROXY_MAP["QQQ"]]
    assert "data privacy" not in [t.lower() for t in prompts.TICKER_PROXY_MAP["QQQ"]]


# ── Migration: invalidate legacy terms once, additively ──────────────────────
def test_migration_invalidates_legacy_generated_terms_once_and_keeps_manual():
    from database.migrate import invalidate_legacy_symbol_proxy_terms

    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE app_config (id INTEGER PRIMARY KEY, symbol_proxy_terms JSON, "
        "symbol_proxy_terms_generated_at JSON, symbol_proxy_terms_meta JSON)"
    )
    conn.execute(
        "INSERT INTO app_config VALUES (1, ?, ?, '{}')",
        (
            json.dumps({"NET": ["net", "hyperscalers"], "NOW": ["now"], "MKC": ["my curated term"]}),
            json.dumps({"NET": "2026-08-24T00:00:00+00:00", "NOW": "2026-08-24T00:00:00+00:00"}),
        ),
    )
    changed = invalidate_legacy_symbol_proxy_terms(conn)
    assert changed == 2

    terms, gen, meta = (json.loads(v) for v in conn.execute(
        "SELECT symbol_proxy_terms, symbol_proxy_terms_generated_at, symbol_proxy_terms_meta FROM app_config"
    ).fetchone())
    assert "NET" not in terms and "NOW" not in terms and "NET" not in gen  # will regenerate
    assert terms["MKC"] == ["my curated term"]  # no timestamp -> user-entered -> kept
    assert meta["MKC"]["source"] == "manual"
    assert meta["NET"]["legacy_terms"] == ["net", "hyperscalers"]  # backed up, not destroyed
    assert meta["NET"]["schema_version"] == 2 or meta["NET"].get("invalidated") is True

    # Idempotent: a second run changes nothing, even after terms are regenerated.
    terms["NET"] = ["cloudflare edge"]
    conn.execute("UPDATE app_config SET symbol_proxy_terms=?", (json.dumps(terms),))
    assert invalidate_legacy_symbol_proxy_terms(conn) == 0
    assert json.loads(conn.execute("SELECT symbol_proxy_terms FROM app_config").fetchone()[0])["NET"] == ["cloudflare edge"]


def test_by_symbol_auto_calibration_is_disabled_in_logic_config():
    path = Path(__file__).resolve().parents[1] / "config" / "logic_config.json"
    cfg = json.loads(path.read_text(encoding="utf-8"))
    assert cfg["entry_thresholds"]["by_symbol_auto"]["enabled"] is False


def test_passing_body_mention_is_context_not_direct():
    names = {"NET": "Cloudflare, Inc."}
    filler = "Markets were mixed today. " * 20
    one = _post("Cathie Wood swaps AMD for Nvidia", content=filler + "She also trimmed Cloudflare. " + filler)
    two = _post("Cathie Wood swaps AMD for Nvidia", content=filler + "Cloudflare slipped. " + filler + "Cloudflare later recovered.")
    head = _post("Cloudflare slips on guidance", content=filler)
    # #124: two body-only mentions no longer qualify; the title/summary must name the company.
    for post, expected in ((one, "CONTEXT"), (two, "CONTEXT"), (head, "IDENTITY")):
        result = _extract([post], ["NET"], company_names_by_symbol=names)
        assert result["match_details_by_symbol"]["NET"][0]["match_type"] == expected
    # builtin instruments keep their old behaviour: one mention of "oil" is still DIRECT
    result = _extract([_post("Quarterly report", content="supply chain note about oil prices")], ["USO"])
    assert result["exposure_hints_by_symbol"]["USO"] == "DIRECT"


def test_meta_word_does_not_match_meta_platforms():
    result = _extract(
        [_post("A meta-analysis of sleep studies"), _post("Meta Platforms unveils new smart glasses")],
        ["META"], company_names_by_symbol={"META": "Meta Platforms, Inc."},
    )
    assert [d["index"] for d in result["match_details_by_symbol"]["META"]] == [1]


def test_brand_extending_company_word_is_kept_as_identity():
    kept, demoted = prompts.split_generic_identity_terms(
        ["spacex", "virginia", "falcon 9"], "Space Exploration Technologies Corp."
    )
    assert "spacex" in kept and "falcon 9" in kept and demoted == ["virginia"]
