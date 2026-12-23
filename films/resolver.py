"""TMDB + Wikidata metadata resolution.

Deliberately Django-free: the module is testable and reusable on its own.
It returns dataclasses, not models — turning them into database rows is
the `resolve` command's job.

Legal constraints baked in: images are never downloaded, only CDN URLs are
passed along; metadata comes from the TMDB API and Wikidata only.
"""

import re
import time
from dataclasses import dataclass, field
from datetime import date

import requests

from .genres import MAX_GENRES_PER_FILM, TMDB_GENRE_MAP, TMDB_TV_GENRE_MAP

TMDB_API = "https://api.themoviedb.org/3"
TMDB_IMAGES = "https://image.tmdb.org/t/p"
WIKIDATA_SPARQL = "https://query.wikidata.org/sparql"
USER_AGENT = "graphfi/1.0 (personal film journal)"
TIMEOUT = 15

# TMDB crew job names -> our role slugs (same values as Credit.Role).
CREW_JOBS = {
    "Director": "dir",
    "Original Music Composer": "comp",
    "Music": "comp",
    "Director of Photography": "dop",
    "Screenplay": "writ",
    "Writer": "writ",
}
CAST_LIMIT = 12

# TMDB person gender codes worth keeping (female, male, non-binary); 0 is
# TMDB's "not set". Same values as Person.Gender.
TMDB_GENDERS = {1, 2, 3}

# Endings of TMDB birthplaces that are not TMDB country names but name one
# without doubt. Historical states TMDB has no code for ("Russian Empire",
# "Austria-Hungary", "German Empire") are deliberately absent: mapping them
# onto a present-day country would put a birth somewhere it did not happen.
PLACE_COUNTRY_ALIASES = {
    "usa": "US", "u.s.a": "US", "us": "US", "u.s": "US", "united states": "US",
    "uk": "GB", "u.k": "GB", "great britain": "GB", "england": "GB",
    "scotland": "GB", "wales": "GB", "northern ireland": "GB",
    "ussr": "SU", "u.s.s.r": "SU",
}

# Wikidata properties -> role slugs, for the post-TMDB fill-in.
WIKIDATA_ROLES = {
    "P57": "dir",
    "P344": "dop",
    "P86": "comp",
    "P58": "writ",
}


class ResolverError(Exception):
    pass


@dataclass
class PersonData:
    name: str
    original_name: str = ""
    tmdb_id: int | None = None
    wikidata_id: str = ""
    photo_url: str = ""
    gender: int | None = None


@dataclass
class PersonDetails:
    """What TMDB's own page for a person adds to what a film's credits
    carry: when and where they were born, and when they died."""
    tmdb_id: int
    birth_date: date | None = None
    death_date: date | None = None
    place_of_birth: str = ""


@dataclass
class CreditData:
    person: PersonData
    role: str
    character: str = ""
    billing: int | None = None
    episodes: int | None = None


@dataclass
class Candidate:
    tmdb_id: int
    title: str
    original_title: str
    year: int | None


@dataclass
class FilmData:
    tmdb_id: int
    title: str
    original_title: str = ""
    year: int | None = None
    imdb_id: str = ""
    poster_url: str = ""
    runtime: int | None = None
    countries: list = field(default_factory=list)  # (ISO code, name) pairs
    genre_slugs: list = field(default_factory=list)
    credits: list = field(default_factory=list)


@dataclass
class SeasonInfo:
    number: int
    name: str = ""
    year: int | None = None
    episode_count: int | None = None
    poster_url: str = ""


@dataclass
class SeriesData:
    tmdb_id: int
    title: str
    original_title: str = ""
    first_year: int | None = None
    last_year: int | None = None
    tv_type: str = ""
    imdb_id: str = ""
    wikidata_id: str = ""
    poster_url: str = ""
    countries: list = field(default_factory=list)  # (ISO code, name) pairs
    genre_slugs: list = field(default_factory=list)
    seasons: list = field(default_factory=list)
    creators: list = field(default_factory=list)


