"""Two workers sharing one Gmail account split employers and skip each other's postings."""
import base64
import shutil
import time
from email import message_from_bytes

import pytest

from hireme import peer
from hireme.store import Store
from hireme.util import digest, now

OWNER = 'test@candidate.invalid'


class Mailbox:
    """A fake Gmail account: send_report delivers into SENT; list/get read it back."""

    def __init__(self):
        self.messages = {}

    def deliver(self, raw, labels=('SENT', 'INBOX'), at=None):
        identity = digest([len(self.messages), raw.decode()])[:16]
        parsed = message_from_bytes(raw)
        headers = [{'name': k, 'value': v} for k, v in parsed.items()]
        part = next(p for p in parsed.walk() if p.get_content_type() == 'text/plain')
        data = base64.urlsafe_b64encode(part.get_payload(decode=True)).decode()
        self.messages[identity] = {'id': identity, 'labelIds': list(labels),
                                   'internalDate': str(int((at or time.time()) * 1000)),
                                   'payload': {'mimeType': 'multipart/alternative', 'headers': headers,
                                               'parts': [{'mimeType': 'text/plain', 'body': {'data': data}}]}}
        return identity


class Client:
    def __init__(self, box, email=OWNER):
        self.box, self.email = box, email
        self.service = self

    def users(self):
        return self

    def messages(self):
        return self

    def list(self, userId, q, labelIds, maxResults):
        assert labelIds == ['SENT'] and 'worker sync' in q
        found = [{'id': i} for i, m in self.box.messages.items() if 'SENT' in m['labelIds']]
        return Result({'messages': list(reversed(found))[:maxResults]})

    def get(self, userId, id, format):
        return Result(self.box.messages[id])

    def send_report(self, subject, body, message_id):
        from email.message import EmailMessage
        message = EmailMessage()
        message['From'] = message['To'] = self.email
        message['Subject'] = subject
        message['Message-ID'] = message_id
        message.set_content(body)
        return self.box.deliver(message.as_bytes())


class Result:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


def configure(store, node, nodes=('alpha', 'beta'), stale=12):
    store.update_settings({'peer_coordination': {'enabled': True, 'node': node, 'nodes': list(nodes), 'stale_hours': stale}})


@pytest.fixture
def pair(store, tmp_path, synthetic_applicant_seed):
    root = tmp_path / 'second'
    shutil.copytree(synthetic_applicant_seed, root)
    other = Store(root)
    configure(store, 'alpha')
    configure(other, 'beta')
    try:
        yield store, other, Mailbox()
    finally:
        other.close()


def company_owned_by(node, nodes=('alpha', 'beta')):
    config = {'nodes': list(nodes)}
    return next(name for name in (f'company{i}' for i in range(100)) if peer.owner(config, name) == node)


def posting(store, company, title='Software Engineer Intern', suffix='1'):
    url = f'https://jobs.ashbyhq.com/{company}/{digest([company, title, suffix])[:8]}'
    job = {'id': digest(url), 'url': url, 'host': 'jobs.ashbyhq.com', 'company': company, 'title': title,
           'location': 'San Francisco, CA', 'description': 'Summer 2027 internship.', 'source': 'test'}
    store.upsert_job(job)
    return job


def applied(store, job, state='confirmed'):
    store.db.execute('INSERT INTO applications VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                     (digest(['app', job['id']]), job['id'], store.company(job['company']), state, '{}', '',
                      now(), now(), now(), 'receipt', None))


def exchange(*stores_and_box):
    *stores, box = stores_and_box
    for each in stores:
        assert peer.sync(each, client_factory=lambda _s: Client(box))


def test_nothing_applies_until_every_peer_has_published(pair):
    alpha, beta, box = pair
    mine = posting(alpha, company_owned_by('alpha'))
    assert peer.skip_reason(alpha, mine) == 'peer_unverified'
    exchange(beta, box)
    exchange(alpha, box)
    assert peer.skip_reason(alpha, mine) is None


def test_each_employer_belongs_to_exactly_one_worker(pair):
    alpha, beta, box = pair
    exchange(alpha, beta, box)
    exchange(alpha, box)
    for index in range(20):
        name = f'employer{index}'
        reasons = [peer.skip_reason(each, posting(each, name)) for each in (alpha, beta)]
        assert sorted(reasons, key=str) == sorted([None, 'peer_owned'], key=str)


def test_a_peer_submission_blocks_the_same_posting_and_role_under_another_link(pair):
    alpha, beta, box = pair
    shared = company_owned_by('beta')
    job = posting(beta, shared)
    applied(beta, job, 'unknown')
    exchange(alpha, beta, box)
    exchange(alpha, box)
    copy = posting(alpha, shared)
    assert copy['url'] == job['url']
    assert peer.skip_reason(alpha, copy) == 'peer_applied'
    other_link = posting(alpha, shared, suffix='2')
    assert peer.skip_reason(alpha, other_link) == 'peer_applied'
    different_role = posting(alpha, shared, title='Data Engineer Intern')
    assert peer.skip_reason(alpha, different_role) == 'peer_owned'


