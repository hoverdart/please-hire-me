"""Coordinate workers that share one applicant and one Gmail account.

Applicant decision (2026-12-05): two Raspberry Pi workers on different
networks may both apply. They never share a ledger, so they coordinate
through the applicant's own mailbox:

* Employers are split between the configured nodes by a stable hash of the
  official board key, falling back to the normalized company name. A node applies only to its own employers while
  every other node is heard from, so the same requisition, role or company
  limit is never worked by two nodes at once.
* After each change, a node mails itself (From and To are the applicant) a
  compressed list of every posting it has submitted or may have submitted.
  Every node skips postings, and roles at the same company, in any peer list.
* A node applies nothing until every peer has published at least once, which
  proves the peer runs this protocol. When a peer has been silent for
  ``stale_hours`` and this cycle's mailbox read succeeded, its employers are
  taken over, still excluding everything in its last list.

Peer messages are trusted only with Gmail's SENT label and the applicant as
both sender and recipient. Their content can only suppress applications; it
never supplies facts, answers, URLs to open or any other action.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import uuid
import zlib
from datetime import datetime, timezone
from email.utils import getaddresses
from functools import lru_cache
from urllib.parse import urlsplit

from .util import (Blocked, application_history_keys, application_identity,
                   ashby_tenant_name, canonical_url, digest, now, role_key)

SUBJECT = 'HireMeMaybe worker sync from '
BEGIN = '-----BEGIN HIREME SYNC-----'
END = '-----END HIREME SYNC-----'
VERSION = 1
HEARTBEAT_SECONDS = 6 * 3600
CLAIM_STATES = ('submitting', 'unknown', 'awaiting_verification', 'confirmed')
SKIP_REASONS = ('peer_applied', 'peer_owned', 'peer_unverified')
NODE = re.compile(r'[a-z0-9][a-z0-9-]{0,31}')
MAX_ENCODED = 4_000_000
MAX_JSON = 32_000_000
MAX_CLAIMS = 50_000

SCHEMA = '''CREATE TABLE IF NOT EXISTS peer_snapshots (node TEXT PRIMARY KEY, message_id TEXT NOT NULL,
 received TEXT NOT NULL, generated TEXT NOT NULL, claims TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS peer_outbox (id INTEGER PRIMARY KEY CHECK(id=1), digest TEXT NOT NULL, sent TEXT NOT NULL,
 message_id TEXT NOT NULL);'''


def validate(value):
    if not isinstance(value, dict) or set(value) != {'enabled', 'node', 'nodes', 'stale_hours'}:
        raise ValueError('Invalid peer_coordination')
    if type(value['enabled']) is not bool:
        raise ValueError('Invalid peer_coordination')
    stale = value['stale_hours']
    if type(stale) is not int or not 2 <= stale <= 168:
        raise ValueError('Peer stale_hours must be a whole number from 2 to 168')
    nodes = value['nodes']
    if not isinstance(nodes, list) or any(not isinstance(n, str) or not NODE.fullmatch(n) for n in nodes):
        raise ValueError('Name peer nodes with lowercase letters, digits and hyphens')
    if len(set(nodes)) != len(nodes):
        raise ValueError('Name each peer node once')
    if value['enabled']:
        if not 2 <= len(nodes) <= 4 or value['node'] not in nodes:
            raise ValueError('Peer coordination needs 2–4 nodes including this one')
    elif value['node'] and not (isinstance(value['node'], str) and NODE.fullmatch(value['node'])):
        raise ValueError('Invalid peer node name')


def ensure_schema(db):
    db.executescript(SCHEMA)


def owner(config, company):
    """The node that applies to this normalized company; stable across nodes."""
    nodes = sorted(config['nodes'])
    return nodes[int(hashlib.sha256(company.encode()).hexdigest()[:12], 16) % len(nodes)]


def _identity(key):
    return json.dumps(list(key), separators=(',', ':'))


@lru_cache(maxsize=8192)
def board_name(url):
    """Stable routing only. Never substitute a board slug for an employer disclosure."""
    identity = application_identity(url)
    if identity[0] == 'ashby':
        return ashby_tenant_name(identity[1])
    if identity[0] in {'job-boards.greenhouse.io', 'job-boards.eu.greenhouse.io',
                       'jobs.lever.co', 'jobs.eu.lever.co'}:
        return identity[1]
    if identity[0] in {'workday', 'workday-posting'}:
        return identity[1].split('.')[0]
    if identity[0] == 'url':
        try:
            parsed = urlsplit(canonical_url(url))
        except ValueError:
            return ''
        if parsed.hostname == 'apply.workable.com':
            match = re.fullmatch(r'/([A-Za-z0-9_-]+)/j/[A-Z0-9]{6,20}(?:/apply)?', parsed.path)
            if match:
                return match[1]
    return ''


def _posting_keys(url, internal_id, role):
    keys = {_identity(k) for k in application_history_keys(url, internal_id)}
    board = board_name(url)
    if board:
        # One extra comparison key keeps the v1 claim and original company
        # label intact. Older readers still understand every posting key.
        keys.add(_identity(('board-role', digest([board.casefold(), role]))))
    return keys


def claims(store, settings=None):
    s = store.settings() if settings is None else settings
    marks = ','.join('?' for _ in CLAIM_STATES)
    rows = store.db.execute(f'''SELECT j.url,j.company,j.title,json_extract(j.payload,'$.location') AS location,
        CASE WHEN json_type(j.payload,'$._greenhouse_internal_job_id')='integer'
            THEN json_extract(j.payload,'$._greenhouse_internal_job_id') END AS internal_id,a.state
        FROM application_records a JOIN jobs j ON j.id=a.job_id WHERE a.state IN ({marks})
        UNION ALL SELECT j.url,j.company,j.title,json_extract(j.payload,'$.location'),
            CASE WHEN json_type(j.payload,'$._greenhouse_internal_job_id')='integer'
                THEN json_extract(j.payload,'$._greenhouse_internal_job_id') END,'manually_applied'
        FROM job_decisions d JOIN jobs j ON j.id=d.job_id WHERE d.decision='manually_applied' ''', CLAIM_STATES)
    found = {}
    for row in rows:
        role = role_key(row['title'] or '', row['location'] or '')
        try:
            keys = sorted(_posting_keys(row['url'], row['internal_id'], role))
        except ValueError:
            continue
        company = store.company(row['company'] or '', s)
        entry = {'k': keys, 'c': company, 'r': role, 's': row['state']}
        found[digest(entry)] = entry
    return sorted(found.values(), key=lambda entry: (entry['c'], entry['r'], entry['k']))


def encode(node, entries):
    payload = json.dumps({'v': VERSION, 'node': node, 'generated': now(), 'claims': entries},
                         separators=(',', ':'), sort_keys=True).encode()
    text = base64.b64encode(zlib.compress(payload, 9)).decode('ascii')
    return '\n'.join(text[i:i + 76] for i in range(0, len(text), 76))


def decode(text, node):
    """Parse one peer list, or None. Every malformed message is ignored."""
    start = text.find(BEGIN)
    end = text.find(END, start + 1)
    if start < 0 or end < 0:
        return None
    encoded = re.sub(r'\s+', '', text[start + len(BEGIN):end])
    if not encoded or len(encoded) > MAX_ENCODED or not re.fullmatch(r'[A-Za-z0-9+/]+={0,2}', encoded):
        return None
    try:
        inflater = zlib.decompressobj()
        raw = inflater.decompress(base64.b64decode(encoded, validate=True), MAX_JSON)
        if inflater.unconsumed_tail or not inflater.eof:
            return None
        data = json.loads(raw)
    except (ValueError, zlib.error):
        return None
    if (not isinstance(data, dict) or data.get('v') != VERSION or data.get('node') != node
            or not isinstance(data.get('generated'), str) or not isinstance(data.get('claims'), list)
            or len(data['claims']) > MAX_CLAIMS):
        return None
    entries = []
    for entry in data['claims']:
        if (not isinstance(entry, dict) or set(entry) != {'k', 'c', 'r', 's'}
                or not isinstance(entry['k'], list) or not 1 <= len(entry['k']) <= 4
                or any(not isinstance(k, str) or len(k) > 600 for k in entry['k'])
                or not isinstance(entry['c'], str) or len(entry['c']) > 200
                or not isinstance(entry['r'], str) or len(entry['r']) > 600
                or entry['s'] not in CLAIM_STATES + ('manually_applied',)):
            return None
        entries.append(entry)
    return {'generated': data['generated'], 'claims': entries}


def _text_part(part, depth=0):
    """The first text/plain body, decoded without the report reader's size cap."""
    if depth > 12:
        return ''
    if part.get('mimeType') == 'text/plain':
        data = part.get('body', {}).get('data', '')
        if data and len(data) <= MAX_ENCODED * 2:
            try:
                return base64.urlsafe_b64decode(data + '=' * (-len(data) % 4)).decode('utf-8', errors='replace')
            except (ValueError, TypeError):
                return ''
    for child in part.get('parts', [])[:20]:
        text = _text_part(child, depth + 1)
        if text:
            return text
    return ''


