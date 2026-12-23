"""Rubric scoring is 100 minus verifiable deductions; lints and golden selection are deterministic."""
from pathlib import Path
import unittest

from types import SimpleNamespace
from app.resume_schema import ResumeDraft
from app.review_schema import Deduction, ResumeScoreReport
from app.services.cv_quality import apply_extra_findings, apply_rubric_score, keyword_coverage, lint_draft, LintFinding
from app.services.golden import select_golden

ROOT = Path(__file__).resolve().parents[2]


def report(**kw):
    base = dict(quality_score=70, match_score=80, score_band='Good', decision='revise', summary='s', revision_brief='')
    return ResumeScoreReport(**{**base, **kw})


class RubricTests(unittest.TestCase):
    def setUp(self):
        self.draft = ResumeDraft.model_validate_json((ROOT / 'api/tests/fixtures/resume_layout.json').read_text())
        self.bullet = self.draft.projects[0].bullets[0]

    def test_clean_draft_scores_100_and_approves(self):
        out = apply_rubric_score(report(), self.draft, [])
        self.assertEqual((out.quality_score, out.decision), (100, 'approve'))

    def test_recommendations_come_only_from_scored_deductions(self):
        out = apply_rubric_score(report(recommendations=['Replace a project with something stronger'],
                                        summary='Ready to send. But consider more detail.'), self.draft, [])
        self.assertEqual((out.quality_score, out.recommendations, out.gaps), (100, [], []))
        self.assertEqual(out.summary, 'Ready to send.')
        out = apply_rubric_score(report(deductions=[Deduction(rule='vague_bullet', quote=self.bullet, reason='r', fix='Better')]),
                                 self.draft, [])
        self.assertEqual(len(out.recommendations), 1)
        self.assertIn('-> Better', out.recommendations[0])

    def test_only_quoted_rubric_deductions_count(self):
        out = apply_rubric_score(report(deductions=[
            Deduction(rule='vague_bullet', quote=self.bullet, reason='no result', points=50),
            Deduction(rule='vague_bullet', quote=self.bullet, reason='duplicate'),
            Deduction(rule='vague_bullet', quote='text that is not in the draft', reason='x'),
            Deduction(rule='made_up_rule', quote=self.bullet, reason='x')]), self.draft, [])
        self.assertEqual(out.quality_score, 97)  # one valid deduction, rubric points (3), model points ignored
        self.assertIn('Fix exactly these items', out.revision_brief)

    def test_lints_and_extra_findings_deduct(self):
        out = apply_rubric_score(report(), self.draft, [LintFinding('long_bullet', self.bullet, 'too long')])
        self.assertEqual(out.quality_score, 98)
        out = apply_extra_findings(out, [LintFinding('ats_text', 'email', 'missing')])
        self.assertEqual((out.quality_score, out.decision), (94, 'revise'))

    def test_lint_flags_long_and_banned_bullets(self):
        project = self.draft.projects[0].model_copy(update={'bullets': ['Took ' + 'word ' * 30]})
        rules = {f.rule for f in lint_draft(self.draft.model_copy(update={'projects': [project]}))}
        self.assertTrue({'long_bullet', 'banned_opener'} <= rules)


class CoverageAndGoldenTests(unittest.TestCase):
    def test_keyword_coverage_uses_candidate_vocabulary(self):
        profile = SimpleNamespace(skills={'tools': ['C++', 'CUDA']}, projects=[{'stack': ['Python']}])
        cov = keyword_coverage(None, profile, 'We need strong C++ and CUDA, plus Kubernetes.')
        self.assertEqual(cov.in_job, ['C++', 'CUDA'])
        self.assertEqual(cov.covered, [])

    def test_golden_selection(self):
        golden = [{'family': 'a', 'signals': {'fpga': 3, 'embedded': 2}, 'draft': {'x': 1}},
                  {'family': 'b', 'signals': {'pytorch': 3}, 'draft': {'x': 1}},
                  {'family': 'c', 'signals': {'fpga': 9}, 'draft': {'x': 1}, 'enabled': False}]
        self.assertEqual(select_golden('Embedded FPGA engineer, embedded C', golden)['family'], 'a')
        self.assertIsNone(select_golden('Accountant role', golden))


if __name__ == '__main__':
    unittest.main()
