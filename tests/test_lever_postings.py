"""Fresh official posting evidence stays separate from the Lever application form."""
from urllib.error import HTTPError,URLError
import pytest
from hireme.ats_adapters import adapter_for,LeverPostingAdapter
from hireme.util import Blocked


def posting(host='jobs.lever.co'):
    req='12345678-1234-1234-1234-123456789abc'
    url=f'https://{host}/acme/{req}'
    job={'host':host,'url':url+'/apply','title':'Software Engineer Intern Summer 2027','description':'Old cached description'}
    data={'id':req,'text':job['title'],'hostedUrl':url,'applyUrl':job['url'],
          'descriptionPlain':'Our mission is to build manufacturing software.',
          'lists':[{'text':'Requirements','content':'<ul><li>Currently pursuing a degree.</li></ul>'}],
          'additionalPlain':'Summer availability required.'}
    return job,data


@pytest.mark.parametrize('host',['jobs.lever.co','jobs.eu.lever.co'])
def test_lever_apply_page_preserves_verified_full_posting(monkeypatch,host):
    job,data=posting(host);calls=[];checks=[]
    class Read:
        def __init__(self,checkpoint=None,deadline=None):assert deadline==123;checkpoint()
        def json(self,url,payload=None):calls.append((url,payload));return data
    monkeypatch.setattr('hireme.net.Network',Read)
    adapter=adapter_for(job);assert isinstance(adapter,LeverPostingAdapter)
    url,text=adapter.navigation(job,checkpoint=lambda:checks.append(True),deadline=123)
    api='api.eu.lever.co' if host=='jobs.eu.lever.co' else 'api.lever.co'
    assert calls==[(f'https://{api}/v0/postings/acme/{data["id"]}?mode=json',None)] and len(checks)==2
    assert url==job['url'] and 'manufacturing software' in text and 'Requirements' in text and 'Currently pursuing' in text
    assert '<li>' not in text and adapter.posting_text('Title\nLocation\nApply for this job\nMilitary status?',text)==text


@pytest.mark.parametrize('changes,reason',[
    ({'id':'another-id'},'posting_inspection_review'),
    ({'text':'A different role'},'posting_changed_review'),
    ({'hostedUrl':'https://jobs.lever.co/another/12345678-1234-1234-1234-123456789abc'},'posting_changed_review'),
    ({'applyUrl':'https://evil.invalid/acme/12345678-1234-1234-1234-123456789abc/apply'},'posting_changed_review'),
    ({'descriptionPlain':''},'posting_inspection_review'),
    ({'descriptionPlain':None},'posting_inspection_review'),
    ({'lists':[{'text':'Requirements'}]},'posting_inspection_review'),
])
def test_unverified_lever_posting_never_falls_back_to_cached_text(monkeypatch,changes,reason):
    job,data=posting();data.update(changes)
    monkeypatch.setattr('hireme.net.Network.json',lambda *a:data)
    with pytest.raises(Blocked,match=reason):adapter_for(job).navigation(job)


@pytest.mark.parametrize('error,reason',[
    (HTTPError('https://api.lever.co',404,'missing',{},None),'expired_posting'),
    (HTTPError('https://api.lever.co',503,'unavailable',{},None),'posting_fetch_failed'),
    (URLError('network failure'),'posting_fetch_failed'),
])
def test_lever_read_failures_remain_non_submission_events(monkeypatch,error,reason):
    job,_=posting()
    def fail(*a):raise error
    monkeypatch.setattr('hireme.net.Network.json',fail)
    with pytest.raises(Blocked,match=reason):adapter_for(job).navigation(job)


def test_lever_read_requires_the_expected_public_host_and_requisition(monkeypatch):
    job,_=posting();calls=[]
    monkeypatch.setattr('hireme.net.Network.json',lambda *a:calls.append(a))
    for url in ['http://jobs.lever.co/acme/12345678-1234-1234-1234-123456789abc',
                'https://127.0.0.1/acme/12345678-1234-1234-1234-123456789abc',
                'https://jobs.lever.co/acme/not-a-posting']:
        with pytest.raises(Blocked,match='posting_inspection_review'):adapter_for(job).navigation({**job,'url':url})
    assert not calls


def test_discovery_and_fresh_inspection_use_rendered_lever_text_over_stale_plain_copies(monkeypatch):
    from hireme.discovery import probe
    job,data=posting()
    data.update(description='<p>Summer <strong>2027</strong> interns build software.</p>',
        descriptionPlain='Summer 2026. Applications close October 10, 2025.',
        additional='',additionalPlain='Old deadline October 10, 2025.',
        salaryDescription='<p>Pay &amp; benefits.</p>',salaryDescriptionPlain='Old compensation.',
        categories={'location':'San Francisco'},country='US')
    class Net:
        def json(self,url):return [data]
    discovered=probe(Net(),'lv','acme')[0]
    monkeypatch.setattr('hireme.net.Network.json',lambda *a:data)
    _,current=adapter_for(job).navigation(job)
    assert discovered['description']==current
    assert 'Summer 2027 interns' in current and 'Pay & benefits.' in current
    assert '2026' not in current and '2025' not in current and 'Old compensation' not in current
    assert '\nRequirements\n' in current and '<strong>' not in current


@pytest.mark.parametrize('value',['',42,[],{}])
def test_empty_or_malformed_rendered_body_never_revives_a_stale_plain_body(monkeypatch,value):
    job,data=posting();data['description']=value
    monkeypatch.setattr('hireme.net.Network.json',lambda *a:data)
    with pytest.raises(Blocked,match='posting_inspection_review'):adapter_for(job).navigation(job)


def test_rendered_lever_text_preserves_inline_words_and_block_boundaries():
    from hireme.ats_adapters import lever_posting_text
    text=lever_posting_text({'description':'<p>Build soft<b>ware</b> &amp; tools.</p><p>Current MS student.</p><script>Stale requirement</script>'},required=True)
    assert text=='Build software & tools.\n\nCurrent MS student.'


@pytest.mark.parametrize('host',['jobs.lever.co','jobs.eu.lever.co'])
def test_posting_opens_verified_application_without_apply_link_text(monkeypatch,host):
    job,data=posting(host)
    job['url']=data['hostedUrl']+'?source=jobboard'
    data['applyUrl']+='?lever-source=jobboard'
    monkeypatch.setattr('hireme.net.Network.json',lambda *a:data)
    url,text=adapter_for(job).navigation(job)
    assert url==data['hostedUrl']+'/apply'
    assert 'Currently pursuing a degree' in text


def test_screening_read_adopts_the_employers_title_for_the_same_requisition(monkeypatch):
    job,data=posting()
    job={**job,'title':'Software Engineer Intern','location':'Remote'}
    data={**data,'text':'Software Engineer Intern - 2027 Summer','categories':{'location':'Fulton, MD'}}
    monkeypatch.setattr('hireme.net.Network.json',lambda *a:data)
    adapter=LeverPostingAdapter()
    with pytest.raises(Blocked,match='posting_changed_review'):adapter.navigation(job)
    official=adapter.public_posting(job)
    assert official['title']=='Software Engineer Intern - 2027 Summer' and official['location']=='Fulton, MD'
    assert 'manufacturing software' in official['description'] and official['_employer_posting_read']
    # The adopted title then matches at apply time.
    assert adapter.navigation(official)[0]==job['url']
    with pytest.raises(Blocked,match='posting_changed_review'):
        monkeypatch.setattr('hireme.net.Network.json',lambda *a:{**data,'hostedUrl':'https://jobs.lever.co/other/'+data['id']})
        adapter.public_posting(job)
