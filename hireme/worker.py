from __future__ import annotations

import json
from bisect import bisect_right
from contextlib import ExitStack
from itertools import islice, repeat
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from .browser import Browser
from .discovery import sweep_boards,sweep_lists,sweep_portals,sweep_simplify,sweep_tech_internships

DISCOVERY_SECONDS=480  # shared by every source in one cycle
BOARD_SECONDS=300      # owned company boards first, before broad lists
from .policy import eligible
from .util import Blocked,now
from .store import worker_lock
from .job_holds import ready, hold, clear, safe_state as safe_job_state, mail_check_failed, LEGACY_MAIL_FAILURES

# Consecutive uncertain outcomes on one ATS before that ATS sits out the
# remainder of a cycle under the posting-only uncertainty scope.
UNCERTAIN_STREAK_LIMIT=3


def _recorded_outcome(store, job_id, fallback):
    # An adapter can fail after persisting an employer response. Cleanup and
    # cancellation errors must not replace that response in counts or reports.
    row = store.db.execute('SELECT state FROM applications WHERE job_id=?', (job_id,)).fetchone()
    state = row[0] if row else None
    if state == 'submitting': return 'unknown'
    return state if state in {'confirmed', 'not_submitted', 'unknown', 'awaiting_verification'} else fallback


# Holds that almost never change: a senior or full-time posting stays out of
# scope. They rotate through their own smaller share of the backlog window so
# that holds a settings, facts or policy change can release are seen sooner.
STABLE_HOLDS=frozenset({'seniority_mismatch','fulltime_out_of_scope'})
# Everything that is not a policy exclusion: transient failures, company and
# mail limits, missing answers, accounts and reviews. Few, and the likeliest
# to become applications, so they rotate on their own cursor.
NEAR_CATEGORIES=frozenset({'transient','limits','mail','information','account','mapping','documents','review'})
# Served from the jobs_screening covering index; keep its columns in step.
SCREENING_QUERY=("SELECT jobs.id,jobs.url,jobs.status,h.reason AS hold_reason,h.category AS hold_category FROM jobs "
                 "LEFT JOIN job_holds h ON h.job_id=jobs.id "
                 "WHERE jobs.status IN ('discovered','blocked','prepared') AND jobs.id NOT IN (SELECT job_id FROM job_decisions)")


def _rotation(ids,cursor,count):
    ids.sort();count=min(count,len(ids))
    position=bisect_right(ids,cursor or '')
    return (ids[position:position+count]+ids[:max(0,count-len(ids)+position)])[:count]


