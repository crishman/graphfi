"""Birth date, death date, birthplace and birth country on a person:
parsing TMDB's person page, the fill_people command, the person page, and
keeping birth-only countries off the production-countries table."""

import io
from datetime import date
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings

from films import resolver
from films.models import Country, Film, Person

COUNTRY_NAMES = {
    "US": "United States of America", "GB": "United Kingdom", "AT": "Austria",
    "DE": "Germany", "SU": "Soviet Union", "RU": "Russia", "UA": "Ukraine",
}


class PersonPayloadTests(SimpleTestCase):
    def test_dates_and_place_are_parsed_and_tidied(self):
        details = resolver.person_from_payload({
            "id": 7, "birthday": "1890-12-05", "deathday": "1976-08-02",
            "place_of_birth": " Vienna,  Austria ",
        })
        self.assertEqual(details, resolver.PersonDetails(
            7, date(1890, 12, 5), date(1976, 8, 2), "Vienna, Austria"))

    def test_missing_or_broken_values_become_empty(self):
        details = resolver.person_from_payload({
            "id": 7, "birthday": None, "deathday": "1931-02-30", "place_of_birth": None,
        })
        self.assertEqual(details, resolver.PersonDetails(7))


class BirthCountryTests(SimpleTestCase):
    def country(self, place):
        return resolver.birth_country(place, COUNTRY_NAMES)

    def test_tmdb_name_and_common_abbreviations(self):
        self.assertEqual(self.country("Vienna, Austria"), ("AT", "Austria"))
        self.assertEqual(self.country("Piqua, Kansas, USA"), ("US", "United States of America"))
        self.assertEqual(self.country("Denver, Colorado, United States"),
                         ("US", "United States of America"))
        self.assertEqual(self.country("Walworth, London, England, UK"), ("GB", "United Kingdom"))
        self.assertEqual(self.country("Leytonstone, London, England"), ("GB", "United Kingdom"))
        self.assertEqual(self.country("Moscow, U.S.S.R."), ("SU", "Soviet Union"))
        self.assertEqual(self.country("Berlin, germany."), ("DE", "Germany"))

    def test_historical_states_and_bare_cities_are_not_guessed(self):
        self.assertIsNone(self.country("Kiev, Russian Empire [now Ukraine]"))
        self.assertIsNone(self.country("Vienna, Austria-Hungary"))
        self.assertIsNone(self.country("Paris"))
        self.assertIsNone(self.country(""))

    def test_bracketed_note_is_not_the_ending(self):
        self.assertEqual(resolver.place_ending("Kiev, Russian Empire [now Ukraine]"),
                         "Russian Empire")
        self.assertEqual(resolver.place_ending("Odessa, Ukraine (then Russian Empire)"),
                         "Ukraine")


def details(tmdb_id, **kw):
    return resolver.PersonDetails(tmdb_id, **kw)


TMDB = {
    1: details(1, birth_date=date(1895, 10, 4), death_date=date(1966, 2, 1),
               place_of_birth="Piqua, Kansas, USA"),
    2: details(2, birth_date=date(1890, 12, 5), death_date=date(1976, 8, 2),
               place_of_birth="Vienna, Austria-Hungary"),
    3: details(3, birth_date=date(1899, 8, 13), place_of_birth="Leytonstone, London, England"),
}


