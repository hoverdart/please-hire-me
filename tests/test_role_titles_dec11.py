"""Titles inside the chosen software and machine-learning roles that the matcher used to miss."""
import pytest

from hireme.policy import _role_matches


@pytest.mark.parametrize('title', [
    'Android Engineer Intern', 'Mobile Engineer Intern', 'iOS Developer Intern', 'Android Engineering Intern',
    'Intern, Embedded Software, Summer 2027', 'Summer 2027 Internship (Software)',
    'Engineering Development Program Intern - Software', 'Internship - Search Backend Infra Engineer',
])
def test_software_titles(title):
    assert _role_matches({'title': title, 'description': ''}, ['software'])


@pytest.mark.parametrize('title', [
    'Intern, Deep Learning Engineer', 'Deep Learning Compiler Intern', 'Intern, ML Compiler (Kernel Auto-Tuning)',
    'Intern - ML Inference Performance Engineer', 'ML & Cloud Infrastructure Engineer Intern',
    'AI/ML Systems Engineering Intern', 'AI Infrastructure Engineer Intern, MS - Summer 2027',
    'AI Post-Training and Model Alignment Intern', 'AI Automation Engineer Intern',
    'Autonomy Engineer Intern - Deep Learning / Computer Vision',
])
def test_machine_learning_titles(title):
    assert _role_matches({'title': title, 'description': ''}, ['machine learning'])


@pytest.mark.parametrize('title,roles', [
    ('Software Product Management Intern', ['software']),
    ('Intern - Application Analyst (Financials Software)', ['software']),
    ('Web Content Intern', ['software']),
    ('AI Product Operator Intern', ['machine learning']),
    ('AI & Analytics Analyst Intern', ['machine learning']),
    ('AI & Management Consulting Intern (Value Engineering - UKI Market)', ['machine learning']),
    ('Recruiting Intern - AI & Automation', ['machine learning']),
    ('Finance & AI Automation Intern', ['machine learning']),
    ('Business Digitalisation & AI Automation Intern', ['machine learning']),
    ('Digital & AI Experience Intern – Summer 2027', ['machine learning']),
    ('Mechanical Engineering Intern', ['software', 'machine learning']),
    ('Backend Office Assistant', ['software']),
])
def test_titles_that_stay_out(title, roles):
    assert not _role_matches({'title': title, 'description': ''}, roles)
