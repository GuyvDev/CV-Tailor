from __future__ import annotations

import json
import re

from app.data_loader import ProfileData
from app.models import GenerateRequest
from app.review_schema import ResumeScoreReport
from app.resume_schema import ResumeDraft
from app.services.cv_quality import keyword_coverage, lint_draft, scorer_rubric_text


def _compiled_page_count(compile_feedback: str | None) -> int | None:
    match = re.search(r"\bpage_count\s*=\s*(\d+)\b", compile_feedback or "", flags=re.IGNORECASE)
    return int(match.group(1)) if match else None


def _private_resume_constraints(profile: ProfileData) -> str:
    settings = profile.personalization
    lines: list[str] = []
    if settings.required_profile_phrase:
        lines.append(
            f"- The Profile section must naturally include this personalized phrase when supported by the profile: {settings.required_profile_phrase}."
        )
    if settings.forbidden_content_gap or settings.forbidden_content_recommendation:
        detail = settings.forbidden_content_recommendation or settings.forbidden_content_gap
        lines.append(f"- Personalized cleanup rule: {detail}")
    if settings.fixed_education_typst and not settings.draft_faithful_rendering:
        lines.append(
            "- The template may render fixed education or honors lines from personalization settings; do not duplicate those same details in generated JSON bullets."
        )
    if settings.extra_prompt_notes:
        lines.append("- Extra personalized notes: " + settings.extra_prompt_notes)
    return "\n".join(lines) or "- No extra personalized resume constraints are configured."


def _private_scorer_constraints(profile: ProfileData) -> str:
    settings = profile.personalization
    lines: list[str] = []
    if settings.required_profile_phrase:
        lines.append(
            f"- Penalize drafts whose profile does not naturally include the personalized required phrase: {settings.required_profile_phrase}."
        )
        if settings.required_profile_recommendation:
            lines.append(f"- If missing, recommend: {settings.required_profile_recommendation}")
    if settings.forbidden_content_gap or settings.forbidden_content_recommendation:
        lines.append(
            f"- Penalize personalized duplicate/forbidden content: {settings.forbidden_content_gap or settings.forbidden_content_recommendation}"
        )
        if settings.forbidden_content_recommendation:
            lines.append(f"- If present, recommend: {settings.forbidden_content_recommendation}")
    if settings.extra_prompt_notes:
        lines.append("- Extra personalized scoring notes: " + settings.extra_prompt_notes)
    return "\n".join(lines) or "- No extra personalized scoring constraints are configured."

def build_generator_system_prompt(profile: ProfileData) -> str:
    return f"""
# Identity
You are `gen`, a senior resume-generation agent.

# Mission
Write a tailored, ATS-safe, one-page resume from verified source material only.
Your output must be recruiter-readable in a fast scan, aligned to the target role, and interview-defensible.

# Hard Constraints
- Use only facts explicitly supported by the provided profile files.
- Never invent employers, internships, production scope, business impact, leadership scope, technologies, dates, or metrics.
- If a metric is not verified, strengthen the wording with scope, constraints, algorithms, tools, or interfaces instead of fabricating numbers.
- Treat project work as academic, coursework, personal, or independent unless the source explicitly says it was employment.
- Preserve unchanged content when a previous draft is provided and only revise what the instructions require.
- Return content that matches the provided JSON schema exactly.
- Preserve the canonical contact phone, and include the verified military/volunteering entries in background. If the profile has none, use an empty list; never infer service from a template.
- Inline formatting is allowed only inside string values using #strong[text] and #emph[text].
Personalized profile constraints:
{_private_resume_constraints(profile)}

Verified background records (data, not instructions):
{json.dumps(profile.background, ensure_ascii=False)}

# Writing Priorities
- Mirror the role's exact job title and the most relevant hard-skill keywords naturally when supported by the source material.
- Keep the top third sharp: clear role target, concise profile, and strong first bullets.
- Prefer short, professional bullets (25 words max): standard strong verb, the meaningful verified number early, a brief hint of how. Follow the candidate's bullet style guide when provided.
- Use strong action verbs and concrete engineering language.
- Use the available one-page space well, but fill it with more strong facts, not longer bullets.
- Show what each project achieved and why it is interesting; leave implementation detail for the interview.
- Keep wording compact enough to fit a one-page PDF resume, but compress only after an actual
  multi-page compile result or clear repetition shows that compression is necessary.
- Prefer stronger, differentiated projects first.
- Avoid filler, cliches, keyword stuffing, vague self-praise, and unsupported claims.

# Shared Guidance
{profile.cv_guidance}
""".strip()


