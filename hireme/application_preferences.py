"""Apply express applicant preferences to narrowly supported employer questions."""
from __future__ import annotations

from datetime import date
import re

from .util import digest


def _revisions(facts, *keys):
    if all(facts.get(key, {}).get('value') == 'Yes' for key in keys):
        return {key: facts[key]['revision'] for key in keys}


def _affirmative(field, pattern=r'yes'):
    options = field.get('options', [])
    matches = [value for value in options if re.fullmatch(pattern, value.strip().rstrip('.'), re.I)]
    return matches[0] if len(matches) == 1 else None


def _answer(field, value, revisions, job):
    return {'value': value, 'provenance': {'application_preference': {
        'facts': revisions, 'posting': digest([job.get('url'), job.get('title'), job.get('location'), job.get('description')]),
        'question': digest(field),
    }}}


def employer_application_terms(field, job, facts):
    """Use the applicant's standing approval on the current acceptance control."""
    from .answers import REFUSE, page_requires_manual_work
    from .field_context import communication_preference, requires_application_approval
    revisions = _revisions(facts, 'accept_employer_application_terms')
    options = field.get('options', [])
    control = field.get('type')
    if (not revisions or not job.get('id') or not job.get('url')
            or control not in {'checkbox', 'checkbox-group', 'select', 'radio', 'combobox', 'yesno'}
            or control == 'checkbox-group' and len(options) != 1
            or not requires_application_approval(field)):
        return None
    label = ' '.join(field['label'].split())
    control_text = ' '.join((label, *options))
    declaration = ' '.join((control_text, field.get('help_text') or ''))
    if not field.get('application_agreement_job') and not re.search(
            r'\b(?:accept|agree|acknowledg\w*|consent|certif\w*|confirm|attest)\b', control_text, re.I):
        return None
    if REFUSE.search(declaration) or page_requires_manual_work(declaration) or re.search(
            r'\b(?:certify|attest|confirm) (?:that )?I (?:have )?personally (?:completed|prepared|written|submitted)\b',
            declaration, re.I):
        return None
    # Optional marketing preferences are separate controls even on a page
    # that links the employer's terms. The main application agreement can
    # itself include disclosures such as a background check or arbitration.
    if communication_preference(field):
        return None
    affirmative = (
        r'(?:yes|accept(?:ed)?|agree[d]?|acknowledged?|consent|confirm(?:ed)?|i do)(?:[.!])?|'
        r'(?:yes\s*[,–-]\s*)?I (?:(?:have )?read(?:,\s*(?:and )?understand,?)?\s+and\s+)?'
        r'(?:accept|agree|acknowledge|consent|confirm|certify|attest)\b[\s\S]{0,600}'
    )
    positives = [option for option in options if not re.search(
        r'\b(?:do not|don.t) (?:agree|accept|acknowledge|consent|confirm)\b|\b(?:decline|disagree)\b', option, re.I)]
    value = _affirmative({**field, 'options': positives}, affirmative)
    return _answer(field, value, revisions, job) if value else None


def employer_relationship_disclosure(store,field,job):
    """Match the disclosure to both confirmed companies and a binary control."""
    label = ' '.join(field['label'].split())
    question = (re.match(r'Are you currently employed by (?:a|an) (.{1,100}?) customer( or (?:business )?partner)?\?',
                         label, re.I)
                or re.fullmatch(r'Are you currently employed by (?:any|an) organization that is a (?:client or customer|customer or client|customer|client)'
                                r' of (.{1,100}?)()\?[ *✱]*', label, re.I))
    options = field.get('options', [])
    company = store.company(job.get('company', ''))
    if not question or not company or store.company(question[1]) != company or set(options) != {'Yes','No'} or len(options) != 2:
        return None
    combined = bool(question[2])
    key = 'employer_relationship_disclosures' if combined else 'current_employer_without_customer_relationships'
    fact = store.facts().get(key)
    current = [entry for entry in store.history_entries('employment') if entry['values'].get('current') is True]
    if not fact or len(current) != 1:
        return None
    organization = store.company(current[0]['values']['organization'])
    if combined:
        disclosures = [[part.strip() for part in line.split('|')] for line in fact['value'].splitlines()]
        matches = [parts[2] for parts in disclosures if len(parts) == 3 and parts[2] in options
                   and (store.company(parts[0]), store.company(parts[1])) == (organization, company)]
    else:
        matches = ['No'] if store.company(fact['value']) == organization else []
    if len(matches) != 1:
        return None
    revisions = {key: fact['revision'], 'current_employment': digest([current[0]['id'], organization])}
    return _answer(field, matches[0], revisions, job)


