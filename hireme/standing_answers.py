"""Answers from standing facts the applicant confirmed for every employer.

Each rule matches one narrow question shape, reads only confirmed facts and
cites their revisions. A missing, unconfirmed or contrary premise abstains so
the question is queued. The model never chooses these values.
"""
from __future__ import annotations

import re

from .util import digest

NO = r'no|no,? (?:i am not|i have not|i do not|i was not)\b.*'


def _label(field):
    return ' '.join(field['label'].split()).strip(' *✱')


def _one(options, pattern):
    matches = [option for option in options if re.fullmatch(pattern, ' '.join(option.split()).rstrip('.'), re.I)]
    return matches[0] if len(matches) == 1 else None


def _facts(store, *keys, value=None):
    """Confirmed facts for every key, or None."""
    facts = store.facts()
    found = {}
    for key in keys:
        fact = facts.get(key)
        if not fact or not fact.get('confirmed') or value is not None and fact['value'] != value:
            return None
        found[key] = fact
    return found


def _answer(value, facts, **extra):
    return {'value': value, 'provenance': {'derived_from': {key: fact['revision'] for key, fact in facts.items()}, **extra}}


def _binary_no(store, field, keys):
    options = field.get('options', [])
    facts = _facts(store, *keys, value='No')
    value = _one(options, NO) if facts else None
    return _answer(value, facts) if value else None


def debarment(store, field):
    label = _label(field)
    if (not re.fullmatch(r'Have you (?:ever )?been(?: or (?:are you )?currently)?(?: been)? debarred by the (?:U\.?S\.? )?(?:FDA|Food and Drug Administration)'
                         r'(?:,)? (?:or|and(?:/or)?) (?:been )?excluded by the (?:OIG|Office of (?:the )?Inspector General)\??', label, re.I)
            or re.search(r'convict|crim|felon|misdemeanor|arrest', label, re.I)):
        return None
    return _binary_no(store, field, ('debarred',))


def family_health_care(store, field):
    label = _label(field)
    question = re.fullmatch(r'Are any (?:of )?your immediate family members practicing health ?care professionals'
                            r'(?P<officials> or government officials)? (?:that|who) (?:may|might|could) use or purchase [\w .,&’\'-]{1,60} products\??',
                            label, re.I)
    if not question:
        return None
    keys = ('family_health_care_professionals', 'government_official') if question['officials'] else ('family_health_care_professionals',)
    return _binary_no(store, field, keys)


def referral(store, field):
    label = _label(field)
    if not (re.fullmatch(r'(?:To your knowledge, )?were you referred (?:to|for) this (?:position|role|job|opportunity)'
                         r'(?: by (?:a|an|any) [^?]{1,200})?\??', label, re.I)
            or re.fullmatch(r'(?:Were|Have) you (?:been )?referred by (?:a|an|any) (?:current )?(?:employee|team member|senior leader|government official)'
                            r'(?: (?:of|at) [^?]{1,80})?\??', label, re.I)):
        return None
    return _binary_no(store, field, ('referred',))


def conflict_of_interest(store, field):
    label = _label(field)
    if not re.fullmatch(r'(?:To your knowledge, )?do you(?: or (?:a|any) (?:close )?(?:relative|family member)s?)? [^?]{10,400}'
                        r'(?:could|would|may|might) create (?:an|a) (?:actual,? (?:or|and(?:/or)?) perceived|actual|perceived|potential) conflict of interest\??',
                        label, re.I):
        return None
    return _binary_no(store, field, ('conflict_disclosures',))


def government_relative(store, field):
    label = _label(field)
    if not re.fullmatch(r'Are you a (?:close )?relative of a government official(?: \([^)]{0,200}\))?\??', label, re.I):
        return None
    return _binary_no(store, field, ('government_official',))


def visa_holder(store, field):
    """A US citizen does not hold a US visa."""
    label = _label(field)
    if not re.fullmatch(r'Do you currently hold an? (?:US |U\.S\. )?visa(?: \(including (?:a )?student visas?\))?\??', label, re.I):
        return None
    facts = _facts(store, 'citizenship', 'temporary_work_authorization')
    if (not facts or re.sub(r'[^a-z]', '', facts['citizenship']['value'].casefold()) not in {'us', 'usa', 'unitedstates', 'unitedstatesofamerica'}
            or facts['temporary_work_authorization']['value'] != 'No'):
        return None
    value = _one(field.get('options', []), r'no')
    return _answer(value, facts) if value else None


