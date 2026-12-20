"""Issue #128: generic category phrases are demoted from identity terms using archive co-occurrence."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from services.sentiment.identity_validation import validate_identity_terms  # noqa: E402


def corpus():
    c = []
    # "memory chips" appears widely, mostly without Micron
    c += ["Samsung and SK Hynix lift memory chips prices"] * 20
    c += ["Micron says memory chips demand is strong"] * 3
    # "falcon 9" appears next to SpaceX
    c += ["SpaceX Falcon 9 launches Starlink batch"] * 12
    c += ["Falcon 9 booster lands, SpaceX says"] * 4
    c += ["Rare phrase widget alpha appears once"] * 2
    return c


def test_generic_category_phrase_is_demoted():
    kept, demoted = validate_identity_terms(["micron", "memory chips"], "Micron Technology, Inc.", corpus())
    assert "memory chips" not in kept and "micron" in kept
    assert demoted[0]["term"] == "memory chips" and demoted[0]["ratio"] < 0.5


def test_real_product_name_is_kept():
    kept, demoted = validate_identity_terms(["falcon 9"], "Space Exploration Technologies Corp.", corpus() + ["SpaceX"] )
    # no anchor in the name for 'spacex' here; add the brand as an anchor via the name
    kept2, demoted2 = validate_identity_terms(["falcon 9"], "SpaceX", corpus())
    assert kept2 == ["falcon 9"] and demoted2 == []


def test_rare_terms_are_kept_because_they_cannot_be_judged():
    kept, demoted = validate_identity_terms(["widget alpha"], "Micron Technology, Inc.", corpus())
    assert kept == ["widget alpha"] and demoted == []


def test_terms_containing_the_company_name_are_always_kept():
    kept, _ = validate_identity_terms(["micron technology inc", "micron memory"], "Micron Technology, Inc.", corpus())
    assert kept == ["micron technology inc", "micron memory"]


def test_disabled_and_missing_company_keep_everything():
    assert validate_identity_terms(["memory chips"], "Micron Technology, Inc.", corpus(), {"enabled": False})[0] == ["memory chips"]
    assert validate_identity_terms(["memory chips"], "", corpus())[0] == ["memory chips"]


def test_config_thresholds_are_respected():
    # ratio 3/23 ~ 0.13: passes only if the bar is lowered below that
    kept, _ = validate_identity_terms(["memory chips"], "Micron Technology, Inc.", corpus(), {"min_cooccurrence_ratio": 0.1})
    assert kept == ["memory chips"]
    kept, _ = validate_identity_terms(["memory chips"], "Micron Technology, Inc.", corpus(), {"min_support": 100})
    assert kept == ["memory chips"]


def test_brand_that_extends_a_name_token_acts_as_anchor():
    # registered name is "Space Exploration Technologies"; articles say "SpaceX"
    texts = ["SpaceX Falcon 9 launch"] * 10 + ["Falcon 9 booster, SpaceX says"] * 2
    kept, demoted = validate_identity_terms(["spacex", "falcon 9"], "Space Exploration Technologies Corp.", texts)
    assert kept == ["spacex", "falcon 9"] and demoted == []
