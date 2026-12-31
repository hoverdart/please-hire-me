"""Only the one unused Pillow interface can receive a time-limited assessment."""
from datetime import date
import pytest

from scripts.audit_dependencies import check_source, findings, needs_review


ISSUE = ('pillow', '13.0.0', {'id':'CVE-2026-137940', 'aliases':['GHSA-rr9w-vmjp-9cg9'], 'fix_versions':[]})
REVIEWED = date(2026,12,31)


def test_only_reviewed_version_before_expiry_without_fix():
    assert needs_review([ISSUE], REVIEWED)
    assert not needs_review([ISSUE], date(2027,1,15))
    for name,version,change in [('other','13.0.0',{}),('pillow','13.0.1',{}),
                                ('pillow','13.0.0',{'id':'another'}),
                                ('pillow','13.0.0',{'aliases':[]}),
                                ('pillow','13.0.0',{'fix_versions':['13.1.0']})]:
        changed=(name,version,{**ISSUE[2],**change})
        assert not needs_review([changed], REVIEWED)
        assert not needs_review([ISSUE,changed], REVIEWED)


def test_missing_or_skipped_packages_fail():
    row={'name':ISSUE[0],'version':ISSUE[1],'vulns':[ISSUE[2]]}
    pins={ISSUE[:2]}
    assert findings({'dependencies':[row]},pins)==[ISSUE]
    for rows in ([],[row,row],[{**row,'skip_reason':'offline'}],[{**row,'version':'wrong'}]):
        with pytest.raises(ValueError):
            findings({'dependencies':rows},pins)


@pytest.mark.parametrize('source',[b'from PIL import ImageMath',b'import PIL._imagingmath',
                                   b'importlib.import_module("PIL.ImageMath")'])
def test_imagemath_reference_blocks_assessment(source):
    with pytest.raises(ValueError):
        check_source('fixture.py',source)