OLYMPIADS = (r'IMO|EGMO|USAMO|USAJMO|USA(?:J)?MO|Putnam|USACO|IOI|ICPC|AIME|AMC(?: ?1[02])?|HMMT|PUMaC|ARML|MathCounts|'
             r'(?:foreign )?National Olympiad|Olympiad|IPhO|IChO|USAPhO|USNCO')


def math_competitions(store, field):
    label = _label(field)
    if not re.fullmatch(r'Have you (?:ever )?(?:participated|competed) in any of the following (?:math(?:ematics)?|programming|math(?:ematics)? or programming|olympiad) competitions\??', label, re.I):
        return None
    options = field.get('options', [])
    none = [o for o in options if re.fullmatch(r"(?:I have not|I haven't|I did not|I never) (?:participated|competed) in any(?: of these| of the above)?(?: competitions)?\.?|none(?: of the above| of these)?\.?", o.strip(), re.I)]
    others = [o for o in options if o not in none]
    if len(none) != 1 or not others or not all(re.fullmatch(rf'(?:(?:{OLYMPIADS})(?:,? (?:or )?|/| or ))+', o.strip() + ' ', re.I) for o in others):
        return None
    facts = _facts(store, 'math_competitions', value='No')
    return _answer(none[0], facts) if facts else None


def act_score(store, field):
    label = _label(field)
    if not re.fullmatch(r'(?:ACT Score|ACT|(?:Provide|What is|What was) your (?:best |highest )?(?:result|score) on (?:the )?ACT|ACT (?:composite )?score)(?: \(if applicable\))?[?:]?', label, re.I):
        return None
    facts = _facts(store, 'act_taken', value='No')
    value = _one(field.get('options', []), r"did not take|didn't take|not taken|I (?:do not|don't) have (?:an )?ACT score|N/?A|none|not applicable|I did not take the ACT")
    return _answer(value, facts) if facts and value else None


def standardized_test_type(store, field):
    label = _label(field)
    if not re.fullmatch(r'Select your Standardized Test score type:?', label, re.I):
        return None
    options = field.get('options', [])
    facts = _facts(store, 'act_taken', 'sat_score')
    value = _one(options, 'SAT')
    if not facts or facts['act_taken']['value'] != 'No' or not value:
        return None
    return _answer(value, facts)


def strongest_language(store, field):
    label = _label(field)
    if not re.fullmatch(r'What is your strongest (?:coding|programming) language\??', label, re.I):
        return None
    facts = _facts(store, 'strongest_programming_language')
    if not facts:
        return None
    wanted = facts['strongest_programming_language']['value'].strip()
    options = field.get('options', [])
    if options:
        value = _one(options, re.escape(wanted))
    else:
        value = wanted if field.get('type') in {'text', 'textarea'} else None
    return _answer(value, facts) if value else None


def weekly_hours(store, field):
    """A stated weekly-hours commitment within the confirmed maximum."""
    label = _label(field)
    hours = [int(n) for n in re.findall(r'\b(\d{2}) (?:\+ )?hours (?:per|a|each|every) week\b', label, re.I)]
    if (len(hours) != 1 or not re.search(r'\b(?:comfortable|willing|able|commit)\b', label, re.I)
            or not re.fullmatch(r'[^?]{0,200}\b(?:are|would|will|can|do) you[^?]{0,300}\?', label, re.I)
            or re.search(r'\b(?:unpaid|without pay|relocat|travel)\b', label, re.I)):
        return None
    # A full-time student commits more than 20 hours only outside the school term.
    if hours[0] > 20 and re.search(r'school year|academic year|semester|quarter|during (?:the )?(?:fall|spring|winter)\b|'
                                   r'while (?:in|attending) (?:school|classes)|during classes', label, re.I):
        return None
    keys = ['max_weekly_hours']
    if re.search(r'\bon.?site|in.?person|in (?:the|our) office|\bHQ\b|headquarters|days (?:a|per) week', label, re.I):
        keys += ['onsite', 'advertised_work_schedule']
    facts = _facts(store, *keys)
    if (not facts or any(facts[key]['value'] != 'Yes' for key in keys[1:])
            or not re.fullmatch(r'\d{2}', facts['max_weekly_hours']['value']) or hours[0] > int(facts['max_weekly_hours']['value'])):
        return None
    value = _one(field.get('options', []), r'yes')
    return _answer(value, facts) if value else None


