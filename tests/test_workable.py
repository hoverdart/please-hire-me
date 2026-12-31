"""Workable hosted applications on the adaptive UI executor (synthetic fixtures only)."""
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from hireme import workable
from hireme.application_evidence import ats_for
from hireme.ats_adapters import WorkablePostingAdapter, adapter_for
from hireme.util import Blocked, digest

URL = 'https://apply.workable.com/acme-robotics/j/AB12CD34EF/apply'


def request(url, method='POST'):
    return SimpleNamespace(url=url, method=method)


def workable_job(**changes):
    job = {'id': digest(URL), 'url': URL, 'host': 'apply.workable.com', 'company': 'Acme Robotics',
           'title': 'Software Engineer Intern', 'location': 'Durham, NC', 'description': '', 'source': 'fixture'}
    return {**job, **changes}


def test_workable_is_its_own_ats():
    assert ats_for(URL) == 'workable'
    assert ats_for('https://apply.workable.com/j/AB12CD34EF') == 'workable'
    assert ats_for('https://jobs.smartrecruiters.com/Acme/1') == 'other'
    assert isinstance(adapter_for(workable_job()), WorkablePostingAdapter)


def test_only_the_application_form_bucket_receives_uploads():
    assert workable.upload_request(request('https://workable-application-form.s3.us-east-1.amazonaws.com/'))
    assert workable.upload_request(request('https://workable-application-form.s3.amazonaws.com/'))
    for url in ('https://workablehr.s3.amazonaws.com/', 'https://attacker.s3.amazonaws.com/',
                'https://workable-application-form.s3.us-east-1.amazonaws.com.evil.test/',
                'https://workable-application-form.s3.us-east-1.amazonaws.com/other-key',
                'https://workable-application-form.s3.us-east-1.amazonaws.com/?acl',
                'http://workable-application-form.s3.us-east-1.amazonaws.com/'):
        assert not workable.upload_request(request(url)), url
    assert not workable.upload_request(request('https://workable-application-form.s3.us-east-1.amazonaws.com/', 'PUT'))


def test_only_cloudflare_beacons_are_passive():
    assert workable.passive_challenge(request('https://apply.workable.com/cdn-cgi/challenge-platform/h/b/jsd/oneshot/x'))
    assert not workable.passive_challenge(request('https://apply.workable.com/api/v1/jobs/AB12CD34EF/apply'))
    assert not workable.passive_challenge(request('https://apply.workable.com/cdn-cgi/challenge-platform/x', 'GET'))


@pytest.mark.parametrize(('url', 'status', 'data', 'expected'), [
    ('https://apply.workable.com/api/v1/jobs/AB12CD34EF/apply', 201, {'uid': 'a1b2c3'}, True),
    ('https://apply.workable.com/api/v1/jobs/AB12CD34EF/apply', 200, {'uid': 'a1b2c3'}, True),
    ('https://apply.workable.com/api/v1/jobs/ZZ99ZZ99ZZ/apply', 201, {'uid': 'a1b2c3'}, False),
    ('https://apply.workable.com/api/v1/jobs/AB12CD34EF/apply', 422, {'uid': 'a1b2c3'}, False),
    ('https://apply.workable.com/api/v1/jobs/AB12CD34EF/apply', 201, {'errors': ['bad']}, False),
    ('https://apply.workable.com/api/v1/jobs/AB12CD34EF/apply', 201, {'uid': 'bad value'}, False),
    ('https://apply.workable.com/api/v1/jobs/AB12CD34EF/form', 201, {'uid': 'a1b2c3'}, False),
    ('https://evil.test/api/v1/jobs/AB12CD34EF/apply', 201, {'uid': 'a1b2c3'}, False),
])
def test_acceptance_needs_this_postings_apply_reply(url, status, data, expected):
    assert workable.application_accepted(workable_job(), request(url), status, data) is expected