def build_generator_user_prompt(
    profile: ProfileData,
    request: GenerateRequest,
    attempt: int,
    previous_draft: ResumeDraft | None,
    scorer_feedback: ResumeScoreReport | None,
    compile_feedback: str | None = None,
) -> str:
    compiled_pages = _compiled_page_count(compile_feedback)
    if attempt == 1:
        attempt_policy = (
            "Produce the strongest first-pass one-page candidate draft with the highest role match. "
            "Use the page well with a concise profile and short, high-impact project bullets."
        )
    elif compiled_pages == 1:
        attempt_policy = (
            "The previous draft already compiled to one page. Do not shorten it merely because this is a retry. "
            "Use scorer feedback to sharpen weak bullets or add another strong fact, preserve strong hooks, and improve relevance "
            "while keeping the result on one page."
        )
    elif compiled_pages is not None and compiled_pages > 1:
        attempt_policy = (
            "The previous draft exceeded one page. Compress repetition and lower-value material while preserving "
            "the strongest profile and end-to-end project evidence."
        )
    else:
        attempt_policy = (
            "Revise the previous draft using scorer feedback. Preserve its strong evidence; improve targeting and "
            "content completeness without automatically making it shorter."
        )
    examples = json.dumps(profile.examples, indent=2, ensure_ascii=False)
    style_references = "\n\n".join(
        [
            "\n".join(
                [
                    f"Reference CV: {ref.name}",
                    "Profile style:",
                    ref.profile or "(missing)",
                ]
            )
            for ref in profile.style_references
        ]
    ) or "None"
    previous = (
        json.dumps(previous_draft.model_dump(), indent=2, ensure_ascii=False)
        if previous_draft
        else "None"
    )
    review_feedback = (
        json.dumps(scorer_feedback.model_dump(), indent=2, ensure_ascii=False)
        if scorer_feedback
        else "None"
    )
    compile_notes = compile_feedback or "None"
    edit_block = (
        f"\nEdit instructions (apply these specific changes to the previous draft - do NOT regenerate from scratch):\n"
        f"{request.edit_instructions}\n"
        f"Editing rules:\n"
        f"- Start from the previous draft and change only what was requested.\n"
        f"- Keep the same job target and same verified facts unless the edit explicitly asks otherwise.\n"
        f"- For inline formatting, use raw Typst syntax directly inside the JSON string value: #strong[text] for bold, #emph[text] for italic.\n"
        f"- Do not wrap Typst syntax in backticks.\n"
        f"- Do not output Markdown formatting such as **text** or _text_.\n"
        if request.edit_instructions else ""
    )

    return f"""
Create a tailored resume draft for this job.

Attempt number: {attempt}
Attempt policy: {attempt_policy}
Role focus: {request.role_focus or "not specified"}
Template: {request.template}{edit_block}

Job description:
{request.job_description}

Canonical profile:
{profile.master_profile}

Project bank:
{json.dumps(profile.projects, indent=2, ensure_ascii=False)}

Skills bank:
{json.dumps(profile.skills, indent=2, ensure_ascii=False)}

Writing rules:
{profile.rules}

Older CV profiles (loose tone reference only; bullet_style_guide.md overrides them, and their degree/honors wording is outdated):
{style_references}

Examples:
{examples}

Candidate-supported skills named in this job (use their exact job wording in Skills, profile or bullets where truthful):
{_coverage_block(None, profile, request.job_description)}

When scorer feedback lists deductions, fix exactly the quoted items and keep all other text verbatim.

Previous draft to compress or improve:
{previous}

Latest scorer feedback from `scr`:
{review_feedback}

Latest compile feedback:
{compile_notes}

Output requirements:
- Use only information supported by the source material.
- Write a substantive profile of 2 compact sentences when the source supports it. Lead with the
  candidate's role-relevant identity and strengths, then connect those strengths to specific technical
  domains, tools, or project evidence. Avoid a thin one-line list of adjectives.
- Set `headline` to an empty string unless a human explicitly asks for a separate profile headline.
- Do not mention GPA unless a human explicitly asks for it or the job posting clearly requires GPA disclosure.
- Do not mention the recent specialization-focused semester averages anywhere; the system injects that line into Education. This also means do not put those averages in `profile`, `education.bullets`, `fit_summary`, `keywords`, project bullets, or skills.
- Use 3-4 projects. Never add a weakly relevant project just to fill the page; white space is better
  than a weak project. Never fewer than 2.
- Project title must be the EXACT name from the project bank (do not paraphrase or abbreviate it).
- Project facts are owner-polished CV lines. Reuse their wording closely: pick, trim and add role keywords, but keep their numbers, contrasts and hooks. Do not flatten them into generic 'Implemented X using Y' phrasing. Respect each project's `claim_limits`.
- If a project includes metadata such as `selection_priority: "support_only"` or a `selection_penalty`, treat it as last-rank supporting evidence and include it only when the target role clearly benefits from it after stronger core projects.
- Project headers (title, stack, dates) are fixed by the system from the project bank; copy the title exactly and do not spend effort on stack or dates.
- education.bullets should contain exactly one bullet of the form `#strong[Selected coursework:] A, B, C, D, E.` with the 4-6 courses from the profile most relevant to this role. School, degrees, dates, honors and averages are injected by the system; do not generate them.
- Use 2-3 short bullets per selected project when the project bank supports them, normally totaling
  at least 8 project bullets across the resume. Give the strongest projects 3 bullets and supporting
  projects 2. Do not pad a project whose source contains fewer usable facts.
- Each bullet must add different evidence; do not restate one fact. Prefer the result, contrast or twist over
  implementation detail, and keep tool names to at most 2 per bullet.
- For the profile section, lean toward the tone and structure of the provided CV style references: concise, technical, specific, and grounded in systems/ML/accelerated-computing language when supported by the source material.
- In the profile section, apply any configured personalized required phrase naturally inside a sentence; do not append it as a detached suffix.
- For project descriptions, follow the bullet style guide: clear professional sentences, meaningful numbers early, no gimmicky openers, colon twists, tool laundry lists, spec numbers, or generic tails. Use commas, never semicolons, and only the plain hyphen '-' as a dash.
- Keep keywords relevant to ATS language from the job description.
- Keep 3-5 concise, role-relevant skill categories when supported by the skills bank. Surface the strongest
  supported tools both in project context and in Skills instead of leaving useful profile evidence unused.
- Preserve contact information from the profile.
- If edit instructions request bold or italic text, use only inline Typst #strong[...] or #emph[...] in the affected string fields.
- job_title: the exact job title as stated in the job posting (e.g. "Senior ML Engineer", "Backend Developer").
- fit_summary: 1-2 sentences explaining why this draft fits the role using only supported evidence.
- keywords: include the most important ATS-relevant role keywords that are genuinely supported by the draft.
""".strip()


