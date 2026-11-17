import csv
import io
import tempfile
from pathlib import Path

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from films.models import Country, Film, Series


class CountryLookupTests(TestCase):
    def test_creates_once_and_matches_name_case_insensitively(self):
        a = Country.lookup("Germany")
        b = Country.lookup("  germany ")
        self.assertEqual(a.pk, b.pk)
        self.assertEqual(Country.objects.count(), 1)

    def test_code_is_learned_by_a_name_only_country(self):
        Country.lookup("Soviet Union")
        su = Country.lookup("Soviet Union", "su")
        self.assertEqual(su.iso_code, "SU")
        self.assertEqual(Country.objects.count(), 1)

    def test_code_wins_over_a_renamed_country(self):
        us = Country.lookup("United States of America", "US")
        self.assertEqual(Country.lookup("USA", "US").pk, us.pk)

    def test_empty_codes_do_not_clash(self):
        Country.lookup("Weimar Republic")
        Country.lookup("Yugoslavia")
        self.assertEqual(Country.objects.filter(iso_code="").count(), 2)

    def test_nameless_country_refused(self):
        with self.assertRaises(ValueError):
            Country.lookup("  ")


class CountryFillTests(TestCase):
    def setUp(self):
        self.film = Film.objects.create(title="Barry Lyndon", year=1975)

    def test_adds_all_to_an_empty_film(self):
        Country.fill(self.film, [("GB", "United Kingdom"), ("US", "United States of America")])
        self.assertEqual(sorted(self.film.countries.values_list("iso_code", flat=True)),
                         ["GB", "US"])

    def test_tops_up_a_film_that_has_only_the_first(self):
        self.film.countries.set([Country.lookup("United Kingdom")])
        Country.fill(self.film, [("GB", "United Kingdom"), ("US", "United States of America")])
        self.assertEqual(self.film.countries.count(), 2)

    def test_owner_country_outside_tmdb_blocks_the_fill(self):
        self.film.countries.set([Country.lookup("Ireland")])
        Country.fill(self.film, [("GB", "United Kingdom")])
        self.assertEqual(list(self.film.countries.values_list("name", flat=True)), ["Ireland"])

    def test_works_for_series(self):
        series = Series.objects.create(title="Twin Peaks", first_year=1990)
        Country.fill(series, [("US", "United States of America")])
        self.assertEqual(series.countries.get().name, "United States of America")


class CountryCsvTests(TestCase):
    def setUp(self):
        call_command("seed_genres", verbosity=0)
        self.dir = Path(tempfile.mkdtemp())

    def run_cmd(self, *args):
        call_command(*args, stdout=io.StringIO(), stderr=io.StringIO())

    def test_export_joins_and_import_splits(self):
        film = Film.objects.create(title="Barry Lyndon", year=1975)
        film.countries.set([Country.lookup("United Kingdom"), Country.lookup("United States of America")])
        out = self.dir / "out.csv"
        self.run_cmd("export_csv", "--out", str(out))
        row = next(csv.DictReader(out.open(encoding="utf-8")))
        self.assertEqual(row["country"], "United Kingdom; United States of America")

        film.countries.clear()
        self.run_cmd("import_csv", str(out))
        self.assertEqual(film.countries.count(), 2)

    def test_old_single_country_export_still_imports(self):
        path = self.dir / "old.csv"
        path.write_text("title,year,country\nMetropolis,1927,Germany\n", encoding="utf-8")
        self.run_cmd("import_csv", str(path))
        film = Film.objects.get(title="Metropolis")
        self.assertEqual(list(film.countries.values_list("name", flat=True)), ["Germany"])

    def test_empty_cell_clears(self):
        film = Film.objects.create(title="Metropolis", year=1927)
        film.countries.set([Country.lookup("Germany")])
        path = self.dir / "clear.csv"
        path.write_text(f"id,title,year,country\n{film.pk},Metropolis,1927,\n", encoding="utf-8")
        self.run_cmd("import_csv", str(path))
        self.assertEqual(film.countries.count(), 0)


class CountryPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        de, us = Country.lookup("Germany", "DE"), Country.lookup("United States of America", "US")
        Country.lookup("Japan", "JP")  # no films, no series
        for title, year, rating, countries in [
            ("Metropolis", 1927, 9, [de]),
            ("M", 1931, 7, [de]),
            ("Cabaret", 1972, None, [de, us]),
            ("Vertigo", 1958, 10, [us]),
        ]:
            Film.objects.create(title=title, year=year, rating=rating).countries.set(countries)
        Series.objects.create(title="Twin Peaks", first_year=1990).countries.set([us])
        cls.de, cls.us = de, us

    def test_table_counts_and_average(self):
        response = self.client.get("/countries/")
        self.assertEqual(response.status_code, 200)
        rows = {r["name"]: r for r in response.context["countries"]}
        self.assertEqual((rows["Germany"]["film_count"], rows["Germany"]["rated_count"]), (3, 2))
        self.assertAlmostEqual(rows["Germany"]["avg"], 8.0)
        self.assertEqual((rows["United States of America"]["film_count"],
                          rows["United States of America"]["series_count"]), (2, 1))
        self.assertAlmostEqual(rows["United States of America"]["avg"], 10.0)
        self.assertEqual(rows["Japan"]["film_count"], 0)
        self.assertIsNone(rows["Japan"]["avg"])
        # Most films first.
        self.assertEqual(response.context["countries"][0]["name"], "Germany")

    def test_film_list_filters_by_country(self):
        response = self.client.get(f"/films/?country={self.us.pk}")
        titles = sorted(f.title for f in response.context["page"])
        self.assertEqual(titles, ["Cabaret", "Vertigo"])

    def test_series_list_filters_by_country(self):
        response = self.client.get(f"/series/?country={self.de.pk}")
        self.assertEqual(list(response.context["series_list"]), [])

    def test_film_page_links_its_countries(self):
        film = Film.objects.get(title="Cabaret")
        response = self.client.get(f"/film/{film.pk}/")
        self.assertContains(response, "Countries")
        self.assertContains(response, f'href="/films/?country={self.us.pk}"')


class CountryMigrationTests(TransactionTestCase):
    """The text field's values must survive the move to the table."""

    before = [("films", "0003_series_seasons")]
    after = [("films", "0004_countries")]

    def test_text_copied_into_countries(self):
        executor = MigrationExecutor(connection)
        executor.migrate(self.before)
        old = executor.loader.project_state(self.before).apps
        OldFilm, OldSeries = old.get_model("films", "Film"), old.get_model("films", "Series")
        OldFilm.objects.create(title="Metropolis", year=1927, country="Germany")
        OldFilm.objects.create(title="M", year=1931, country="germany")
        OldFilm.objects.create(title="Bare", year=1929, country="")
        OldSeries.objects.create(title="Twin Peaks", first_year=1990,
                                 country="United States of America")

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(self.after)
        new = executor.loader.project_state(self.after).apps
        NewFilm, NewSeries = new.get_model("films", "Film"), new.get_model("films", "Series")
        NewCountry = new.get_model("films", "Country")

        self.assertEqual(sorted(NewCountry.objects.values_list("name", flat=True)),
                         ["Germany", "United States of America"])
        self.assertEqual(NewFilm.objects.get(title="M").countries.get().name, "Germany")
        self.assertEqual(NewFilm.objects.get(title="Bare").countries.count(), 0)
        self.assertEqual(NewSeries.objects.get().countries.get().name, "United States of America")

        # And back: one country per item in the text field again.
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(self.before)
        old = executor.loader.project_state(self.before).apps
        self.assertEqual(old.get_model("films", "Film").objects.get(title="Metropolis").country,
                         "Germany")

        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())
