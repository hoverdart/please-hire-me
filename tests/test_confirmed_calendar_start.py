"""An application calendar needs permission for the day, even if a month is known."""
import pytest

from hireme.answers import resolve,validate_package
from hireme.util import Blocked,digest


def calendar(label='What is the earliest date you are available to start this position?', **changes):
    return {'label':label,'type':'text','date_format':'MM/DD/YYYY','options':[],
            'required':True,'maxlength':-1,**changes}


@pytest.mark.parametrize('label',[
    'What is the earliest date you are available to start this position?',
    'Earliest available start date *',
])
@pytest.mark.parametrize('style,expected', [('MM/DD/YYYY','06/17/2031'), ('YYYY-MM-DD','2031-06-17')])
def test_exact_calendar_date_for_posting(store, job, package, label, style, expected, monkeypatch):
    store.put_facts({'earliest_start':'2031-06', 'internship_start':'2031-06-17','fulltime_start':'2032-08-05'})
    monkeypatch.setattr(store,'writing_answer',lambda *args: pytest.fail('used writing instead of a date'))
    context={**job,'title':'Automation Intern Summer 2031'}
    field=calendar(label,date_format=style)
    answer=resolve(store, job['host'], field, context=context)
    assert answer['value']==expected and answer['provenance']['fact_key']=='internship_start'
    package.update(answers=[answer], steps=[], facts_hash=digest(store.facts()))
    validate_package(store,context,package)
    grad={**job,'title':'Software Engineer, New Grad'}
    assert resolve(store, job['host'], field, context=grad)['provenance']['fact_key']=='fulltime_start'
    with pytest.raises(Blocked):
        resolve(store, job['host'], field, context={**job,'title':'Part-Time Engineer'})


def test_internship_calendar_has_no_invented_or_conflicting_day(store,job):
    store.put_facts({'earliest_start':'2031-06','fulltime_start':'2032-08-05'})
    context={**job,'title':'Automation Intern Summer 2031'}
    with pytest.raises(Blocked,match='month alone'):
        resolve(store,job['host'],calendar(),context=context)
    store.put_facts({'internship_start':'2031-07-02'})
    with pytest.raises(Blocked):
        resolve(store,job['host'],calendar(),context=context)
    store.put_facts({'internship_start':'2031-06-17'})
    with pytest.raises(Blocked):
        resolve(store,job['host'],calendar(help_text='Choose the first Monday you can attend.'),context=context)
    field=calendar(date_format=None)
    assert resolve(store,job['host'],field,context=context)['provenance']['fact_key']=='earliest_start'
