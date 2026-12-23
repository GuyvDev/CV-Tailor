"""Apply scorer fixes in code: precise, verifiable edits instead of a second blind rewrite.

A fix is applied only when it cannot add unsupported content:
- bullets: an exact bank fact, deletion, or a rewrite whose numbers all exist in that project's bank facts;
- profile: replacement of the quoted span, with numbers limited to the bank / canonical profile;
- weak_project_choice: swap in an existing bank project (its first facts);
- keyword_gap: add a skill that exists in the skills bank.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.data_loader import ProfileData
from app.resume_schema import ProjectEntry, ResumeDraft
from app.review_schema import Deduction
from app.services.cv_quality import MAX_WORDS, _norm, _plain

NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)?")


@dataclass
class PatchResult:
    draft: ResumeDraft
    applied: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in NUMBER_RE.findall(_plain(text))}


def _bank(profile: ProfileData) -> dict[str, dict]:
    return {str(p.get("title", "")): p for p in profile.projects}


def _bank_fact(fix: str, profile: ProfileData) -> tuple[str, str] | None:
    probe = _norm(fix)
    for title, project in _bank(profile).items():
        for fact in project.get("facts", []):
            if _norm(fact) == probe:
                return title, fact.rstrip(".")
    return None


def _safe_rewrite(fix: str, allowed_text: str) -> bool:
    return 0 < len(_plain(fix).split()) <= MAX_WORDS and _numbers(fix) <= _numbers(allowed_text)


def apply_fixes(draft: ResumeDraft, deductions: list[Deduction], profile: ProfileData) -> PatchResult:
    result = PatchResult(draft.model_copy(deep=True))
    bank = _bank(profile)
    skills_vocab = {_norm(item): item for items in profile.skills.values() for item in items}
    for d in deductions:
        if not d.points:
            continue
        label = f"{d.rule}: {_plain(d.quote)[:60]}"
        if _apply_one(result.draft, d, profile, bank, skills_vocab):
            result.applied.append(label)
        else:
            result.skipped.append(label)
    return result


def _apply_one(draft: ResumeDraft, d: Deduction, profile: ProfileData, bank: dict, skills_vocab: dict) -> bool:
    quote, fix = _norm(d.quote), d.fix.strip()
    if d.rule == "keyword_gap":
        skill = skills_vocab.get(_norm(fix))
        if not skill or not draft.skills:
            return False
        if all(_norm(item) != _norm(skill) for b in draft.skills for item in b.items):
            draft.skills[0].items.append(skill)
        return True
    if d.rule == "sparse_project":
        project = next((p for p in draft.projects if _norm(p.title) == quote), None)
        fact = _bank_fact(fix, profile) if fix else None
        if project is None or fact is None or fact[0] != project.title or len(project.bullets) >= 3:
            return False
        project.bullets.append(fact[1])
        return True
    if d.rule == "weak_project_choice":
        new = bank.get(fix) or next((p for t, p in bank.items() if _norm(t) == _norm(fix)), None)
        index = next((i for i, p in enumerate(draft.projects) if _norm(p.title) == quote), None)
        if new is None or index is None or any(p.title == new["title"] for p in draft.projects):
            return False
        facts = [f.rstrip(".") for f in new.get("facts", [])][:max(2, len(draft.projects[index].bullets))]
        draft.projects[index] = ProjectEntry(title=new["title"], stack=new.get("header_stack", [])[:2],
                                             dates=new.get("header_dates", ""), bullets=facts[:3])
        return True
    for project in draft.projects:
        for i, bullet in enumerate(project.bullets):
            if _norm(bullet) != quote and quote not in _norm(bullet):
                continue
            if fix == "":
                if len(project.bullets) <= 1:
                    return False
                project.bullets.pop(i)
                return True
            fact = _bank_fact(fix, profile)
            source = bank.get(project.title, {})
            if fact and fact[0] == project.title:
                project.bullets[i] = fact[1]
                return True
            if not fact and _safe_rewrite(fix, " ".join(source.get("facts", [])) + " " + bullet):
                project.bullets[i] = fix.rstrip(".")
                return True
            return False
    if quote and quote in _norm(draft.profile) and fix:
        allowed = profile.master_profile + " " + " ".join(f for p in bank.values() for f in p.get("facts", []))
        if not _numbers(fix) <= _numbers(allowed + " " + draft.profile):
            return False
        span = _locate(draft.profile, d.quote)
        if span is None:
            return False
        draft.profile = draft.profile[:span[0]] + fix + draft.profile[span[1]:]
        return True
    return False


def _locate(text: str, quote: str) -> tuple[int, int] | None:
    """Find the quoted span in text, tolerating markup and whitespace differences."""
    start = text.find(quote)
    if start >= 0:
        return start, start + len(quote)
    words = [re.escape(w) for w in _plain(quote).split()]
    if not words:
        return None
    match = re.search(r"(?:#strong\[|#emph\[|\])*\s*".join(words), text)
    return (match.start(), match.end()) if match else None
