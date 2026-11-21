from collections import Counter

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q

from films import resolver
from films.models import Country, Person


class Command(BaseCommand):
    help = (
        "Fill in people's birth date, death date, birthplace and birth country "
        "from TMDB: one request per person with a TMDB id and one of those "
        "still empty. Fills empty fields only — what the owner set stays."
    )

    def add_arguments(self, parser):
        parser.add_argument("--limit", type=int, default=0,
                            help="Stop after this many people (0 = all).")

    def handle(self, *args, **options):
        api_key = settings.TMDB_API_KEY
        if not api_key:
            raise CommandError("TMDB_API_KEY is empty — set it in the environment.")
        try:
            country_names = resolver.fetch_country_names(api_key)
        except resolver.ResolverError as exc:
            raise CommandError(str(exc))

        people = (Person.objects.filter(tmdb_id__isnull=False)
                  .filter(Q(birth_date__isnull=True) | Q(death_date__isnull=True)
                          | Q(birth_place="") | Q(birth_country__isnull=True))
                  .order_by("pk"))
        if options["limit"]:
            people = people[:options["limit"]]
        total = len(people)

        filled, failed = Counter(), 0
        unmatched = Counter()
        for n, person in enumerate(people, 1):
            if n % 250 == 0:
                self.stderr.write(f"… {n}/{total}")
            try:
                details = resolver.fetch_person(person.tmdb_id, api_key)
            except resolver.ResolverError as exc:
                self.stderr.write(self.style.ERROR(f"{person} ({person.tmdb_id}): {exc}"))
                failed += 1
                continue
            changed = []
            if person.birth_date is None and details.birth_date:
                person.birth_date = details.birth_date
                changed.append("birth_date")
            if person.death_date is None and details.death_date:
                person.death_date = details.death_date
                changed.append("death_date")
            if not person.birth_place and details.place_of_birth:
                person.birth_place = details.place_of_birth
                changed.append("birth_place")
            # The country follows the birthplace on record, the owner's if
            # they typed one, so the two never disagree.
            if person.birth_country_id is None and person.birth_place:
                found = resolver.birth_country(person.birth_place, country_names)
                if found:
                    code, name = found
                    person.birth_country = Country.lookup(name, code)
                    changed.append("birth_country")
                else:
                    unmatched[resolver.place_ending(person.birth_place)] += 1
            if changed:
                person.save(update_fields=changed)
                filled.update(changed)

        self.stdout.write(self.style.SUCCESS(
            f"Checked {total} people: birth dates {filled['birth_date']}, death dates "
            f"{filled['death_date']}, birthplaces {filled['birth_place']}, birth countries "
            f"{filled['birth_country']}{f'; {failed} failed' if failed else ''}."
        ))
        if unmatched:
            listed = ", ".join(f"{ending or '(blank)'} ({count})"
                               for ending, count in unmatched.most_common(20))
            self.stdout.write(f"Birthplaces with no country TMDB knows: {listed}")