def part_time_hours(store, field, job):
    from .policy import employment_kind
    if (field.get('help_text') or field.get('type') in ('checkbox-group', 'checkbox') or field.get('multiple')
            or not re.fullmatch(r'Are you able to work part-time \(up to 20 hours per week\) or full-time '
                                r'\(up to 40 hours per week\)\?', _label(field), re.I)
            or 'part-time' not in store.settings()['seniority'] or employment_kind(job)!='part-time'):
        return None
    facts = _facts(store, 'max_weekly_hours')
    options = field.get('options', [])
    part = _one(options, r'part-time \(up to 20 hours per week\)')
    if (not facts or not part or len(options)!=2 or not _one(options, r'full-time \(up to 40 hours per week\)')
            or not re.fullmatch(r'\d\d',facts['max_weekly_hours']['value'])
            or int(facts['max_weekly_hours']['value']) < 20):
        return None
    return _answer(part, facts, posting=digest([job.get('url'), job.get('title')]))


def application_text_updates(store, field, job):
    """Only the named employer's status and scheduling updates for this role."""
    match = re.fullmatch(r'Select YES to receive quick text messages from ([\w& .-]{2,64}) regarding interview scheduling, '
                         r'status updates, and logistics for this role\. \(Message frequency varies\. Standard text rates apply\. '
                         r'Opt out anytime by replying STOP\.\)', _label(field), re.I)
    if (not match or field.get('help_text') or not job.get('company')
            or store.company(job['company']) != store.company(match[1])
            or sorted(field.get('options', []))!=['No','Yes']):
        return None
    facts = _facts(store, 'sms')
    if facts and facts['sms']['value'] in ('Yes','No'):
        return _answer(facts['sms']['value'], facts)


def self_relocation(store, field, job):
    """Relocating without assistance when the posting is elsewhere."""
    options = field.get('options', [])
    themselves = [o for o in options if re.search(r'\b(?:would|will|plan to|am willing to|can) (?:plan to )?(?:relocate|move) (?:myself|on my own|without (?:relocation )?assistance)\b', o, re.I)]
    assisted = [o for o in options if re.search(r'\brelocation assistance\b', o, re.I) and o not in themselves]
    resident = [o for o in options if re.search(r'\bI (?:currently )?live in (?:this|the) (?:location|area|city)\b', o, re.I)]
    if len(themselves) != 1 or len(assisted) != 1 or len(resident) != 1:
        return None
    if not re.search(r'\b(?:relocat\w*|physically based|office location|live)\b', _label(field), re.I):
        return None
    facts = _facts(store, 'city', 'relocate', 'relocation_assistance')
    location = job.get('location', '')
    if (not facts or facts['relocate']['value'] != 'Yes' or facts['relocation_assistance']['value'] != 'No'
            or not location.strip() or facts['city']['value'].casefold() in location.casefold()
            or re.search(r'\bremote\b|\banywhere\b', location, re.I)):
        return None
    return _answer(themselves[0], facts, posting=digest([job.get('url'), location]))


def relocate_to_posting(store, field, job):
    """"Located in, or willing to relocate to <the posting's city>?" from confirmed relocation."""
    label = _label(field)
    match = re.search(r'\bare you (?:currently )?(?:located|based|living) in,? or (?:are you )?willing to relocate to '
                      r'([A-Z][A-Za-z .\'-]{1,40}?)\s*\?$', label, re.I)
    options = field.get('options', [])
    yes = _one(options, r'yes')
    if not match or not yes or not _one(options, NO) or len(options) != 2:
        return None
    city = match[1].strip()
    location = job.get('location', '')
    # Only the posting's own city: never a different office named in the question.
    if not re.search(r'(?<![A-Za-z])' + re.escape(city) + r'(?![A-Za-z])', location, re.I):
        return None
    summer = re.search(r'summer\s*2027', job.get('title', ''), re.I)
    keys = ['summer_2027_relocate' if summer else 'relocate']
    prefix = label[:match.start()]
    if prefix.strip():
        # A stated in-person requirement is part of the premise.
        if not re.fullmatch(r'this (?:position|role|internship) requires you to work (?:\d|five) days (?:per|a) week'
                            r'(?: (?:in|at) (?:the|our) office)?(?: for the duration of the internship)?\.\s*', prefix, re.I):
            return None
        keys.append('onsite')
    facts = _facts(store, *keys, value='Yes')
    return _answer(yes, facts, posting=digest([job.get('url'), location])) if facts else None


