"""Resolve common form variants from current, confirmed inputs."""
import pytest

from hireme.answers import resolve, validate_package
from hireme.application_preferences import office_attendance
from hireme.field_context import model_derivable, protected_from_model
from hireme.standing_answers import derived_answer
from hireme.util import Blocked, digest


def question(label, options=(), **extra):
    return {'label':label, 'required':True, 'type':'radio' if options else 'text',
            'options':list(options), 'maxlength':-1, **extra}


@pytest.mark.parametrize('label', [
    'When can you start?', 'When are you available to start? *', 'When would you be available to start this position?',
    'When can you  start the new job?✱',
])
def test_current_dates_beat_writing_cache(store, job, package, monkeypatch, label):
    monkeypatch.setattr(store, 'writing_answer', lambda *args: pytest.fail('checked generated writing for a confirmed date'))
    store.put_facts({'internship_start':'2031-06-03', 'fulltime_start':'2032-08-15'})
    for title, key in [('Engineering Intern, Applied AI','internship_start'), ('Engineer, New Grad','fulltime_start')]:
        context = {**job, 'title':title}
        answer = resolve(store, job['host'], question(label), context=context)
        assert answer['provenance']['fact_key'] == key
        package.update(answers=[answer], steps=[], facts_hash=digest(store.facts()))
        validate_package(store, context, package)
    with pytest.raises(Blocked):
        resolve(store, job['host'], question(label), context={**job, 'title':'Part-time Engineer'})


@pytest.mark.parametrize('label', ['How did you find this position? *', 'How did you initially hear about this job?*',
                                   'How did you first hear about Example before applying for this position?'])
def test_board_not_employee_or_recruiter(store, job, label):
    store.put_facts({'referral_source':'LinkedIn, Company website'})
    options = ['LinkedIn Employee Post', 'LinkedIn Reach Out from Example']
    assert derived_answer(store, question(label, options), job) is None
    answer = resolve(store, job['host'], question(label, options+['LinkedIn Job Post','Example Careers Page']), context=job)
    assert answer['value']=='LinkedIn Job Post'
    assert 'referral_source' in answer['provenance']['derived_from']


def test_general_robotics_question_needs_an_affirmative(store, job):
    label = 'Do you have prior robotics experience through coursework, personal projects, research, student organizations, or internships?'
    field = question(label, ['Yes','No'])
    store.put_facts({'robots_experience':'Yes'})
    assert resolve(store, job['host'], field, context=job)['value']=='Yes'
    assert derived_answer(store, {**field,'help_text':'At least three years.'}, job) is None
    assert derived_answer(store, {**field,'label':label.replace('or internships','and internships')}, job) is None
    store.put_facts({'robots_experience':'No'})
    assert derived_answer(store, field, job) is None


@pytest.mark.parametrize('label', [
    'Do you have any outstanding offers or deadlines?', 'Do you currently have an offer?',
    'Please list your pending offers.', 'Do you have any offer deadlines we should be aware of?',
])
def test_outdated_offers_have_no_model_fallback(store, job, monkeypatch, label):
    field = question(label)
    store.put_facts({},clear_keys=['outstanding_offers'])
    assert protected_from_model(field) and not model_derivable(field)
    monkeypatch.setattr(store, 'writing_answer', lambda *args: pytest.fail('used a previous generated answer'))
    with pytest.raises(Blocked,match='missing_fact'):
        resolve(store, job['host'], field, provider=object(), context=job)


@pytest.mark.parametrize('label,location,options', [
    ('Are you able to work out of our San Francisco or New York office 4 days per week (Wednesdays WFH)?', 'New York, NY', []),
    ('We follow a flexible hybrid model that requires you in our SF office four days per week. Are you ok with this requirement?”',
     'San Francisco, CA', ['Yes','No']),
    ('Are you currently located in, or willing to relocate to, the Greater New York City area and work from our NYC office '
     'for the duration of the internship?', 'New York City, NY', ['Yes','No']),
])
def test_named_attendance_checks_every_premise(store, job, package, label, location, options):
    keys = ['onsite','advertised_work_schedule','relocate','summer_2027_relocate']
    store.put_facts(dict.fromkeys(keys,'Yes'))
    context = {**job, 'location':location, 'title':'Summer 2027 Engineering Intern'}
    field = question(label,options)
    answer = resolve(store, job['host'], field, context=context)
    assert answer['value']=='Yes' and set(answer['provenance']['application_preference']['facts'])==set(keys)
    package.update(answers=[answer], steps=[], facts_hash=digest(store.facts()))
    validate_package(store, context, package)
    facts=store.facts()
    for key in keys:
        assert not office_attendance(field, context, {**facts,key:{'value':'No'}}, {})
    assert not office_attendance(field, {**context, 'location':'Boston, MA'}, facts, {})
    assert not office_attendance({**field,'help_text':'No relocation support.'}, context, facts, {})
    assert not office_attendance({**field,'options':['Yes, I can pay for relocation','No']}, context, facts, {})


def test_office_declines_and_additional_conditions_stay_unanswered():
    facts = {key:{'value':'Yes','revision':1} for key in ('onsite','advertised_work_schedule')}
    for label in ('Are you unable to work onsite four days per week?', 'Can you work onsite 3 days a week without a stipend?'):
        assert not office_attendance(question(label,['Yes','No']),{},facts,{})
