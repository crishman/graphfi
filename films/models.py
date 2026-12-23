from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

from .genres import MAX_GENRES_PER_FILM


class Genre(models.Model):
    slug = models.SlugField("slug", unique=True)
    label = models.CharField("label", max_length=100)
    order = models.PositiveSmallIntegerField("order", default=0)

    class Meta:
        ordering = ["order", "slug"]
        verbose_name = "genre"
        verbose_name_plural = "genres"

    def __str__(self):
        return self.label


class Country(models.Model):
    """A production country. The name is what TMDB calls it ("United
    States of America", "Soviet Union"); the code is TMDB's ISO 3166-1
    alpha-2, empty for countries typed in by hand until a resolver run
    brings it."""

    name = models.CharField("name", max_length=100, unique=True)
    iso_code = models.CharField("ISO 3166-1 code", max_length=2, blank=True)

    class Meta:
        ordering = ["name"]
        constraints = [
            models.UniqueConstraint(
                fields=["iso_code"], condition=~models.Q(iso_code=""),
                name="unique_country_iso_code",
            ),
        ]
        verbose_name = "country"
        verbose_name_plural = "countries"

    def __str__(self):
        return self.name

    @classmethod
    def lookup(cls, name, iso_code=""):
        """The one country for this name and code, created if new. A code
        wins over a name; a known name without a code learns it here."""
        name, iso_code = name.strip(), iso_code.strip().upper()
        country = None
        if iso_code:
            country = cls.objects.filter(iso_code=iso_code).first()
        if country is None and name:
            country = cls.objects.filter(name__iexact=name).first()
        if country is None:
            if not name:
                raise ValueError("A country needs a name.")
            return cls.objects.create(name=name, iso_code=iso_code)
        if iso_code and not country.iso_code:
            country.iso_code = iso_code
            country.save(update_fields=["iso_code"])
        return country

    @classmethod
    def fill(cls, item, pairs):
        """Give a film or series the countries TMDB lists, as (code, name)
        pairs. The resolver never wins over the owner: if the item already
        carries a country TMDB does not list, nothing is touched. Otherwise
        the missing ones are added — so a film migrated with only its first
        country gets the co-producers on the next resolve."""
        if not pairs:
            return
        wanted = [cls.lookup(name, code) for code, name in pairs]
        have = set(item.countries.values_list("pk", flat=True))
        if have - {c.pk for c in wanted}:
            return
        item.countries.add(*[c for c in wanted if c.pk not in have])


class Person(models.Model):
    # TMDB's own codes, so the resolver stores what it gets unchanged.
    # TMDB's 0, "not set", is kept as empty.
    class Gender(models.IntegerChoices):
        FEMALE = 1, "Female"
        MALE = 2, "Male"
        NON_BINARY = 3, "Non-binary"

    name = models.CharField("name", max_length=200)
    original_name = models.CharField("original name", max_length=200, blank=True)
    tmdb_id = models.IntegerField("TMDB id", null=True, blank=True, unique=True)
    wikidata_id = models.CharField("Wikidata id", max_length=32, blank=True)
    # A link to the TMDB CDN, never a downloaded file — licensing requirement.
    photo_url = models.URLField("photo URL", blank=True)
    birth_date = models.DateField("birth date", null=True, blank=True)
    death_date = models.DateField("death date", null=True, blank=True)
    # TMDB's free text, kept as given: "Piqua, Kansas, USA".
    birth_place = models.CharField("birthplace", max_length=300, blank=True)
    # The country the birthplace ends with, when TMDB knows it as a country;
    # empty for historical states ("Russian Empire") until set by hand.
    birth_country = models.ForeignKey(
        Country, verbose_name="birth country", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="people_born",
    )
    gender = models.PositiveSmallIntegerField(
        "gender", choices=Gender.choices, null=True, blank=True,
        help_text="From TMDB; empty = not recorded there.",
    )

    class Meta:
        ordering = ["name"]
        verbose_name = "person"
        verbose_name_plural = "people"

    def __str__(self):
        return self.name

    @property
    def age_at_death(self):
        if not (self.birth_date and self.death_date):
            return None
        born, died = self.birth_date, self.death_date
        return died.year - born.year - ((died.month, died.day) < (born.month, born.day))


class Film(models.Model):
    title = models.CharField("title", max_length=300)
    original_title = models.CharField("original title", max_length=300, blank=True)
    year = models.IntegerField("release year", db_index=True)
    tmdb_id = models.IntegerField("TMDB id", null=True, blank=True, unique=True)
    imdb_id = models.CharField("IMDb id", max_length=16, blank=True)
    wikidata_id = models.CharField("Wikidata id", max_length=32, blank=True)
    # A link to the TMDB CDN, never a downloaded file — licensing requirement.
    poster_url = models.URLField("poster URL", blank=True)
    runtime = models.PositiveIntegerField("runtime, min", null=True, blank=True)
    countries = models.ManyToManyField(Country, verbose_name="countries", blank=True,
                                       related_name="films")
    rating = models.PositiveSmallIntegerField(
        "rating",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(10)],
        help_text="Whole numbers 1–10, empty = not watched yet.",
    )
    watched_at = models.DateField("watched on", null=True, blank=True, db_index=True)
    note = models.TextField("note", blank=True)
    genres = models.ManyToManyField(Genre, verbose_name="genres", blank=True, related_name="films")

    class Meta:
        ordering = ["-year", "title"]
        constraints = [
            models.UniqueConstraint(fields=["title", "year"], name="unique_film_title_year"),
        ]
        verbose_name = "film"
        verbose_name_plural = "films"

    def __str__(self):
        return f"{self.title} ({self.year})"

    def clean(self):
        # The genre limit lives in form validation and here, not in the
        # schema: M2M rows are written after save, so the database cannot
        # enforce it.
        if self.pk and self.genres.count() > MAX_GENRES_PER_FILM:
            raise ValidationError(
                {"genres": f"No more than {MAX_GENRES_PER_FILM} genres per film."}
            )