def _tmdb_get(path, api_key, **params):
    if not api_key:
        raise ResolverError("TMDB_API_KEY is empty — set it in the environment.")
    params["api_key"] = api_key
    try:
        response = requests.get(
            f"{TMDB_API}{path}",
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        return response.json()
    except requests.HTTPError as exc:
        # The request URL carries the API key, and requests puts the URL
        # into its messages, so neither the message nor the chained
        # exception may travel: say what failed, from the path and status.
        status = exc.response.status_code if exc.response is not None else "?"
        raise ResolverError(f"TMDB request failed: HTTP {status} for {path}") from None
    except requests.RequestException as exc:
        raise ResolverError(f"TMDB request failed: {type(exc).__name__} for {path}") from None


def _release_year(release_date):
    if release_date and len(release_date) >= 4 and release_date[:4].isdigit():
        return int(release_date[:4])
    return None


def search_movie(title, year, api_key):
    payload = _tmdb_get("/search/movie", api_key, query=title, year=year or "")
    return [
        Candidate(
            tmdb_id=hit["id"],
            title=hit.get("title", ""),
            original_title=hit.get("original_title", ""),
            year=_release_year(hit.get("release_date")),
        )
        for hit in payload.get("results", [])
    ]


def _genre_slugs(genres, mapping):
    slugs = []
    for genre in genres:
        slug = mapping.get(genre.get("id"))
        if slug and slug not in slugs:
            slugs.append(slug)
    return slugs[:MAX_GENRES_PER_FILM]


def _countries(payload):
    """Every production country TMDB lists, in its order, as
    (ISO 3166-1 code, name) pairs; nameless entries are dropped."""
    pairs = []
    for country in payload.get("production_countries") or []:
        name = (country.get("name") or "").strip()
        if name:
            pairs.append(((country.get("iso_3166_1") or "").strip().upper(), name))
    return pairs


def film_from_payload(payload):
    """Builds FilmData from a /movie/{id}?append_to_response=credits
    payload. Pure function — the network-free part, tested separately."""
    genre_slugs = _genre_slugs(payload.get("genres", []), TMDB_GENRE_MAP)

    poster_path = payload.get("poster_path")

    credits = []
    seen = set()
    cast = sorted(payload.get("credits", {}).get("cast", []), key=lambda c: c.get("order", 0))
    for member in cast[:CAST_LIMIT]:
        person = _person_from_tmdb(member)
        credits.append(
            CreditData(person, "act", character=member.get("character", "") or "",
                       billing=member.get("order"))
        )
        seen.add((person.tmdb_id, "act"))
    for member in payload.get("credits", {}).get("crew", []):
        role = CREW_JOBS.get(member.get("job", ""))
        if role is None or (member.get("id"), role) in seen:
            continue
        seen.add((member.get("id"), role))
        credits.append(CreditData(_person_from_tmdb(member), role))

    return FilmData(
        tmdb_id=payload["id"],
        title=payload.get("title", ""),
        original_title=payload.get("original_title", "") or "",
        year=_release_year(payload.get("release_date")),
        imdb_id=payload.get("imdb_id") or "",
        poster_url=f"{TMDB_IMAGES}/w342{poster_path}" if poster_path else "",
        runtime=payload.get("runtime") or None,
        countries=_countries(payload),
        genre_slugs=genre_slugs,
        credits=credits,
    )


def _person_from_tmdb(member):
    profile_path = member.get("profile_path")
    gender = member.get("gender")
    return PersonData(
        name=member.get("name", ""),
        original_name=member.get("original_name", "") or "",
        tmdb_id=member.get("id"),
        photo_url=f"{TMDB_IMAGES}/w185{profile_path}" if profile_path else "",
        gender=gender if gender in TMDB_GENDERS else None,
    )


def fetch_movie(tmdb_id, api_key):
    payload = _tmdb_get(f"/movie/{tmdb_id}", api_key, append_to_response="credits")
    return film_from_payload(payload)


def _date(value):
    try:
        return date.fromisoformat(value) if value else None
    except (TypeError, ValueError):
        return None


def _place(value):
    """TMDB birthplaces are free text, with stray spaces (" Vienna, Austria")."""
    parts = [part.strip() for part in (value or "").split(",")]
    return ", ".join(part for part in parts if part)


def person_from_payload(payload):
    return PersonDetails(
        tmdb_id=payload["id"],
        birth_date=_date(payload.get("birthday")),
        death_date=_date(payload.get("deathday")),
        place_of_birth=_place(payload.get("place_of_birth")),
    )


def fetch_person(tmdb_id, api_key):
    return person_from_payload(_tmdb_get(f"/person/{tmdb_id}", api_key))


def fetch_country_names(api_key):
    """TMDB's country list as {ISO code: English name} — the same names its
    production countries use, so a birth country and a production country
    meet in one Country row."""
    payload = _tmdb_get("/configuration/countries", api_key)
    return {c["iso_3166_1"]: c["english_name"] for c in payload
            if c.get("iso_3166_1") and c.get("english_name")}


def place_ending(place):
    """The last part of a birthplace, without bracketed notes or a final
    full stop: "Kiev, Russian Empire [now Ukraine]" -> "Russian Empire"."""
    place = re.sub(r"[\[(].*?[\])]", "", place or "")
    parts = [part.strip() for part in place.split(",") if part.strip()]
    return parts[-1].rstrip(".").strip() if parts else ""


def birth_country(place, country_names):
    """(ISO code, TMDB name) for the country a birthplace ends with, or None
    when the ending is not a country TMDB knows — a historical state, a
    city given alone, a typo. Nothing is guessed."""
    ending = place_ending(place).lower()
    if not ending:
        return None
    by_name = {name.lower(): code for code, name in country_names.items()}
    code = by_name.get(ending) or PLACE_COUNTRY_ALIASES.get(ending)
    if code and code in country_names:
        return code, country_names[code]
    return None


def search_tv(title, year, api_key):
    payload = _tmdb_get("/search/tv", api_key, query=title, first_air_date_year=year or "")
    return [
        Candidate(
            tmdb_id=hit["id"],
            title=hit.get("name", ""),
            original_title=hit.get("original_name", ""),
            year=_release_year(hit.get("first_air_date")),
        )
        for hit in payload.get("results", [])
    ]


def series_from_payload(payload):
    """Builds SeriesData from a /tv/{id}?append_to_response=external_ids
    payload. Season 0 is TMDB's "Specials" — a grab bag with meaningless
    dates — and is left out. Pure function, tested separately."""
    poster_path = payload.get("poster_path")
    external = payload.get("external_ids") or {}
    seasons = []
    for season in payload.get("seasons", []):
        number = season.get("season_number")
        if not number:
            continue
        season_poster = season.get("poster_path")
        seasons.append(SeasonInfo(
            number=number,
            name=season.get("name", "") or "",
            year=_release_year(season.get("air_date")),
            episode_count=season.get("episode_count") or None,
            poster_url=f"{TMDB_IMAGES}/w342{season_poster}" if season_poster else "",
        ))
    return SeriesData(
        tmdb_id=payload["id"],
        title=payload.get("name", ""),
        original_title=payload.get("original_name", "") or "",
        first_year=_release_year(payload.get("first_air_date")),
        last_year=_release_year(payload.get("last_air_date")),
        tv_type=payload.get("type", "") or "",
        imdb_id=external.get("imdb_id") or "",
        wikidata_id=external.get("wikidata_id") or "",
        poster_url=f"{TMDB_IMAGES}/w342{poster_path}" if poster_path else "",
        countries=_countries(payload),
        genre_slugs=_genre_slugs(payload.get("genres", []), TMDB_TV_GENRE_MAP),
        seasons=seasons,
        creators=[_person_from_tmdb(member) for member in payload.get("created_by", [])],
    )


def season_credits_from_payload(payload, episode_count=None):
    """Regular cast and directors of one season, from a
    /tv/{id}/season/{n}/aggregate_credits payload.

    A season's cast list is everyone who ever walked through it (The
    Twilight Zone's first season lists 357), so only people in at least
    half of the season's episodes count as its cast: that leaves I Love
    Lucy its four stars and The Twilight Zone its host. Every episode
    director counts, with the number of episodes kept. Pure function."""
    cast = payload.get("cast", [])
    if not episode_count:
        episode_count = max((m.get("total_episode_count") or 0 for m in cast), default=0)
    threshold = max(1, episode_count / 2)

    credits = []
    for member in sorted(cast, key=lambda m: m.get("order", 0)):
        episodes = member.get("total_episode_count") or 0
        if episodes < threshold:
            continue
        roles = member.get("roles") or []
        main = max(roles, key=lambda r: r.get("episode_count") or 0) if roles else {}
        credits.append(CreditData(
            _person_from_tmdb(member), "act", character=main.get("character", "") or "",
            billing=member.get("order"), episodes=episodes,
        ))
    seen = set()
    for member in payload.get("crew", []):
        episodes = sum(job.get("episode_count") or 0
                       for job in member.get("jobs", []) if job.get("job") == "Director")
        if not episodes or member.get("id") in seen:
            continue
        seen.add(member.get("id"))
        credits.append(CreditData(_person_from_tmdb(member), "dir", episodes=episodes))
    return credits


def fetch_series(tmdb_id, api_key):
    payload = _tmdb_get(f"/tv/{tmdb_id}", api_key, append_to_response="external_ids")
    return series_from_payload(payload)


def fetch_season_credits(tmdb_id, number, episode_count, api_key):
    payload = _tmdb_get(f"/tv/{tmdb_id}/season/{number}/aggregate_credits", api_key)
    return season_credits_from_payload(payload, episode_count)


def _wikidata_query(imdb_id):
    unions = "\n    UNION ".join(
        f'{{ ?film wdt:{prop} ?person . BIND("{role}" AS ?role) }}'
        for prop, role in WIKIDATA_ROLES.items()
    )
    return f"""
SELECT ?role ?person ?personLabel WHERE {{
  ?film wdt:P345 "{imdb_id}" .
  {unions}
  SERVICE wikibase:label {{ bd:serviceParam wikibase:language "en" . }}
}}"""


def wikidata_credits(imdb_id):
    """Credits from Wikidata by IMDb id, grouped by role slug.

    For 1920s–1950s cinema TMDB routinely has no cinematographer or
    composer; one SPARQL query fills those in. The caller passes only the
    roles TMDB did not provide.
    """
    if not imdb_id:
        return {}
    # Be polite to the public endpoint: pause before the request, send an
    # identifying User-Agent.
    time.sleep(1)
    try:
        response = requests.get(
            WIKIDATA_SPARQL,
            params={"query": _wikidata_query(imdb_id), "format": "json"},
            headers={"User-Agent": USER_AGENT},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ResolverError(f"Wikidata request failed: {exc}") from exc
    return parse_wikidata_response(payload)


def parse_wikidata_response(payload):
    """Pure part of wikidata_credits, tested separately."""
    by_role = {}
    seen = set()
    for binding in payload.get("results", {}).get("bindings", []):
        role = binding.get("role", {}).get("value", "")
        uri = binding.get("person", {}).get("value", "")
        name = binding.get("personLabel", {}).get("value", "")
        qid = uri.rsplit("/", 1)[-1] if uri else ""
        if role not in WIKIDATA_ROLES.values() or not name or (qid, role) in seen:
            continue
        # A bare Q-id label means Wikidata has no readable name — skip.
        if name == qid:
            continue
        seen.add((qid, role))
        by_role.setdefault(role, []).append(PersonData(name=name, wikidata_id=qid))
    return by_role
