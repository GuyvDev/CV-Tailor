"""Original drafts retain original styling without static factual overlays."""
import asyncio
import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import AsyncMock

from app.data_loader import PersonalizationSettings
from app.models import CompileResponse, RerenderRequest
from app.renderer import draft_faithful_template, render_resume
from app.resume_schema import ResumeDraft
from app.services.job_store import JobStore
from app.services.rerender import digest, prepare_rerender, run_rerender

ROOT = Path(__file__).resolve().parents[2]
PREAMBLE = '#let theme-blue = rgb("123456")\n#let resume-page(body) = body\n#let section(title) = title\n#let project(body) = body\n#let bullet(body) = body\n#show: resume-page'
TEMPLATE = PREAMBLE + '\nSTATIC-CONTACT\n{{PROFILE_SECTION}}\nSTATIC-DEGREE-AND-GRADES\n{{BODY_CONTENT}}\nSTATIC-MILITARY-VOLUNTEER\n'


class OriginalTemplateRerenderTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store = JobStore(Path(self.directory.name))
        self.draft = ResumeDraft.model_validate_json((ROOT / 'api/tests/fixtures/resume_layout.json').read_text())
        self.draft.projects[0].dates = '2024–2025'
        self.personalization = PersonalizationSettings(
            fixed_education_typst='STATIC-FIXED-DEGREE',
            contact_header_typst='STATIC-OVERRIDE-CONTACT')
        self.profile = SimpleNamespace(template=TEMPLATE, personalization=self.personalization)
        self.source = '123456abcdef'
        metadata = self.store.create_job(self.source, 'engineering', 'default', extra={
            'actual_provider': 'codex', 'edit_source_job_id': 'abcdef123456',
            'job_description': 'Public synthetic engineering position'})
        self.store.record_status(metadata, status='completed', page_count=1,
                                 pdf_url=f'/files/{self.source}/resume.pdf', quality_score=90,
                                 match_score=80, review_summary='Original score report')
        self.store.write_text_artifact(self.source, 'draft.json', self.draft.model_dump_json())
        self.store.write_binary_artifact(self.source, 'resume.pdf', b'%PDF-original')
        self.payload = RerenderRequest(source_job_id=self.source,
            expected_draft_sha256=digest(self.draft.model_dump()),
            expected_pdf_sha256=hashlib.sha256(b'%PDF-original').hexdigest())
        self.original = self.source_files()

    def source_files(self):
        return {p.name: p.read_bytes() for p in (self.store.output_dir / self.source).iterdir()}

    def compiler(self, pages=1, pdf=b'%PDF-new', success=True, action=None):
        async def compile_source(source):
            if action:
                action()
            return source, CompileResponse(success=success, page_count=pages,
                pdf_base64=base64.b64encode(pdf).decode())
        return SimpleNamespace(compile_resume=AsyncMock(side_effect=compile_source))

    def test_opt_in_keeps_original_style_and_exact_draft_without_overlays(self):
        rendered = render_resume(TEMPLATE, self.draft, self.personalization, draft_faithful=True)
        self.assertTrue(rendered.startswith(PREAMBLE))
        self.assertNotIn('STATIC-', rendered)
        for value in [self.draft.contact.name, self.draft.education.school,
                      self.draft.education.degree, self.draft.projects[0].title, '2024–2025']:
            self.assertIn(value, rendered)
        self.assertEqual(self.personalization.fixed_education_typst, 'STATIC-FIXED-DEGREE')
        normal = render_resume(TEMPLATE, self.draft, self.personalization)
        self.assertIn('STATIC-MILITARY-VOLUNTEER', normal)
        self.assertIn('STATIC-FIXED-DEGREE', normal)

    def test_unsupported_template_never_creates_job(self):
        for template in [None, 'unknown {{BODY_CONTENT}}', TEMPLATE + '{{PROFILE_SECTION}}',
                         PREAMBLE + '{{BODY_CONTENT}}{{PROFILE_SECTION}}']:
            with self.subTest(template=template):
                self.profile.template = template
                with self.assertRaises((ValueError, AttributeError)):
                    prepare_rerender(self.store, self.profile, self.payload)
                self.assertEqual(len(list(self.store.output_dir.iterdir())), 1)

    def test_conflicting_modes_rejected(self):
        with self.assertRaises(ValueError):
            render_resume(TEMPLATE, self.draft, exact=True, draft_faithful=True)

    def test_completed_new_artifact_inherits_truthful_provenance_and_preserves_source(self):
        identifier = prepare_rerender(self.store, self.profile, self.payload)
        compiler = self.compiler()
        asyncio.run(run_rerender(self.store, compiler, self.profile, self.payload, identifier))
        result = self.store.load(identifier)
        self.assertNotEqual(identifier, self.source)
        self.assertEqual(result.status, 'completed')
        self.assertEqual(result.quality_score, 90)
        self.assertEqual(result.extra['actual_provider'], 'codex')
        self.assertEqual(result.extra['generation_source_job_id'], self.source)
        self.assertTrue(result.extra['generation_reused'])
        self.assertTrue(result.extra['render_only'])
        self.assertEqual(result.extra['new_model_calls'], 0)
        self.assertEqual(self.source_files(), self.original)
        new_draft = json.loads((self.store.output_dir / identifier / 'draft.json').read_text())
        self.assertEqual(new_draft, self.draft.model_dump())
        compiler.compile_resume.assert_awaited_once()

    def test_source_hash_and_original_provider_guards_before_mutation(self):
        for change in ['draft', 'pdf', 'provider', 'nested-render', 'status']:
            with self.subTest(change=change):
                for filename, content in self.original.items():
                    (self.store.output_dir / self.source / filename).write_bytes(content)
                metadata = self.store.load(self.source)
                if change == 'draft':
                    value = self.draft.model_dump(); value['profile'] += ' changed'
                    self.store.write_text_artifact(self.source, 'draft.json', json.dumps(value))
                elif change == 'pdf':
                    self.store.write_binary_artifact(self.source, 'resume.pdf', b'%PDF-changed')
                elif change == 'provider':
                    self.store.record_status(metadata, extra={'actual_provider': 'deterministic'})
                elif change == 'nested-render':
                    self.store.record_status(metadata, extra={'actual_provider': 'codex', 'render_only': True})
                else:
                    self.store.record_status(metadata, status='running')
                with self.assertRaises(ValueError):
                    prepare_rerender(self.store, self.profile, self.payload)
                self.assertEqual(len(list(self.store.output_dir.iterdir())), 1)

    def test_unsafe_artifact_path_refused(self):
        metadata = self.store.load(self.source)
        self.store.record_status(metadata, pdf_url=f'/files/{self.source}/../resume.pdf')
        with self.assertRaises(ValueError):
            prepare_rerender(self.store, self.profile, self.payload)

    def test_symlink_source_refused(self):
        path = self.store.output_dir / self.source / 'draft.json'
        target = self.store.output_dir / 'other.json'
        path.rename(target); path.symlink_to(target)
        with self.assertRaises(ValueError):
            prepare_rerender(self.store, self.profile, self.payload)

    def test_compile_failure_overflow_and_non_pdf_leave_source_unchanged(self):
        for pages, pdf, success in [(2, b'%PDF-overflow', True), (1, b'not-pdf', True),
                                    (1, b'%PDF-failure', False)]:
            with self.subTest(pages=pages, pdf=pdf):
                identifier = prepare_rerender(self.store, self.profile, self.payload)
                compiler = self.compiler(pages=pages, pdf=pdf, success=success)
                asyncio.run(run_rerender(self.store, compiler, self.profile, self.payload, identifier))
                self.assertEqual(self.store.load(identifier).status, 'failed')
                self.assertFalse((self.store.output_dir / identifier / 'resume.pdf').exists())
                self.assertEqual(self.source_files(), self.original)

    def test_changed_source_during_compile_never_publishes_pdf(self):
        identifier = prepare_rerender(self.store, self.profile, self.payload)
        def change():
            metadata = self.store.load(self.source)
            self.store.record_status(metadata, match_score=12)
        compiler = self.compiler(action=change)
        asyncio.run(run_rerender(self.store, compiler, self.profile, self.payload, identifier))
        self.assertEqual(self.store.load(identifier).status, 'failed')
        self.assertFalse((self.store.output_dir / identifier / 'resume.pdf').exists())

    def test_changed_template_before_execution_fails_without_compile(self):
        identifier = prepare_rerender(self.store, self.profile, self.payload)
        self.profile.template = TEMPLATE.replace('123456', '654321')
        compiler = self.compiler()
        asyncio.run(run_rerender(self.store, compiler, self.profile, self.payload, identifier))
        self.assertEqual(self.store.load(identifier).status, 'failed')
        compiler.compile_resume.assert_not_called()


if __name__ == '__main__':
    unittest.main()