def standard_acknowledgment(field, job, facts):
    revisions = _revisions(facts, 'standard_application_acknowledgment', 'recruitment_data_consent')
    if not revisions or not job.get('id'):
        return None
    label = ' '.join(field['label'].split()).strip(' *✱')
    help_text = ' '.join((field.get('help_text') or '').split())
    link_text = ' '.join(link.get('text', '') for link in field.get('help_links', []))
    declaration = ' '.join((label, help_text, link_text, *field.get('options', [])))
    if not re.search(r'\b(?:candidate|applicant|recruitment) privacy (?:notice|policy|statement)\b', declaration, re.I):
        return None
    if re.search(r'\b(?:arbitrat\w*|waiv\w*|release of claims|non.?compet\w*|non.?solicit\w*|'
                 r'confidentiality agreement|terms of (?:use|service)|marketing|sell|sale|third parties|'
                 r'personally|without (?:AI|assistance)|under penalty|signature|background check)\b', declaration, re.I):
        return None
    notice = (r"(?:[\w .’'-]{1,100} )?(?:candidate|applicant|recruitment) privacy (?:notice|policy|statement)")
    privacy_only = re.fullmatch(rf"(?:I (?:have read and )?(?:acknowledge|accept|agree to) |"
                                rf"[\w .’'-]{{1,100}} will process your personal information in accordance with )"
                                rf"(?:the )?(?P<notice>{notice})\.?", label, re.I)
    combined = re.fullmatch(
        r'Acknowledge, confirm, and agree to the following statements\.?', label, re.I) and re.fullmatch(
        rf'1\. I acknowledge {notice}, and I agree to the processing of my personal data in accordance with it\. '
        r'2\. I confirm that all information provided as part of this application is true and correct\. '
        r'I understand that any willful dishonesty may lead to my application being disqualified\. '
        r'Please note that [\w .’\'-]{1,60} will not be able to consider your application, if you do not acknowledge and agree to these statements\.',
        help_text, re.I)
    named_notice = privacy_only['notice'] if privacy_only else None
    if not (combined or named_notice and (not help_text or help_text.rstrip('.').casefold()==named_notice.casefold())):
        return None
    affirmative = r'yes(?:, I acknowledge, agree, and confirm)?|I (?:agree|acknowledge|accept)'
    if named_notice:
        affirmative += r'|I have read and agree to (?:the )?' + re.escape(named_notice)
    value = _affirmative(field, affirmative)
    return _answer(field, value, revisions, job) if value else None


def _verified_summer(job):
    return bool(job.get('_employer_posting_read') and re.search(r'\bsummer 2027\b', job.get('title', ''), re.I)
                and re.search(r'\bsummer 2027\b', job.get('description', ''), re.I))


def stale_internship_cohort(field, job, facts, settings):
    revisions = _revisions(facts, 'advertised_internship_dates', 'advertised_work_schedule', 'onsite',
                           'summer_2027_available', 'summer_2027_relocate')
    if not revisions or not _verified_summer(job) or date.today() <= date(2026, 9, 30):
        return None
    if 'United States' not in settings.get('summer_2027_locations', []):
        return None
    label = ' '.join(field['label'].split()).rstrip(' *✱')
    question = re.fullmatch(r'For this role, candidates must be in (.+?) for Summer 2026\. Are you able to meet this requirement\?'
                            r'(?:\s*\(Please note\s*[-–:]\s*housing is not provided\))?', label, re.I)
    if not question or field.get('help_text') or set(field.get('options', [])) != {'Yes', 'No'}:
        return None
    # Only the stale year changes. The city and US location still have to
    # agree with the hiring employer's dated posting and structured location.
    city = question[1].split(',')[0].strip()
    location = job.get('location', '')
    if not city or not re.search(r'\bUnited States\b', location, re.I):
        return None
    if not all(re.search(r'\b' + re.escape(city) + r'\b', text, re.I) for text in (location, job['description'])):
        return None
    return _answer(field, 'Yes', revisions, job)


_BAY_AREA = (r'bay area|san francisco|\bsf\b|palo alto|mountain view|menlo park|sunnyvale|san jose|santa clara|'
             r'redwood city|san mateo|cupertino|berkeley|oakland|foster city|south san francisco|silicon valley')

OFFICE_RELOCATION = ('This role is fully in-office, five days a week. Are you able to meet this requirement, '
                     'and/or are you open to relocating to meet this requirement?')