def test_official_posting_read_binds_the_requisition(monkeypatch):
    calls = []

    class Network:
        def __init__(self, **kwargs): pass

        def json(self, url):
            calls.append(url)
            return {'shortcode': 'AB12CD34EF', 'state': 'published', 'title': 'Software Engineer Intern',
                    'description': '<p>Build <b>robot</b> software.</p>', 'requirements': '<ul><li>Python</li></ul>'}
    monkeypatch.setattr('hireme.net.Network', Network)
    navigation, text = WorkablePostingAdapter().navigation(workable_job())
    assert navigation == 'https://apply.workable.com/acme-robotics/j/AB12CD34EF/apply/'
    assert calls == ['https://apply.workable.com/api/v2/accounts/acme-robotics/jobs/AB12CD34EF']
    assert 'Build robot software.' in text and 'Python' in text
    with pytest.raises(Blocked, match='posting_changed_review'):
        WorkablePostingAdapter().navigation(workable_job(title='Senior Staff Engineer'))


def test_renamed_account_falls_back_to_the_form_and_missing_form_means_closed(monkeypatch):
    forms = {'present': True}

    class Network:
        def __init__(self, **kwargs): pass

        def json(self, url):
            if '/api/v2/' in url or not forms['present']:
                raise HTTPError(url, 404, 'Not Found', {}, None)
            return [{'name': 'Personal information', 'fields': []}]
    monkeypatch.setattr('hireme.net.Network', Network)
    assert WorkablePostingAdapter().navigation(workable_job()) == (URL, None)
    forms['present'] = False
    with pytest.raises(Blocked, match='expired_posting'):
        WorkablePostingAdapter().navigation(workable_job())


@pytest.mark.parametrize('url', ['https://apply.workable.com/acme/jobs/1', 'http://apply.workable.com/acme/j/AB12CD34EF',
                                 'https://apply.workable.com.evil.test/acme/j/AB12CD34EF'])
def test_unrecognised_links_need_review(url):
    with pytest.raises(Blocked, match='posting_inspection_review'):
        WorkablePostingAdapter().navigation(workable_job(url=url))


def test_workable_scope_settings_and_probation(store):
    from hireme.rollout import PROBATION, _method
    store.update_settings({'allowed_application_ats': ['ashby', 'greenhouse', 'lever', 'workday', 'workable']})
    assert 'workable' in PROBATION and _method('workable') == 'adapter_confirmation'
    with pytest.raises(ValueError):
        store.update_settings({'allowed_application_ats': ['workable', 'smartrecruiters']})


def test_workable_form_labels_and_choices_are_observed_cleanly(store):
    from hireme.browser_agent import AdaptiveBrowser
    from hireme.browser_observation import observe
    with AdaptiveBrowser(store, test_url='http://127.0.0.1') as browser:
        browser.page.set_content('''
          <div><span id="r_label"><strong>Resume</strong></span>
            <label for="file1"><svg><text>SVGs not supported by this browser.</text></svg></label>
            <label for="file1" id="r_desc" role="button">Choose file</label>
            <input id="file1" type="file" required aria-labelledby="r_label r_desc"></div>
          <fieldset><legend>Do you currently have eligibility to work in the US?</legend>
            <label><input type="radio" name="QA_1" value="true" required aria-label="Do you currently have eligibility to work in the US? YES">YES</label>
            <label><input type="radio" name="QA_1" value="false" required aria-label="Do you currently have eligibility to work in the US? NO">NO</label>
          </fieldset>
          <label for="d">What is your earliest available start date?<svg><text>SVGs not supported by this browser.</text></svg></label>
          <input id="d" type="text">''')
        fields = {f['type']: f for f in observe(browser.page)['fields']}
    assert fields['file']['label'] == 'Resume'
    assert fields['radio']['options'] == ['YES', 'NO']
    assert fields['text']['label'] == 'What is your earliest available start date?'


@pytest.mark.parametrize(('label', 'key'), [
    ('Do you currently have eligibility to work in the US?', 'work_authorized_us'),
    ('Are you able to work in the United States without requiring sponsorship?', 'unrestricted_authorization'),
    ('Are you willing work in the office 5x a week?', 'onsite'),
    ('Are you able to work on-site?', 'onsite'),
    ('Are you able to relocate and work on-site in Durham?', None),
])
def test_workable_screening_labels_map_to_confirmed_facts(label, key):
    from hireme.answers import field_key
    assert field_key(label) == key


