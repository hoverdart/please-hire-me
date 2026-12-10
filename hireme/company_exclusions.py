"""Company exclusions use explicit aliases and recognized posting identities."""
from .util import application_identity, company_normalizer


def exclusion_names(company, url, aliases):
    """Prefer an explicitly bound US Greenhouse tenant for the dashboard action."""
    if aliases and url:
        identity = application_identity(url)
        if identity[0] == 'job-boards.greenhouse.io' and identity[1] in aliases:
            return (aliases[identity[1]], company)
    return (company,)


def excluded(job, settings):
    names = settings['skip_companies'] + settings['interview_companies']
    if not names:
        return False
    aliases = settings['company_aliases']
    normalize = company_normalizer(aliases)
    blocked = {normalize(name) for name in names}
    return any(normalize(name) in blocked for name in exclusion_names(job['company'], job.get('url'), aliases))