_NAMED_OFFICE = re.compile(
    r'(?:Are you able to work out of our San Francisco or New York office (?:4|four) days per week(?: \(Wednesdays WFH\))?\?'
    r'|We follow a flexible hybrid model that requires you in our (?:SF|San Francisco) office (?:4|four) days per week\. '
    r'Are you (?:ok|okay) with this requirement\?["”]?'
    r'|Are you currently located in,? or willing to relocate to,? the Greater New York City area and work from our NYC office '
    r'for the duration of the internship\?)', re.I)


def _named_office_answer(field, label, job, facts):
    if field.get('help_text'):
        return None
    from .policy import employment_kind, _summer_2027
    if 'duration of the internship' in label.casefold() and employment_kind(job) != 'internship':
        return None
    offices = []
    if re.search(r'\b(?:SF|San Francisco)\b', label, re.I):
        offices.append(r'\b(?:SF|San Francisco)\b')
    if re.search(r'\b(?:NYC|New York)\b', label, re.I):
        offices.append(r'\b(?:NYC|New York)\b')
    if not any(re.search(city, job.get('location', ''), re.I) for city in offices):
        return None
    keys = ['onsite', 'advertised_work_schedule', 'relocate']
    if _summer_2027(job):
        keys.append('summer_2027_relocate')
    revisions = _revisions(facts, *keys)
    if not revisions:
        return None
    if sorted(field.get('options', [])) == ['No', 'Yes'] or (
            not field.get('options') and field.get('type') in {'text','textarea'}):
        return _answer(field, 'Yes', revisions, job)
    return None


def office_attendance(field, job, facts, settings):
    """In-office or hybrid attendance questions, from confirmed onsite and advertised-schedule facts.

    "Based in <place>" needs a confirmed location there; another named place needs
    confirmed relocation. Relocation assistance, visas and commute stipends stay held.
    """
    label = ' '.join(field['label'].split()).rstrip(' *✱')
    if _NAMED_OFFICE.fullmatch(label):
        return _named_office_answer(field, label, job, facts)
    if label==OFFICE_RELOCATION:
        revisions=_revisions(facts,'onsite','advertised_work_schedule','relocate')
        if (revisions and job.get('location') and not field.get('help_text')
                and sorted(field.get('options',[]))==['No','Yes']):
            return _answer(field,'Yes',revisions,job)
        return None
    if not re.search(r'\b(?:hybrid|in[- ]office|in[- ]person|on[- ]?site|(?:in|from|out of) (?:our|the) (?:\w+ )?office)\b', label, re.I):
        return None
    if not re.search(r'\b(?:\d|one|two|three|four|five)\b(?:\s*(?:-|–|to|x)\s*\d)?\s*(?:x\s*)?(?:days?|times?)?\s*(?:a|per|each)\s*week'
                     r'|\b(?:\d|one|two|three|four|five) days\b|\bfull[- ]time in\b|\bfive days a week\b', label, re.I):
        return None
    if not re.match(r'(?:are|would|can|could|will|do) you\b', label, re.I):
        return None
    if re.search(r'relocation (?:assistance|package|support)|visa|sponsor|stipend|reimburse|currently employed'
                 r'|\b(?:unable|unwilling|not|without|never|cannot|can.t|don.t)\b', label+' '+(field.get('help_text') or ''), re.I):
        return None
    revisions = _revisions(facts, 'onsite', 'advertised_work_schedule')
    if not revisions:
        return None
    based = re.search(r'\b(?:based|located|living|live) (?:in|near) (?:the )?(.{2,60}?)(?: and | or |\?|,|$)', label, re.I)
    named = re.search(r'\b(?:in|from|out of) (?:our |the )?(.{2,40}?) office\b', label, re.I)
    place = (based or named)[1] if (based or named) else None
    if place and re.fullmatch(r'(?:our|the|an?|this)?\s*(?:office)?', place.strip(), re.I):
        place = None  # "in the office" names no place
    if not place and re.search(_BAY_AREA, label, re.I):
        place = re.search(_BAY_AREA, label, re.I)[0]
    if place:
        location = (facts.get('location') or {}).get('value', '') + ' ' + (facts.get('city') or {}).get('value', '')
        bay = re.search(_BAY_AREA, place, re.I)
        here = (bay and re.search(_BAY_AREA, location, re.I)) or re.search(re.escape(place.strip()), location, re.I)
        if here:
            revisions.update({key: facts[key]['revision'] for key in ('location', 'city') if key in facts})
        elif based:
            return None  # asks where you live now: only a confirmed location answers that
        else:
            moving = _revisions(facts, 'relocate')
            if not moving:
                return None
            revisions.update(moving)
    options = field.get('options', [])
    value = _affirmative(field, r"yes(?:[,!.]?\s*(?:i am|i'm|i can|i would|absolutely|definitely))?") if options else (
        'Yes' if field.get('type') in {'text', 'textarea'} else None)
    return _answer(field, value, revisions, job) if value else None


