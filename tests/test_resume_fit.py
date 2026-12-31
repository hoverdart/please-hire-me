"""One-page fitting, print-aware rewriting and reference formatting (diagnosis 2026-12-15).

Live second-sv resumes cut about eight lines each to fit one page. Before this fix,
every role was trimmed to one bullet before any weak project was dropped, freed space
was never refilled, and skill labels containing "&" lost their bold.
"""
import io

import pytest
from pypdf import PdfReader

from hireme import tailored_resumes
from hireme.resume_styles import _contact_lines, _entry_block, _styles, bullet_lines, render_resume, validate_style
from hireme.util import Blocked

REFERENCE = {'template': 'reference', 'reference_hash': 'f' * 64, 'font': 'sans', 'max_bullets': 6, 'max_pages': 1,
             'margin': 36, 'body_size': 9, 'line_spacing': 1.15, 'date_layout': 'right',
             'section_order': ['education', 'experience', 'projects', 'skills']}
FILLER = ('with documented integration checks, staged rollouts, reviewed migrations, written runbooks and '
          'careful operational handoffs between several groups')


def fixture_sources(projects=12):
    """Synthetic applicant: one strongly relevant role and many unrelated projects."""
    role = [f'Built Kafka stream processor {index} in Rust for telemetry ingestion {FILLER}.' for index in range(5)]
    history = [{'id': 'role', 'kind': 'employment', 'values': {'organization': 'Fixture Systems', 'title': 'Intern',
                                                              'start': '2025-06', 'end': '2025-08', 'description': '\n'.join(role)}}]
    for index in range(projects):
        history.append({'id': f'p{index}', 'kind': 'project', 'values': {'name': f'Garden Planner {index}', 'description':
                        f'Made a watering calendar {index} for balcony plants {FILLER}.\n'
                        f'Drew seasonal planting charts {index} for neighbours {FILLER}.'}})
    return {'facts': {'full_name': {'value': 'Test Person'}, 'email': {'value': 'test@candidate.invalid'}},
            'history': history, 'skill_groups': [],
            'job': {'id': 'j', 'url': '', 'company': 'Acme', 'title': 'Streaming Intern',
                    'description': 'Kafka stream processing in Rust for telemetry ingestion.'},
            'style': validate_style(REFERENCE)}


def kept(content, section):
    return {entry['heading']: list(entry['lines']) for key, entries in content['sections'] if key == section for entry in entries}


def test_fit_drops_unrelated_projects_before_a_relevant_roles_bullets_and_refills_the_page():
    sources = fixture_sources()
    content = tailored_resumes.assemble(sources)
    data, _, measured = tailored_resumes._fit(content, sources['style'])
    assert measured['pages'] == 1
    role = kept(content, 'experience')
    assert len(next(iter(role.values()))) >= 3, 'the relevant role keeps more than its two protected bullets'
    assert len(kept(content, "projects")) < 12, 'unrelated projects are cut before the relevant role'
    # Refilled: no single dropped bullet of a shown entry fits back on the page.
    for _, entries in content['sections']:
        for entry in entries:
            if not entry.get('bulleted'):
                continue
            item = next(item for item in content['explanation'] if item['source_id'] == entry['source_id'])
            for line in item['lines']:
                if line['selected'] or line['text'] in entry['lines']:
                    continue
                entry['lines'].append(line['text'])
                with pytest.raises(Blocked, match='resume_too_long'):
                    render_resume(content, sources['style'])
                entry['lines'].pop()
    reasons = [line['reason'] for item in content['explanation'] for line in item['lines'] if not line['selected']]
    assert any('fit the measured page' in reason for reason in reasons)


def test_fit_keeps_two_bullets_per_role_while_weaker_evidence_remains():
    sources = fixture_sources(projects=14)
    content = tailored_resumes.assemble(sources)
    tailored_resumes._fit(content, sources['style'])
    assert all(len(lines) >= 2 for lines in kept(content, 'experience').values())


