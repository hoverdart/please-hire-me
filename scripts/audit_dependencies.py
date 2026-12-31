"""Audit every locked package. Check the applicability of one upstream advisory."""
from datetime import datetime, timezone, date
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
DEVELOPMENT = ROOT / 'requirements/development.lock'
RUNTIME = ROOT / 'requirements/runtime.lock'
REVIEW_BY = date(2027, 1, 15)


def key(name):
    return re.sub(r'[-_.]+', '-', name.lower())


def pins(lock):
    return {(key(name), version) for name, version in
            (line.split('==') for line in lock.read_text().splitlines() if line and not line.startswith('#'))}


def findings(report, expected):
    rows = report['dependencies']
    if len(rows) != len(expected) or {(key(row['name']), row['version']) for row in rows} != expected:
        raise ValueError('Audit did not cover the complete dependency lock')
    result = []
    for row in rows:
        if 'skip_reason' in row or not isinstance(row['vulns'], list):
            raise ValueError('Incomplete advisory data')
        for advisory in row['vulns']:
            result.append((key(row['name']), row['version'], advisory))
    return result


def needs_review(issues, today):
    if len(issues) != 1 or today >= REVIEW_BY:
        return False
    package, version, advisory = issues[0]
    return (package == 'pillow' and version == '13.0.0'
            and advisory['id'] == 'CVE-2026-137940'
            and 'GHSA-rr9w-vmjp-9cg9' in advisory['aliases'] and advisory['fix_versions'] == [])


def check_source(path, content):
    if re.search(rb'imagemath|_imagingmath', content, re.I):
        raise ValueError(f'Possible use of the affected Pillow interface in {path}')


def check_runtime():
    # This assessment covers text PDF generation with ReportLab only. A new
    # Pillow release or a reference from any shipped package requires review.
    with urllib.request.urlopen('https://pypi.org/pypi/pillow/json', timeout=20) as response:
        if json.load(response)['info']['version'] != '13.0.0':
            raise ValueError('A new Pillow release is available. Review the locks.')
    for package in ('hireme', 'sharedcore', 'outbound'):
        for source in (ROOT / package).rglob('*.py'):
            check_source(source, source.read_bytes())
    with tempfile.TemporaryDirectory() as directory:
        subprocess.run([sys.executable, '-m', 'pip', 'download', '-q', '--only-binary=:all:',
                        '--no-deps', '-r', str(RUNTIME), '--dest', directory], check=True)
        wheels = list(Path(directory).glob('*.whl'))
        if len(wheels) != len(pins(RUNTIME)):
            raise ValueError('Runtime wheel set incomplete')
        inspected = 0
        for wheel in wheels:
            with zipfile.ZipFile(wheel) as archive:
                for path in archive.namelist():
                    if wheel.name.lower().startswith('pillow-13.0.0-') and path == 'PIL/ImageMath.py':
                        inspected += 1
                    elif path.endswith('.py'):
                        check_source(f'{wheel.name}/{path}', archive.read(path))
        if inspected != 1:
            raise ValueError('Unexpected Pillow distribution layout')


def main():
    audit = subprocess.run([sys.executable, '-m', 'pip_audit', '-r', str(DEVELOPMENT),
                            '--disable-pip', '--no-deps', '--format', 'json'], stdout=subprocess.PIPE)
    issues = findings(json.loads(audit.stdout), pins(DEVELOPMENT))
    for name, version, advisory in issues:
        print(name, version, advisory['id'], 'fixes', advisory['fix_versions'], flush=True)
    if not issues and audit.returncode == 0:
        print('No advisories in the development lock.')
        return
    if audit.returncode != 1 or not needs_review(issues, datetime.now(timezone.utc).date()):
        raise SystemExit('Resolve dependency findings before merging')
    check_runtime()
    print('::warning::CVE-2026-137940 is present in Pillow 13.0.0. No ImageMath references '
          f'found in application or runtime Python sources. Recheck before {REVIEW_BY} UTC.')


if __name__ == '__main__':
    main()