# Counties for cities wholly inside one county, so the derivation never guesses.
COUNTIES = {('berkeley', 'ca'): 'Alameda', ('oakland', 'ca'): 'Alameda', ('fremont', 'ca'): 'Alameda',
            ('albany', 'ca'): 'Alameda', ('emeryville', 'ca'): 'Alameda', ('san francisco', 'ca'): 'San Francisco',
            ('san ramon', 'ca'): 'Contra Costa', ('palo alto', 'ca'): 'Santa Clara', ('san jose', 'ca'): 'Santa Clara',
            ('mountain view', 'ca'): 'Santa Clara', ('sunnyvale', 'ca'): 'Santa Clara'}


def county(store, field):
    if not re.fullmatch(r'(?:Home |Current )?County(?: of residence)?:?', _label(field), re.I) or field.get('options'):
        return None
    facts = _facts(store, 'city', 'state')
    name = COUNTIES.get((facts['city']['value'].strip().casefold(), facts['state']['value'].strip().casefold())) if facts else None
    return _answer(name, facts) if name else None


def _hourly(value):
    match = re.fullmatch(r'\$?\s*(\d{1,3}(?:\.\d{1,2})?)\s*(?:/\s*(?:hr?|hour)|per hour|an hour|hourly)', value.strip(), re.I)
    return float(match[1]) if match else None


def annual_compensation(store, field, job):
    """Annualize the confirmed hourly rate for the role's term at 40 hours a week."""
    label = _label(field)
    if not re.fullmatch(r'What (?:is|are) your (?:desired|expected) annual(?:ized)? (?:salary|base salary|(?:total )?compensation(?: expectations?)?)\??'
                        r'|What are your annualized (?:total )?compensation expectations\??', label, re.I):
        return None
    if field.get('options') or field.get('type') not in {'text', 'textarea', 'number'}:
        return None
    from .policy import _summer_2027, employment_kind
    kind = employment_kind(job) if job.get('id') else None
    if kind == 'internship' and _summer_2027(job):
        key = 'salary'
    elif kind == 'part-time':
        key = 'parttime_salary'
    else:
        return None
    facts = _facts(store, key)
    rate = _hourly(facts[key]['value']) if facts else None
    if not rate:
        return None
    annual = round(rate * 40 * 52)
    numeric = field.get('type') == 'number' or re.search(r'numbers? only|numeric', field.get('help_text', '') or '', re.I)
    value = str(annual) if numeric else f'${annual:,} (${rate:g}/hour at 40 hours a week)'
    if field.get('maxlength', -1) > 0 and len(value) > field['maxlength']:
        value = str(annual)
    return _answer(value, facts, posting=digest([job.get('url'), job.get('title')]))


US_CITIZENSHIP = {'us', 'usa', 'unitedstates', 'unitedstatesofamerica'}
EMBARGOED = r'(?:North Korea|Syria|Iran|Cuba|Crimea|Sudan|Russia|Belarus|Venezuela|(?:the )?(?:so-called )?(?:Donetsk|Luhansk)(?: People\'s Republic)?)'


def _us_only(store):
    facts = _facts(store, 'citizenship', 'sole_us_citizenship', value=None)
    if (not facts or facts['sole_us_citizenship']['value'] != 'Yes'
            or re.sub(r'[^a-z]', '', facts['citizenship']['value'].casefold()) not in US_CITIZENSHIP):
        return None
    return facts


