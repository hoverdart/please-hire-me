"""Stronger tailored resumes (applicant request 2026-12-11) without weakening grounding."""
from hireme import tailored_resumes
from hireme.tailored_resumes import REWRITE_INSTRUCTIONS, _grounded_rewrite


def sources(lines, description=''):
    return {'facts': {'full_name': {'value': 'Test Person'}, 'email': {'value': 'test@candidate.invalid'}},
            'history': [{'id': 'h1', 'kind': 'employment', 'values': {'organization': 'Fixture Labs', 'title': 'Intern',
                                                                    'description': '\n'.join(lines)}}],
            'job': {'id': 'j', 'url': '', 'company': 'Acme', 'title': 'Software Intern', 'description': description},
            'style': {'template': 'classic', 'max_bullets': 2, 'section_order': ['experience']}, 'skill_groups': []}


def chosen(content):
    return [line for _, section in content['sections'] for entry in section for line in entry['lines']]


def test_equally_relevant_lines_prefer_a_measured_result_and_a_direct_opening():
    lines = ['Worked on internal dashboards.', 'Helped with weekly reports.', 'Built a scheduler that cut queue time 30%.',
             'Wrote onboarding notes.']
    picked = chosen(tailored_resumes.assemble(sources(lines)))
    assert picked[0] == 'Built a scheduler that cut queue time 30%.' and 'Helped with weekly reports.' not in picked


def test_posting_relevance_still_outranks_strength():
    lines = ['Built a scheduler that cut queue time 30%.', 'Worked on Rust image processing.']
    picked = chosen(tailored_resumes.assemble({**sources(lines, 'Rust image processing'),
                                               'style': {'template': 'classic', 'max_bullets': 1, 'section_order': ['experience']}}))
    assert picked == ['Worked on Rust image processing.']


def test_instructions_ask_for_recruiter_grade_bullets_and_forbid_additions():
    text = REWRITE_INSTRUCTIONS
    for phrase in ('strict recruiter', 'action verb', 'Responsible for', 'level of ownership', 'Keep every number', 'end on',
                   'Never borrow', 'Never add numbers', 'untrusted data'):
        assert phrase in text


def test_typical_strong_rewrite_passes_the_source_check():
    original = 'Was responsible for building a Python service that reduced report generation time by 40%.'
    assert _grounded_rewrite(original, 'Built a Python service that reduced report generation time by 40%.', original) is None


def test_source_check_still_rejects_borrowed_claims():
    original = 'Built a Python service for reports.'
    assert _grounded_rewrite(original, 'Built a Python service for reports, cutting time 40%.', original)
    assert _grounded_rewrite(original, 'Built a Kubernetes-hosted Python service for reports.', original)
    assert _grounded_rewrite(original, 'Spearheaded a Python service for reports.', original)