def test_a_silent_peer_is_taken_over_except_for_its_listed_postings(pair, monkeypatch):
    alpha, beta, box = pair
    theirs = company_owned_by('beta')
    done = posting(beta, theirs, suffix='done')
    applied(beta, done)
    exchange(beta, box)
    exchange(alpha, box)
    fresh = posting(alpha, theirs, title='Platform Intern')
    assert peer.skip_reason(alpha, fresh) == 'peer_owned'
    later = time.time() + 13 * 3600
    monkeypatch.setattr(peer.time, 'time', lambda: later)
    assert peer.skip_reason(alpha, fresh) is None
    assert peer.skip_reason(alpha, posting(alpha, theirs, suffix='done')) == 'peer_applied'
    # A failed mailbox read never takes over: the peer may have published since.
    alpha.peer_receive_ok = False
    assert peer.skip_reason(alpha, fresh) == 'peer_owned'


def test_only_messages_the_applicant_sent_to_themself_are_read(pair):
    alpha, beta, box = pair
    exchange(alpha, box)
    sent = Client(box, email='someone@else.invalid')
    configure(beta, 'beta')
    peer.publish(beta, sent)
    # Delivered to the inbox only (not SENT): spoofed or forwarded copies are ignored.
    forged = Client(box)
    identity = peer.publish(beta, forged, force=True)
    box.messages[identity]['labelIds'] = ['INBOX']
    peer.receive(alpha, Client(box))
    assert alpha.db.execute('SELECT COUNT(*) FROM peer_snapshots').fetchone()[0] == 0


def test_unchanged_lists_are_not_resent_until_the_heartbeat(pair, monkeypatch):
    alpha, _, box = pair
    client = Client(box)
    assert peer.publish(alpha, client)
    assert peer.publish(alpha, client) is None
    applied(alpha, posting(alpha, 'acme'))
    assert peer.publish(alpha, client)
    later = time.time() + peer.HEARTBEAT_SECONDS + 60
    monkeypatch.setattr(peer.time, 'time', lambda: later)
    assert peer.publish(alpha, client)


@pytest.mark.parametrize('text', [
    'no markers', peer.BEGIN + '\n!!!\n' + peer.END,
    peer.BEGIN + '\n' + base64.b64encode(b'not zlib').decode() + '\n' + peer.END,
])
def test_malformed_lists_are_ignored(text):
    assert peer.decode(text, 'beta') is None


def test_a_list_names_its_sender():
    assert peer.decode(peer.BEGIN + '\n' + peer.encode('alpha', []) + '\n' + peer.END, 'beta') is None
    assert peer.decode(peer.BEGIN + '\n' + peer.encode('beta', []) + '\n' + peer.END, 'beta')['claims'] == []


@pytest.mark.parametrize('value', [
    {'enabled': True, 'node': 'alpha', 'nodes': ['alpha'], 'stale_hours': 12},
    {'enabled': True, 'node': 'gamma', 'nodes': ['alpha', 'beta'], 'stale_hours': 12},
    {'enabled': True, 'node': 'alpha', 'nodes': ['alpha', 'Beta'], 'stale_hours': 12},
    {'enabled': True, 'node': 'alpha', 'nodes': ['alpha', 'beta'], 'stale_hours': 1},
    {'enabled': True, 'node': 'alpha', 'nodes': ['alpha', 'beta']},
])
def test_invalid_configuration_is_rejected(value):
    from hireme.config import validate_settings
    with pytest.raises(ValueError):
        validate_settings({'peer_coordination': value})


def test_disabled_coordination_changes_nothing(store):
    assert peer.skip_reason(store, posting(store, 'acme')) is None
    assert peer.sync(store, client_factory=lambda _s: pytest.fail('no mail access')) is None


def test_busy_worker_cannot_bury_peer_snapshot(pair):
    alpha,beta,box=pair
    peer.publish(beta,Client(box))
    for _ in range(31):
        peer.publish(alpha,Client(box),force=True)

    class Targeted(Client):
        def list(self,userId,q,labelIds,maxResults):
            assert 'subject:"'+peer.SUBJECT+'beta"' in q
            assert labelIds==['SENT']
            found=[{'id':k} for k,m in self.box.messages.items()
                   if any(h['name']=='Subject' and h['value']==peer.SUBJECT+'beta' for h in m['payload']['headers'])]
            if alpha.db.execute('SELECT 1 FROM peer_snapshots').fetchone():
                assert ' after:' in q
            return Result({'messages':found[:maxResults]})

    assert peer.receive(alpha,Targeted(box))==['beta']
    assert peer.receive(alpha,Targeted(box))==[]


