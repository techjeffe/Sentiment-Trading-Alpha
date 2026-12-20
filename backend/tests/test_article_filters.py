"""Issue #122: evergreen opinion / "theory" articles are ignored before matching and analysis."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.sentiment.article_filters import commentary_pattern_hit, filter_commentary_posts  # noqa: E402

THEORY = [
    "Price Prediction: Meta Stock Will Hit $900 on This Date",
    "13% Below Its IPO Price, Is SpaceX Stock a Buy? - Yahoo Finance",
    "Buy and Hold Forever? Here's How Costco Wholesale and Walmart Stack Up.",
    "History Says This Is What Happens to Nvidia Stock in September",
    "These 3 Growth Stocks Can Outperform Through AI Tailwinds and Everyday Consumer Strength",
    "Broadcom vs. Nvidia: 1 Critical Metric Shows Which Artificial Intelligence (AI) Chipmaker Is the Better Buy",
    "Meta Price Prediction: The Case for 30%+ Upside After a Selloff",
    "Should You Buy Oracle Stock Before Its Earnings?",
]

REAL_NEWS = [
    "Nvidia posts record quarterly revenue as data center sales jump 70%",
    "Analyst downgrades Micron to Hold, cuts price target to $120",
    "Stock Market Today, July 8: Stocks Slide and Dow Drops 1.5% as Middle East Tensions Spike",
    "Cloudflare (NET) shares rise after outage report; company says service restored",
    "Broadcom vs Qualcomm: court rules in patent dispute",
    "Fed holds rates steady, signals two cuts later this year",
    "ServiceNow (NOW) to acquire Moveworks in $2.85B deal",
    "SpaceX Is Building a $16.8 Billion Chip Fab in Texas",
    "Meta Platforms fined by EU over data transfers",
    "Micron, Chip Stocks Fall Despite Samsung Profit Surge",
]


@pytest.mark.parametrize("title", THEORY)
def test_theory_titles_are_excluded(title):
    assert commentary_pattern_hit(title) is not None


@pytest.mark.parametrize("title", REAL_NEWS)
def test_real_news_is_not_excluded(title):
    assert commentary_pattern_hit(title) is None


def _post(title):
    return SimpleNamespace(title=title, summary="", content="")


def test_filter_drops_theory_and_reports_patterns():
    posts = [_post(t) for t in THEORY[:2] + REAL_NEWS[:2]]
    kept, info = filter_commentary_posts(posts)
    assert [p.title for p in kept] == REAL_NEWS[:2]
    assert info["excluded"] == 2 and sum(info["by_pattern"].values()) == 2


def test_disabled_filter_keeps_everything():
    posts = [_post(t) for t in THEORY]
    kept, info = filter_commentary_posts(posts, {"enabled": False})
    assert len(kept) == len(posts) and info["excluded"] == 0


def test_patterns_come_from_config():
    kept, info = filter_commentary_posts([_post("Totally Custom Opinion Headline"), _post("Earnings beat")],
                                         {"enabled": True, "title_patterns": ["custom opinion"]})
    assert [p.title for p in kept] == ["Earnings beat"] and info["excluded"] == 1


def test_bad_pattern_does_not_crash():
    kept, _ = filter_commentary_posts([_post("anything")], {"enabled": True, "title_patterns": ["(unclosed"]})
    assert len(kept) == 1