def test_citizenship_answers_plain_uppercase_choices(store):
    from hireme.answers import _work_status_answer
    store.put_facts({'citizenship': 'United States'})
    field = {'label': 'Are you able to work in the United States without requiring sponsorship?', 'type': 'radio',
             'options': ['YES', 'NO'], 'required': True}
    answer = _work_status_answer(store, field, 'unrestricted_authorization', {'location': 'Durham, NC, United States'})
    assert answer['value'] == 'YES' and 'citizenship_revision' in answer['provenance']


def test_workable_address_is_the_confirmed_city_region_and_country(store):
    from hireme.answers import _workable_address, field_key
    store.put_facts({'city': 'Fixture City', 'state': 'CA', 'country': 'United States'})
    field = {'label': '*Address', 'type': 'text', 'options': [], 'required': True}
    answer = _workable_address(store, 'apply.workable.com', field)
    assert answer['value'] == 'Fixture City, CA, United States'
    assert set(answer['provenance']['workable_address']) == {'city_revision', 'state_revision', 'country_revision'}
    assert _workable_address(store, 'jobs.lever.co', field) is None
    assert _workable_address(store, 'apply.workable.com', {**field, 'label': 'Street address'}) is None
    assert field_key('What is your earliest available start date?') == 'earliest_start'


def test_date_picker_needs_a_full_confirmed_date():
    assert workable.needs_full_date('MM/DD/YYYY', 'May 2027')
    assert not workable.needs_full_date('MM/DD/YYYY', '05/24/2027')
    assert not workable.needs_full_date(None, 'May 2027')


@pytest.mark.parametrize('label', ['When can you start the new role?', 'When is the earliest you would want to start working with us?',
                                   'When can you start?', 'When are you available to start?'])
def test_general_start_questions_use_the_confirmed_earliest_start(label):
    from hireme.answers import field_key
    assert field_key(label) == 'earliest_start'
    assert field_key('When can you start the internship?') == 'internship_start'


@pytest.mark.parametrize('classes', [
    'iti--separate-dial-code',
    'iti--input-container iti--has-country-selector iti--show-flags iti--inline-country-selector',
])
def test_separate_calling_code_is_part_of_the_verified_phone(store, classes):
    from hireme.answers import resolve
    from hireme.browser_agent import AdaptiveBrowser
    from hireme.browser_observation import observe

    store.put_facts({'phone': '+12025550142'})
    with AdaptiveBrowser(store, test_url='http://127.0.0.1') as browser:
        browser.job = workable_job()
        browser.current_host = browser.job['host']
        browser.page.set_content(f'''
            <label for="tel">Phone</label>
            <div class="iti {classes}">
              <div class="iti__country-container">
                <button type="button" class="iti__selected-country">
                  <span class="iti__selected-dial-code">+1</span></button>
                <div hidden><span class="iti__dial-code">(+44)</span></div>
              </div>
              <input id="tel" class="iti__tel-input" type="tel" maxlength="255">
            </div>''')
        field = observe(browser.page)['fields'][0]
        answer = resolve(store, browser.job['host'], field, context=browser.job)
        assert answer['provenance']['fact_key'] == 'phone'
        assert answer['value'] == '+12025550142'
        browser._fill_ui(answer)
        phone = browser.page.locator('input')
        assert phone.input_value() == '2025550142'
        phone.fill('(202) 555-0142')
        assert browser._matches(answer)
        other = {**answer, 'value': '+12025550143'}
        assert not browser._matches(other)
        for bad in ('', '202555014', '12025550142', '2025550142 ext', '+12025550142'):
            phone.fill(bad)
            assert not browser._matches(answer)
        phone.fill('2025550142')
        for invalid in ('2025550142', '+442025550142', '12025550142', '+12025550142x1'):
            unapproved = {**answer, 'value': invalid}
            assert not browser._matches(unapproved)
            with pytest.raises(Blocked, match='phone_country_review'):
                browser._fill_ui(unapproved)
        browser.job = workable_job(host='other.invalid')
        assert not browser._matches(answer)
        browser.job = workable_job()
        dial = browser.page.locator('.iti__selected-dial-code')
        dial.evaluate("e=>e.textContent='+44'")
        assert not browser._matches(answer)
        with pytest.raises(Blocked, match='phone_country_review'):
            browser._fill_ui(answer)
        assert phone.input_value() == '2025550142'
        dial.evaluate("e=>{e.textContent='+1';e.hidden=true}")
        assert not browser._matches(answer)
        dial.evaluate("e=>{e.hidden=false;e.after(e.cloneNode(true))}")
        assert not browser._matches(answer)
        with pytest.raises(Blocked, match='phone_country_review'):
            browser._fill_ui(answer)
        dial.evaluate_all("nodes=>nodes.forEach(e=>e.remove())")
        with pytest.raises(Blocked, match='phone_country_review'):
            browser._fill_ui(answer)