def _application_ids(store,query,selected,scope,prefer_internships=False,*,budget=None,paused_ats=(),peer_filter=None,peer_skips=None):
    """Choose this run's screening window: new postings first, then rotating holds.

    Returns (ids, excluded, deferred, cursor). ``paused_ats`` postings cannot be
    read or applied to in this run, so they are deferred instead of filling the
    window. ``cursor`` is the backlog position to record, or None.
    """
    from .application_evidence import ats_for
    priority="CASE WHEN source IN ('tech-internships:summer','simplify:internships') THEN 0 ELSE 1 END," if prefer_internships else ''
    rows=store.db.execute(query+' ORDER BY '+priority+'score DESC,first_seen DESC',selected)
    enabled=set(scope);paused=set(paused_ats)
    candidates=[];near=[];held=[];stable=[];excluded=0;waiting=0
    for row in rows:
        platform=ats_for(row['url'])
        if enabled and platform not in enabled:
            excluded+=1
        elif platform in paused:
            waiting+=1
        elif budget is not None and row['status']=='blocked':
            keys=row.keys()
            reason=row['hold_reason'] if 'hold_reason' in keys else None
            category=row['hold_category'] if 'hold_category' in keys else None
            (stable if reason in STABLE_HOLDS else near if category in NEAR_CATEGORIES else held).append(row['id'])
        else:
            candidates.append(row['id'])
    examined=0
    cursor={}
    def pool(ids,key=None):
        nonlocal examined
        rows=(_peer_rows(store,ids,peer_filter) if peer_filter else zip(ids,repeat(None)))
        for job_id,reason in rows:
            examined+=1
            if key:cursor[key]=job_id
            if reason:peer_skips[reason]+=1
            else:yield job_id

    backlog=len(near)+len(held)+len(stable)
    if budget is None or len(candidates)+backlog<=budget:
        window=list(pool(candidates+near+held+stable))
        return window,excluded,waiting,None

    # Preserve the new/held allocation and each independent backlog cursor.
    # Filter in priority order, before an ID spends one of these slots. Only
    # the IDs actually inspected advance a cursor, including fenced postings.
    latest=store.db.execute("SELECT detail FROM events WHERE kind='screening_backlog_cursor' AND subject='worker' ORDER BY seq DESC LIMIT 1").fetchone()
    saved=json.loads(latest[0]) if latest else {}
    cursor.update({key:saved.get(key,'') for key in ('job_id','near_job_id','stable_job_id')})
    # Limit local identity reads separately from employer reads and attempts.
    lookahead=4*budget if peer_filter else budget
    def new_candidates():
        # Resume only after a peer-crowded prefix exhausted its lookahead.
        # Ordinary runs still start with the newest, highest-ranked postings.
        offset=0
        previous=saved.get('new_job_id')
        if peer_filter and previous:
            try:offset=candidates.index(previous)+1
            except ValueError:pass
        ordered=candidates[offset:offset+lookahead]
        if offset and len(ordered)<lookahead:
            ordered+=candidates[:min(offset,lookahead-len(ordered))]
        yield from pool(ordered)
        if peer_filter and len(ordered)<len(candidates):
            cursor['new_job_id']=ordered[-1]

    new_pool=new_candidates()
    near_pool=pool(_rotation(near,cursor['near_job_id'],lookahead),'near_job_id')
    held_pool=pool(_rotation(held,cursor['job_id'],lookahead),'job_id')
    stable_pool=pool(_rotation(stable,cursor['stable_job_id'],lookahead),'stable_job_id')
    current=list(islice(new_pool,budget-min(backlog,budget//4)))
    remaining=budget-len(current)
    stable_slots=min(len(stable),remaining//4)
    near_slots=min(len(near),(remaining-stable_slots)//2)
    volatile=list(islice(held_pool,remaining-stable_slots-near_slots))
    nearby=list(islice(near_pool,remaining-stable_slots-len(volatile)))
    settled=list(islice(stable_pool,remaining-len(volatile)-len(nearby)))
    window=current+nearby+volatile+settled
    if peer_filter:
        for available in (new_pool,near_pool,held_pool,stable_pool):
            window.extend(islice(available,budget-len(window)))
    deferred=len(candidates)+backlog-examined+waiting
    return window,excluded,deferred,cursor if cursor!=saved and (any(cursor.values()) or saved.get('new_job_id')) else None


def _peer_rows(store,ids,peer_filter):
    for index,row in enumerate(_candidate_rows(store,ids)):
        if index%100==0:store.checkpoint()
        reason=peer_filter(json.loads(row['payload']))
        if reason=='peer_unverified':
            # Missing peer lists fence every ID in this snapshot equally.
            yield from zip(ids[ids.index(row['id']):],repeat(reason))
            return
        yield row['id'],reason


def _candidate_rows(store,ids):
    # Freeze the ranking via IDs. Keep only one batch of possibly large
    # posting bodies in memory and finish each SELECT before updating jobs.
    for offset in range(0,len(ids),100):
        batch=ids[offset:offset+100]
        placeholders=','.join('?' for _ in batch)
        rows={row['id']:row for row in store.db.execute(
            f'SELECT id,payload FROM jobs WHERE id IN ({placeholders})',batch)}
        for job_id in batch:
            if job_id in rows:yield rows[job_id]


def _browser_timeout(error):
    """Only the automation library's own timeout, never an arbitrary error named TimeoutError."""
    return type(error).__name__=='TimeoutError' and type(error).__module__.split('.')[0] in {'patchright','playwright'}


def _record_preflight_stop(store, started, reason):
    """Surface restricted scheduler failures even when no batch could start."""
    rid=uuid.uuid4().hex
    detail={'mode':'live','phase':'preflight','attempts':0,'confirmed':0,'reason':reason}
    store.db.execute("INSERT INTO runs(id,started,finished,status,detail) VALUES(?,?,?,'blocked',?)",
                     (rid,started,now(),json.dumps(detail)))
    # If the model login has lapsed the existing owner report channel can
    # still work. Never exercise mail on an invalid rollout or mail check.
    if reason=='provider_unavailable' and store.settings()['gmail_reports']:
        try:
            from .reports import queue_report,flush_reports
            queue_report(store,rid)
            flush_reports(store)
        except Exception as error:
            store.event('batch_report_failed',rid,{'reason':getattr(error,'reason',type(error).__name__)})


def cycle(store,repo,discover=True,live=True,limit=None,browser_factory=Browser,max_attempts=None,job_ids=None,requested_generation=None):
    with worker_lock(store.root):
        from .rollout import check as check_rollout
        requested_live=live
        paused_at_start=live and not store.settings()['live_enabled']
        # A normal paused schedule is a successful no-op, including after an
        # update invalidates its rollout pin. Explicit preparation and every
        # enabled run still need the current rollout checks.
        if not paused_at_start:
            started=now()
            try:
                live=check_rollout(store,live=live,job_ids=job_ids)
            except Blocked as error:
                if live and store.settings()['rollout_stage']=='restricted':
                    _record_preflight_stop(store,started,error.reason)
                raise
        store.recover()
        from .reports import recover_reports
        recover_reports(store)
        store.peer_receive_ok=False
        if live and not paused_at_start:
            retried=store.retry_undispatched_ashby()
            if retried:store.event('undispatched_ashby_retried',None,{'jobs':retried})
            # Read peer lists before screening; a failed read never takes over a peer's employers.
            from .peer import sync as peer_sync
            peer_sync(store)
        store.run_generation=store.control_generation() if live else None
        store.preparation_generation=(store.control_generation() if requested_generation is None else requested_generation) if not live else None
        rid=uuid.uuid4().hex; s=store.settings(); count=0; attempts=0; reasons={}; outcomes={}; start=time.monotonic();discovered_count=None;eligible_count=None
        from collections import Counter
        from .application_evidence import ats_for
        by_ats={'discovered':None,'eligible':None,'attempted':Counter(),'confirmed':Counter()}
        screening_skips=Counter();detail_reads=None;screening_deferred=0;phase_seconds={}
        focused=s['rollout_stage']=='restricted' and 'summer-internship' in s['seniority']
        store.run_deadline=start+s['cycle_timeout_seconds']
        store.active_run_id=rid
        store.prior_mail_checked=set()
        store.prior_mail_failures={}
        store.prior_mail_service_failure=None
        store.prior_mail_maintenance_scope=None
        max_attempts=min(max_attempts or s['max_attempts_per_cycle'],s['max_attempts_per_cycle'])
        store.prior_mail_check_limit=max_attempts
        store.db.execute("INSERT INTO runs(id,started,status,detail) VALUES(?,?,'running',?)",(rid,now(),json.dumps({'mode':'live' if live else 'prepare'})))
        phase_started=start

        def enter_phase(phase):
            nonlocal phase_started
            moment=time.monotonic()
            phase_started=moment
            store.db.execute("UPDATE runs SET detail=? WHERE id=?",(json.dumps({
                'mode':'live' if live else 'prepare','phase':phase,'phase_started':now(),
                'discovered':discovered_count,'eligible':eligible_count,'screening_deferred':screening_deferred,
                'phase_seconds':phase_seconds,'by_ats':by_ats}),rid))

        def record_confirmation(platform):
            nonlocal count
            by_ats['confirmed'][platform]+=1
            count+=1

        def finish_phase(phase):
            phase_seconds[phase]=round(time.monotonic()-phase_started,3)

        try:
            if paused_at_start or requested_live and not s['live_enabled']:
                missing=store.missing_setup()
                if missing or not s['onboarding_complete']:
                    raise Blocked('setup_incomplete',', '.join(missing))
                raise Blocked('paused')
            from .workday_commission_state import bind_run
            bind_run(store,rid,job_ids=job_ids,live=live,discover=discover,limit=limit,
                     max_attempts=max_attempts,browser_factory=browser_factory)
            if store.missing_setup() or not s['onboarding_complete']:
                raise Blocked('setup_incomplete',', '.join(store.missing_setup()))
            store.checkpoint()
            from .storage import require_space
            try:require_space(store.root)
            except ValueError:raise Blocked('storage_low','Free disk space before starting another application batch') from None
            if discover:
                last_job=store.db.execute('SELECT COALESCE(MAX(rowid),0) FROM jobs').fetchone()[0]
                enter_phase('discovery')
                # Leave time to process saved candidates. Discovery has its own
                # shared budget instead of three independent long sweeps. Runs
                # take ~15 minutes of a 2-hour interval, so discovery can use 8.
                from .net import Network
                discovery_deadline=min(store.run_deadline,time.monotonic()+DISCOVERY_SECONDS)
                net=Network(discovery_deadline,checkpoint=store.checkpoint)
                restricted=s['rollout_stage']=='restricted'
                if focused:
                    priority=Network(min(discovery_deadline,time.monotonic()+40),checkpoint=store.checkpoint)
                    sweep_simplify(store,priority,'internships',focused=True)
                    if time.monotonic()<discovery_deadline:
                        priority=Network(min(discovery_deadline,time.monotonic()+20),checkpoint=store.checkpoint)
                        sweep_tech_internships(store,priority)
                if restricted:
                    # Check boards that can feed this worker before broader sources
                    # consume the shared discovery budget. Leave time for lists.
                    ats=[key for name,key in (('ashby','ash'),('greenhouse','gh'),('lever','lv'))
                         if name in s['allowed_application_ats']]
                    remaining=discovery_deadline-time.monotonic()
                    if ats and remaining>0:
                        options={'prioritize_fit':True} if focused else {}
                        sweep_boards(store,repo,ats=ats,deadline_seconds=min(BOARD_SECONDS,remaining),**options)
                store.checkpoint()
                if time.monotonic()<discovery_deadline:
                    if focused:sweep_lists(store,net,include_internships=False)
                    else:sweep_lists(store,net)
                store.checkpoint()
                if time.monotonic()<discovery_deadline:sweep_portals(store,net)
                store.checkpoint()
                remaining=discovery_deadline-time.monotonic()
                if not restricted and remaining>0:sweep_boards(store,repo,ats=None,deadline_seconds=remaining)
                store.checkpoint()
                if time.monotonic()<discovery_deadline:
                    from .platform_connections import sweep_connections
                    cycle_deadline=store.run_deadline
                    store.run_deadline=discovery_deadline
                    try:sweep_connections(store)
                    except Blocked as error:
                        if error.reason!='cycle_timeout' or time.monotonic()>=cycle_deadline:raise
                    finally:store.run_deadline=cycle_deadline
                finish_phase('discovery')
            # Existing URLs are updated in place by upsert_job. Only new rows
            # belong to the discovery denominator, including out-of-scope ATSes.
            new_urls=store.db.execute('SELECT url FROM jobs WHERE rowid>?',(last_job,)) if discover else ()
            by_ats['discovered']=Counter(ats_for(row[0]) for row in new_urls)
            discovered_count=sum(by_ats['discovered'].values())
            query=SCREENING_QUERY
            selected=tuple(job_ids or ())
            if selected:query+=' AND jobs.id IN ('+','.join('?' for _ in selected)+')'
            enter_phase('screening')
            budget=None if selected else max(192,min(640,24*max_attempts))
            from .discovery import workday_quiet_until
            paused_ats=('workday',) if not selected and workday_quiet_until(store) is not None else ()
            from .peer import screening_filter
            ids,excluded,screening_deferred,backlog_cursor=_application_ids(store,query,selected,s['allowed_application_ats'],focused,
                                                                            budget=budget,paused_ats=paused_ats,
                                                                            peer_filter=screening_filter(store,s),peer_skips=screening_skips)
            from .job_holds import upgrade_information_holds,upgrade_scope_holds
            upgrade_scope_holds(store,ids)
            upgrade_information_holds(store,ids)
            if excluded:reasons['ats_out_of_scope']=excluded
            from .application_quality import rescreen_scope
            for reason,excluded in rescreen_scope(store,_candidate_rows(store,ids),s).items():reasons[reason]=reasons.get(reason,0)+excluded
            from .posting_inspection import refresh_candidates,needs_details
            # No browser/model work occurs inside the screening transactions.
            detail_budget=2*max_attempts if focused and discover else max_attempts
            finish_phase('screening')
            enter_phase('posting_details')
            detail_reads=refresh_candidates(store,_candidate_rows(store,ids),s,0 if limit==0 else detail_budget)
            finish_phase('posting_details')
            enter_phase('ranking')
            ranked=[]
            from .application_quality import relevance
            confirmed_history=store.history_entries()
            # Screening only makes local decisions. Small bounded transactions
            # group their related writes, avoiding several SD-card fsyncs per
            # excluded job. Browser/model work remains outside transactions.
            pending=_candidate_rows(store,ids);screening_done=False
            from .peer import skip_reason as peer_skip
            while not screening_done:
                batch_started=time.monotonic()
                with store.transaction():
                    from .ashby_guard import screening_snapshot
                    ashby_snapshot=screening_snapshot(store)
                    for _ in range(100):
                        store.checkpoint()
                        try:row=next(pending)
                        except StopIteration:
                            screening_done=True;break
                        job=json.loads(row['payload'])
                        alias_reason=ashby_snapshot.reason(job)
                        peer_reason=peer_skip(store,job,s)
                        if peer_reason:
                            screening_skips[peer_reason]+=1
                        elif alias_reason:
                            screening_skips[alias_reason]+=1
                        elif needs_details(job):
                            existing=store.db.execute('SELECT reason FROM job_holds WHERE job_id=?',(job['id'],)).fetchone()
                            screening_skips[existing['reason'] if existing else 'posting_details_required']+=1
                        elif ready(store,job,ashby_snapshot=ashby_snapshot,selected_live=live and bool(selected)):
                            try:
                                store._check_budget(job,s)
                                score,evidence=eligible(job,s,store.facts())
                                score,quality=relevance(job,score,evidence,confirmed_history)
                                store.db.execute("UPDATE jobs SET score=?,reason='',status=CASE WHEN status='blocked' THEN 'discovered' ELSE status END WHERE id=? AND (score IS NOT ? OR reason!='' OR status='blocked')",(score,job['id'],score))
                                ranked.append((score,job))
                                job['_quality']=quality
                            except Blocked as e:
                                store.block(job['id'],e.reason,e.detail);hold(store,job,e.reason,e.detail,'screening');reasons[e.reason]=reasons.get(e.reason,0)+1
                                store.event('job_screening_blocked',job['id'],{'run_id':rid,'outcome':'blocked','reason':e.reason,'detail':e.detail})
                        else:
                            existing=store.db.execute('SELECT reason FROM job_holds WHERE job_id=?',(job['id'],)).fetchone()
                            screening_skips[existing['reason'] if existing else 'retained_application_or_draft']+=1
                        if time.monotonic()-batch_started>=.25:break
            from .util import application_history_keys
            unique=[];seen=set()
            for score,job in sorted(ranked,key=lambda entry:-entry[0]):
                identities=application_history_keys(job['url'],job.get('_greenhouse_internal_job_id'))
                if seen.intersection(identities):screening_skips['duplicate_listing']+=1
                else:unique.append((score,job))
                seen.update(identities)
            ranked=unique
            ats_holds=set()
            uncertain_streak={}
            from .rollout import PROBATION_ATTEMPTS,probation
            on_probation=probation(store) if live else set()
            probation_attempts={}
            if live and s['stop_on_uncertain_outcome'] and s['uncertain_stop_scope']=='ats':
                from .application_evidence import ats_for,quarantined_ats
                ats_holds=quarantined_ats(store)
                ready_ranked=[(score,job) for score,job in ranked if ats_for(job['url']) not in ats_holds]
                if len(ranked)!=len(ready_ranked):screening_skips['ats_verification_pending']+=len(ranked)-len(ready_ranked)
                ranked=ready_ranked
            eligible_count=len(ranked)
            by_ats['eligible']=Counter(ats_for(job['url']) for _,job in ranked)
            if backlog_cursor:
                store.event('screening_backlog_cursor','worker',backlog_cursor)
            finish_phase('ranking')
            today=datetime.now(ZoneInfo(s['timezone'])).date()
            sent_today=sum(1 for r in store.db.execute("SELECT attempted FROM application_records WHERE state='confirmed'")
                          if r[0] and datetime.fromisoformat(r[0]).astimezone(ZoneInfo(s['timezone'])).date()==today)
            # A target is a ceiling on verified completions, not a quota to
            # catch up by consuming more marginal or blocked opportunities.
            target=min(s['max_per_cycle'],s['target_per_cycle'],s['max_per_day']-sent_today)
            if limit is not None:target=min(target,limit)
            if ranked and target>0:
                enter_phase('applications')
                if live:
                    from .prior_applications import advance_waiting_scan
                    advance_waiting_scan(store,(job for _,job in ranked))
                with ExitStack() as browser_lock_stack:
                    if browser_factory is Browser:
                        from .platform_browser import ConnectedBrowser
                        factory=ConnectedBrowser
                    else:factory=browser_factory
                    with ExitStack() as browser_stack:
                        browser=None
                        prepared_postings=set()
                        if not live and not selected:
                            # Reuse the requisition identity across feed aliases.
                            # Broad preparation spends its budget on new packets first.
                            prepared_postings={key for row in store.db.execute("""SELECT j.url,
                                CASE WHEN json_type(j.payload,'$._greenhouse_internal_job_id')='integer'
                                    THEN json_extract(j.payload,'$._greenhouse_internal_job_id') END AS internal_job_id
                                FROM applications a CROSS JOIN jobs j ON j.id=a.job_id WHERE a.state='prepared'""")
                                for key in application_history_keys(row['url'],row['internal_job_id'])}
                        # Failed checks rotate behind fresh candidates. Incomplete
                        # scans retain priority so they make progress next cycle.
                        failures=tuple(sorted(LEGACY_MAIL_FAILURES))
                        waiting={row['job_id']:row['updated'] for row in store.db.execute(
                            "SELECT job_id,reason,evidence,updated FROM job_holds WHERE reason LIKE 'prior_application_%' OR reason IN ("+','.join('?' for _ in failures)+')',failures)
                            if mail_check_failed(row)} if live else {}
                        if waiting:
                            from .prior_applications import require_recent_check
                            for _,job in ranked:
                                if job['id'] not in waiting:continue
                                try:require_recent_check(store,job)
                                except Exception:pass
                                else:waiting.pop(job['id'])
                        # Give untried forms the first chance, then revisit quota
                        # holds oldest first. A long outage must not monopolize
                        # every batch with the same high-ranked forms.
                        limited=dict(store.db.execute(
                            "SELECT job_id,updated FROM job_holds WHERE reason='provider_rate_limited'"))
                        for _,job in sorted(ranked,key=lambda x:(x[1]['id'] in waiting,waiting.get(x[1]['id'],''),
                                limited.get(x[1]['id'],''),
                                not prepared_postings.isdisjoint(application_history_keys(
                                    x[1]['url'],x[1].get('_greenhouse_internal_job_id'))),-x[0])):
                            if count>=target or (max_attempts is not None and attempts>=max_attempts):break
                            store.checkpoint()
                            if ats_holds:
                                from .application_evidence import ats_for
                                if ats_for(job['url']) in ats_holds:
                                    screening_skips['ats_verification_pending']+=1
                                    continue
                            if live and job['host'].endswith('.myworkdayjobs.com'):
                                from .discovery import workday_backoff_until,workday_quiet_until
                                if workday_quiet_until(store) is not None:
                                    screening_skips['workday_rate_limited' if workday_backoff_until(store) is not None else 'workday_quiet']+=1
                                    continue
                            if live and on_probation:
                                from .application_evidence import ats_for
                                platform=ats_for(job['url'])
                                if platform in on_probation and probation_attempts.get(platform,0)>=PROBATION_ATTEMPTS:
                                    screening_skips['ats_probation']+=1
                                    continue
                            attempt_started=False
                            stage='screening'
                            try:
                                store.check_job_decision(job['id'])
                                store._check_budget(job,store.settings())
                                if live:
                                    stage='mail'
                                    from .prior_applications import preflight
                                    preflight(store,job)
                                stage='browser_start'
                                if browser is None:
                                    browser_lock_stack.enter_context(worker_lock(store.root,'browser'))
                                    browser=browser_stack.enter_context(factory(store))
                                platform=ats_for(job['url'])
                                by_ats['attempted'][platform]+=1
                                attempts+=1
                                attempt_started=True
                                if live and on_probation:
                                    from .application_evidence import ats_for
                                    platform=ats_for(job['url'])
                                    if platform in on_probation:probation_attempts[platform]=probation_attempts.get(platform,0)+1
                                store.event('application_started',job['id'],{'run_id':rid,'attempt':attempts,'company':job['company'],'title':job['title'],'quality':job.pop('_quality',{})})
                                outcome=browser.apply(job,live=live)
                                if live and outcome=='confirmed' and _recorded_outcome(store,job['id'],None)!='confirmed':
                                    raise Blocked('confirmation_missing','The adapter returned success without a confirmed application record; review the employer result before retrying')
                                clear(store,job['id'])
                                outcomes[outcome]=outcomes.get(outcome,0)+1
                                store.event('application_finished',job['id'],{'run_id':rid,'outcome':outcome})
                                store.db.execute('UPDATE jobs SET status=? WHERE id=? AND id NOT IN (SELECT job_id FROM job_decisions)',(outcome,job['id']))
                                if live and outcome=='confirmed':record_confirmation(platform)
                                elif not live and outcome=='prepared':count+=1
                            except Blocked as e:
                                if not attempt_started:
                                    if stage=='browser_start':raise
                                    reasons[e.reason]=reasons.get(e.reason,0)+1
                                    if e.reason in ('paused','cycle_timeout'):raise
                                    # Only a new company is out of mail-check slots. Later
                                    # roles at a checked company still pass full preflight.
                                    if e.reason=='prior_application_check_budget':continue
                                    store.block(job['id'],e.reason,e.detail);hold(store,job,e.reason,e.detail,'screening')
                                    store.event('job_screening_blocked',job['id'],{'run_id':rid,'outcome':'blocked','reason':e.reason,'detail':e.detail})
                                    continue
                                outcome=_recorded_outcome(store,job['id'],'blocked')
                                if outcome!='blocked':outcomes[outcome]=outcomes.get(outcome,0)+1
                                if live and outcome=='confirmed':record_confirmation(platform)
                                store.event('application_finished',job['id'],{'run_id':rid,'outcome':outcome,'reason':e.reason,'detail':e.detail})
                                if e.reason=='model_budget_exhausted' and safe_job_state(store,job['id']):
                                    store.block(job['id'],e.reason,e.detail);hold(store,job,e.reason,e.detail)
                                if e.reason in ('paused','cycle_timeout','model_budget_exhausted'):raise
                                reasons[e.reason]=reasons.get(e.reason,0)+1
                                if safe_job_state(store,job['id']):
                                    store.block(job['id'],e.reason,e.detail);hold(store,job,e.reason,e.detail)
                            except Exception as e:
                                if not attempt_started:
                                    # Startup is a batch failure, not a per-job
                                    # browser outcome. Preserve its original
                                    # propagation and sanitized run reporting.
                                    if stage=='browser_start':raise
                                    store.checkpoint()
                                    reason='prior_application_mail_unavailable' if stage=='mail' else 'browser_error'
                                    reasons[reason]=reasons.get(reason,0)+1
                                    store.block(job['id'],reason,type(e).__name__);hold(store,job,reason,stage='screening')
                                    store.event('job_screening_blocked',job['id'],{'run_id':rid,'outcome':'blocked','reason':reason,'error':type(e).__name__})
                                    continue
                                # Browser call logs can contain filled values, signed
                                # URLs and credentials. Persist the failure category,
                                # never arbitrary exception text (also used in mail).
                                outcome=_recorded_outcome(store,job['id'],'error')
                                if outcome!='error':outcomes[outcome]=outcomes.get(outcome,0)+1
                                if live and outcome=='confirmed':record_confirmation(platform)
                                store.event('application_finished',job['id'],{'run_id':rid,'outcome':outcome,'error':type(e).__name__})
                                # Record the known outcome before cancellation can
                                # stop this run, including a pause during readback.
                                store.checkpoint()
                                # A browser timeout before any submit intent (for example
                                # when the host sleeps mid-form) sent no application; it
                                # retries on the bounded transient schedule. safe_state
                                # and ready() still exclude uncertain drafts and outcomes.
                                reason='browser_timeout' if _browser_timeout(e) else 'browser_error'
                                reasons[reason]=reasons.get(reason,0)+1
                                if safe_job_state(store,job['id']):
                                    store.block(job['id'],reason,type(e).__name__);hold(store,job,reason,type(e).__name__)
                            state=_recorded_outcome(store,job['id'],None) if live else None
                            if state=='unknown':
                                from .application_evidence import reconcile_unknowns
                                pending=store.db.execute("SELECT id FROM applications WHERE job_id=? AND state='unknown'",(job['id'],)).fetchone()
                                if pending:
                                    try:reconcile_unknowns(store,attempt_id=pending['id'])
                                    except Exception as error:
                                        store.event('application_reconciliation_failed',pending['id'],{'type':type(error).__name__})
                                    state=_recorded_outcome(store,job['id'],None)
                                    if state in {'confirmed','not_submitted'}:
                                        if outcomes.get('unknown'):
                                            outcomes['unknown']-=1
                                            if not outcomes['unknown']:del outcomes['unknown']
                                        outcomes[state]=outcomes.get(state,0)+1
                                        if state=='confirmed':record_confirmation(platform)
                            if state=='confirmed':
                                from .application_evidence import ats_for
                                uncertain_streak.pop(ats_for(job['url']),None)
                            current_policy=store.settings() if state in {'unknown','awaiting_verification'} else None
                            if current_policy and current_policy['stop_on_uncertain_outcome']:
                                scope=current_policy['uncertain_stop_scope']
                                from .application_evidence import ats_for
                                platform=ats_for(job['url'])
                                attempt=store.db.execute('SELECT id FROM applications WHERE job_id=? AND state=?',(job['id'],state)).fetchone()
                                if scope in {'ats','posting'} and attempt and platform in {'ashby','greenhouse','lever','workday'}:
                                    if scope=='ats':
                                        store.event('ats_application_quarantined',attempt['id'],{'ats':platform})
                                        ats_holds.add(platform)
                                        continue
                                    # The retained attempt already holds this posting
                                    # permanently (never retried). Other postings
                                    # continue; a run of uncertain outcomes on one
                                    # ATS pauses that ATS for the rest of this cycle
                                    # only, so a systemic break cannot spend the
                                    # backlog.
                                    uncertain_streak[platform]=uncertain_streak.get(platform,0)+1
                                    store.event('uncertain_posting_held',attempt['id'],
                                                {'ats':platform,'state':state,'consecutive':uncertain_streak[platform]})
                                    if uncertain_streak[platform]>=UNCERTAIN_STREAK_LIMIT:
                                        store.event('ats_cycle_paused',platform,{'reason':'consecutive_uncertain_outcomes',
                                                                                 'count':uncertain_streak[platform],'run_id':rid})
                                        ats_holds.add(platform)
                                    continue
                                store.update_settings({'live_enabled':False})
                                store.event('restricted_worker_stopped',job['id'],{'reason':'uncertain_outcome'})
                                raise Blocked('uncertain_outcome_stop','Automatic applications paused after an unverified outcome')
                finish_phase('applications')
            store.checkpoint()
            if getattr(store,'rate_limited_run',None)==rid:
                # A resume can fall back to confirmed lines without blocking
                # the form. Retain the provider outage in that case too.
                reasons.setdefault('provider_rate_limited',1)
            detail=json.dumps({'target':target,'attempts':attempts,'outcomes':outcomes,'confirmed':count if live else 0,'prepared':count if not live else 0,'shortfall':max(0,target-count),'reasons':reasons,'mode':'live' if live else 'prepare','discovered':discovered_count,'eligible':eligible_count,'detail_reads':detail_reads,'screening_skips':dict(screening_skips),'screening_deferred':screening_deferred,'phase_seconds':phase_seconds,'by_ats':by_ats})
            store.db.execute("UPDATE runs SET finished=?,status='finished',submitted=?,detail=? WHERE id=?",(now(),count if live else 0,detail,rid))
            return json.loads(detail)
        except Exception as e:
            store.recover()
            status='paused' if isinstance(e,Blocked) and e.reason=='paused' else 'blocked'
            reason=str(e) if isinstance(e,Blocked) else type(e).__name__
            store.db.execute("UPDATE runs SET finished=?,status=?,submitted=?,detail=? WHERE id=?",(now(),status,count if live else 0,json.dumps({'confirmed':count if live else 0,'prepared':count if not live else 0,'attempts':attempts,'outcomes':outcomes,'reason':reason,'reasons':reasons,'mode':'live' if live else 'prepare','discovered':discovered_count,'eligible':eligible_count,'detail_reads':detail_reads,'screening_skips':dict(screening_skips),'screening_deferred':screening_deferred,'phase_seconds':phase_seconds,'by_ats':by_ats}),rid))
            raise
        finally:
            store.run_generation=None
            store.preparation_generation=None
            store.run_deadline=None
            store.active_run_id=None
            store.prior_mail_checked=None
            store.prior_mail_failures=None
            store.prior_mail_service_failure=None
            store.prior_mail_maintenance_scope=None
            try:
                from .reports import queue_report,flush_reports
                queue_report(store,rid)
                if live:flush_reports(store)
            except Exception as e:
                store.event('batch_report_failed',rid,{'reason':getattr(e,'reason',type(e).__name__)})
            if live:
                # Publish this cycle's submissions to peer workers.
                from .peer import sync as peer_sync
                peer_sync(store,receive_first=False)
            if live and store.settings()['gmail_feedback']:
                try:
                    from .recruiting_feedback import sync
                    store.event('recruiting_feedback_sync',rid,sync(store))
                except Exception as error:
                    store.event('recruiting_feedback_sync_failed',rid,{'reason':getattr(error,'reason',type(error).__name__)})


def daemon(store,repo):
    # Only one scheduling loop per shared identity ledger, including across clones.
    with worker_lock(store.root,'scheduler'):
        while True:
            try:cycle(store,repo)
            except Blocked as e:store.event('cycle_blocked','scheduler',{'reason':e.reason,'detail':e.detail})
            except Exception as e:store.event('cycle_failed','scheduler',{'type':type(e).__name__})
            seconds=store.settings()['schedule_hours']*3600
            for _ in range(seconds):time.sleep(1)