def embargoed_country(store, field):
    """A sole US citizen and resident is not a citizen or resident of an embargoed country."""
    label = _label(field)
    listed = re.search(r'(?:citizenship|citizen|national|permanent resid\w*)[^?]{0,120}?(?:one of the following|any of the following|in any of|of)\s*(?:countries|country)?\s*:?\s*'
                       r'(' + EMBARGOED + r'(?:\s*[;,]\s*(?:or\s+|and\s+)?' + EMBARGOED + r'){1,8})\s*\??', label, re.I)
    if not listed or re.search(r'travel|visit|business|family|relative|employ|ancest|born|birth', label, re.I):
        return None
    facts = _us_only(store)
    value = _one(field.get('options', []), r'no') if facts else None
    return _answer(value, facts) if value else None


def military_service(store, field):
    label = _label(field)
    status = re.fullmatch(r'What is your (?:current )?military status\??', label, re.I)
    if not (status or re.fullmatch(r'(?:Have you (?:ever )?served|Do you currently serve|Are you currently serving) in the (?:U\.?S\.? )?(?:military|armed forces)\??', label, re.I)
            or re.fullmatch(r'Are you (?:a )?(?:currently )?transitioning (?:U\.?S\.? )?(?:service ?member|military member)s?\??', label, re.I)):
        return None
    facts = _facts(store, 'military_service', value='No')
    if not facts:
        return None
    pattern = r'(?:I have )?never served in (?:the|any) (?:U\.?S\.? )?(?:military|armed forces)|not applicable' if status else r'no'
    value = _one(field.get('options', []), pattern)
    return _answer(value, facts) if value else None


def military_contacts(store, field):
    label = _label(field)
    if not (re.search(r'\b(?:military|armed forces|service ?members?)\b', label, re.I)
            and re.search(r'\b(?:know|relatives?|family|spouse|partner|friends?|household|related)\b', label, re.I)
            and re.match(r'(?:Do|Are|Have|Is)\b', label, re.I)):
        return None
    if re.search(r'employ|work(?:ed)? (?:for|at)|refer|veteran status|disab', label, re.I):
        return None
    facts = _facts(store, 'military_contacts', 'military_service', value='No')
    value = _one(field.get('options', []), NO) if facts else None
    return _answer(value, facts) if value else None


def current_clearance(store, field):
    label = _label(field)
    if not (re.fullmatch(r'(?:Do you (?:currently )?(?:hold|have) (?:an? |any )?(?:active|current) (?:U\.?S\.? )?(?:Security )?Clearance(?:\(s\))?\??'
                         r'(?: If so, what (?:clearance|level)[^?]{0,60}\??)?)', label, re.I)
            or re.fullmatch(r'(?:Active|Current) (?:U\.?S\.? )?Security Clearance(?:\(s\))?(?: Level)?', label, re.I)
            or re.fullmatch(r'What is your (?:current|active) (?:U\.?S\.? )?(?:security )?clearance(?: level)?\??', label, re.I)):
        return None
    facts = _facts(store, 'current_clearance', 'active_top_secret')
    if not facts or facts['active_top_secret']['value'] != 'No' or facts['current_clearance']['value'].casefold() not in {'none', 'no', 'no clearance'}:
        return None
    options = field.get('options', [])
    if options:
        value = (_one(options, r'not applicable|n/?a|none|no(?: active)?(?: security)? clearance|i do not (?:hold|have)[^.]{0,60}')
                 or _one(options, r'no'))
    elif field.get('type') in {'text', 'textarea'}:
        value = 'No' if re.match(r'Do you', label, re.I) else 'None'
    else:
        value = None
    return _answer(value, facts) if value else None


def stay_connected(store, field):
    label = _label(field)
    if not re.match(r'Stay Connected\b', label, re.I) or not re.search(r'safe sender|status updates|interview invitations', label, re.I):
        return None
    facts = _facts(store, 'stay_connected', value='Yes')
    value = _one(field.get('options', []), r'yes(?:,? I (?:will|have|agree|understand)[^.]{0,80})?|I (?:will|have|agree|understand|acknowledge)[^.]{0,80}|ok(?:ay)?|acknowledged?') if facts else None
    return _answer(value, facts) if value else None


