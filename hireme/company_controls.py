"""Explicit company-boundary changes; attempted evidence is never rewritten."""
from __future__ import annotations


from .company_exclusions import exclusion_names
from .config import validate_settings
from .prior_applications import company_hold
from .store import write_settings
from .util import now, company_normalizer


def skip_company(store, job_id):
    if not isinstance(job_id, str) or not job_id or len(job_id) > 100:
        raise ValueError('Choose an existing opportunity')
    with store.transaction():
        job = store.db.execute('SELECT company,url FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not job: raise ValueError('Opportunity not found')
        settings = store.settings()
        normalize = company_normalizer(settings['company_aliases'])
        aliases = settings['company_aliases']
        company = exclusion_names(job['company'], job['url'], aliases)[0]
        key = normalize(company)
        existing = {normalize(name) for name in settings['skip_companies']}
        if key not in existing:
            settings = validate_settings({'skip_companies': [*settings['skip_companies'], company]}, settings)
            write_settings(store.db, settings)
        candidates = store.db.execute("""SELECT id,company,title,url FROM jobs WHERE status IN ('discovered','blocked','prepared')
            AND NOT EXISTS(SELECT 1 FROM application_records a WHERE a.job_id=jobs.id AND a.state!='prepared')""")
        matches = [dict(row) for row in candidates if any(normalize(name) == key
                   for name in exclusion_names(row['company'], row['url'], aliases))]
        stamp = now()
        for row in matches:
            jid = row['id']
            exclusion = company_hold(store, row)
            if exclusion.reason == 'prior_application_email':
                from .job_holds import hold
                store.block(jid, exclusion.reason, exclusion.detail)
                hold(store, row, exclusion.reason, exclusion.detail, 'company_control')
            else:
                store.db.execute("UPDATE jobs SET status='blocked',reason='company_blocked',updated=? WHERE id=?", (stamp, jid))
            store.db.execute("DELETE FROM applications WHERE job_id=? AND state='prepared'", (jid,))
            store.db.execute('UPDATE questions SET resolved=1 WHERE job_id=?', (jid,))
        store.event('company_skipped', key, {'company': company, 'opportunities_held': len(matches)})
    store.export_config()
    return {'company': company, 'message': f'Future applications at {company} are skipped. Use Include this company again in opportunity details to remove the exclusion. Past attempts stay recorded.'}


def annotate_companies(store, jobs):
    settings = store.settings()
    normalize = company_normalizer(settings['company_aliases'])
    skipped = {normalize(name) for name in settings['skip_companies']}
    return [{**job, 'company_skipped': any(normalize(name) in skipped for name in
             exclusion_names(job['company'], job.get('url'), settings['company_aliases']))} for job in jobs]


def allow_company(store, job_id):
    if not isinstance(job_id, str) or not job_id or len(job_id) > 100:
        raise ValueError('Choose an existing opportunity')
    with store.transaction():
        job = store.db.execute('SELECT company,url FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not job: raise ValueError('Opportunity not found')
        settings = store.settings()
        normalize = company_normalizer(settings['company_aliases'])
        names = exclusion_names(job['company'], job['url'], settings['company_aliases'])
        skipped = {normalize(name) for name in settings['skip_companies']}
        company = next((name for name in names if normalize(name) in skipped), names[0])
        key = normalize(company)
        remaining = [name for name in settings['skip_companies'] if normalize(name) != key]
        removed = len(settings['skip_companies']) - len(remaining)
        if removed:
            settings = validate_settings({'skip_companies': remaining}, settings)
            write_settings(store.db, settings)
        store.event('company_allowed', key, {'company': company, 'exclusions_removed': removed})
    store.export_config()
    return {'company': company, 'removed': removed,
            'message': f"{company} is no longer excluded. The next batch will reevaluate unattempted opportunities. Past attempts, company limits and uncertain outcomes stay recorded."}
