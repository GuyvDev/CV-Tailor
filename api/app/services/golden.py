"""Golden base CVs: one owner-approved CV per role family, tailored per job instead of written from scratch."""
from __future__ import annotations

import re

from app.resume_schema import ResumeDraft

MIN_SIGNAL_SCORE = 3
TITLE_WEIGHT = 10

TAILOR_INSTRUCTIONS = """The previous draft is the owner-approved golden CV for the "{label}" role family.
Retarget it to this specific job with minimal, high-value changes:
- Mirror the exact job title and the job's top supported keywords in the profile.
- Keep golden bullets verbatim unless a change clearly improves fit for this job.
- Keep the golden project set. Swap a project or bullet only for a clearly stronger match from the project bank (use bank facts verbatim).
- Never add a project just to fill space; the golden page length is intentional.
- Pick the coursework bullet and skills ordering for this job.
- Never lengthen bullets, and never add claims beyond the project bank.
- Frame the candidate's work as academic and project work. Never write 'X experience' or 'professional' for coursework."""


def _count(text: str, signal: str) -> int:
    return len(re.findall(rf"(?<![A-Za-z0-9]){re.escape(signal)}(?![A-Za-z0-9])", text, flags=re.IGNORECASE))


def score_families(job_description: str, golden: list[dict]) -> list[tuple[int, dict]]:
    # The job title outweighs shared boilerplate (e.g. one company's common "about us" text).
    title = next((line for line in job_description.splitlines() if line.strip()), "")
    scored = []
    for family in golden:
        signals = family.get("signals", {})
        score = sum(int(weight) * (_count(job_description, signal) + TITLE_WEIGHT * _count(title, signal))
                    for signal, weight in signals.items())
        scored.append((score, family))
    return sorted(scored, key=lambda item: item[0], reverse=True)


def select_golden(job_description: str, golden: list[dict]) -> dict | None:
    """Best-matching enabled golden family, or None when the job matches no family clearly."""
    enabled = [family for family in golden if family.get("enabled", True) and family.get("draft")]
    ranked = score_families(job_description, enabled)
    if not ranked or ranked[0][0] < MIN_SIGNAL_SCORE:
        return None
    return ranked[0][1]


def golden_draft(family: dict) -> ResumeDraft:
    return ResumeDraft.model_validate(family["draft"])


def tailor_instructions(family: dict) -> str:
    return TAILOR_INSTRUCTIONS.format(label=family.get("label", family.get("family", "")))
