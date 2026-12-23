"""Render the exact stored original draft with original styling, without a model."""
from __future__ import annotations
import base64
import hashlib
import json
import re
from uuid import uuid4

from app.renderer import render_resume
from app.resume_schema import ResumeDraft


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def snapshot(store, payload):
    if not re.fullmatch('[a-f0-9]{12}', payload.source_job_id):
        raise ValueError('Exact original source identity required')
    source = store.load(payload.source_job_id)
    if (source.job_id != payload.source_job_id or source.status != 'completed'
            or source.page_count != 1 or source.extra.get('render_only')
            or source.extra.get('actual_provider') not in ('codex', 'abacus', 'openai')):
        raise ValueError('Completed original generated/scored source required')
    prefix = '/files/' + source.job_id + '/'
    if not source.pdf_url or not source.pdf_url.startswith(prefix) or not re.fullmatch(r'[A-Za-z0-9_.-]+\.pdf', source.pdf_url[len(prefix):]):
        raise ValueError('Exact owned source PDF required')
    folder = store.output_dir / source.job_id
    draft_path = folder / 'draft.json'; pdf_path = folder / source.pdf_url[len(prefix):]
    if folder.is_symlink() or draft_path.is_symlink() or pdf_path.is_symlink():
        raise ValueError('Linked source artifact refused')
    raw = json.loads(draft_path.read_text(encoding='utf-8'))
    if digest(raw) != payload.expected_draft_sha256 or hashlib.sha256(pdf_path.read_bytes()).hexdigest() != payload.expected_pdf_sha256:
        raise ValueError('Original draft or PDF changed')
    draft = ResumeDraft.model_validate(raw)
    if digest(draft.model_dump(exclude_unset=True)) != digest(raw):
        raise ValueError('Stored original draft schema changed')
    return source, draft


def prepare_rerender(store, profile, payload):
    source, draft = snapshot(store, payload)
    # Validate original style support before any mutation; no default fallback.
    rendered = render_resume(profile.template, draft, profile.personalization, draft_faithful=True)
    identifier = uuid4().hex[:12]
    extra = {**source.extra, 'generation_source_job_id': source.job_id,
             'render_only': True, 'draft_faithful_original_template': True,
             'source_draft_sha256': payload.expected_draft_sha256,
             'source_pdf_sha256': payload.expected_pdf_sha256,
             'source_metadata_sha256': digest(source.model_dump(mode='json')),
             'original_template_sha256': hashlib.sha256(profile.template.encode()).hexdigest(),
             'render_source_sha256': hashlib.sha256(rendered.encode()).hexdigest(),
             'generation_reused': True, 'new_model_calls': 0}
    # Source generation/scoring metadata is retained as inherited provenance,
    # never described as a new generator/scorer call.
    metadata = store.create_job(identifier, source.role_focus, source.template, extra=extra)
    store.record_status(metadata, stage='queued_original_template_rerender', attempts=0,
                        quality_score=source.quality_score, match_score=source.match_score,
                        score_band=source.score_band, review_summary=source.review_summary,
                        recommendations=source.recommendations)
    return identifier


async def run_rerender(store, compiler, profile, payload, identifier):
    metadata = store.load(identifier)
    try:
        source, draft = snapshot(store, payload)
        if digest(source.model_dump(mode='json')) != metadata.extra['source_metadata_sha256']:
            raise ValueError('Original generation/scoring provenance changed')
        rendered = render_resume(profile.template, draft, profile.personalization, draft_faithful=True)
        if hashlib.sha256(rendered.encode()).hexdigest() != metadata.extra['render_source_sha256']:
            raise ValueError('Captured original rendering source changed')
        metadata = store.record_status(metadata, status='running', stage='compiling_original_template_rerender')
        compiled_source, result = await compiler.compile_resume(rendered)
        # Recheck exact source identity/currentness after the compiler returns.
        current, _ = snapshot(store, payload)
        if digest(current.model_dump(mode='json')) != metadata.extra['source_metadata_sha256']:
            raise ValueError('Original generation/scoring provenance changed')
        if not result.success or result.page_count != 1 or not result.pdf_base64:
            raise ValueError('Original template rerender failed compilation or one-page requirement')
        pdf = base64.b64decode(result.pdf_base64, validate=True)
        if not pdf.startswith(b'%PDF-'):
            raise ValueError('Compiler did not return a PDF')
        store.write_text_artifact(identifier, 'draft.json', draft.model_dump_json(indent=2))
        store.write_text_artifact(identifier, 'resume.typ', compiled_source)
        store.write_binary_artifact(identifier, 'resume.pdf', pdf)
        # Inherited score reports remain linked explicitly to their original
        # source job. They are not copied as purported new scoring results.
        store.record_status(metadata, status='completed', stage='completed_original_template_rerender',
                            page_count=1, pdf_url='/files/' + identifier + '/resume.pdf',
                            typst_url='/files/' + identifier + '/resume.typ',
                            compile_logs=[result.compile_log], fit_summary=draft.fit_summary,
                            keywords=draft.keywords)
    except Exception as error:
        store.record_status(metadata, status='failed', stage='failed_original_template_rerender',
                            error='Original template rerender failed: ' + type(error).__name__)
