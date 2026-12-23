"""The confined caller's approved draft must never trigger another model."""
import asyncio
import base64
import importlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock,Mock,patch

from fastapi import BackgroundTasks,HTTPException
from app.data_loader import load_profile_data
from app.models import CompileResponse,GenerateRequest
from app.resume_schema import ResumeDraft
from app.services.job_store import JobStore
from app.data_loader import PersonalizationSettings
from app.renderer import render_resume

ROOT=Path(__file__).resolve().parents[2]

class DeterministicRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.runtime=tempfile.TemporaryDirectory();cls.addClassCleanup(cls.runtime.cleanup)
        with patch.dict(os.environ,{'OUTPUT_DIR':cls.runtime.name+'/outputs','PROFILE_DIR':cls.runtime.name+'/profile'}):
            cls.api=importlib.import_module('app.main')

    def test_missing_draft_rejected_before_job_creation(self):
        with patch.object(self.api,'job_store') as store:
            with self.assertRaises(HTTPException) as e:
                asyncio.run(self.api.generate_resume(GenerateRequest(job_description='Software engineer job description',deterministic_only=True),BackgroundTasks()))
            self.assertEqual(e.exception.status_code,400);store.create_job.assert_not_called()

    def test_exact_layout_cannot_add_static_claims_or_shorten_dates(self):
        draft=ResumeDraft.model_validate_json((ROOT/'api/tests/fixtures/resume_layout.json').read_text())
        draft.projects[0].dates='2024–2025'
        source=render_resume('Unreviewed volunteering claim {{BODY_CONTENT}}',draft,PersonalizationSettings(fixed_education_typst='Unreviewed degree',contact_header_typst='Unreviewed contact'),exact=True)
        self.assertNotIn('Unreviewed',source)
        self.assertIn('2024–2025',source)

    def test_render_and_overflow_never_discover_or_call_models(self):
        draft=ResumeDraft.model_validate_json((ROOT/'api/tests/fixtures/resume_layout.json').read_text())
        profile=load_profile_data(ROOT/'data/profile.example')
        for pages in [1,2]:
            with self.subTest(pages=pages),tempfile.TemporaryDirectory() as directory:
                store=JobStore(Path(directory));store.create_job('test-owned',None,'default')
                generator=Mock()
                async def compile_resume(source):
                    return source,CompileResponse(success=True,page_count=pages,pdf_base64=base64.b64encode(b'%PDF-test').decode())
                payload=GenerateRequest(job_description='Software engineer job description',approved_draft=draft,deterministic_only=True)
                with (
                    patch.object(self.api,'job_store',store),
                    patch.object(self.api,'_provider_candidates',side_effect=AssertionError('No provider discovery')),
                    patch.object(self.api,'_resume_generator',return_value=generator),
                    patch.object(self.api,'load_profile_data',return_value=profile),
                    patch.object(self.api,'_read_app_settings_secret',return_value={}),
                    patch.object(self.api.compiler_client,'compile_resume',AsyncMock(side_effect=compile_resume)),
                ):
                    asyncio.run(self.api.run_generation_job('test-owned',payload))
                for method in ['generate_resume','score_resume','review_resume','revise_resume']:
                    getattr(generator,method).assert_not_called()
                self.assertEqual(generator.mock_calls,[])
                self.assertEqual(store.load('test-owned').status,'completed' if pages==1 else 'failed')

if __name__=='__main__':unittest.main()