@override_settings(TMDB_API_KEY="fake-key")
class FillPeopleCommandTests(TestCase):
    def setUp(self):
        self.us = Country.lookup("United States of America")   # no code yet, as on the live DB
        self.keaton = Person.objects.create(name="Buster Keaton", tmdb_id=1)
        self.lang = Person.objects.create(name="Fritz Lang", tmdb_id=2)
        # The owner already typed a birthplace and a birth date by hand.
        self.hitch = Person.objects.create(name="Alfred Hitchcock", tmdb_id=3,
                                           birth_date=date(1899, 8, 14),
                                           birth_place="London, United Kingdom")
        self.unlinked = Person.objects.create(name="Nobody", tmdb_id=None)

    def run_command(self, fetch=None, names=None):
        out, err = io.StringIO(), io.StringIO()
        fetch = fetch or mock.Mock(side_effect=lambda tmdb_id, key: TMDB[tmdb_id])
        with mock.patch.object(resolver, "fetch_person", fetch), \
                mock.patch.object(resolver, "fetch_country_names",
                                  mock.Mock(return_value=names or COUNTRY_NAMES)):
            call_command("fill_people", stdout=out, stderr=err)
        return fetch, out.getvalue(), err.getvalue()

    def test_fills_empty_fields_and_links_the_country(self):
        fetch, out, _ = self.run_command()
        self.assertEqual(sorted(c.args[0] for c in fetch.call_args_list), [1, 2, 3])
        self.keaton.refresh_from_db()
        self.assertEqual((self.keaton.birth_date, self.keaton.death_date, self.keaton.birth_place),
                         (date(1895, 10, 4), date(1966, 2, 1), "Piqua, Kansas, USA"))
        self.assertEqual(self.keaton.birth_country, self.us)
        self.us.refresh_from_db()
        self.assertEqual(self.us.iso_code, "US")          # the existing row learned its code
        self.assertEqual(Country.objects.count(), 2)       # + United Kingdom, nothing else
        self.assertIn("birth dates 2, death dates 2, birthplaces 2, birth countries 2", out)

    def test_owner_values_stay_and_drive_the_country(self):
        self.run_command()
        self.hitch.refresh_from_db()
        self.assertEqual(self.hitch.birth_date, date(1899, 8, 14))
        self.assertEqual(self.hitch.birth_place, "London, United Kingdom")
        self.assertEqual(self.hitch.birth_country.name, "United Kingdom")

    def test_historical_state_is_left_empty_and_reported(self):
        _, out, _ = self.run_command()
        self.lang.refresh_from_db()
        self.assertEqual(self.lang.birth_place, "Vienna, Austria-Hungary")
        self.assertIsNone(self.lang.birth_country)
        self.assertIn("Birthplaces with no country TMDB knows: Austria-Hungary (1)", out)

    def test_people_with_everything_set_are_not_fetched(self):
        at = Country.lookup("Austria", "AT")
        Person.objects.filter(pk=self.lang.pk).update(
            birth_date=date(1890, 12, 5), death_date=date(1976, 8, 2),
            birth_place="Vienna", birth_country=at)
        fetch, _, _ = self.run_command()
        self.assertEqual(sorted(c.args[0] for c in fetch.call_args_list), [1, 3])

    def test_tmdb_failure_is_reported_not_fatal(self):
        def fetch(tmdb_id, key):
            if tmdb_id == 1:
                raise resolver.ResolverError("TMDB request failed: HTTP 404 for /person/1")
            return TMDB[tmdb_id]
        _, out, err = self.run_command(mock.Mock(side_effect=fetch))
        self.assertIn("1 failed", out)
        self.assertIn("HTTP 404", err)
        self.keaton.refresh_from_db()
        self.assertIsNone(self.keaton.birth_date)

    @override_settings(TMDB_API_KEY="")
    def test_needs_a_key(self):
        with self.assertRaises(CommandError):
            call_command("fill_people", stdout=io.StringIO(), stderr=io.StringIO())


class PersonPageTests(TestCase):
    def test_life_line(self):
        person = Person.objects.create(
            name="Buster Keaton", birth_date=date(1895, 10, 4), death_date=date(1966, 2, 1),
            birth_place="Piqua, Kansas, USA")
        html = self.client.get(f"/person/{person.pk}/").content.decode()
        self.assertIn('Born <span class="num">4 October 1895</span> in Piqua, Kansas, USA', html)
        self.assertIn('Died <span class="num">1 February 1966</span>, aged <span class="num">70</span>', html)

    def test_country_alone_and_still_living(self):
        person = Person.objects.create(name="Someone", birth_date=date(1950, 1, 1),
                                       birth_country=Country.lookup("Japan", "JP"))
        html = self.client.get(f"/person/{person.pk}/").content.decode()
        self.assertIn('Born <span class="num">1 January 1950</span> in Japan', html)
        self.assertNotIn("Died", html)

    def test_nothing_known_shows_no_line(self):
        person = Person.objects.create(name="Unknown")
        html = self.client.get(f"/person/{person.pk}/").content.decode()
        self.assertNotIn("person-life", html)

    def test_age_at_death_before_and_after_birthday(self):
        self.assertEqual(Person(birth_date=date(1895, 10, 4), death_date=date(1966, 10, 3)).age_at_death, 70)
        self.assertEqual(Person(birth_date=date(1895, 10, 4), death_date=date(1966, 10, 4)).age_at_death, 71)
        self.assertIsNone(Person(birth_date=date(1895, 10, 4)).age_at_death)


class BirthCountriesOffProductionTableTests(TestCase):
    def test_birth_only_country_is_hidden_others_stay(self):
        de = Country.lookup("Germany", "DE")
        Country.lookup("Japan", "JP")                       # unused, typed by hand: stays
        ie = Country.lookup("Ireland", "IE")                # only a birthplace: hidden
        Film.objects.create(title="M", year=1931).countries.set([de])
        Person.objects.create(name="Rex Ingram", birth_country=ie)
        Person.objects.create(name="Fritz Lang", birth_country=de)
        names = [r["name"] for r in self.client.get("/countries/").context["countries"]]
        self.assertEqual(names, ["Germany", "Japan"])
