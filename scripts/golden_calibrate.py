"""Calibrate golden CVs against their reference jobs: score -> apply fixes in code -> re-score.

Run inside the API container (uses its provider login), from the repo root:
  docker compose exec -T api python - [--write] [--only embedded] [--rounds 2] < scripts/golden_calibrate.py
Costs one scorer call per round per family. --write saves an improved golden (owner_approved stays false).
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, "/app")

from app.data_loader import load_profile_data  # noqa: E402
from app.main import _provider_candidates, _resume_generator  # noqa: E402
from app.models import GenerateRequest  # noqa: E402
from app.renderer import render_resume  # noqa: E402
from app.services import ledger  # noqa: E402
from app.services.compiler_client import CompilerClient  # noqa: E402
from app.services.cv_quality import apply_extra_findings, ats_text_check  # noqa: E402
from app.services.golden import golden_draft  # noqa: E402
from app.services.openai_service import enforce_active_profile_scope  # noqa: E402
from app.services.patcher import apply_fixes  # noqa: E402

PROFILE_DIR = Path("/app/data/profile")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--only", default="")
    parser.add_argument("--rounds", type=int, default=2)
    args = parser.parse_args(sys.argv[1:])
    profile = load_profile_data(PROFILE_DIR)
    generator = _resume_generator(_provider_candidates("auto", "")[0])
    compiler = CompilerClient("http://typst-compiler:8001")
    ledger_file = ledger.ledger_path(PROFILE_DIR.parent)
    for family in profile.golden:
        if args.only and family["family"] not in args.only.split(","):
            continue
        jd = (PROFILE_DIR / family["reference_job"]).read_text()
        request = GenerateRequest(job_description=jd, label=f"calibrate-{family['family']}")
        draft = enforce_active_profile_scope(profile, golden_draft(family))
        best = None
        for round_no in range(1, args.rounds + 1):
            compiled = asyncio.run(compiler.compile(render_resume(profile.template, draft, profile.personalization)))
            if not compiled.success or compiled.page_count != 1:
                print(f"{family['family']} round {round_no}: does not fit one page ({compiled.page_count})")
                break
            report = generator.score_resume(profile, request, draft, 1, round_no, "success=True, page_count=1, log=n/a")
            report = apply_extra_findings(report, ats_text_check(base64.b64decode(compiled.pdf_base64), draft))
            ledger.record(ledger_file, family["family"], report.deductions, quality=report.quality_score)
            print(f"\n{family['family']} round {round_no}: Q={report.quality_score} M={report.match_score}")
            for d in report.deductions:
                print(f"   -{d.points} [{d.rule}] {d.quote[:80]}\n        fix: {d.fix[:110]}")
            if best is None or report.quality_score > best[1]:
                best = (draft, report.quality_score)
            if report.quality_score >= 100:
                break
            patch = apply_fixes(draft, report.deductions, profile)
            print(f"   patch: applied={patch.applied} skipped={patch.skipped}")
            if not patch.applied:
                break
            draft = enforce_active_profile_scope(profile, patch.draft)
        if args.write and best is not None:
            path = PROFILE_DIR / "golden" / f"{family['family']}.json"
            stored = json.loads(path.read_text())
            stored["draft"] = json.loads(best[0].model_dump_json())
            stored["calibrated_quality"] = best[1]
            stored["owner_approved"] = False
            path.write_text(json.dumps(stored, indent=2, ensure_ascii=False) + "\n")
            print(f"   saved {path.name} (best Q={best[1]})")


if __name__ == "__main__":
    main()
