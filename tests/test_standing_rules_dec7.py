"""Standing answers confirmed by the applicant on 2026-12-07: referral order, office
order, physical ability and non-compete. Each rule answers only its own question shape."""
import pytest

from hireme import standing_answers
from hireme.config import validate_fact
from tests.test_standing_answers import field, posting

FACTS = {'referral_source': 'Handshake, Word of mouth, LinkedIn, Company website',
         'office_preference': 'Bay Area, San Francisco, Los Angeles, California, Austin, New York, Anywhere',
         'physical_requirements': 'Yes', 'non_compete': 'No'}


def answer(store, label, options=('Yes', 'No'), kind='combobox'):
    store.put_facts(FACTS)
    found = standing_answers.derived_answer(store, field(label, options, kind), posting(store))
    return found and found['value']


@pytest.mark.parametrize('options,expected', [
    (('LinkedIn Job Posting', 'University Career Portal (e.g., Handshake)', 'Company Website / Careers Page'),
     'University Career Portal (e.g., Handshake)'),
    (('Word of mouth', 'LinkedIn', 'Google'), 'Word of mouth'),
    (('LinkedIn', 'Company website', 'Indeed'), 'LinkedIn'),
    (('Company website', 'Other'), 'Company website'),
])
def test_referral_follows_the_confirmed_order(store, options, expected):
    assert answer(store, 'How did you hear about us?*', options) == expected


def test_referral_free_text_uses_the_first_source(store):
    assert answer(store, 'How did you hear about this role?', (), 'text') == 'Handshake'


@pytest.mark.parametrize('label,options,expected', [
    ('Which office location(s) are you interested in?', ('New York, NY', 'San Mateo, CA', 'Seattle, WA'), 'San Mateo, CA'),
    ('Preferred office location', ('Austin, TX', 'New York, NY', 'Los Angeles, CA'), 'Los Angeles, CA'),
    ('Preferred office location', ('London', 'Austin, TX', 'Seattle'), 'Austin, TX'),
    ('Preferred office location', ('London', 'Seattle'), 'London'),  # "Anywhere" is the applicant's last choice
])
def test_office_preference_follows_the_confirmed_order(store, label, options, expected):
    assert answer(store, label, options) == expected


def test_office_preference_multi_select_takes_ranks_up_to_the_limit(store):
    options = ('Palo Alto, CA', 'New York, NY', 'Washington, DC', 'Denver, CO', 'London, UK')
    store.put_facts(FACTS)
    label = ('What are your preferred office location(s) to work from in addition to the location you are '
             'applying to? Select 1-3 from below.✱')
    found = standing_answers.derived_answer(store, field(label, options, 'checkbox-group'), posting(store))
    assert found['value'] == 'Palo Alto, CA; New York, NY'


@pytest.mark.parametrize('label', [
    'Which office are you applying for?*',
    'What location are you applying to?',
    'Which office do you currently live closest to?',
    'Are you willing to relocate to our preferred office location?',
])
def test_office_preference_never_answers_other_location_questions(store, label):
    assert answer(store, label, ('New York, NY', 'San Mateo, CA')) is None


def test_two_offices_for_one_rank_stay_held(store):
    assert answer(store, 'Preferred office location', ('Palo Alto, CA', 'Mountain View, CA')) is None


@pytest.mark.parametrize('label,options,expected', [
    ('Are you physically able to perform the functions of the job for which you are applying?*',
     ('Yes', 'Yes, with accommodations', 'No'), 'Yes'),
    ('Are you able to perform the essential functions of the job?', ('Yes', 'No'), 'Yes'),
    ('Are you subject to a non-compete agreement?', ('Yes', 'No'), 'No'),
    ('Non-compete/Notice period comments', (), 'I am not subject to a non-compete.'),
])
def test_physical_and_non_compete_answers(store, label, options, expected):
    assert answer(store, label, options, 'text' if not options else 'combobox') == expected


@pytest.mark.parametrize('label', [
    'Are you bound by any confidentiality, non-disclosure, non-compete, or patent agreements?',
    'Are you subject to any non-compete or non-solicitation agreements with your current employer?',
])
def test_bundled_agreements_stay_held(store, label):
    assert standing_answers.non_compete(store, field(label)) is None


def test_rules_abstain_without_the_confirmed_fact(store):
    assert standing_answers.physical_requirements(store, field('Are you physically able to perform the job?')) is None
    assert standing_answers.office_preference(store, field('Preferred office location', ('Austin, TX',))) is None


def test_office_preference_fact_validation():
    assert validate_fact('office_preference', FACTS['office_preference'])
    with pytest.raises(ValueError):
        validate_fact('office_preference', 'Bay Area; DROP TABLE')


@pytest.mark.parametrize('label,expected', [
    ('Select 1-3 from below.', (1, 3)), ('Please choose 2 to 4 options', (2, 4)), ('Select between one and three', (1, 3)),
    ('Select 1 option', (1, 1)), ('Select 3', (3, 3)), ('Select up to 2', (1, 2)),
])
def test_selection_ranges_are_read_as_ranges(label, expected):
    from hireme.answers import choice_limit
    assert choice_limit({'type': 'checkbox-group', 'label': label}) == expected
