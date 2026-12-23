"""Deterministic CV quality checks: rubric deductions, lints, keyword coverage, ATS text check.

Quality is "100 minus verifiable deductions". The LLM scorer may only deduct by rubric rule and
must quote the exact draft text; code lints add deterministic deductions. No extra model calls.
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

from app.data_loader import ProfileData
from app.resume_schema import ResumeDraft
from app.review_schema import Deduction, ResumeScoreReport

# rule id -> (points, description shown to the scorer)
RUBRIC: dict[str, tuple[int, str]] = {
    "unsupported_claim": (6, "A claim, number or scope not supported by the profile, project bank or claim_limits."),
    "vague_bullet": (3, "A bullet with no concrete result, number, scope or interesting finding."),
    "unclear_or_gimmicky": (2, "Hard to understand on first read, casual/theatrical wording, colon twist, or negative framing."),
    "long_or_multi_idea": (2, "Over 25 words, or several distinct achievements in one bullet. One result with its baseline and a short 'by/with' hint of how is ONE idea; do not deduct for that pattern."),
    "tool_list_or_filler": (2, "Tool laundry list, spec-number filler, or generic tail."),
    "redundant": (2, "Repeats a fact or verb pattern already shown elsewhere."),
    "profile_not_targeted": (3, "Profile does not mirror the target role or misses the strongest relevant theme."),
    "weak_project_choice": (3, "A clearly stronger, relevant bank project or fact was left out for a weaker one."),
    "keyword_gap": (2, "A must-have skill from the job that the candidate verifiably has is missing from the CV."),
    "profile_note": (0, "Profile wording suggestion when objective targeting is already met. Logged only."),
    "weak_bank_fact": (0, "An owner-approved bank fact that still reads weak. No score impact; logged for owner review. Give a better wording as fix."),
}
# deterministic lint rules (code-only)
LINT_POINTS = {"long_bullet": 2, "banned_opener": 2, "too_many_bullets": 2, "repeated_opener": 1,
               "ats_text": 4, "ats_keyword_split": 1, "profile_title_mirror": 2}
BANNED_OPENERS = {"took", "raced", "caught", "taught", "chased", "let", "turned", "steered",
                  "responsible", "worked", "helped", "involved", "assisted"}
MAX_WORDS = 25
APPROVE_AT = 95


@dataclass
class LintFinding:
    rule: str
    quote: str
    reason: str

    @property
    def points(self) -> int:
        return LINT_POINTS.get(self.rule, 1)


def _plain(value: str) -> str:
    value = re.sub(r"#(?:strong|emph)\[(.*?)\]", r"\1", value)
    return re.sub(r"\s+", " ", value).strip()


def _norm(value: str) -> str:
    value = re.sub(r"(?<=\d)\s*\u00d7", "x", _plain(value)).lower().rstrip(".")
    return re.sub(r"[^a-z0-9%+.]+", " ", value).strip()


def draft_text(draft: ResumeDraft) -> str:
    parts = [draft.profile, *draft.education.bullets]
    for project in draft.projects:
        parts += [project.title, *project.stack, *project.bullets]
    for bucket in draft.skills:
        parts += [bucket.category, *bucket.items]
    return "\n".join(_plain(part) for part in parts)


def lint_draft(draft: ResumeDraft) -> list[LintFinding]:
    findings: list[LintFinding] = []
    openers: dict[str, int] = {}
    for project in draft.projects:
        if len(project.bullets) > 3:
            findings.append(LintFinding("too_many_bullets", project.title, f"{len(project.bullets)} bullets; max 3."))
        for bullet in project.bullets:
            words = _plain(bullet).split()
            if len(words) > MAX_WORDS:
                findings.append(LintFinding("long_bullet", bullet, f"{len(words)} words; max {MAX_WORDS}."))
            first = words[0].lower().strip(",.") if words else ""
            if first in BANNED_OPENERS:
                findings.append(LintFinding("banned_opener", bullet, f"Starts with '{words[0]}'; use a standard strong verb."))
            openers[first] = openers.get(first, 0) + 1
    for verb, count in openers.items():
        if verb and count > 2:
            findings.append(LintFinding("repeated_opener", verb, f"'{verb}' opens {count} bullets; vary the verbs."))
    title = _norm(draft.job_title)
    title_words = [w for w in title.split() if len(w) > 3 and w not in {"junior", "senior", "student", "intern"}]
    if title_words and not any(w in _norm(draft.profile) for w in title_words):
        findings.append(LintFinding("profile_title_mirror", draft.job_title, "Profile does not echo the target job title."))
    return findings


def _vocabulary(profile: ProfileData) -> set[str]:
    terms: set[str] = set()
    for items in profile.skills.values():
        terms.update(str(item) for item in items)
    for project in profile.projects:
        terms.update(str(item) for item in project.get("stack", []))
        terms.update(str(item) for item in project.get("header_stack", []))
    return {re.sub(r"\s*\(.*?\)", "", term).strip() for term in terms if len(term) >= 1}


def _contains(text: str, term: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9+#]){re.escape(term)}(?![A-Za-z0-9+#])", text, flags=re.IGNORECASE) is not None


@dataclass
class KeywordCoverage:
    in_job: list[str] = field(default_factory=list)
    covered: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)

    @property
    def ratio(self) -> float:
        return len(self.covered) / len(self.in_job) if self.in_job else 1.0


def keyword_coverage(draft: ResumeDraft | None, profile: ProfileData, job_description: str) -> KeywordCoverage:
    """Candidate-supported skills that the job mentions, and whether the CV shows them."""
    in_job = sorted(term for term in _vocabulary(profile) if len(term) > 1 and _contains(job_description, term))
    text = draft_text(draft) if draft else ""
    covered = [term for term in in_job if _contains(text, term)]
    return KeywordCoverage(in_job, covered, [term for term in in_job if term not in covered])


def ats_text_check(pdf_bytes: bytes, draft: ResumeDraft) -> list[LintFinding]:
    """What a text-layer (non-OCR) ATS parser extracts: contact, headings, glyphs, bullet text."""
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - optional in minimal test environments
        return []
    try:
        text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(pdf_bytes)).pages)
    except Exception:  # an unreadable PDF must never fail the job; the check is advisory
        return []
    flat = re.sub(r"\s+", " ", text)
    findings: list[LintFinding] = []
    checks = {"name": draft.contact.name, "email": draft.contact.email,
              "phone": re.sub(r"\D", "", draft.contact.phone)}
    digits = re.sub(r"\D", "", flat)
    for key, value in checks.items():
        if value and ((key == "phone" and value not in digits) or (key != "phone" and value.lower() not in flat.lower())):
            findings.append(LintFinding("ats_text", key, f"Contact {key} not extractable from the PDF text layer."))
    for heading in ("PROFILE", "EDUCATION", "PROJECTS", "SKILLS"):
        if heading not in text.upper():
            findings.append(LintFinding("ats_text", heading, f"Section heading {heading} not found in extracted text."))
    if "�" in text:
        findings.append(LintFinding("ats_text", "�", "Unrecognized glyphs in the extracted text."))
    squashed_pdf = _norm(flat).replace(" ", "")
    for project in draft.projects:
        for bullet in project.bullets:
            probe = "".join(_norm(bullet).split()[:6])
            if probe and probe not in squashed_pdf:
                findings.append(LintFinding("ats_text", bullet, "Bullet text not recovered in reading order."))
    for bucket in draft.skills:
        for item in bucket.items:
            term = re.sub(r"\s*\(.*?\)", "", _plain(item)).strip()
            if term and not _contains(flat, term) and term.replace(" ", "").lower() in flat.replace(" ", "").lower():
                findings.append(LintFinding("ats_keyword_split", term, f"Skill '{term}' is split in the PDF text layer (kerning); some ATS may miss it."))
    return findings


def scorer_rubric_text() -> str:
    rules = "\n".join(f"  - `{rule}` (-{points}): {desc}" for rule, (points, desc) in RUBRIC.items())
    return f"""Quality is computed by code as 100 minus valid deductions. Report every problem as a deduction:
