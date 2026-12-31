"""Workable hosted applications (apply.workable.com) on the adaptive UI executor.

Reviewed 2026-12-11 against the public careers client. One page holds the
whole form. Choosing a resume reads a presigned upload (GET
/api/v1/jobs/{shortcode}/form/upload/{field}) and posts the file to Workable's
application-form S3 bucket. The final click posts JSON to
/api/v1/jobs/{shortcode}/apply after Cloudflare Turnstile runs, and the client
reads the new application's ``uid`` from that reply.

These helpers only recognise those requests. Grants still come from the
active UI operation, which checks that the upload carries the approved
document's exact bytes and journals every write.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

HOST = 'apply.workable.com'
UPLOAD_HOST = re.compile(r'workable-application-form\.s3(?:[.-][a-z0-9-]{1,30}){0,3}\.amazonaws\.com')
# Turnstile loads its widget frame and posts its own verification there.
CHALLENGE_HOST = 'challenges.cloudflare.com'
SHORTCODE = re.compile(r'/j/([A-Z0-9]{6,20})(?:/|$)')
TOKEN = re.compile(r'[A-Za-z0-9._~-]{1,300}')


def is_workable(job):
    return bool(job) and job.get('host') == HOST


def shortcode(url):
    match = SHORTCODE.search(urlsplit(url or '').path)
    return match[1] if match else None


def passive_challenge(request):
    """Cloudflare's bot-management beacon on the employer origin.

    The page's own Cloudflare script posts browser signals here. It carries no
    applicant data and cannot save or submit an application.
    """
    return request.method == 'POST' and urlsplit(request.url).path.startswith('/cdn-cgi/challenge-platform/')


def upload_request(request):
    parsed = urlsplit(request.url)
    return (request.method == 'POST' and parsed.scheme == 'https' and parsed.port in (None, 443)
            and not parsed.username and not parsed.password and not parsed.query
            and bool(UPLOAD_HOST.fullmatch(parsed.hostname or '')) and parsed.path == '/')


def application_accepted(job, request, status, data):
    """The final apply request for this posting returned a new application."""
    code = shortcode(job.get('url'))
    parsed = urlsplit(request.url)
    return bool(code and 200 <= status < 300 and request.method == 'POST'
                and parsed.hostname == HOST and not parsed.query
                and re.fullmatch(r'/api/v1/jobs/' + re.escape(code) + r'/apply/?', parsed.path)
                and isinstance(data, dict) and isinstance(data.get('uid'), str) and TOKEN.fullmatch(data['uid']))


def decline_optional_cookies(page):
    """Close Workable's modal cookie notice by declining optional cookies.

    Its backdrop intercepts every click on the form. Declining sends no
    request and sets only Workable's own consent cookies.
    """
    dialog = page.locator('[data-ui="cookie-consent"][role="dialog"]')
    if not dialog.filter(visible=True).count():
        return False
    dialog.locator('button[data-ui="cookie-consent-decline"]').click(timeout=5000)
    dialog.first.wait_for(state='hidden', timeout=5000)
    return True


def needs_full_date(placeholder, value):
    """Workable's date picker accepts only a typed MM/DD/YYYY date."""
    return (placeholder or '').strip().upper() == 'MM/DD/YYYY' and not re.fullmatch(r'\d{2}/\d{2}/\d{4}', value or '')


def phone_widget(control):
    """Read only this telephone control and its visible, separate calling code.

    None means a plain input. An incomplete or ambiguous widget must not fall
    back to a phone value from this or any other field.
    """
    return control.evaluate('''input => {
        const widget = input.closest('.iti');
        if (!widget || !widget.matches(
            '.iti--separate-dial-code, .iti--input-container.iti--inline-country-selector'
        )) return null;
        const phones = widget.querySelectorAll('input[type="tel"]');
        const codes = widget.querySelectorAll('.iti__selected-dial-code');
        if (phones.length !== 1 || phones[0] !== input || codes.length !== 1) return {};
        const code = codes[0];
        if (!code.closest('.iti__selected-country') || code.closest('.iti') !== widget) return {};
        if (!code.checkVisibility({opacityProperty:true, visibilityProperty:true})
            || !code.offsetWidth || !code.offsetHeight) return {};
        return {code:code.innerText.trim(), number:input.value};
    }''')


def national_phone(widget, approved):
    """A confirmed +1 number has exactly ten digits beyond that calling code."""
    if widget.get('code') != '+1' or not re.fullmatch(r'\+1[0-9]{10}', approved):
        return None
    return approved[2:]


def phone_matches(widget, approved):
    national = national_phone(widget, approved)
    actual = widget.get('number', '')
    return bool(national and re.fullmatch(r'[0-9 ().-]+', actual)
                and re.sub(r'[ ().-]', '', actual) == national)
