"""Issue #124: market wraps / list pieces / passing mentions are demoted from DIRECT."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.sentiment.article_filters import wrap_title_hit  # noqa: E402
from services.sentiment.prompts import classify_post_for_symbol, normalize_text_for_matching  # noqa: E402


def _classify(title, summary="", content="", sym="NET", name="Cloudflare, Inc."):
    post = SimpleNamespace(title=title, summary=summary, content=content or summary)
    blob = normalize_text_for_matching(f"{title} {summary} {content}")
    return classify_post_for_symbol(post, blob, sym, company_name=name, identity_terms=["cloudflare"])["match_type"]


def test_company_article_stays_direct():
    assert _classify("Cloudflare launches new edge AI service", "Cloudflare said Tuesday") == "IDENTITY"


def test_list_title_demoted():
    assert _classify("Commvault, Asana, Atlassian, Cloudflare, and Twilio Stocks Trade Up, What You Need To Know") == "CONTEXT"
    assert _classify("Top Research Reports for Tesla, Bank of America & Cloudflare") == "CONTEXT"


def test_market_wrap_title_demoted():
    assert _classify("Tech stocks live: Cloudflare jumps as Nasdaq rises") == "CONTEXT"
    assert _classify("Inflation Data, FedEx, Cloudflare, and More to Watch This Week") == "CONTEXT"
    assert _classify("Stocks Rally as Buyers Return", "Cloudflare (NET) led gains") == "CONTEXT"


def test_body_only_mentions_demoted_even_with_two_hits():
    body = "Cloudflare was mentioned. " * 3
    assert _classify("Chevron stock near a record high", "Oil rallies", body) == "CONTEXT"


def test_disabled_restores_old_behaviour(monkeypatch):
    from config import logic_loader
    monkeypatch.setitem(logic_loader.LOGIC, "entity_linking", {"direct_demotion": {"enabled": False}})
    body = "Cloudflare was mentioned. " * 3
    assert _classify("Chevron stock near a record high", "Oil rallies", body) == "IDENTITY"


def test_wrap_title_hit_none_for_plain_headline():
    assert wrap_title_hit("Cloudflare beats earnings estimates") is None
    assert wrap_title_hit("Anything", {"enabled": False}) is None
