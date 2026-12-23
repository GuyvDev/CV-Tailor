from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Deduction(BaseModel):
    rule: str
    quote: str
    reason: str = ""
    fix: str = ""  # exact replacement text, a bank fact, a project title or skill to add; "" deletes a bullet
    points: int = 0  # set by code from the rubric, never trusted from the model


class ResumeScoreReport(BaseModel):
    quality_score: int = Field(ge=0, le=100)
    match_score: int = Field(ge=0, le=100)
    score_band: str
    decision: Literal["approve", "revise"]
    summary: str
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    revision_brief: str
    deductions: list[Deduction] = Field(default_factory=list)


SCORE_REPORT_SCHEMA = {
    "name": "resume_score_report",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "quality_score": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "Overall CV quality score using ATS-safe, clarity, impact, and credibility criteria.",
            },
            "match_score": {
                "type": "integer",
                "minimum": 0,
                "maximum": 100,
                "description": "Match score against the target role and job description.",
            },
            "score_band": {
                "type": "string",
                "description": "Short label such as Excellent, Strong, Good, Moderate, or Weak.",
            },
            "decision": {
                "type": "string",
                "enum": ["approve", "revise"],
                "description": "Approve only when the draft is strong, ATS-safe, and ready to ship without another rewrite.",
            },
            "summary": {
                "type": "string",
                "description": "Two-sentence summary of strengths, weaknesses, and recruiter-readiness.",
            },
            "strengths": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Top strengths already present in the draft.",
            },
            "gaps": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Biggest issues that lower CV quality or role match.",
            },
            "recommendations": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Concrete ways to improve the CV without inventing facts.",
            },
            "revision_brief": {
                "type": "string",
                "description": "Compact rewrite instructions for the generator agent's next attempt.",
            },
            "deductions": {
                "type": "array",
                "description": "Rubric violations. Each quotes the exact draft text; quality is 100 minus valid deductions.",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "rule": {"type": "string", "enum": [
                            "unsupported_claim", "vague_bullet", "unclear_or_gimmicky", "long_or_multi_idea",
                            "tool_list_or_filler", "redundant", "profile_not_targeted", "weak_project_choice",
                            "keyword_gap", "weak_bank_fact"]},
                        "quote": {"type": "string"},
                        "reason": {"type": "string"},
                        "fix": {"type": "string", "description": (
                            "The exact correction. Bullet: an exact project-bank fact (same project preferred) or a "
                            "rewrite that adds no new numbers or claims, max 25 words; empty string deletes the bullet. "
                            "Profile: replacement text for the quoted span. weak_project_choice: the exact bank title "
                            "to swap in. keyword_gap: the exact skill to add.")},
                    },
                    "required": ["rule", "quote", "reason", "fix"],
                },
            },
        },
        "required": [
            "quality_score",
            "match_score",
            "score_band",
            "decision",
            "summary",
            "strengths",
            "gaps",
            "recommendations",
            "revision_brief",
            "deductions",
        ],
    },
}
