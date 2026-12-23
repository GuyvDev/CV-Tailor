"""Golden regression: run each golden family's reference job through the live API and compare.

Usage:  python3 scripts/golden_regression.py [--api http://localhost:8000] [--only embedded,ml_cv]
Costs one normal pipeline run per family. Prints family selection, scores, deductions, and how far
the tailored CV drifted from the golden base. Writes outputs/golden_regression_<timestamp>.json.
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "data/profile/golden"


def _post(api: str, payload: dict) -> str:
    request = urllib.request.Request(f"{api}/api/generate", json.dumps(payload).encode(),
                                     {"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(request))["job_id"]


def _get(api: str, job_id: str) -> dict:
    return json.load(urllib.request.urlopen(f"{api}/api/jobs/{job_id}"))


def _bullets(draft: dict) -> set[str]:
    return {b.strip().rstrip(".") for p in draft.get("projects", []) for b in p.get("bullets", [])}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    families = [json.loads(p.read_text()) for p in sorted(GOLDEN.glob("*.json"))]
    if args.only:
        families = [f for f in families if f["family"] in args.only.split(",")]
    jobs = {}
    for family in families:
        jd = (ROOT / "data/profile" / family["reference_job"]).read_text()
        jobs[_post(args.api, {"job_description": jd, "label": f"golden-regression-{family['family']}",
                              "template": "default", "provider": "auto"})] = family
    results, pending = [], dict(jobs)
    while pending:
        time.sleep(6)
        for job_id in list(pending):
            meta = _get(args.api, job_id)
            if meta["status"] not in ("completed", "failed", "stopped"):
                continue
            family = pending.pop(job_id)
            row = {"family": family["family"], "job_id": job_id, "status": meta["status"],
                   "selected": meta.get("extra", {}).get("golden_family"),
                   "quality": meta.get("quality_score"), "match": meta.get("match_score")}
            out = ROOT / "outputs" / job_id
            if (out / "draft.json").exists():
                golden, tailored = _bullets(family["draft"]), _bullets(json.loads((out / "draft.json").read_text()))
                row["golden_bullets_kept"] = f"{len(golden & tailored)}/{len(golden)}"
            if (out / "score_report.json").exists():
                row["deductions"] = [f"-{d['points']} {d['rule']}: {d['quote'][:70]}"
                                     for d in json.loads((out / "score_report.json").read_text()).get("deductions", [])]
            results.append(row)
            print(f"{row['family']:10} selected={row['selected']!s:10} Q={row['quality']} M={row['match']} "
                  f"kept={row.get('golden_bullets_kept')} {row['status']}")
            for line in row.get("deductions", []):
                print("    " + line)
    report = ROOT / "outputs" / f"golden_regression_{datetime.now():%Y%m%d_%H%M}.json"
    report.write_text(json.dumps(results, indent=2, ensure_ascii=False))
    print(f"\nSaved {report.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
