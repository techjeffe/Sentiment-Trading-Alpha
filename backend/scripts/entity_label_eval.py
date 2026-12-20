"""
#117 Part A: human-labelling export and precision/recall scoring for entity linking.

  python backend/scripts/entity_label_eval.py export --db <trading_system.db> [--model M] [--out-dir DIR]
  python backend/scripts/entity_label_eval.py score  --out-dir DIR

`export` samples articles from the live DB (opened READ-ONLY), classifies every sampled
article for every custom symbol with the production matcher, and writes 200 article-symbol
pairs stratified by symbol:

  labeling_sheet.csv  what the human sees. BLIND: no match results, no model output.
  answer_key.json     system match type/terms and sampling stratum per pair, plus stratum
                      population sizes (used to weight the recall estimate). Do not open
                      before labelling.
  terms.json          the company names and identity/context terms that were evaluated.

Unmatched articles are sampled on purpose (a random stratum and a "near-miss" stratum with a
loose lexical hit), otherwise recall cannot be measured.

Labels are entered by a human in the `label` column:
  2 = directly about this company (names it, its products, or its ticker)
  1 = indirectly relevant (sector / supplier / customer / macro news that plausibly moves this stock)
  0 = not relevant
The model under test never produces or sees labels.

Local Ollama only; no cloud calls. Company-name lookup uses ticker_info (ticker symbols only).
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import re
import sqlite3
import sys
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from config.logic_loader import LOGIC  # noqa: E402
from services.sentiment.article_filters import filter_commentary_posts  # noqa: E402
from services.sentiment.prompts import (  # noqa: E402
    BUILTIN_IDENTITY_TERMS,
    classify_post_for_symbol,
    normalize_text_for_matching,
)

DEFAULT_POOL = 6000
DEFAULT_PAIRS = 200
DEFAULT_SEED = 117
DEFAULT_START = "2026-06-01"
DEFAULT_END = "2026-09-09"
# Share of each symbol's quota drawn from each stratum (shortfalls are redistributed).
STRATUM_SHARE = {"identity": 0.30, "context": 0.20, "near_miss": 0.25, "random_unmatched": 0.25}
STRATA = tuple(STRATUM_SHARE)


# ───────────────────────────── sampling ─────────────────────────────

def allocate_quotas(symbols: Sequence[str], total: int) -> Dict[str, int]:
    """Spread `total` pairs over symbols as evenly as possible (stratified by symbol)."""
    base, extra = divmod(total, len(symbols))
    return {s: base + (1 if i < extra else 0) for i, s in enumerate(symbols)}


def stratum_targets(quota: int, available: Dict[str, int]) -> Dict[str, int]:
    """Per-stratum sample sizes for one symbol; unused capacity flows to other strata."""
    want = {k: int(round(quota * STRATUM_SHARE[k])) for k in STRATA}
    # make the targets sum exactly to quota
    diff = quota - sum(want.values())
    want["random_unmatched"] += diff
    got = {k: min(want[k], available.get(k, 0)) for k in STRATA}
    short = quota - sum(got.values())
    # redistribute shortfall: unmatched strata first (they are what makes recall measurable)
    for k in ("random_unmatched", "near_miss", "context", "identity"):
        if short <= 0:
            break
        room = available.get(k, 0) - got[k]
        add = min(room, short)
        got[k] += add
        short -= add
    return got


def near_miss(post: Any, symbol: str, company_name: str) -> bool:
    """Loose lexical hit that the strict matcher rejected: worth a human look for recall."""
    text = normalize_text_for_matching(
        " ".join(str(getattr(post, a, "") or "") for a in ("title", "summary", "content"))
    )
    tokens = {symbol.lower()}
    for tok in normalize_text_for_matching(company_name).split():
        if len(tok) >= 4 and tok not in {"inc", "corp", "corporation", "company", "group", "holdings",
                                         "international", "limited", "incorporated", "resources", "the"}:
            tokens.add(tok)
    return any(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text) for t in tokens)


def classify_pool(posts: List[Any], symbols: Sequence[str], names: Dict[str, str],
                  terms: Dict[str, Dict[str, List[str]]]) -> Dict[str, Dict[str, List[Dict[str, Any]]]]:
    """symbol -> stratum -> [{idx, match_type, identity_hits, context_hits}]"""
    out: Dict[str, Dict[str, List[Dict[str, Any]]]] = {s: {k: [] for k in STRATA} for s in symbols}
    for idx, post in enumerate(posts):
        blob = normalize_text_for_matching(
            " ".join(str(getattr(post, a, "") or "") for a in ("title", "summary", "content"))
        )
        for sym in symbols:
            t = terms.get(sym, {})
            cls = classify_post_for_symbol(
                post, blob, sym,
                company_name=names.get(sym, ""),
                identity_terms=t.get("identity_terms", []),
                context_terms=t.get("context_terms", []),
                strict_ticker=not names.get(sym),
            )
            if cls["match_type"] == "IDENTITY":
                stratum = "identity"
            elif cls["match_type"] == "CONTEXT":
                stratum = "context"
            elif near_miss(post, sym, names.get(sym, "")):
                stratum = "near_miss"
            else:
                stratum = "random_unmatched"
            out[sym][stratum].append({"idx": idx, **cls})
    return out


def draw_pairs(classified: Dict[str, Dict[str, List[Dict[str, Any]]]], total: int, seed: int) -> List[Dict[str, Any]]:
    rng = random.Random(seed)
    symbols = list(classified)
    quotas = allocate_quotas(symbols, total)
    pairs: List[Dict[str, Any]] = []
    for sym in symbols:
        avail = {k: len(v) for k, v in classified[sym].items()}
        targets = stratum_targets(quotas[sym], avail)
        for stratum, n in targets.items():
            for item in rng.sample(classified[sym][stratum], n):
                pairs.append({"symbol": sym, "stratum": stratum, **item})
    rng.shuffle(pairs)  # the labeller must not see symbols/strata grouped
    return pairs


# ───────────────────────────── scoring ─────────────────────────────

def _pos(label: int, strict: bool) -> bool:
    return label >= (2 if strict else 1)


def score_pairs(rows: List[Dict[str, Any]], populations: Dict[str, Dict[str, int]]) -> Dict[str, Any]:
    """rows: [{symbol, stratum, match_type, label}] with human labels (0/1/2).

    Precision is measured on the matched strata. Recall is a stratified estimate: each
    sampled pair stands for population[sym][stratum] / n_sampled pairs of its stratum.
    """
    by_sym: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_sym[r["symbol"]].append(r)

    def prec(items: List[Dict[str, Any]], strict: bool) -> Optional[float]:
        return round(sum(_pos(i["label"], strict) for i in items) / len(items), 4) if items else None

    def recall(items: List[Dict[str, Any]], pop: Dict[str, int], strict: bool, matched_strata: Sequence[str]) -> Optional[float]:
        n = defaultdict(int)
        for i in items:
            n[i["stratum"]] += 1
        tp = fn = 0.0
        for i in items:
            if not _pos(i["label"], strict):
                continue
            w = pop.get(i["stratum"], 0) / n[i["stratum"]]
            if i["stratum"] in matched_strata:
                tp += w
            else:
                fn += w
        return round(tp / (tp + fn), 4) if (tp + fn) > 0 else None

    result: Dict[str, Any] = {"per_symbol": {}, "overall": {}}
    for sym, items in sorted(by_sym.items()):
        pop = populations.get(sym, {})
        ident = [i for i in items if i["stratum"] == "identity"]
        anym = [i for i in items if i["stratum"] in ("identity", "context")]
        result["per_symbol"][sym] = {
            "pairs": len(items),
            "n_identity": len(ident), "n_matched": len(anym),
            "precision_direct_relevant": prec(ident, False),      # DIRECT matches with label >= 1
            "precision_direct_strict": prec(ident, True),         # DIRECT matches with label == 2
            "precision_any_match": prec(anym, False),
            "recall_direct": recall(items, pop, False, ("identity",)),
            "recall_any_match": recall(items, pop, False, ("identity", "context")),
            "positives": sum(_pos(i["label"], False) for i in items),
        }
    # overall = pooled over symbols (each symbol's strata weighted by its own population)
    ident_all = [r for r in rows if r["stratum"] == "identity"]
    any_all = [r for r in rows if r["stratum"] in ("identity", "context")]
    tp_d = tp_a = fn_d = fn_a = 0.0
    for sym, items in by_sym.items():
        pop = populations.get(sym, {})
        n = defaultdict(int)
        for i in items:
            n[i["stratum"]] += 1
        for i in items:
            if not _pos(i["label"], False):
                continue
            w = pop.get(i["stratum"], 0) / n[i["stratum"]]
            if i["stratum"] == "identity":
                tp_d += w
            else:
                fn_d += w
            if i["stratum"] in ("identity", "context"):
                tp_a += w
            else:
                fn_a += w
    result["overall"] = {
        "pairs": len(rows),
        "precision_direct_relevant": prec(ident_all, False),
        "precision_direct_strict": prec(ident_all, True),
        "precision_any_match": prec(any_all, False),
        "recall_direct": round(tp_d / (tp_d + fn_d), 4) if (tp_d + fn_d) else None,
        "recall_any_match": round(tp_a / (tp_a + fn_a), 4) if (tp_a + fn_a) else None,
    }
    return result


# ───────────────────────────── I/O ─────────────────────────────

def _open_ro(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db.resolve().as_posix()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def load_pool(db: Path, start: str, end: str, n: int, seed: int) -> List[Any]:
    conn = _open_ro(db)
    rows = conn.execute(
        "SELECT id, source, url, title, summary, full_content, published_at FROM scraped_articles "
        "WHERE published_at > ? AND published_at <= ? ORDER BY id",
        (start, end + " 23:59:59"),
    ).fetchall()
    conn.close()
    rng = random.Random(seed)
    if len(rows) > n:
        rows = rng.sample(rows, n)
    return [
        SimpleNamespace(
            id=r["id"], source=r["source"], url=r["url"], title=r["title"] or "",
            summary=r["summary"] or "", content=r["full_content"] or r["summary"] or "",
            keywords=[], published_at=str(r["published_at"]),
        )
        for r in rows
    ]


def load_config(db: Path) -> Dict[str, Any]:
    conn = _open_ro(db)
    row = conn.execute("SELECT * FROM app_config LIMIT 1").fetchone()
    conn.close()
    cfg = dict(row)
    for key in ("custom_symbols", "symbol_company_aliases"):
        try:
            cfg[key] = json.loads(cfg.get(key) or ("[]" if key == "custom_symbols" else "{}"))
        except Exception:
            cfg[key] = [] if key == "custom_symbols" else {}
    return cfg


async def build_terms(symbols: Sequence[str], names: Dict[str, str], descs: Dict[str, str], model: str) -> Dict[str, Dict[str, List[str]]]:
    """Generate identity/context terms exactly as production does (local Ollama only)."""
    from services.sentiment.engine import SentimentEngine

    engine = SentimentEngine(model_name=model)
    out: Dict[str, Dict[str, List[str]]] = {}
    for sym in symbols:
        res = await engine._generate_symbol_terms(
            sym, model, company_name=names.get(sym, ""), description=descs.get(sym, "")
        )
        out[sym] = {"mode": res["mode"], "identity_terms": res["identity_terms"], "context_terms": res["context_terms"]}
    return out


def cmd_export(args: argparse.Namespace) -> int:
    db = Path(args.db)
    if not db.exists():
        print(f"live DB not found: {db} (pass --db)")
        return 2
    cfg = load_config(db)
    symbols = [s.upper() for s in (args.symbols or cfg["custom_symbols"]) if s.upper() not in BUILTIN_IDENTITY_TERMS]
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    names: Dict[str, str] = {}
    descs: Dict[str, str] = {}
    override = json.loads(Path(args.names_file).read_text(encoding="utf-8")) if args.names_file else {}
    from services.ticker_info import get_business_description, get_company_name
    for sym in symbols:
        entry = override.get(sym) or {}
        names[sym] = str(entry.get("company_name") or cfg["symbol_company_aliases"].get(sym) or get_company_name(sym) or "")
        descs[sym] = str(entry.get("description") or get_business_description(sym) or "")
    missing = [s for s in symbols if not names[s]]
    if missing:
        print(f"WARNING: no company name resolved for {missing}; they will use strict ticker matching "
              f"(pass --names-file to supply them).")

    if args.terms_file:
        terms = json.loads(Path(args.terms_file).read_text(encoding="utf-8"))["terms"]
    else:
        model = args.model or str(cfg.get("extraction_model") or "").strip()
        if not model:
            print("no extraction model configured; pass --model")
            return 2
        terms = asyncio.run(build_terms(symbols, names, descs, model))
    (out_dir / "terms.json").write_text(
        json.dumps({"names": names, "descriptions": descs, "terms": terms}, indent=2), encoding="utf-8"
    )

    posts = load_pool(db, args.start, args.end, args.pool, args.seed)
    print(f"pool: {len(posts)} articles, symbols: {symbols}")
    classified = classify_pool(posts, symbols, names, terms)
    populations = {s: {k: len(v) for k, v in classified[s].items()} for s in symbols}
    pairs = draw_pairs(classified, args.pairs, args.seed)

    sheet_rows, key = [], {}
    for n, p in enumerate(pairs, 1):
        post = posts[p["idx"]]
        pid = f"P{n:03d}"
        sheet_rows.append({
            "pair_id": pid, "symbol": p["symbol"], "company": names.get(p["symbol"], ""),
            "company_description": descs.get(p["symbol"], ""),
            "published_at": post.published_at, "source": post.source, "title": post.title,
            "excerpt": re.sub(r"\s+", " ", (post.summary or post.content or ""))[:600],
            "url": post.url, "label": "", "notes": "",
        })
        key[pid] = {"symbol": p["symbol"], "article_id": post.id, "stratum": p["stratum"],
                    "match_type": p["match_type"], "identity_hits": p["identity_hits"], "context_hits": p["context_hits"]}
    with open(out_dir / "labeling_sheet.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=list(sheet_rows[0]))
        w.writeheader()
        w.writerows(sheet_rows)
    (out_dir / "answer_key.json").write_text(
        json.dumps({"seed": args.seed, "pool": len(posts), "populations": populations, "pairs": key}, indent=2),
        encoding="utf-8",
    )
    (out_dir / "README.txt").write_text(__doc__ or "", encoding="utf-8")
    by = defaultdict(lambda: defaultdict(int))
    for p in pairs:
        by[p["symbol"]][p["stratum"]] += 1
    print(f"wrote {len(pairs)} pairs to {out_dir}")
    for s in symbols:
        print(f"  {s}: {dict(by[s])}  population={populations[s]}")
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    out_dir = Path(args.out_dir)
    key = json.loads((out_dir / "answer_key.json").read_text(encoding="utf-8"))
    rows = []
    with open(out_dir / args.labels, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            raw = str(r.get("label", "")).strip()
            if raw == "":
                continue
            if raw not in {"0", "1", "2"}:
                print(f"bad label {raw!r} for {r['pair_id']}; use 0, 1 or 2")
                return 2
            meta = key["pairs"][r["pair_id"]]
            rows.append({"symbol": meta["symbol"], "stratum": meta["stratum"],
                         "match_type": meta["match_type"], "label": int(raw)})
    total = len(key["pairs"])
    if len(rows) < total:
        print(f"WARNING: only {len(rows)}/{total} pairs are labelled; results are incomplete")
    res = score_pairs(rows, key["populations"])
    print(json.dumps(res, indent=2))
    (out_dir / "score.json").write_text(json.dumps(res, indent=2), encoding="utf-8")
    return 0


def load_posts_by_id(db: Path, ids: Sequence[int]) -> Dict[int, Any]:
    conn = _open_ro(db)
    out: Dict[int, Any] = {}
    ids = list(ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ",".join("?" * len(chunk))
        for r in conn.execute(
            f"SELECT id, source, url, title, summary, full_content, published_at FROM scraped_articles WHERE id IN ({q})",
            chunk,
        ):
            out[r["id"]] = SimpleNamespace(
                id=r["id"], source=r["source"], url=r["url"], title=r["title"] or "",
                summary=r["summary"] or "", content=r["full_content"] or r["summary"] or "",
                keywords=[], published_at=str(r["published_at"]),
            )
    conn.close()
    return out


def cmd_rescore(args: argparse.Namespace) -> int:
    """Re-classify the existing labelled pairs with the CURRENT matcher (no new labelling)."""
    out_dir = Path(args.out_dir)
    key = json.loads((out_dir / "answer_key.json").read_text(encoding="utf-8"))
    tj = json.loads((out_dir / "terms.json").read_text(encoding="utf-8"))
    names, terms = tj["names"], tj["terms"]
    labels = {}
    with open(out_dir / args.labels, newline="", encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            if str(r.get("label", "")).strip() in {"0", "1", "2"}:
                labels[r["pair_id"]] = int(r["label"])
    posts = load_posts_by_id(Path(args.db), [m["article_id"] for m in key["pairs"].values()])
    rows = []
    for pid, meta in key["pairs"].items():
        post = posts.get(meta["article_id"])
        if post is None or pid not in labels:
            continue
        sym = meta["symbol"]
        blob = normalize_text_for_matching(" ".join(str(getattr(post, a, "") or "") for a in ("title", "summary", "content")))
        t = terms.get(sym, {})
        # Production drops commentary (#122) before matching, so such pairs never reach DIRECT.
        if filter_commentary_posts([post], (LOGIC.get("article_filters") or {}).get("exclude_commentary"))[0] == []:
            rows.append({"pair_id": pid, "symbol": sym, "title": post.title, "label": labels[pid],
                         "before": meta["match_type"], "after": "FILTERED"})
            continue
        cls = classify_post_for_symbol(
            post, blob, sym, company_name=names.get(sym, ""),
            identity_terms=t.get("identity_terms", []), context_terms=t.get("context_terms", []),
            strict_ticker=not names.get(sym),
        )
        rows.append({"pair_id": pid, "symbol": sym, "title": post.title, "label": labels[pid],
                     "before": meta["match_type"], "after": cls["match_type"]})
    def prec(items, strict):
        d = [r for r in items if r["after"] == "IDENTITY"]
        return (round(sum(1 for r in d if r["label"] >= (2 if strict else 1)) / len(d), 4), len(d)) if d else (None, 0)
    res = {"pairs": len(rows),
           "direct_before": sum(1 for r in rows if r["before"] == "IDENTITY"),
           "direct_after": sum(1 for r in rows if r["after"] == "IDENTITY"),
           "precision_relevant(label>=1)": prec(rows, False), "precision_strict(label=2)": prec(rows, True),
           "per_symbol": {s: {"relevant": prec([r for r in rows if r["symbol"] == s], False),
                              "strict": prec([r for r in rows if r["symbol"] == s], True)}
                          for s in sorted({r["symbol"] for r in rows})},
           "label2_demoted_below_direct": [r for r in rows if r["label"] == 2 and r["before"] == "IDENTITY" and r["after"] != "IDENTITY"],
           "label2_not_direct_after": [r for r in rows if r["label"] == 2 and r["after"] != "IDENTITY"],
           "still_direct_but_label0": [(r["pair_id"], r["symbol"], r["title"][:90]) for r in rows if r["after"] == "IDENTITY" and r["label"] == 0]}
    print(json.dumps(res, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("--db", required=True, help="live trading_system.db (opened read-only)")
    e.add_argument("--out-dir", default="entity_labels_117")
    e.add_argument("--model", default="", help="local Ollama model for term generation (default: configured extraction model)")
    e.add_argument("--symbols", nargs="*")
    e.add_argument("--names-file", help='JSON {"NET": {"company_name": "...", "description": "..."}}')
    e.add_argument("--terms-file", help="reuse a previous terms.json instead of calling the model")
    e.add_argument("--pool", type=int, default=DEFAULT_POOL)
    e.add_argument("--pairs", type=int, default=DEFAULT_PAIRS)
    e.add_argument("--seed", type=int, default=DEFAULT_SEED)
    e.add_argument("--start", default=DEFAULT_START)
    e.add_argument("--end", default=DEFAULT_END)
    e.set_defaults(fn=cmd_export)
    s = sub.add_parser("score")
    s.add_argument("--out-dir", default="entity_labels_117")
    s.add_argument("--labels", default="labeling_sheet.csv", help="the labelled CSV inside out-dir")
    s.set_defaults(fn=cmd_score)
    r = sub.add_parser("rescore", help="re-classify the labelled pairs with the current matcher")
    r.add_argument("--db", required=True)
    r.add_argument("--out-dir", default="entity_labels_117")
    r.add_argument("--labels", default="labeling_sheet.csv")
    r.set_defaults(fn=cmd_rescore)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
