"""Sampler and scorer for the #117 human-labelling export."""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.append(str(Path(__file__).resolve().parents[1]))
sys.path.append(str(Path(__file__).resolve().parents[1] / "scripts"))

import entity_label_eval as ev


def _posts():
    posts = []
    for i in range(40):
        posts.append(SimpleNamespace(id=i, title=f"Cloudflare launches product {i}", summary="", content="", keywords=[]))
    for i in range(40):
        posts.append(SimpleNamespace(id=100 + i, title=f"Edge network CDN demand rises {i}", summary="", content="", keywords=[]))
    for i in range(40):
        posts.append(SimpleNamespace(id=200 + i, title=f"Net income rose for bakery {i}", summary="", content="", keywords=[]))
    for i in range(200):
        posts.append(SimpleNamespace(id=300 + i, title=f"Local sports story {i}", summary="", content="", keywords=[]))
    return posts


def test_quotas_are_even_and_sum_to_total():
    q = ev.allocate_quotas(list("ABCDEFGHIJKL"), 200)
    assert sum(q.values()) == 200 and max(q.values()) - min(q.values()) <= 1


def test_draw_includes_unmatched_strata_and_is_deterministic():
    posts = _posts()
    terms = {"NET": {"identity_terms": [], "context_terms": ["edge network", "cdn"]},
             "NOW": {"identity_terms": [], "context_terms": []}}
    names = {"NET": "Cloudflare, Inc.", "NOW": "ServiceNow, Inc."}
    cls = ev.classify_pool(posts, ["NET", "NOW"], names, terms)
    assert len(cls["NET"]["identity"]) == 40 and len(cls["NET"]["context"]) == 40
    assert len(cls["NET"]["near_miss"]) == 40  # "Net income ..." is a loose ticker-word hit, not a match
    assert len(cls["NET"]["random_unmatched"]) == 200
    a = ev.draw_pairs(cls, 40, seed=1)
    b = ev.draw_pairs(cls, 40, seed=1)
    assert a == b and len(a) == 40
    assert {p["symbol"] for p in a} == {"NET", "NOW"}
    # NOW has no matches at all: all of its pairs must come from the unmatched strata
    assert {p["stratum"] for p in a if p["symbol"] == "NOW"} <= {"near_miss", "random_unmatched"}
    assert any(p["stratum"] in ("near_miss", "random_unmatched") for p in a if p["symbol"] == "NET")


def test_ticker_word_is_a_near_miss_not_a_match():
    posts = [SimpleNamespace(id=1, title="Net sales climbed", summary="", content="", keywords=[])]
    cls = ev.classify_pool(posts, ["NET"], {"NET": "Cloudflare, Inc."}, {"NET": {"identity_terms": [], "context_terms": []}})
    assert len(cls["NET"]["near_miss"]) == 1 and cls["NET"]["identity"] == []


def test_score_pairs_precision_and_weighted_recall():
    rows = (
        # 4 identity pairs: 3 relevant (2 direct, 1 indirect), 1 not
        [{"symbol": "NET", "stratum": "identity", "match_type": "IDENTITY", "label": l} for l in (2, 2, 1, 0)]
        # 2 context pairs: 1 relevant
        + [{"symbol": "NET", "stratum": "context", "match_type": "CONTEXT", "label": l} for l in (1, 0)]
        # 4 random-unmatched pairs from a population of 400: 1 relevant -> stands for 100 missed articles
        + [{"symbol": "NET", "stratum": "random_unmatched", "match_type": "NONE", "label": l} for l in (1, 0, 0, 0)]
    )
    pops = {"NET": {"identity": 4, "context": 2, "near_miss": 0, "random_unmatched": 400}}
    res = ev.score_pairs(rows, pops)["per_symbol"]["NET"]
    assert res["precision_direct_relevant"] == 0.75
    assert res["precision_direct_strict"] == 0.5
    assert res["precision_any_match"] == round(4 / 6, 4)
    # direct TP = 3; misses = 1 (context-only) + 100 (unmatched, weighted)
    assert res["recall_direct"] == round(3 / 104, 4)  # the context-only positive counts as a DIRECT miss
    assert res["recall_any_match"] == round(4 / 104, 4)