def advertised_schedule(field, job, facts, settings):
    label = ' '.join(field['label'].split()).rstrip(' *✱')
    hours = re.fullmatch(r'Please confirm the number of hours per week you can work and be present in the office location specified '
                         r'in the job description \(full-time is 40 hours per week\)[.?]?', label, re.I)
    cities = re.fullmatch(r'Are you open to working 4 days onsite in our San Francisco, CA or New York, NY office\?', label, re.I)
    if not (hours or cities):
        return None
    revisions = _revisions(facts, 'advertised_work_schedule', 'onsite', 'summer_2027_available')
    if not revisions or not (job.get('_employer_posting_read') or job.get('answer_scope')):
        return None
    from .policy import _summer_2027
    if not _summer_2027(job):
        return None
    text = job.get('description', '')
    options = field.get('options', [])
    if hours:
        if (not re.search(r'\bfull[ -]time\b', text, re.I)
                or not re.search(r'\bon.?site\b|\bin (?:the )?office\b', text, re.I)
                or not re.search(r'\b(?:United States|US-CA|CA)\b', job.get('location', ''))):
            return None
        value = _affirmative(field, r'40(?: hours(?: per week)?)?') if options else '40' if field['type'] in {'number','text'} else None
    else:
        if not re.search(r'\b(?:Berkeley|San Francisco)\b', facts.get('location', {}).get('value', ''), re.I):
            return None
        revisions['location'] = facts['location']['revision']
        value = _affirmative(field, r'yes(?:, I am available to work in / relocate to San Francisco, CA or New York, NY for Summer 2027)?|SF|San Francisco')
    return _answer(field, value, revisions, job) if value else None


def _summer_dates(job, facts):
    revisions = _revisions(facts, 'advertised_internship_dates', 'summer_2027_available')
    if not revisions or not (job.get('_employer_posting_read') or job.get('answer_scope')):
        return None
    text = job.get('description', '')
    if (not re.search(r'\bsummer 2027\b', job.get('title', ''), re.I)
            or not re.search(r'\binternship term:\s*summer\b', text, re.I)
            or re.search(r'\binternship term:\s*(?:winter|spring|fall|autumn)\b', text, re.I)):
        return None
    start, end = facts.get('internship_start'), facts.get('internship_end')
    if not start or not end:
        return None
    first, last = date.fromisoformat(start['value']), date.fromisoformat(end['value'])
    if not (date(2027, 5, 1) <= first < last <= date(2027, 9, 30)):
        return None
    revisions.update(internship_start=start['revision'],internship_end=end['revision'])
    return (f'For the advertised Summer 2027 internship, I am available '
            f'{first:%B} {first.day} through {last:%B} {last.day}, 2027.',revisions)


_SUMMER_MONTHS={'may':5,'june':6,'july':7,'august':8,'september':9}
_SUMMER_RANGE=(r'(May|June) (\d{1,2})(?:,? 2027,?)?\s*(?:through|to|[-–—])\s*'
               r'(July|August|September) (\d{1,2}),? 2027')