def test_ordinary_phone_needs_the_full_number_even_beside_another_dial_code(store):
    from hireme.answers import resolve
    from hireme.browser_agent import AdaptiveBrowser
    from hireme.browser_observation import observe

    store.put_facts({'phone': '+12025550142'})
    with AdaptiveBrowser(store, test_url='http://127.0.0.1') as browser:
        browser.job = workable_job()
        browser.current_host = browser.job['host']
        browser.page.set_content('''
            <div class="iti"><span class="iti__selected-dial-code">+1</span></div>
            <label for="tel">Phone</label><input id="tel" name="phone" type="tel" required>''')
        field = observe(browser.page)['fields'][0]
        answer = resolve(store, browser.job['host'], field, context=browser.job)
        browser.page.locator('input').fill('2025550142')
        assert not browser._matches(answer)
        browser._fill_ui(answer)
        assert browser._matches(answer)
        assert browser.page.locator('input').input_value() == '+12025550142'


@pytest.mark.parametrize('state', ['new', 'prepared', 'confirmed', 'unknown', 'not_submitted', 'awaiting_verification'])
def test_workable_phone_recheck_only_for_unsent_fields(store, package, state, monkeypatch):
    from hireme import job_holds
    store.update_settings({'allowed_application_ats': ['ashby', 'greenhouse', 'lever', 'workable']})
    job = workable_job(title='Software Engineer Intern Summer 2027', location='San Francisco, United States',
                       description='Build Python and TypeScript software.')
    store.upsert_job(job)
    aid = None
    if state != 'new':
        aid = store.prepare(job, {**package, 'job_id': job['id'], 'url': job['url']})
    reason = 'browser_no_progress'
    detail = ('The browser action did not reach a verified result: Fill approved answer for Phone '
              '(writes=0, acknowledgements=0, changed=True)')
    with monkeypatch.context() as old:
        old.setattr(job_holds, '_workable_phone_repair', lambda *args: False)
        store.block(job['id'], reason, detail)
        job_holds.hold(store, job, reason, detail)
        assert not job_holds.ready(store, job)
    if state not in ('new', 'prepared'):
        store.begin_submit(aid)
        store.finish(aid, state)
    assert job_holds.ready(store, job) is (state in ('new', 'prepared'))
    if state == 'new':
        job_holds.hold(store, job, reason, detail)
        assert not job_holds.ready(store, job)


@pytest.mark.parametrize('label,writes', [('Phone', 1), ('Email', 0), ('Phone extension', 0)])
def test_workable_recheck_does_not_change_unrelated_holds(store, label, writes):
    from hireme import job_holds
    job = workable_job()
    store.upsert_job(job)
    detail = (f'The browser action did not reach a verified result: Fill approved answer for {label} '
              f'(writes={writes}, acknowledgements=0, changed=True)')
    store.block(job['id'], 'browser_no_progress', detail)
    assert not job_holds._workable_phone_repair(store, job, 'browser_no_progress')