def _combined(first, second):
    # An ambiguous order may suppress a posting, never release an earlier
    # claim. Ties arise both from Gmail and from legacy second-only stamps.
    combined = {digest(claim):claim for claim in (*first, *second)}
    if len(combined) > MAX_CLAIMS:
        raise Blocked('peer_unverified','Peer lists exceed the claim limit')
    return list(combined.values())


def receive(store, client, settings=None):
    """Store the newest list from each peer. Returns the nodes updated."""
    s = store.settings() if settings is None else settings
    config = s['peer_coordination']
    peers = set(config['nodes']) - {config['node']}
    messages = client.service.users().messages()
    # A busy worker's own updates must not push its quieter peers off the
    # first page. Search each configured node and still verify every header.
    listed = []
    received_at = dict(store.db.execute('SELECT node,received FROM peer_snapshots'))
    for node in sorted(peers):
        store.checkpoint()
        query = 'subject:"' + SUBJECT + node + '" newer_than:30d'
        if node in received_at:
            # Keep an overlap at the Gmail server timestamp. A cached message
            # id is skipped below without fetching its body a second time.
            query += ' after:' + str(int(datetime.fromisoformat(received_at[node]).timestamp()) - 1)
        listed.extend(messages.list(userId='me', q=query,
                                    labelIds=['SENT'], maxResults=30).execute().get('messages', []))
    known = {row['message_id'] for row in store.db.execute('SELECT message_id FROM peer_snapshots')}
    newest = {}
    for item in listed:
        store.checkpoint()
        identity = item.get('id')
        if not isinstance(identity, str) or identity in known:
            continue
        known.add(identity)
        message = messages.get(userId='me', id=identity, format='full').execute()
        labels = message.get('labelIds', [])
        if 'SENT' not in labels or 'DRAFT' in labels:
            continue
        headers = {}
        for header in message.get('payload', {}).get('headers', []):
            headers.setdefault(header.get('name', '').casefold(), []).append(header.get('value', ''))
        if any(len(headers.get(name, [])) != 1 for name in ('from', 'to', 'subject')):
            continue
        if any([address.casefold() for _, address in getaddresses(headers[name])] != [client.email]
               for name in ('from', 'to')):
            continue
        subject = re.fullmatch(re.escape(SUBJECT) + r'([a-z0-9][a-z0-9-]{0,31})', headers['subject'][0].strip())
        if not subject or subject[1] not in peers:
            continue
        try:
            received = int(message['internalDate']) / 1000
        except (KeyError, TypeError, ValueError):
            continue
        if received > time.time() + 300:
            continue
        node = subject[1]
        if node in newest and newest[node][0] > received:
            continue
        parsed = decode(_text_part(message.get('payload', {})), node)
        if parsed is not None:
            if node in newest and newest[node][0] == received:
                parsed['claims'] = _combined(newest[node][2]['claims'], parsed['claims'])
            newest[node] = (received, identity, parsed)
    updated = []
    with store.transaction():
        for node, (received, identity, parsed) in newest.items():
            stamp = datetime.fromtimestamp(received, timezone.utc).isoformat(timespec='milliseconds')
            row = store.db.execute('SELECT received,claims FROM peer_snapshots WHERE node=?', (node,)).fetchone()
            if row:
                prior = datetime.fromisoformat(row['received']).timestamp()
                if prior > received:
                    continue
                if prior == received or ('.' not in row['received'] and int(prior) == int(received)):
                    previous = json.loads(row['claims'])
                    parsed['claims'] = _combined(previous, parsed['claims'])
                    if parsed['claims'] == previous:
                        continue
            store.db.execute('''INSERT INTO peer_snapshots VALUES(?,?,?,?,?,?) ON CONFLICT(node) DO UPDATE SET
                message_id=excluded.message_id,received=excluded.received,generated=excluded.generated,
                claims=excluded.claims,updated=excluded.updated''',
                (node, identity, stamp, parsed['generated'], json.dumps(parsed['claims'], separators=(',', ':')), now()))
            updated.append(node)
    if updated:
        store.event('peer_sync_received', 'peer', {'nodes': sorted(updated)})
    store.peer_cache = None
    return updated