class Credit(models.Model):
    class Role(models.TextChoices):
        DIRECTOR = "dir", "Director"
        ACTOR = "act", "Actor"
        COMPOSER = "comp", "Composer"
        CINEMATOGRAPHER = "dop", "Cinematographer"
        WRITER = "writ", "Writer"

    film = models.ForeignKey(
        Film, verbose_name="film", on_delete=models.CASCADE, related_name="credits"
    )
    person = models.ForeignKey(
        Person, verbose_name="person", on_delete=models.CASCADE, related_name="credits"
    )
    role = models.CharField("role", max_length=4, choices=Role.choices)
    character = models.CharField("character", max_length=200, blank=True)
    billing = models.PositiveSmallIntegerField("billing order", null=True, blank=True)

    class Meta:
        ordering = ["billing", "id"]
        constraints = [
            models.UniqueConstraint(fields=["film", "person", "role"], name="unique_credit"),
        ]
        indexes = [
            models.Index(fields=["person", "role"]),
            models.Index(fields=["role"]),
        ]
        verbose_name = "credit"
        verbose_name_plural = "credits"

    def __str__(self):
        return f"{self.person} — {self.get_role_display()} — {self.film}"


# TV lives beside the films, never inside them: no film query can pick up a
# season by accident. People and genres are shared.


class Series(models.Model):
    title = models.CharField("title", max_length=300)
    original_title = models.CharField("original title", max_length=300, blank=True)
    first_year = models.IntegerField("first aired", db_index=True)
    last_year = models.IntegerField("last aired", null=True, blank=True)
    tmdb_id = models.IntegerField("TMDB id", null=True, blank=True, unique=True)
    imdb_id = models.CharField("IMDb id", max_length=16, blank=True)
    wikidata_id = models.CharField("Wikidata id", max_length=32, blank=True)
    tv_type = models.CharField("TMDB type", max_length=40, blank=True,
                               help_text="Scripted, Miniseries, … as TMDB has it.")
    # A link to the TMDB CDN, never a downloaded file — licensing requirement.
    poster_url = models.URLField("poster URL", blank=True)
    countries = models.ManyToManyField(Country, verbose_name="countries", blank=True,
                                       related_name="series")
    note = models.TextField("note", blank=True)
    genres = models.ManyToManyField(Genre, verbose_name="genres", blank=True, related_name="series")

    class Meta:
        ordering = ["-first_year", "title"]
        constraints = [
            models.UniqueConstraint(fields=["title", "first_year"], name="unique_series_title_year"),
        ]
        verbose_name = "series"
        verbose_name_plural = "series"

    def __str__(self):
        return f"{self.title} ({self.first_year})"

    def clean(self):
        if self.pk and self.genres.count() > MAX_GENRES_PER_FILM:
            raise ValidationError(
                {"genres": f"No more than {MAX_GENRES_PER_FILM} genres per series."}
            )


class Season(models.Model):
    """The rated unit of TV: a season has its own air year, so it sits on
    the timeline where it aired — Twin Peaks' third season in 2017, not
    in 1990. A series' rating is the average of its rated seasons and is
    never stored."""

    series = models.ForeignKey(
        Series, verbose_name="series", on_delete=models.CASCADE, related_name="seasons"
    )
    number = models.PositiveSmallIntegerField("season")
    name = models.CharField("name", max_length=200, blank=True)
    year = models.IntegerField("aired", null=True, blank=True, db_index=True)
    episode_count = models.PositiveSmallIntegerField("episodes", null=True, blank=True)
    # A link to the TMDB CDN, never a downloaded file — licensing requirement.
    poster_url = models.URLField("poster URL", blank=True)
    rating = models.PositiveSmallIntegerField(
        "rating",
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(10)],
        help_text="Whole numbers 1–10, empty = not watched yet.",
    )
    watched_at = models.DateField("watched on", null=True, blank=True, db_index=True)
    note = models.TextField("note", blank=True)

    class Meta:
        ordering = ["series", "number"]
        constraints = [
            models.UniqueConstraint(fields=["series", "number"], name="unique_season"),
        ]
        verbose_name = "season"
        verbose_name_plural = "seasons"

    def __str__(self):
        return f"{self.series.title} — season {self.number}"


class SeasonCredit(models.Model):
    # Same values as Credit.Role where the role exists on both sides, so
    # labels and people tables line up. Creator is TV's own.
    class Role(models.TextChoices):
        DIRECTOR = "dir", "Director"
        ACTOR = "act", "Actor"
        CREATOR = "crea", "Creator"

    season = models.ForeignKey(
        Season, verbose_name="season", on_delete=models.CASCADE, related_name="credits"
    )
    person = models.ForeignKey(
        Person, verbose_name="person", on_delete=models.CASCADE, related_name="season_credits"
    )
    role = models.CharField("role", max_length=4, choices=Role.choices)
    character = models.CharField("character", max_length=200, blank=True)
    episodes = models.PositiveSmallIntegerField("episodes", null=True, blank=True)
    billing = models.PositiveSmallIntegerField("billing order", null=True, blank=True)

    class Meta:
        ordering = ["billing", "id"]
        constraints = [
            models.UniqueConstraint(fields=["season", "person", "role"], name="unique_season_credit"),
        ]
        indexes = [models.Index(fields=["person", "role"])]
        verbose_name = "season credit"
        verbose_name_plural = "season credits"

    def __str__(self):
        return f"{self.person} — {self.get_role_display()} — {self.season}"