SOURCES = {
    'handshake': r'[^;]{0,60}\bhandshake\b[^;]{0,40}',
    'word of mouth': r'word[- ]of[- ]mouth\b[^;]{0,40}',
    'linkedin': r'linked ?in(?:\.com| jobs?| job post(?:ing)?| job (?:board|search|listing))?',
    'indeed': r'indeed(?:\.com)?\b[^,;]{0,40}',
    'company website': r'(?:(?:the )?(?:company|corporate|employer|our|(?!glassdoor|handshake|built ?in|wellfound|angel|simplify|ziprecruiter|monster|dice|google|github|levels|university|school|college)[A-Z][\w&.-]{0,30})(?:\'s)? )?(?:web ?site|careers? (?:page|site|website|portal))(?:\s*/\s*careers? (?:page|site))?(?: \([^)]{0,40}\))?',
}


def _source_key(text):
    text = ' '.join(text.casefold().replace('the ', '').split())
    if text == 'handshake':
        return 'handshake'
    if re.fullmatch(r'word[- ]of[- ]mouth', text):
        return 'word of mouth'
    if 'linkedin' in text.replace(' ', ''):
        return 'linkedin'
    if 'indeed' in text:
        return 'indeed'
    if re.fullmatch(r'(?:company|corporate|employer)?\s*(?:web ?site|careers? (?:page|site))', text):
        return 'company website'
    return None


def referral_source(store, field):
    """Answer "how did you hear" with the applicant's listed sources, most common first."""
    label = _label(field)
    if not re.fullmatch(r'(?:Please (?:tell us|share|indicate|let us know) )?how (?:did )?you (?:(?:first|initially) )?'
                        r'(?:(?:hear|heard|learn|learned|find out|found out) (?:about|of) (?:us|this|the|our|[A-Z])[^?]{0,80}'
                        r'|find (?:this|the|our) (?:position|job|opportunity|role|opening|internship))'
                        r'\??(?:\s*\(?(?:If (?:Other|other)|Please specify)[^)]{0,60}\)?\.?)?\.?', label, re.I):
        return None
    if re.search(r'referr|who referred|employee name|recruiter name', label, re.I):
        return None
    facts = _facts(store, 'referral_source')
    if not facts:
        return None
    sources = [key for part in re.split(r'\s*[,;]\s*(?:or\s+)?|\s+or\s+', facts['referral_source']['value']) if (key := _source_key(part))]
    if not sources:
        return None
    options = field.get('options', [])
    if field.get('type') == 'checkbox-group' or re.search(r'select all|check all', label, re.I):
        return None
    if not options:
        if field.get('type') not in {'text', 'textarea'}:
            return None
        names = {'handshake': 'Handshake', 'word of mouth': 'Word of mouth', 'linkedin': 'LinkedIn', 'indeed': 'Indeed',
                 'company website': 'Company website'}
        return _answer(names[sources[0]], facts)
    for source in sources:
        value = _one(options, SOURCES[source])
        if value:
            return _answer(value, facts)
    if {'linkedin', 'indeed'} & set(sources):
        value = _one(options, r'(?:online )?job (?:board|site|posting|search(?: site)?)s?(?: \([^)]{0,60}\))?|job board[^,;]{0,60}')
        if value:
            return _answer(value, facts)
    return None


def robotics_experience(store, field):
    # Working with robots supports a positive general answer. The converse
    # need not hold for coursework, research or club experience.
    if (field.get('help_text') or sorted(field.get('options', [])) != ['No','Yes']
            or not re.fullmatch(r'Do you have prior robotics experience through coursework, personal projects, '
                                r'research, student organizations, or internships\??', _label(field), re.I)):
        return None
    facts = _facts(store, 'robots_experience', value='Yes')
    return _answer('Yes', facts) if facts else None


PLACES = {
    'bay area': r'bay area|palo alto|mountain view|menlo park|sunnyvale|san jose|santa clara|redwood city|san mateo|'
                r'cupertino|berkeley|oakland|foster city|south san francisco|silicon valley',
    'san francisco': r'san francisco|\bsf\b',
    'los angeles': r'los angeles|\bla\b|santa monica|culver city|el segundo|irvine|pasadena|burbank|hawthorne|long beach',
    'california': r'california|\bca\b|san diego|sacramento',
    'new york': r'new york|\bnyc\b|manhattan|brooklyn',
}
_ANYWHERE = re.compile(r'anywhere|any (?:location|office|place)|no preference|open to (?:any|all)', re.I)