def publish(store, client, settings=None, *, force=False):
    """Mail this node's list when it changed, or as a heartbeat."""
    s = store.settings() if settings is None else settings
    config = s['peer_coordination']
    entries = claims(store, s)
    fingerprint = digest(entries)
    row = store.db.execute('SELECT digest,sent FROM peer_outbox WHERE id=1').fetchone()
    if (not force and row and row['digest'] == fingerprint
            and time.time() - datetime.fromisoformat(row['sent']).timestamp() < HEARTBEAT_SECONDS):
        return None
    message_id = '<' + uuid.uuid4().hex + '@please-hire-me.local>'
    body = ('Coordination list between your HireMeMaybe workers. No action is needed; '
            'a Gmail filter on this subject can skip the inbox.\n\n'
            f'Postings this worker has applied to or may have applied to: {len(entries)}.\n\n'
            f'{BEGIN}\n{encode(config["node"], entries)}\n{END}\n')
    sent = client.send_report(SUBJECT + config['node'], body, message_id)
    store.db.execute('''INSERT INTO peer_outbox VALUES(1,?,?,?) ON CONFLICT(id) DO UPDATE SET
        digest=excluded.digest,sent=excluded.sent,message_id=excluded.message_id''', (fingerprint, now(), message_id))
    store.event('peer_sync_sent', 'peer', {'claims': len(entries), 'gmail_id': sent})
    return sent


