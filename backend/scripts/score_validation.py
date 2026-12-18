"""
Score → outcome validation CLI.

Manual companion to the auto-run scheduler (main.py) and the frontend
endpoint (GET /api/v1/alpha/score-validation). All three share the same
report logic in services/score_validation.py.

Usage:  python backend/scripts/score_validation.py [--fetch]
        --fetch   pull price history for opportunity symbols that lack it
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))

from database.engine import SessionLocal
from database.models import TradingOpportunity
from services.score_validation import compute_report, refresh_price_history


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Score→outcome validation.")
    parser.add_argument("--fetch", action="store_true",
                        help="Pull price history for opportunity symbols that lack it")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        symbols = [o.symbol for o in db.query(TradingOpportunity).all() if o.symbol]
        if args.fetch:
            result = refresh_price_history(db, symbols)
            print(f"Fetched {len(result['fetched'])} — "
                  f"still missing: {result['still_missing'] or 'none'}")
        report = compute_report(db)
    finally:
        db.close()

    print(f"Score→outcome validation  ({report['as_of']})")
    print(f"benchmark: {report['benchmark']}   "
          f"opportunities: {report['total_opportunities']}")
    print("=" * 78)
    print(f"{'bucket':<8}{'n':>4}{'immature':>9}   "
          + "  ".join(f"{h}d ret%   " for h in report["horizons"])
          + "  " + "  ".join(f"{h}d alpha%" for h in report["horizons"]))
    print("-" * 78)
    for b in report["buckets"]:
        parts = "".join(
            f"{b['fwd'][h]:6.2f}  " if b["fwd"][h] is not None else "  n/a  "
            for h in report["horizons"]
        )
        alpha_parts = "".join(
            f"{b['alpha'][h]:6.2f}  " if b["alpha"][h] is not None else "  n/a  "
            for h in report["horizons"]
        )
        print(f"{b['label']:<8}{b['n']:>4}{b['immature']:>9}   "
              + parts + "  " + alpha_parts)
    print("=" * 78)
    print(f"\n{report['matured']}/{report['total_opportunities']} opportunities "
          f"have matured outcomes. The rest were scored recently — forward "
          f"windows haven't elapsed yet.")
    print(f"Hit rate (5d positive): {report['hit_rate_5d']['positive']}/"
          f"{report['hit_rate_5d']['n']} of matured rows.")


if __name__ == "__main__":
    main()