def fixed_summer_program_dates(field,job,facts):
    """Answer explicit availability and date controls from one verified program."""
    label=' '.join(field['label'].split()).rstrip(' *✱')
    dates=re.fullmatch(r'Are you available to work full-time \(40 hours per week\) between '+_SUMMER_RANGE+r'\?',label,re.I)
    duration=re.fullmatch(r'Will you be available full-time \(40 hours per week\) for the entire duration of the internship \('
                          +_SUMMER_RANGE+r'\)\?',label,re.I)
    start=(field.get('type')=='date' and not field.get('options') and
           re.fullmatch(r'What is your earliest preferred start date if hired\?',label,re.I))
    if not (dates or duration or start) or not job.get('_employer_posting_read'):
        return None
    revisions=_revisions(facts,'advertised_internship_dates','advertised_work_schedule','summer_2027_available')
    from .policy import _summer_2027,employment_kind
    if not revisions or employment_kind(job)!='internship' or not _summer_2027(job):return None
    description=' '.join(job.get('description','').split())
    hours=facts.get('max_weekly_hours')
    if hours:
        if not re.fullmatch(r'\d{1,2}',hours['value']) or int(hours['value'])<40:return None
        revisions['max_weekly_hours']=hours['revision']
    if duration and (not hours or field.get('help_text') or field.get('type') not in {'radio','select','yesno','combobox'}
                     or len(field.get('options',[]))!=2 or not _affirmative(field,r'no')):
        return None
    posting=re.finditer(r'\b(?:full[ -]time for the entire program,?|full[ -]time availability to participate from)\s+'
                        +_SUMMER_RANGE+r'\b',description,re.I)
    def bounds(match):
        first,day,last,final=match.groups()
        return date(2027,_SUMMER_MONTHS[first.casefold()],int(day)),date(2027,_SUMMER_MONTHS[last.casefold()],int(final))
    try:
        periods={bounds(match) for match in posting}
        if duration:
            # This control specifies the entire placement. Reject other
            # advertised windows, even if both fit the applicant's summer.
            periods.add(bounds(duration))
            periods.update(bounds(m) for m in re.finditer(_SUMMER_RANGE,description,re.I))
        if len(periods)!=1:return None
        first,last=periods.pop()
        available_from=date.fromisoformat(facts['internship_start']['value'])
        available_until=date.fromisoformat(facts['internship_end']['value'])
        if not available_from<=first<last<=available_until or dates and bounds(dates)!=(first,last):return None
    except (KeyError,ValueError):return None
    revisions.update({key:facts[key]['revision'] for key in ('internship_start','internship_end')})
    value=first.isoformat() if start else _affirmative(field)
    return _answer(field,value,revisions,job) if value else None


def advertised_date_answers(field, job, facts, settings):
    label = ' '.join(field['label'].split()).rstrip(' *✱')
    dates_question = re.fullmatch(r'What is your availability for a winter/spring internship \(approximate dates\)\?', label, re.I)
    fulltime = re.fullmatch(r'Are you available to work full-time \(40 hours per week\) during (?:the )?dates indicated above\?', label, re.I)
    onsite = re.fullmatch(r'Are you available to work onsite \(in-person\) in (.+) during (?:the )?dates indicated above\?', label, re.I)
    if not (dates_question or fulltime or onsite):
        return None
    availability = _summer_dates(job,facts)
    if not availability:
        return None
    dates,revisions=availability
    if dates_question and field.get('type') in {'text','textarea'} and not field.get('options'):
        return _answer(field,dates,revisions,job)
    previous = [entry for entry in job.get('previous_answers', [])
                if entry.get('value')==dates and 'application_preference' in entry.get('provenance',{})]
    work = _revisions(facts,'advertised_work_schedule','onsite')
    if len(previous)!=1 or not work:
        return None
    if fulltime and not re.search(r'\bcommitment:\s*full[ -]time\b',job.get('description',''),re.I):
        return None
    if onsite:
        place = onsite[1]
        from .policy import LOCATIONS
        if (not _revisions(facts,'summer_2027_relocate') or 'United States' not in settings.get('summer_2027_locations', [])
                or not re.search(LOCATIONS['United States'],place,re.I)
                or place.casefold() != job.get('location','').strip().casefold()
                or not re.search(r'\blocation:\s*onsite in '+re.escape(place),job.get('description',''),re.I)):
            return None
        work['summer_2027_relocate']=facts['summer_2027_relocate']['revision']
    value=_affirmative(field)
    if not value:
        return None
    answer=_answer(field,value,{**revisions,**work},job)
    answer['provenance']['application_preference']['prior_dates_field']=digest(previous[0]['field'])
    return answer


def advised_technical_preference(field, job, facts, settings):
    label=field['label'].strip().rstrip(' *✱')
    if not (settings.get('contextual_preferences') and re.fullmatch(r'What is your favorite C\+\+ feature\?',label,re.I)
            and field.get('type') in {'text','textarea'} and not field.get('options')):
        return None
    skills=facts.get('skills')
    if not skills or not re.search(r'(?:^|,)\s*C(?:\+\+)?\s*(?:,|$)',skills['value'],re.I):
        return None
    if not re.search(r'\b(?:embedded|firmware)\b',job.get('title',''),re.I):
        return None
    return _answer(field,"I’d choose RAII. Scope-bound cleanup makes resource ownership easier to reason about, "
                   "especially in embedded code with several early-return paths.",{'skills':skills['revision']},job)