@pytest.mark.parametrize('path',[
    'job-boards.greenhouse.io/{}/jobs/312',
    'boards.greenhouse.io/embed/job_app?token=312&for={}',
    'jobs.ashbyhq.com/{}/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/application',
    'jobs.lever.co/{}/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/apply',
    '{}.wd1.myworkdayjobs.com/careers/job/Town/Software-Engineer_ABC',
    'apply.workable.com/{}/j/AB12CD34/apply/',
])
def test_different_feed_labels_cannot_create_two_owners(pair, path):
    from hireme.util import Blocked
    from hireme.discovery import posting as official
    alpha,beta,box=pair
    board=company_owned_by('alpha')
    url='https://'+path.format(board)
    job=official(url,board,'Firmware Intern','Sacramento','test','Coding')
    other={**job,'company':company_owned_by('beta'),'source':'alternate'}
    alpha.upsert_job(job)
    beta.upsert_job(other)
    exchange(beta,alpha,box)
    exchange(beta,box)
    assert peer.skip_reason(alpha,job) is None
    assert peer.screening_filter(beta,beta.settings())(other)=='peer_owned'
    assert peer.skip_reason(beta,other)=='peer_owned'
    with pytest.raises(Blocked,match='peer_owned'):
        beta._check_budget(other,beta.settings())
    applied(alpha,job,'unknown')
    exchange(alpha,beta,box)
    assert peer.skip_reason(beta,other)=='peer_applied'


def test_board_role_claim_survives_changed_company_and_posting(pair):
    from hireme.discovery import posting as official
    from hireme.util import Blocked
    alpha,beta,box=pair
    board=company_owned_by('alpha')
    def make(name,number):
        return official(f'https://job-boards.greenhouse.io/{board}/jobs/{number}',
                        name,'Firmware Intern','Sacramento','test','Coding')
    first=make('Example Robotics',111)
    second=make('Example Automation',222)
    alpha.upsert_job(first)
    alpha.upsert_job(second)
    applied(alpha,first)
    exchange(beta,alpha,box)
    exchange(beta,box)
    assert peer.skip_reason(beta,second)=='peer_applied'
    assert peer.skip_reason(beta,{**second,'title':'Different Role'})=='peer_owned'
    with pytest.raises(Blocked,match='duplicate_role'):
        alpha._check_budget(second,alpha.settings())
    assert alpha.company(second['company']) not in alpha.application_history()[0]['company_keys']
    with pytest.raises(Blocked,match='company_limit'):
        alpha._check_budget({**second,'title':'Different Role'},{**alpha.settings(),'max_per_company':1})


def test_explicit_alias_applies_to_official_board_before_partition(pair):
    alpha,beta,box=pair
    name=company_owned_by('beta')
    for each in (alpha,beta):
        each.update_settings({'company_aliases':{company_owned_by('alpha'):name}})
    exchange(alpha,beta,box)
    exchange(alpha,box)
    label=company_owned_by('alpha')
    url=f'https://job-boards.greenhouse.io/{label}/jobs/21'
    job={'company':'Unrelated Feed Name','title':'Engineer','url':url}
    assert peer.skip_reason(alpha,job)=='peer_owned'
    assert peer.skip_reason(beta,job) is None
    assert not peer.board_name('https://not-an-ats.invalid/fake/jobs/42')


@pytest.mark.parametrize('offset,legacy',[(0,False),(5,False),(0,True)])
def test_server_time_ties_never_erase_an_earlier_unknown(pair,offset,legacy):
    from datetime import datetime, timezone
    alpha,beta,box=pair
    first=posting(beta,'prior')
    second=posting(beta,'current')
    applied(beta,first,'unknown')
    initial=peer.publish(beta,Client(box))
    millis=int(time.time()-10)*1000+220
    box.messages[initial]['internalDate']=str(millis)
    assert peer.receive(alpha,Client(box))==['beta']
    if legacy:
        stamp=datetime.fromtimestamp(millis/1000,timezone.utc).isoformat(timespec='seconds')
        alpha.db.execute('UPDATE peer_snapshots SET received=?',(stamp,))
    # Simulate a later self-report with a new claim. A stamp tie must
    # preserve both sets even if the source no longer sends the older one.
    if not offset:
        beta.db.execute("UPDATE applications SET state='not_submitted' WHERE job_id=?",(first['id'],))
    applied(beta,second)
    updated=peer.publish(beta,Client(box))
    box.messages[updated]['internalDate']=str(millis+offset)
    assert peer.receive(alpha,Client(box))==['beta']
    assert peer.skip_reason(alpha,first)=='peer_applied'
    assert peer.skip_reason(alpha,second)=='peer_applied'
    assert peer.receive(alpha,Client(box))==[]