def sync(store, settings=None, client_factory=None, *, receive_first=True):
    """Exchange lists with peers; a failure leaves every peer-owned employer skipped."""
    s = store.settings() if settings is None else settings
    if not s['peer_coordination']['enabled']:
        return None
    if receive_first:
        store.peer_receive_ok = False
    try:
        if client_factory is None:
            from .gmail import GmailClient as client_factory
        client = client_factory(store)
        if receive_first:
            receive(store, client, s)
            store.peer_receive_ok = True
        publish(store, client, s)
    except Blocked as error:
        store.event('peer_sync_failed', 'peer', {'reason': error.reason})
    except Exception as error:
        # Gmail API errors can carry request details; record only the type.
        store.event('peer_sync_failed', 'peer', {'reason': type(error).__name__})
    return getattr(store, 'peer_receive_ok', False)


def _snapshots(store):
    rows = store.db.execute('SELECT node,message_id,received,claims FROM peer_snapshots').fetchall()
    key = tuple((row['node'], row['message_id']) for row in rows)
    cache = getattr(store, 'peer_cache', None)
    if cache and cache[0] == key:
        return cache[1]
    snapshots = {}
    for row in rows:
        try:
            entries = json.loads(row['claims'])
        except ValueError:
            continue
        snapshots[row['node']] = {
            'received': datetime.fromisoformat(row['received']).timestamp(),
            'keys': {k for entry in entries for k in entry['k']},
            'roles': {(entry['c'], entry['r']) for entry in entries},
        }
    store.peer_cache = (key, snapshots)
    return snapshots


def left_to_peer(store, company, settings=None):
    """True when another live node owns this company, so its boards need not be read here.

    Unverified or silent peers return False: this node keeps reading so that a
    stale peer's employers are taken over with fresh postings.
    """
    s = store.settings() if settings is None else settings
    config = s['peer_coordination']
    if not config['enabled'] or not company:
        return False
    snapshots = _snapshots(store)
    peers = set(config['nodes']) - {config['node']}
    if any(node not in snapshots for node in peers):
        return False
    responsible = owner(config, store.company(company, s))
    if responsible == config['node']:
        return False
    return time.time() - snapshots[responsible]['received'] <= config['stale_hours'] * 3600


def skip_reason(store, job, settings=None):
    """Why this worker must leave the posting to a peer, or None."""
    s = store.settings() if settings is None else settings
    config = s['peer_coordination']
    if not config['enabled']:
        return None
    return _posting_skip(store, job, s, _snapshots(store))


def screening_filter(store, settings):
    """Evaluate a bounded screening window against one view of the peer lists."""
    if not settings['peer_coordination']['enabled']:
        return None
    snapshots = _snapshots(store)
    return lambda job: _posting_skip(store, job, settings, snapshots)


def _posting_skip(store, job, settings, snapshots):
    config = settings['peer_coordination']
    peers = set(config['nodes']) - {config['node']}
    if any(node not in snapshots for node in peers):
        return 'peer_unverified'
    company = store.company(job.get('company') or '', settings)
    board = store.company(board_name(job['url']), settings)
    role = role_key(job.get('title') or '', job.get('location') or '')
    try:
        identities = _posting_keys(job['url'], job.get('_greenhouse_internal_job_id'), role)
    except ValueError:
        identities = set()
    for node in peers:
        snapshot = snapshots[node]
        if (identities & snapshot['keys'] or (company, role) in snapshot['roles']
                or board and (board, role) in snapshot['roles']):
            return 'peer_applied'
    responsible = owner(config, board or company)
    if responsible == config['node']:
        return None
    stale = time.time() - snapshots[responsible]['received'] > config['stale_hours'] * 3600
    if stale and getattr(store, 'peer_receive_ok', False):
        return None
    return 'peer_owned'