def office_preference(store, field):
    """Pick offices in the applicant's confirmed order. Never "which office are you applying for"."""
    label = _label(field)
    if (not re.search(r'\b(?:preferred|prefer|preference)\b.{0,40}\b(?:office|location|city|site)|'
                      r'\bwhich (?:of our )?(?:office|location|site)s?(?:\(s\))?(?: location(?:s|\(s\))?)? '
                      r'(?:are you|would you|do you) (?:most )?(?:interested|prefer|like)', label, re.I)
            or re.match(r'(?:which|what) (?:office|location|site)s?\b[^?]*\bapplying\b', label, re.I)
            or re.search(r'currently|reside|live\b|relocat|commut', label, re.I)):
        return None
    facts = _facts(store, 'office_preference')
    if not facts:
        return None
    ranks = [part.strip() for part in facts['office_preference']['value'].split(',') if part.strip()]
    options = [o for o in field.get('options', []) if not re.fullmatch(r'\s*other\b.*', o, re.I)]
    if not field.get('options'):
        return _answer(facts['office_preference']['value'], facts) if field.get('type') in {'text', 'textarea'} else None
    from .answers import _multiple, choice_limit
    limit = choice_limit(field)
    chosen = []
    for rank in ranks:
        if _ANYWHERE.fullmatch(rank):
            hits = [o for o in options if o not in chosen]
        else:
            pattern = PLACES.get(rank.casefold(), r'\b' + re.escape(rank) + r'\b')
            hits = [o for o in options if re.search(pattern, o, re.I) and o not in chosen]
        if not limit:
            if len(hits) == 1 or (hits and _ANYWHERE.fullmatch(rank)):
                return _answer(hits[0], facts)
            if len(hits) > 1:
                return None  # two offices for one rank: not the applicant's choice to invent
            continue
        for hit in hits:
            if limit[1] is not None and len(chosen) >= limit[1]:
                break
            # "Anywhere" only fills the minimum a form requires; it is not a preference for each office.
            if _ANYWHERE.fullmatch(rank) and len(chosen) >= limit[0]:
                break
            chosen.append(hit)
    value = _multiple(field, chosen) if limit and chosen else None
    return _answer(value, facts) if value else None


def physical_requirements(store, field):
    label = _label(field)
    if not re.search(r'\b(?:physically )?able to perform (?:all )?(?:of )?(?:the )?(?:essential )?(?:physical )?'
                     r'(?:functions|duties|requirements)\b', label, re.I):
        return None
    facts = _facts(store, 'physical_requirements', value='Yes')
    if not facts:
        return None
    options = field.get('options', [])
    if not options:
        return _answer('Yes', facts) if field.get('type') in {'text', 'textarea'} else None
    value = _one(options, r'yes')
    return _answer(value, facts) if value else None


def non_compete(store, field):
    """Only a question about a non-compete alone; bundled agreements stay queued."""
    label = _label(field)
    if (not re.search(r'non.?compete', label, re.I)
            or re.search(r'confidential|disclosure|patent|solicit|intellectual|\bIP\b|assignment|other agreement', label, re.I)):
        return None
    facts = _facts(store, 'non_compete', value='No')
    if not facts:
        return None
    options = field.get('options', [])
    if not options:
        return _answer('I am not subject to a non-compete.', facts) if field.get('type') in {'text', 'textarea'} else None
    value = _one(options, NO) or _one(options, r'not subject[^.]{0,60}|none')
    return _answer(value, facts) if value else None


def derived_answer(store, field, job):
    for rule in (debarment, family_health_care, referral, conflict_of_interest, government_relative, visa_holder,
                 math_competitions, act_score, standardized_test_type, strongest_language, weekly_hours, county,
                 embargoed_country, military_service, military_contacts, current_clearance, stay_connected,
                 referral_source, robotics_experience, office_preference, physical_requirements, non_compete):
        answer = rule(store, field)
        if answer:
            return answer
    return (application_text_updates(store, field, job) or part_time_hours(store, field, job)
            or self_relocation(store, field, job) or relocate_to_posting(store, field, job)
            or annual_compensation(store, field, job))
