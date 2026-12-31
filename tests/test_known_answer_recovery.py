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


@pytest.mark.parametrize('choice',['Yes','No'])
def test_sms_is_limited_to_the_named_employer_and_this_application(store,job,choice):
    store.put_facts({'sms':choice})
    context={**job,'company':'Example'}
    label=('Select YES to receive quick text messages from Example regarding interview scheduling, status updates, '
           'and logistics for this role. (Message frequency varies. Standard text rates apply. Opt out anytime by replying STOP.)*')
    field=question(label,['Yes','No'])
    answer=resolve(store,job['host'],field,context=context)
    assert answer['value']==choice
    assert 'sms' in answer['provenance']['derived_from']
    assert not derived_answer(store,field,{**context,'company':'Other'})
    assert not derived_answer(store,{**field,'label':label.replace('logistics','marketing')},context)
    assert not derived_answer(store,{**field,'help_text':'Also receive promotions'},context)


def test_hours_choose_part_time_only_for_a_part_time_posting(store,job,package):
    options=['Part-Time (up to 20 hours per week)', 'Full-Time (up to 40 hours per week)']
    field=question('Are you able to work part-time (up to 20 hours per week) or full-time (up to 40 hours per week)?*',options)
    context={**job,'title':'Part-time Engineer'}
    store.put_facts({'max_weekly_hours':'20'})
    store.update_settings({'seniority':['part-time']})
    answer=resolve(store, job['host'], field, context=context)
    assert answer['value']==options[0]
    package.update(answers=[answer],steps=[],facts_hash=digest(store.facts()))
    validate_package(store,context,package)
    assert not derived_answer(store,field,{**job,'title':'New Grad Engineer'})
    assert not derived_answer(store,{**field,'multiple':True},context)
    store.put_facts({'max_weekly_hours':'15'})
    assert not derived_answer(store,field,context)


def test_ashby_city_lookup_inspects_and_preserves_the_city_selection(store,job):
    from hireme.browser import Browser
    from hireme.answers import widget_key
    store.put_facts({'location':'Madison, WI','city':'Madison'})
    label='City where you currently live'
    with Browser(store) as browser:
        browser.current_host='jobs.ashbyhq.com'
        browser.page.set_content("""
        <div data-field-path="place" data-field-entry-id="field_01">
          <label for="place">City where you currently live</label>
          <input id="place" required role="combobox" aria-controls="places" class="ashby-application-form-input-autocomplete">
          <div id="places" role="listbox"></div>
        </div>
        <script>
          const city=document.getElementById('place'), menu=document.getElementById('places');
          city.oninput=()=>{menu.innerHTML=city.value.startsWith('Madison')
            ? '<div role="option">Madison, AL</div><div role="option">Madison, WI</div>' : ''};
          menu.onclick=e=>{city.value=e.target.textContent;city.dataset.selected='true'};
        </script>""")
        field,=browser._snapshot()
        assert widget_key(field)=='location'
        assert field['options']==['Madison, AL','Madison, WI']
        answer=resolve(store,browser.current_host,field,context=job)
        assert answer['value']=='Madison, WI' and answer['provenance']['fact_key']=='location'
        from hireme.ats_widgets import select_combobox_exact
        control=browser._control(field)
        select_combobox_exact(browser,control,field,answer['value'])
        assert control.get_attribute('data-selected')=='true'
        assert browser._snapshot(inspect_locations=False)[0]['value']=='Madison, WI'
    assert widget_key(question(label))=='city'
    store.put_facts({'city':'Another City'})
    with pytest.raises(Blocked,match='missing_fact'):
        resolve(store,'jobs.ashbyhq.com',field,context=job)


def test_entire_program_duration_has_to_fit_confirmed_schedule(store,job,package):
    from hireme.application_preferences import fixed_summer_program_dates
    store.put_facts({'advertised_internship_dates':'Yes','advertised_work_schedule':'Yes',
                     'summer_2027_available':'Yes','max_weekly_hours':'40',
                     'internship_start':'2027-06-01','internship_end':'2027-08-20'})
    role={**job,'title':'2027 Summer Intern – Quantitative Modeling',
          'description':'Build software for a summer internship.', '_employer_posting_read':'fixture'}
    label='Will you be available full-time (40 hours per week) for the entire duration of the internship (June 2 – August 5, 2027)?*'
    control=question(label,['Yes','No'],type='combobox')
    answer=resolve(store,job['host'],control,context=role)
    assert answer['value']=='Yes'
    assert set(answer['provenance']['application_preference']['facts'])=={
        'internship_start','internship_end','advertised_internship_dates','advertised_work_schedule',
        'summer_2027_available','max_weekly_hours'}
    package.update(answers=[answer],steps=[],facts_hash=digest(store.facts()))
    validate_package(store,role,package)
    for change in [{'label':label.replace('June 2','May 30')},{'label':label.replace('August 5','August 27')},
                   {'label':label.replace('June 2','June 31')},{'label':label.replace('2027','2028')},
                   {'help_text':'This requires weekend travel.'},{'options':['Yes','Prefer not to answer']}]:
        assert fixed_summer_program_dates({**control,**change},role,store.facts()) is None
    for change in [{'_employer_posting_read':None},{'description':'Our dates are June 6 – August 11, 2027.'},
                   {'title':'2027 Fall Internship'}]:
        assert fixed_summer_program_dates(control,{**role,**change},store.facts()) is None
    for key,value in [('advertised_internship_dates','No'),('advertised_work_schedule','No'),
                      ('summer_2027_available','No'),('max_weekly_hours','20')]:
        facts=store.facts()
        facts[key]['value']=value
        assert fixed_summer_program_dates(control,role,facts) is None
    facts=store.facts()
    del facts['max_weekly_hours']
    assert fixed_summer_program_dates(control,role,facts) is None