def test_skill_labels_with_an_ampersand_are_bold_like_the_others():
    style = validate_style(REFERENCE)
    block, rest = _entry_block({'heading': '', 'bulleted': False,
                                'lines': ['Languages: Python, C', 'Systems & Infra: PostgreSQL, Docker']},
                               style, _styles(style), 540)
    texts = [paragraph.text for paragraph in block + rest if hasattr(paragraph, 'text')]
    assert '<b>Languages:</b> Python, C' in texts
    assert '<b>Systems &amp; Infra:</b> PostgreSQL, Docker' in texts


def test_long_contact_lines_break_between_items_in_balanced_lines():
    style = _styles(validate_style(REFERENCE))['contact']
    values = ['Sample City, ST', '(555) 010-0000', 'sample@example.invalid', 'sample.example', 'github.com/sample-person',
              'linkedin.com/in/sample-person-with-long-handle']
    markup = _contact_lines(values, values, style, 540)
    first, second = markup.split('<br/>')
    assert not first.endswith('|') and not second.startswith('|')
    assert first.count('|') + second.count('|') == len(values) - 2
    assert _contact_lines(values[:2], values[:2], style, 540) == 'Sample City, ST | (555) 010-0000'


def test_print_measurement_counts_the_bold_metrics_the_page_uses():
    style = validate_style(REFERENCE)
    plain = 'Measured a cache across many hosts and regions ' * 4
    metric = plain.replace('many', '1,234+').replace('regions', '98.7%')
    lines, fill = bullet_lines(plain, style)
    assert lines >= 2 and 0 < fill <= 1
    assert bullet_lines(metric, style) >= bullet_lines(plain, style)


class Tightener:
    """A synthetic model that shortens one line, lengthens another, and records what it was asked."""
    def __init__(self):
        self.calls = []

    def request(self, instruction, data, schema):
        self.calls.append((instruction, data))
        if 'Independently check' in instruction:
            return {'unsupported': []}
        result = []
        for line in data['lines']:
            if 'stream processor 0' in line['confirmed_line']:
                result.append({'id': line['id'], 'text': 'Built Kafka stream processor 0 in Rust for telemetry ingestion with staged rollouts.'})
            elif 'stream processor 1' in line['confirmed_line']:
                result.append({'id': line['id'], 'text': line['confirmed_line'].replace('careful operational handoffs',
                              'careful operational handoffs and also many many more careful operational handoffs')})
        return {'lines': result}


def test_rewrites_get_a_print_budget_and_never_print_longer(store):
    sources = {**fixture_sources(projects=1), 'rewrite': True, 'writing_voice': None}
    content = tailored_resumes.assemble(sources)
    model = Tightener()
    record = tailored_resumes.rewrite(store, sources, content, model)
    targets = model.calls[0][1]['lines']
    for target in targets:
        printed, fill = bullet_lines(target['confirmed_line'], sources['style'])
        assert ('max_characters' in target) == (printed > 1 and fill < tailored_resumes.ORPHAN_FRACTION)
    outcomes = {line['original'][:40]: line for line in record['lines']}
    assert outcomes['Built Kafka stream processor 0 in Rust f']['used'] is True
    assert outcomes['Built Kafka stream processor 1 in Rust f']['reason'] == 'Source check: prints on more lines than the confirmed line'
    assert 'natural English' in model.calls[0][0] and 'max_characters' in model.calls[0][0]


def test_rewritten_lines_are_fitted_to_the_page_instead_of_discarded(store, job):
    store.update_settings({'tailored_resumes': True, 'tailored_writing': True,
                           'resume_style': {**REFERENCE, 'mode': 'rewrite'}})
    for entry in fixture_sources()['history']:
        store.put_history_entry(entry['kind'], entry['values'], source='Synthetic fixture', confirmed=True)
    target = {**job, 'title': 'Streaming Intern', 'description': 'Kafka stream processing in Rust for telemetry ingestion.'}
    document = tailored_resumes.generate(store, target, provider=Tightener())
    record = tailored_resumes.explain(store, document['artifact_id'])
    assert record['rewriting']['status'] == 'rewritten' and record['method'] == 'grounded_rewrite'
    pdf = PdfReader(io.BytesIO(tailored_resumes.validate(store, target, document)))
    assert len(pdf.pages) == 1
    assert 'with staged rollouts.' in pdf.pages[0].extract_text()
