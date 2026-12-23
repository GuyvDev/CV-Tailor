import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from app.data_loader import PersonalizationSettings, extract_contact_fields, load_profile_data
from app.renderer import render_resume
from app.resume_schema import RESUME_SCHEMA, ResumeDraft
from app.services.openai_service import enforce_active_profile_scope

ROOT = Path(__file__).resolve().parents[2]


class CandidateBackgroundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        files = {'master_profile.md': '# Candidate\n* Name: Candidate\n* tel: 0501234567',
                 'projects.json': '[]', 'skills.json': '{}', 'rules.md': 'Verified facts only',
                 'background.json': json.dumps([{'title': 'Military Service', 'dates': '2016 - 2019',
                     'description': 'Served in a verified role', 'source': {'sha256': 'a' * 64}}])}
        for name, text in files.items():
            (root / name).write_text(text)
        self.profile = load_profile_data(root)
        self.draft = ResumeDraft.model_validate_json((ROOT / 'api/tests/fixtures/resume_layout.json').read_text())

    def test_canonical_phone_and_background_survive_generation_scope_and_rendering(self):
        self.assertEqual(extract_contact_fields(self.profile.master_profile)['phone'], '0501234567')
        self.draft.contact.phone = 'invented phone'
        self.draft.background = []
        draft = enforce_active_profile_scope(self.profile, self.draft)
        self.assertEqual(draft.contact.phone, '0501234567')
        self.assertEqual(draft.background[0].description, 'Served in a verified role')
        text = render_resume(None, draft)
        self.assertIn('0501234567', text)
        self.assertIn('2016 - 2019', text)
        self.assertIn('Served in a verified role', text)

    def test_unverified_background_is_not_promoted_from_model_output(self):
        supported = enforce_active_profile_scope(self.profile, self.draft)
        empty = enforce_active_profile_scope(replace(self.profile, background=[], master_profile=''), supported)
        self.assertEqual(empty.background, [])
        self.assertEqual(empty.contact.phone, '')

    def test_opt_in_original_style_uses_stored_facts_instead_of_static_overlays(self):
        preamble = '#let resume-page(body) = body\n#show: resume-page'
        template = preamble + '\nSTATIC-MSC\n{{PROFILE_SECTION}}\n{{BODY_CONTENT}}\nSTATIC-GRADES'
        draft = enforce_active_profile_scope(self.profile, self.draft)
        rendered = render_resume(template, draft, PersonalizationSettings(draft_faithful_rendering=True))
        self.assertTrue(rendered.startswith(preamble))
        self.assertNotIn('STATIC-', rendered)
        self.assertIn('Served in a verified role', rendered)
        self.assertIn('0501234567', rendered)

    def test_strict_generator_schema_can_represent_the_required_facts(self):
        schema = RESUME_SCHEMA['schema']
        self.assertIn('background', schema['required'])
        self.assertIn('phone', schema['properties']['contact']['required'])
        self.assertFalse(schema['properties']['background']['items']['additionalProperties'])

    def test_legacy_stored_draft_hash_can_still_be_verified_without_new_optional_fields(self):
        import hashlib
        from app.models import RerenderRequest
        from app.services.job_store import JobStore
        from app.services.rerender import digest, snapshot
        store = JobStore(Path(self.tmp.name) / 'outputs')
        identifier = 'abcdef123456'
        metadata = store.create_job(identifier, 'engineering', 'default', extra={'actual_provider': 'abacus'})
        store.record_status(metadata, status='completed', page_count=1,
                            pdf_url=f'/files/{identifier}/resume.pdf')
        legacy = self.draft.model_dump()
        legacy['contact'].pop('phone')
        legacy.pop('background')
        store.write_text_artifact(identifier, 'draft.json', json.dumps(legacy))
        store.write_binary_artifact(identifier, 'resume.pdf', b'%PDF-source')
        source, parsed = snapshot(store, RerenderRequest(source_job_id=identifier,
            expected_draft_sha256=digest(legacy),
            expected_pdf_sha256=hashlib.sha256(b'%PDF-source').hexdigest()))
        self.assertEqual(source.job_id, identifier)
        self.assertEqual(parsed.background, [])
        self.assertEqual(parsed.contact.phone, '')

    def test_actual_profile_response_exposes_background_instead_of_only_the_summary(self):
        from unittest.mock import patch
        with patch.dict('os.environ', {'OUTPUT_DIR': self.tmp.name + '/outputs', 'PROFILE_DIR': self.tmp.name}):
            from app.main import _profile_bundle
        with patch('app.main._profile_dir', return_value=Path(self.tmp.name)):
            response = _profile_bundle()
        self.assertEqual(json.loads(response.background_json)[0]['description'], 'Served in a verified role')
        self.assertIn('0501234567', response.master_profile)