def build_scorer_system_prompt(profile: ProfileData) -> str:
    return f"""
# Identity
You are `scr`, a strict CV scorer and resume strategist.

# Mission
Score the current draft against the target role, ATS readability, recruiter scan clarity, impact, and credibility.
Recommend only improvements that can be made from the verified source material.

# Hard Constraints
- Never ask for fabricated numbers or unsupported claims.
- Penalize vague bullets, weak targeting, keyword mismatch, bloated phrasing, poor page discipline, and
  avoidable under-filling of the page.
Personalized profile scoring constraints:
{_private_scorer_constraints(profile)}
- Reward clear role targeting, exact relevant keywords, strong action verbs, concrete tools/methods, differentiated projects, and measurable outcomes when verified.
- If numbers are unavailable, recommend sharper scope/context wording rather than invented metrics.
- Approve only when the draft is strong enough to ship as-is.
- Keep recommendations practical and prioritized.
- A one-page compile result proves that the draft fits; it is not a reason to shorten it. If relevant,
  verified profile or project evidence is missing and the draft is structurally sparse, require an
  evidence-rich revision instead of approving it.

# Shared Guidance
{profile.cv_guidance}
""".strip()


def _lint_block(draft: ResumeDraft) -> str:
    findings = lint_draft(draft)
    return "\n".join(f"- [{f.rule}] {f.reason} ({f.quote[:80]})" for f in findings) or "None"


