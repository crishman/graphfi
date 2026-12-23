import datetime

from django.core.management import call_command
from django.test import TestCase

from films.models import Credit, Film, Genre, Person


class ViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_genres", verbosity=0)
        g = {x.slug: x for x in Genre.objects.all()}
        cls.kid = Film.objects.create(
            title="The Kid", year=1921, rating=9, watched_at=datetime.date(2026, 1, 11)
        )
        cls.kid.genres.set([g["comedy"], g["drama"]])
        cls.zorro = Film.objects.create(title="Zorro", year=1920, rating=7)
        cls.bare = Film.objects.create(title="Bare <Film> & Co", year=1929)
        cls.chaplin = Person.objects.create(name="Charlie Chaplin")
        Credit.objects.create(film=cls.kid, person=cls.chaplin, role="dir")

    def test_profile_renders(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<svg", count=5)

    def test_profile_axis_toggle(self):
        response = self.client.get("/?axis=watched")
        self.assertContains(response, "switch to release year")
        self.assertContains(response, 'href="?axis=count"')

    def test_profile_count_axis(self):
        response = self.client.get("/?axis=count")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "films per year</strong>")
        self.assertContains(response, "switch to ratings by release year")
        self.assertContains(response, "switch to watch date")
        self.assertContains(response, "1920 — 1 film, 1 rated, avg 7.0")
        self.assertContains(response, "1929 — 1 film, none rated yet")   # unrated still counts

    def test_profile_unknown_axis_falls_back_to_release_year(self):
        response = self.client.get("/?axis=bogus")
        self.assertContains(response, "switch to watch date")
        self.assertContains(response, "switch to films per year")

    def test_film_list_and_filters(self):
        self.assertContains(self.client.get("/films/"), "The Kid")
        response = self.client.get("/films/?year=1920")
        self.assertContains(response, "Zorro")
        self.assertNotContains(response, "The Kid")
        response = self.client.get("/films/?genre=comedy")
        self.assertContains(response, "The Kid")
        self.assertNotContains(response, "Zorro")
        response = self.client.get("/films/?unrated=1")
        self.assertContains(response, "Bare")
        self.assertNotContains(response, "Zorro")
        response = self.client.get("/films/?q=zor")
        self.assertContains(response, "Zorro")

    def test_film_list_sorting(self):
        response = self.client.get("/films/?sort=rating")
        body = response.content.decode()
        self.assertLess(body.index("Zorro"), body.index("The Kid"))

    def test_film_detail_with_unsafe_title(self):
        response = self.client.get(f"/film/{self.bare.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Bare &lt;Film&gt; &amp; Co")

    def test_film_detail_same_year_block(self):
        Film.objects.create(title="Way Down East", year=1920)
        response = self.client.get(f"/film/{self.zorro.pk}/")
        self.assertContains(response, "Way Down East")

    def test_film_detail_404(self):
        self.assertEqual(self.client.get("/film/99999/").status_code, 404)

    def test_people_role_tabs(self):
        response = self.client.get("/people/?role=dir")
        self.assertContains(response, "Charlie Chaplin")
        self.assertEqual(self.client.get("/people/?role=hack").status_code, 404)

    def test_people_form_tabs_for_sliced_roles(self):
        # The Kid has no runtime, so it is a feature; the default view is
        # the features table and the other two forms are one click away.
        response = self.client.get("/people/?role=dir")
        self.assertContains(response, "Directors — features")
        self.assertContains(response, "?role=dir&amp;form=short")
        self.assertContains(response, "?role=dir&amp;form=animation")
        response = self.client.get("/people/?role=dir&form=short")
        self.assertContains(response, "Directors — shorts")
        self.assertNotContains(response, "Charlie Chaplin")
        self.assertEqual(self.client.get("/people/?role=dir&form=epic").status_code, 404)

    def test_people_unsliced_roles_ignore_form(self):
        response = self.client.get("/people/?role=comp&form=epic")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h2>Composers</h2>", html=False)
        self.assertNotContains(response, "form-nav")

    def test_profile_links_other_forms_for_sliced_roles_only(self):
        Credit.objects.create(film=self.kid, person=self.chaplin, role="comp")
        response = self.client.get("/")
        self.assertContains(response, "/people/?role=dir&amp;form=short")
        self.assertContains(response, "/people/?role=dir&amp;form=animation")
        self.assertContains(response, 'href="/people/?role=comp"')
        self.assertNotContains(response, "/people/?role=comp&amp;form=")

    def test_people_feature_cast_split_shorts_not(self):
        edna = Person.objects.create(name="Edna Purviance", gender=Person.Gender.FEMALE)
        extra = Person.objects.create(name="Unknown Extra")
        Credit.objects.create(film=self.kid, person=edna, role="act")
        Credit.objects.create(film=self.kid, person=extra, role="act")
        response = self.client.get("/people/?role=act")
        self.assertContains(response, "Actors — features")
        self.assertContains(response, "Actresses — features")
        self.assertContains(response, "Edna Purviance")
        self.assertContains(response, "In neither table — 1 people")
        self.assertContains(response, "Unknown Extra")
        response = self.client.get("/people/?role=act&form=short")
        self.assertContains(response, "Actors — shorts")
        self.assertNotContains(response, "Actresses")
        self.assertNotContains(response, "In neither table")
        response = self.client.get("/people/?role=dir")
        self.assertNotContains(response, "Actresses")
        self.assertNotContains(response, "In neither table")

    def test_profile_shows_actresses_block(self):
        edna = Person.objects.create(name="Edna Purviance", gender=Person.Gender.FEMALE)
        Credit.objects.create(film=self.kid, person=edna, role="act")
        response = self.client.get("/")
        self.assertContains(response, ">Actresses</a>", html=False)
        self.assertContains(response, "Edna Purviance")

    def test_person_detail_actress_heading(self):
        edna = Person.objects.create(name="Edna Purviance", gender=Person.Gender.FEMALE)
        Credit.objects.create(film=self.kid, person=edna, role="act")
        self.assertContains(self.client.get(f"/person/{edna.pk}/"), "As actress")

    def test_people_below_threshold_shown_open_when_no_ranked(self):
        # Chaplin has one rated film — below the default threshold of 3 —
        # so the ranked table is empty and the rest list must be visible.
        response = self.client.get("/people/?role=dir")
        self.assertContains(response, "<details open>", html=False)
        self.assertContains(response, "everyone so far is in the list below")

    def test_profile_shows_below_threshold_people(self):
        response = self.client.get("/")
        self.assertContains(response, "still below the ranking threshold")
        self.assertContains(response, "Charlie Chaplin")

    def test_person_detail(self):
        response = self.client.get(f"/person/{self.chaplin.pk}/")
        self.assertContains(response, "The Kid")

    def test_empty_database_renders_everywhere(self):
        Credit.objects.all().delete()
        Person.objects.all().delete()
        Film.objects.all().delete()
        for url in ("/", "/?axis=watched", "/?axis=count", "/films/", "/people/", "/add/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)


class RateFilmTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.film = Film.objects.create(title="The General", year=1926)

    def test_widget_shown_to_everyone(self):
        """The card widget is open, like /add/ — the site has no accounts."""
        response = self.client.get(f"/film/{self.film.pk}/")
        self.assertContains(response, "rate-form")
        self.assertContains(response, 'name="rating" value="10"')

    def test_rating_saved_with_default_date(self):
        response = self.client.post(f"/film/{self.film.pk}/rate/", {"rating": "9"})
        self.assertEqual(response.status_code, 302)
        self.film.refresh_from_db()
        self.assertEqual(self.film.rating, 9)
        self.assertIsNotNone(self.film.watched_at)

    def test_rating_saved_with_explicit_date(self):
        self.client.post(f"/film/{self.film.pk}/rate/",
                         {"rating": "7", "watched_at": "2026-08-10"})
        self.film.refresh_from_db()
        self.assertEqual(self.film.rating, 7)
        self.assertEqual(str(self.film.watched_at), "2026-08-10")

    def test_keep_updates_date_only(self):
        Film.objects.filter(pk=self.film.pk).update(rating=8)
        self.client.post(f"/film/{self.film.pk}/rate/",
                         {"rating": "keep", "watched_at": "2026-08-01"})
        self.film.refresh_from_db()
        self.assertEqual(self.film.rating, 8)
        self.assertEqual(str(self.film.watched_at), "2026-08-01")

    def test_clear_removes_rating_keeps_date(self):
        import datetime

        Film.objects.filter(pk=self.film.pk).update(
            rating=8, watched_at=datetime.date(2026, 8, 1))
        self.client.post(f"/film/{self.film.pk}/rate/", {"rating": "clear"})
        self.film.refresh_from_db()
        self.assertIsNone(self.film.rating)
        self.assertEqual(str(self.film.watched_at), "2026-08-01")

    def test_garbage_rating_ignored(self):
        for raw in ("0", "11", "9.5", "ten"):
            self.client.post(f"/film/{self.film.pk}/rate/", {"rating": raw})
        self.film.refresh_from_db()
        self.assertIsNone(self.film.rating)

    def test_day_first_date_format_accepted(self):
        self.client.post(f"/film/{self.film.pk}/rate/",
                         {"rating": "keep", "watched_at": "20.08.2026"})
        self.film.refresh_from_db()
        self.assertEqual(str(self.film.watched_at), "2026-08-20")

    def test_bad_date_reports_error_but_saves_rating(self):
        response = self.client.post(
            f"/film/{self.film.pk}/rate/",
            {"rating": "6", "watched_at": "not-a-date"}, follow=True,
        )
        self.film.refresh_from_db()
        self.assertEqual(self.film.rating, 6)
        self.assertContains(response, "Could not read the date")

    def test_save_shows_confirmation_message(self):
        response = self.client.post(
            f"/film/{self.film.pk}/rate/", {"rating": "8"}, follow=True,
        )
        self.assertContains(response, "rating 8, watched")


class BulkAddViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_genres", verbosity=0)

    def test_get_form(self):
        self.assertEqual(self.client.get("/add/").status_code, 200)

    def test_preview_shows_statuses_without_saving(self):
        response = self.client.post(
            "/add/", {"text": "Nosferatu | 1922 | 8", "action": "preview"}
        )
        self.assertContains(response, "new")
        self.assertEqual(Film.objects.count(), 0)

    def test_save_applies_and_redirects(self):
        response = self.client.post(
            "/add/", {"text": "Nosferatu | 1922 | 8 | | horror", "action": "save"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Film.objects.count(), 1)

    def test_broken_text_reports_lines_and_saves_nothing(self):
        text = "Good | 1922\nbroken\nAlso Good | 1923 | 99"
        response = self.client.post("/add/", {"text": text, "action": "save"})
        self.assertEqual(response.status_code, 200)  # stays on the page
        self.assertContains(response, "line 2")
        self.assertContains(response, "line 3")
        self.assertEqual(Film.objects.count(), 0)