- Each deduction has `rule` (one of the ids below), `quote` (exact text copied from the draft JSON), `reason`
  and `fix`. The fix is applied automatically by code, so it must be exact and final:
  * bullet: an exact project-bank fact (prefer the same project), or a rewrite of the quoted bullet that adds no
    new numbers or claims (max 25 words), or "" to delete the bullet;
  * profile: replacement text for exactly the quoted span;
  * weak_project_choice: quote the weak project's title, fix = the exact bank title to use instead;
  * keyword_gap: quote any text, fix = the exact skill name from the skills bank to add.
- Only deduct when you can give a fix that makes the draft better. No fix, no deduction.
- A deduction whose quote is not found verbatim in the draft is discarded. Do not deduct for anything not listed.
- Owner-approved project-bank facts (bullets that match a bank fact) are curated separately. Never use
  vague_bullet, unclear_or_gimmicky or long_or_multi_idea on them; report wording concerns as `weak_bank_fact`
  (0 points) with a better wording as fix. They can still get weak_project_choice, redundant or unsupported_claim.
- If you find no rule violations, return an empty list; a clean draft scores 100.
- `quality_score` you return is informational only; `match_score` stays your holistic role-fit judgment
  and is naturally capped by real gaps (for example required years of experience).
Rubric rules:
{rules}"""


def _quote_in_draft(quote: str, draft: ResumeDraft) -> bool:
    probe = _norm(quote)
    return bool(probe) and probe in _norm(draft_text(draft) + "\n" + draft.job_title)


def apply_extra_findings(report: ResumeScoreReport, findings: list[LintFinding]) -> ResumeScoreReport:
    """Add post-compile findings (e.g. ATS text check) to an already computed report."""
    if not findings:
        return report
    extra = [Deduction(rule=f.rule, quote=f.quote, reason=f.reason, points=f.points) for f in findings]
    quality = max(0, report.quality_score - sum(d.points for d in extra))
    return report.model_copy(update={
        "quality_score": quality,
        "deductions": [*report.deductions, *extra],
        "decision": "approve" if quality >= APPROVE_AT and report.decision == "approve" else "revise",
        "revision_brief": report.revision_brief + "\n- " + "\n- ".join(f"[{d.rule}] {d.reason}" for d in extra),
    })


WORDING_RULES = {"vague_bullet", "unclear_or_gimmicky", "long_or_multi_idea"}


def bank_fact_set(profile: ProfileData | None) -> set[str]:
    if profile is None:
        return set()
    return {_norm(fact) for project in profile.projects for fact in project.get("facts", [])}


def profile_is_targeted(draft: ResumeDraft, profile: ProfileData, job_description: str) -> bool:
    """Objective targeting: profile echoes the job title and names 2+ supported job keywords."""
    text = _norm(draft.profile)
    title_words = [w for w in _norm(draft.job_title).split()
                   if len(w) > 3 and w not in {"junior", "senior", "student", "intern", "program", "fellows"}]
    echoes_title = not title_words or any(w in text for w in title_words)
    keywords = keyword_coverage(None, profile, job_description).in_job
    named = sum(1 for term in keywords if _contains(draft.profile, term))
    # With fewer than 2 supported job keywords there is no objective test; defer to the scorer.
    return echoes_title and len(keywords) >= 2 and named >= 2


def _valid_project_swap(fix: str, draft: ResumeDraft, profile: ProfileData | None) -> bool:
    if profile is None:
        return True
    titles = {_norm(str(p.get("title", ""))) for p in profile.projects}
    return _norm(fix) in titles and _norm(fix) not in {_norm(p.title) for p in draft.projects}


def apply_rubric_score(report: ResumeScoreReport, draft: ResumeDraft, lints: list[LintFinding],
                       profile: ProfileData | None = None, job_description: str = "") -> ResumeScoreReport:
    bank = bank_fact_set(profile)
    targeted = bool(profile and job_description and profile_is_targeted(draft, profile, job_description))
    valid: list[Deduction] = []
    seen: set[tuple[str, str]] = set()
    for item in report.deductions:
        rule = item.rule
        if rule in WORDING_RULES and _norm(item.quote) in bank:
            rule = "weak_bank_fact"  # curated wording: log for owner review, no score impact
        if rule == "weak_project_choice" and not _valid_project_swap(item.fix, draft, profile):
            continue  # no valid fix, no deduction (prevents swap flip-flops)
        if rule == "profile_not_targeted" and targeted:
            rule = "profile_note"  # objective targeting already met: log only
        key = (rule, _norm(item.quote))
        if rule in RUBRIC and key not in seen and _quote_in_draft(item.quote, draft):
            seen.add(key)
            valid.append(item.model_copy(update={"rule": rule, "points": RUBRIC[rule][0]}))
    lint_deductions = [Deduction(rule=f.rule, quote=f.quote, reason=f.reason, points=f.points) for f in lints]
    quality = max(0, 100 - sum(d.points for d in valid) - sum(d.points for d in lint_deductions))
    fixes = [f"[{d.rule}] \"{_plain(d.quote)[:120]}\": {d.reason}" + (f" -> fix: {d.fix}" if d.fix else "")
             for d in [*valid, *lint_deductions] if d.points]
    brief = report.revision_brief
    if fixes:
        brief = "Fix exactly these items and keep everything else verbatim:\n- " + "\n- ".join(fixes) + (
            f"\n{brief}" if brief else "")
    # Recommendations come only from valid, scored deductions, so they always agree with the score.
    scored = [d for d in [*valid, *lint_deductions] if d.points]
    recommendations = [f"{_plain(d.quote)[:80]}: " + (f"-> {d.fix}" if d.fix else d.reason) for d in scored]
    summary = report.summary
    if not scored:
        summary = re.split(r"(?<=[.!?])\s+", summary.strip(), maxsplit=1)[0]  # keep the verdict, drop leftover advice
    return report.model_copy(update={
        "quality_score": quality,
        "deductions": [*valid, *lint_deductions],
        "decision": "approve" if quality >= APPROVE_AT else "revise",
        "recommendations": recommendations,
        "gaps": [d.reason for d in scored],
        "summary": summary,
        "revision_brief": brief,
    })
