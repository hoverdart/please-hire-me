"""Ashby boards whose hosted page name contains spaces ("Skyband%20Systems").

The URL carries the name percent-encoded; Ashby's client sends it decoded in
GraphQL variables. Both must bind to the same posting without widening what
any guard accepts.
"""
import json
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.usefixtures("fast_form_pacing")

from hireme.ats_adapters import AshbyPostingAdapter
from hireme.ashby_drafts import AshbyDraft
from hireme.util import Blocked, application_identity, digest
from tests.test_ashby_drafts import REQ, draft, request, submission_fixture

SPACED = 'Skyband%20Systems'


@pytest.mark.parametrize('url', [
    f'https://jobs.ashbyhq.com/Skyband%20Systems/{REQ}',
    f'https://jobs.ashbyhq.com/skyband%20systems/{REQ}/application?embed=true',
    f'https://jobs.ashbyhq.com/SKYBAND%20SYSTEMS/{REQ}/',
])
def test_spaced_board_urls_share_one_posting_identity(url):
    assert application_identity(url) == ('ashby', 'skyband%20systems', REQ)


@pytest.mark.parametrize('segment', ['Skyband Systems', 'Skyband%2FSystems', 'Skyband%20%20Systems',
                                     '%20Skyband', 'Skyband%20', 'Skyband%2520Systems', 'Skyband+Systems'])
def test_other_escapes_and_raw_spaces_gain_no_ashby_identity(segment):
    assert application_identity(f'https://jobs.ashbyhq.com/{segment}/{REQ}')[0] == 'url'


def test_draft_binds_the_decoded_board_name_and_keeps_the_encoded_page(store, job, package):
    d, ashby = draft(store, job, package, tenant=SPACED, name='Skyband Systems')
    assert d.identity == ('skyband systems', REQ) and d.package
    # The browser reports the same posting with the board's own casing.
    d.bind_page(f'https://jobs.ashbyhq.com/skyband%20systems/{REQ}/application')
    assert d.identity == ('skyband systems', REQ)
    assert d.navigation_url == f'https://jobs.ashbyhq.com/skyband%20systems/{REQ}'
    r, data = request(organizationHostedJobsPageName='Skyband Systems')
    assert d.allow(r, data, 'decoded-name')


@pytest.mark.parametrize('name', ['Skyband%20Systems', 'skyband', 'Skyband  Systems', 'Other Systems'])
def test_draft_saves_require_the_exact_decoded_board_name(store, job, package, name):
    d, _ = draft(store, job, package, tenant=SPACED, name='Skyband Systems')
    r, data = request(organizationHostedJobsPageName=name)
    assert not d.allow(r, data, 'wrong-name')


def test_official_posting_read_with_an_encoded_name_never_enables_a_draft(store, job, package):
    # Ashby's client sends the decoded name. An encoded name in a response
    # body is not the board's form and grants nothing.
    url = f'https://jobs.ashbyhq.com/{SPACED}/{REQ}'
    ashby = {**job, 'url': url, 'host': 'jobs.ashbyhq.com', 'id': digest(url)}
    store.upsert_job(ashby)
    d = AshbyDraft(store, ashby)
    read = SimpleNamespace(method='POST', url='https://jobs.ashbyhq.com/api/non-user-graphql',
        post_data=json.dumps({'operationName': 'ApiJobPosting', 'query': 'query ApiJobPosting { jobPosting { id } }',
                              'variables': {'organizationHostedJobsPageName': SPACED, 'jobPostingId': REQ}}))
    d.observe_posting(read, SimpleNamespace(status=200, json=lambda: {'data': {'jobPosting': {'id': REQ}}}))
    assert d.postings == {} and d.submission_contexts == {}


@pytest.mark.parametrize('name,allowed', [('Skyband Systems', True), ('skyband systems', True),
                                          ('Skyband%20Systems', False), ('Other Systems', False)])
def test_final_submission_binds_the_decoded_board_name(store, job, package, name, allowed):
    _, grant, r, data = submission_fixture(store, job, package, tenant=SPACED, name='Skyband Systems')
    store.begin_submit(grant.aid)
    data['variables']['organizationHostedJobsPageName'] = name
    r.post_data = json.dumps(data)
    assert bool(grant.allow(r, data)) is allowed


def test_official_board_read_verifies_a_spaced_board_posting(store, monkeypatch):
    url = f'https://jobs.ashbyhq.com/skyband%20systems/{REQ}/application?embed=true'
    job = {'id': digest(url), 'url': url, 'host': 'jobs.ashbyhq.com', 'company': 'Skyband Systems',
           'title': 'Software Engineer Intern', 'location': '', 'description': '', 'source': 'simplify:internships'}
    store.upsert_job(job)
    entry = {'id': REQ, 'title': 'Software Engineer Intern', 'descriptionPlain': 'Build avionics software.',
             'jobUrl': f'https://jobs.ashbyhq.com/Skyband%20Systems/{REQ}',
             'applyUrl': f'https://jobs.ashbyhq.com/Skyband%20Systems/{REQ}/application'}
    requested = []

    def json_read(self, url, data=None, retry=True):
        requested.append(url)
        return {'jobs': [entry]}
    monkeypatch.setattr('hireme.net.Network.json', json_read)
    adapter = AshbyPostingAdapter()
    official = adapter.public_posting(job)
    assert requested == ['https://api.ashbyhq.com/posting-api/job-board/skyband%20systems?includeCompensation=true']
    assert adapter.listing == 'listed' and official['title'] == 'Software Engineer Intern'
    entry['applyUrl'] = f'https://jobs.ashbyhq.com/Other%20Systems/{REQ}/application'
    with pytest.raises(Blocked, match='posting_changed_review'):
        AshbyPostingAdapter().public_posting(job)
