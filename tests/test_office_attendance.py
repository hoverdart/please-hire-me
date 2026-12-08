"""In-office and hybrid questions answered from confirmed onsite/advertised-schedule facts."""
import pytest

from hireme.application_preferences import office_attendance


def facts(**extra):
    base = {'onsite': {'value': 'Yes', 'revision': 1}, 'advertised_work_schedule': {'value': 'Yes', 'revision': 2},
            'location': {'value': 'Berkeley, CA', 'revision': 3}, 'city': {'value': 'Berkeley', 'revision': 4}}
    return {**base, **extra}


def field(label, options=('Yes', 'No')):
    return {'label': label, 'type': 'combobox' if options else 'text', 'options': list(options)}


JOB = {'url': 'https://jobs.example/1', 'title': 'Intern', 'location': 'San Francisco, CA', 'description': 'x'}


@pytest.mark.parametrize('label,options', [
    ('Are you based in the SF Bay Area and excited to work 2-3x per week in our office?', ('Yes', 'No', 'Not yet, but relocating')),
    ('Are you open to a hybrid work model of 3 days in the office per week?', ('Yes', 'No')),
    ('Are you able to work out of the office in the Bay Area, CA at least 4 days per week?', ('Yes', 'No')),
    ('Would you be comfortable working in-office five days a week?', ('Yes', 'No')),
])
def test_attendance_questions_are_answered_yes(label, options):
    answer = office_attendance(field(label, options), JOB, facts(), {})
    assert answer and answer['value'] == 'Yes'


def test_based_elsewhere_needs_a_confirmed_location_there():
    assert office_attendance(field('Are you based in Seattle and able to work 3 days per week in our office?'), JOB, facts(), {}) is None


def test_another_city_office_needs_confirmed_relocation():
    label = 'Are you able to work from our Austin office 4 days per week?'
    assert office_attendance(field(label), JOB, facts(), {}) is None
    moved = office_attendance(field(label), JOB, facts(relocate={'value': 'Yes', 'revision': 9}), {})
    assert moved['value'] == 'Yes' and moved['provenance']['application_preference']['facts']['relocate'] == 9


@pytest.mark.parametrize('label', [
    'Will you need relocation assistance to work in our office 5 days a week?',
    'Do you require visa sponsorship to work onsite 4 days per week?',
    'Are you open to working in our office?',  # no stated schedule
])
def test_other_questions_stay_held(label):
    assert office_attendance(field(label), JOB, facts(), {}) is None


def test_without_the_confirmed_facts_nothing_is_answered():
    label = 'Are you open to a hybrid work model of 3 days in the office per week?'
    assert office_attendance(field(label), JOB, facts(onsite={'value': 'No', 'revision': 1}), {}) is None
