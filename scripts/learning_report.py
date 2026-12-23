"""Show what the learning ledger has collected: repeatedly penalized lines and suggested rewordings.

Usage: python3 scripts/learning_report.py [--min 2]
Zero model calls. Review the suggestions, then update projects.json or data/profile/golden/*.json by hand.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

LEDGER = Path(__file__).resolve().parents[1] / "data/learning/ledger.json"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min", type=int, default=2)
    args = parser.parse_args()
    if not LEDGER.exists():
        print("No ledger yet. It fills as CVs are scored.")
        return
    data = json.loads(LEDGER.read_text())
    lines = sorted(data["lines"].values(), key=lambda line: line["count"], reverse=True)
    print(f"Scored drafts: {data.get('scored_drafts', 0)}\n")
    for line in lines:
        if line["count"] < args.min:
            continue
        rules = ", ".join(f"{rule} x{n}" for rule, n in line["rules"].items())
        families = ", ".join(f"{fam} x{n}" for fam, n in line["families"].items())
        print(f"[{line['count']}x] {line['text'][:110]}\n    rules: {rules} | families: {families}")
        for fix, n in sorted(line.get("fixes", {}).items(), key=lambda item: -item[1])[:2]:
            print(f"    suggested ({n}x): {fix[:140]}")
        print(f"    last reason: {line.get('last_reason', '')[:160]}\n")


if __name__ == "__main__":
    main()