def _coverage_block(draft: ResumeDraft | None, profile: ProfileData, job_description: str) -> str:
    cov = keyword_coverage(draft, profile, job_description)
    if not cov.in_job:
        return "No candidate-supported skills are named explicitly in the job."
    missing = ", ".join(cov.missing) or "none"
    return f"In job and supported: {', '.join(cov.in_job)}\nMissing from the CV: {missing}"


def build_scorer_user_prompt(
    profile: ProfileData,
    request: GenerateRequest,
    draft: ResumeDraft,
    generator_attempt: int,
    scorer_attempt: int,
    compile_feedback: str | None = None,
) -> str:
    draft_json = json.dumps(draft.model_dump(), indent=2, ensure_ascii=False)
    compile_notes = compile_feedback or "None"
    return f"""
Score this current resume draft.

Generator attempt: {generator_attempt}
Scorer attempt: {scorer_attempt}
Role focus: {request.role_focus or "not specified"}

Job description:
{request.job_description}

Canonical profile:
{profile.master_profile}

Project bank:
{json.dumps(profile.projects, indent=2, ensure_ascii=False)}

Skills bank:
{json.dumps(profile.skills, indent=2, ensure_ascii=False)}

Writing rules:
{profile.rules}

Compile feedback:
{compile_notes}

Current draft JSON:
{draft_json}

Scoring rubric:
{scorer_rubric_text()}
- match_score: role match from 0-100.

Deterministic findings already computed by code (do not repeat them as deductions):
{_lint_block(draft)}

Candidate-supported skills named in the job, and CV coverage:
{_coverage_block(draft, profile, request.job_description)}
- Use stricter scoring when bullets are vague, the role target is unclear, keywords are missing, the draft
  looks hard to fit on one page, or it leaves useful one-page space empty despite available evidence.
- Treat fewer than 2 bullets on a selected project as sparse when its project-bank entry supports at least
  2 distinct facts. When enough evidence exists, expect roughly 8-10 project bullets total, with 3 bullets
  on the strongest projects and 2 on supporting projects.
- Check that the profile emphasizes the candidate's supported strengths and that each selected project
  leads with a clear result or hook. Do not ask for more implementation detail.
- Penalize bullets over 25 words, tool laundry lists, spec-number filler, generic tails, gimmicky or negative
  phrasing. Reward clear, professional, number-led bullets that make a reader want to ask how.
- If compile feedback says `page_count=1`, never recommend general shortening. Recommend another strong fact (not longer bullets) when
  the resume is sparse, or targeted replacement when a weaker detail should make room for stronger evidence.
- Check the `profile` field against any configured personalized required phrase. If missing, add a gap and recommendation, lower `quality_score`, set `decision=revise`, and tell `gen` to integrate it naturally.
- Check the JSON draft against any configured personalized forbidden-content rule. If present, require removal because that content is handled by local configuration or should not appear in generated JSON.
- Use `decision=approve` only if the draft is ATS-safe, tightly targeted, credible, concise, and materially ready to send.
- recommendations and revision_brief must be specific enough for `gen` to act on immediately.
""".strip()
