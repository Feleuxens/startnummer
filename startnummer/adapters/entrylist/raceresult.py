"""Competition rosters and results from public my.raceresult.com events.

The event page loads its lists as JSON. That interface is undocumented and every
organizer configures their own columns, so columns are found by expression and
label instead of position.
"""

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from html import unescape
from typing import Any
from urllib.parse import urlencode, urlparse

from startnummer.adapters.entrylist.names import parse_name
from startnummer.core.batch import WorkflowError
from startnummer.core.enums import NameOrder
from startnummer.core.interfaces import EntryList, RosterName
from startnummer.core.models import Athlete, Placing, Race, RankingKind

HOST = "my.raceresult.com"
MAX_LISTS = 40  # requests for one tab of an event

_MALE = {"männlich", "männer", "male", "men", "herren", "m"}
_FEMALE = {"weiblich", "frauen", "female", "women", "damen", "w", "f"}
_CHILD_AGE = 16
_CHILD_RACE = r"kids|kinder|children|schüler|bambini"


def event_id(url: str) -> str | None:
    """The event in a my.raceresult.com link, whichever tab it opens."""
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https") or parsed.hostname != HOST:
            return None
    except ValueError:
        return None
    match = re.match(r"^/(\d{1,12})(?:/|$)", parsed.path)
    return match[1] if match else None


def is_raceresult(url: str | None) -> bool:
    try:
        return bool(url) and urlparse(url.strip()).hostname == HOST
    except ValueError:
        return False


@dataclass
class EventResults:
    placings: list[Placing] = field(default_factory=list)
    country: str | None = None


@dataclass
class _Row:
    groups: tuple[str, ...]
    values: list[Any]


class _Table:
    """One published list, with its columns located."""

    def __init__(self, document: dict[str, Any]) -> None:
        self.fields = [str(name) for name in document["DataFields"]]
        self.shown = [
            (str(item.get("Expression") or ""), _text(item.get("Label")))
            for item in (document.get("list") or {}).get("Fields") or []
        ]
        self.rows = list(_rows(document.get("data") or {}))
        self.bib = self._column(r"^\[?(Display)?BIB\]?$|\[BIB\]", r"^(start-?(nr|nummer)|stnr|bib|plate|nr|no)\b")
        self.name = self._column(
            r"^\[?(AnzeigeName|DisplayName|FLNAME|LFNAME)\]?$|LASTNAME.*FIRSTNAME|FIRSTNAME.*LASTNAME",
            r"^(name|athlet|teilnehmer|participant)",
        )
        self.last = self._column(r"^\[?LASTNAME\]?$")
        self.first = self._column(r"^\[?FIRSTNAME\]?$")
        self.club = self._column(r"^\[?(CLUB|VEREIN)\]?$", r"^(verein|club)")
        self.year = self._column(r"^\[?YEAR\]?$", r"^(jg|jahrgang|yob|year)")
        self.contest = self._column(r"^\[?CONTEST\.?NAME")
        self.age_group = self._column(r"^\[?AGEGROUP1?\.NAME\]?$")
        self.gender = self._column(r"^\[?(GeschlechtMW|SEX|GENDER)")
        self.rank = self._column(r"Pl\.p|rank|platz|place", r"^(platz|pl|plc|place|rank|rang|pos)\b")
        # Internal columns identify a person even where the organizer hides the bib.
        self.person = next((self.fields.index(name) for name in ("ID", "BIB") if name in self.fields), None)

    def _column(self, expression: str, label: str | None = None) -> int | None:
        for pattern, part in ((expression, 0), (label, 1)):
            for item in self.shown if pattern else ():
                if re.search(pattern, item[part], re.I) and item[0] in self.fields:
                    return self.fields.index(item[0])
        return None

    def expression(self, column: int) -> str:
        return self.fields[column]

    def value(self, row: _Row, column: int | None) -> str:
        return _text(row.values[column]) if column is not None and column < len(row.values) else ""

    def name_order(self, source: str) -> NameOrder:
        """The order the organizer's name field states, which beats guessing."""
        if self.name is None or "," in source:
            return NameOrder.AUTO
        if re.search(r"FIRSTNAME.*LASTNAME|\bFLNAME", self.fields[self.name], re.I):
            return NameOrder.GIVEN_FIRST
        if re.search(r"LASTNAME.*FIRSTNAME|\bLFNAME", self.fields[self.name], re.I):
            return NameOrder.SURNAME_FIRST
        return NameOrder.AUTO

    def person_name(self, row: _Row) -> str:
        if self.name is not None:
            return self.value(row, self.name)
        last, first = self.value(row, self.last), self.value(row, self.first)
        return f"{last}, {first}" if last and first else last or first


def _text(value: Any) -> str:
    text = re.sub(r"\[img:[^\]]*\]|<[^>]*>", " ", str(value if value is not None else ""))
    return " ".join(unescape(text).split())


def _rows(data: Any, groups: tuple[str, ...] = ()) -> Iterator[_Row]:
    if isinstance(data, dict):
        for key, value in data.items():
            yield from _rows(value, (*groups, _text(re.sub(r"^#\d+_", "", str(key)))))
    elif isinstance(data, list):
        for values in data:
            if isinstance(values, list):
                yield _Row(groups, values)


def _ranking_kind(expression: str, groups: tuple[str, ...]) -> RankingKind | None:
    """What a rank counts, from its organizer-chosen field name or else its grouping."""
    if re.search(r"MW|gender|sex|geschl", expression, re.I):
        return RankingKind.GENDER
    if re.search(r"AK|age|\bAG", expression, re.I):
        return RankingKind.AGE_GROUP
    if re.search(r"ges|overall|total", expression, re.I):
        return RankingKind.OVERALL
    if not groups:
        return RankingKind.OVERALL
    if groups[-1].casefold() in _MALE | _FEMALE:
        return RankingKind.GENDER
    return RankingKind.AGE_GROUP if re.search(r"[UMWF]\s?\d{2}\b", groups[-1], re.I) else None


def _gender(text: str) -> str | None:
    key = text.casefold()
    return "men" if key in _MALE else "women" if key in _FEMALE else None


class RaceResultEvent:
    def __init__(self, url: str, fetch: Callable[[str], bytes]) -> None:
        identifier = event_id(url)
        if identifier is None:
            raise WorkflowError(
                "Use the link of one my.raceresult.com event, such as https://my.raceresult.com/123456/"
            )
        self._base = f"https://{HOST}/{identifier}"
        self._fetch = fetch

    def _json(self, path: str) -> dict[str, Any]:
        document = json.loads(self._fetch(f"{self._base}/{path}").decode("utf-8-sig"))
        if not isinstance(document, dict):
            raise ValueError("Malformed raceresult response")
        return document

    def _tables(self, tab: str, config: dict[str, Any], only: set[str] | None = None) -> Iterator[tuple[str, _Table]]:
        """Each published list of a tab with the contest it is limited to."""
        lists = (config.get("TabConfig") or {}).get("Lists") or []
        if only is not None:
            lists = [i for i in lists if str(i.get("Contest") or "0") == "0" or f"contest-{i['Contest']}" in only]
        for item in lists[:MAX_LISTS]:
            contest = str(item.get("Contest") or "0")
            query = urlencode(
                {"key": config["key"], "listname": item["Name"], "page": tab, "contest": contest, "r": "all", "l": 0}
            )
            yield contest, _Table(self._json(f"{tab}/list?{query}"))

    @staticmethod
    def _races(config: dict[str, Any]) -> list[Race]:
        contests = config.get("contests") or {}
        return [Race(id=f"contest-{key}", source_name=_text(name)) for key, name in contests.items() if _text(name)]

    @staticmethod
    def _race(contest: str, table: _Table, row: _Row, races: list[Race]) -> str | None:
        if contest != "0":
            return f"contest-{contest}"
        names = {race.source_name.casefold(): race.id for race in races}
        candidates = (table.value(row, table.contest), *row.groups)
        found = next((names[name.casefold()] for name in candidates if name.casefold() in names), None)
        return found or (races[0].id if len(races) == 1 else None)

    def roster(self, *, name_order: NameOrder = NameOrder.AUTO) -> EntryList:
        """Read the participant lists, then the results of races they leave out."""
        roster = EntryList(name_order=name_order)
        people: dict[str, tuple[Athlete, str]] = {}
        problem: Exception | None = None
        for tab in ("participants", "results"):
            entered = {race for athlete in roster.athletes for race in athlete.entered_events}
            missing = {race.id for race in roster.races} - entered
            has_bibs = any(athlete.bib for athlete in roster.athletes)
            if has_bibs and not missing:
                break
            if roster.athletes and not has_bibs:
                # Entries can be published before bibs are assigned; results are the better source.
                fallback, roster, people = roster, EntryList(name_order=name_order), {}
            else:
                fallback = None
            try:
                self._read(tab, roster, people, missing if has_bibs else None)
            except (WorkflowError, ValueError, KeyError, TypeError, AttributeError) as exc:
                # Organizers can switch off either tab.
                problem = problem or exc
            if fallback is not None and not any(athlete.bib for athlete in roster.athletes):
                roster = fallback
        if not roster.athletes and problem is not None:
            if isinstance(problem, WorkflowError | ValueError):
                raise problem
            raise ValueError("Malformed raceresult lists") from problem
        return roster

    def _read(self, tab: str, roster: EntryList, people: dict[str, tuple[Athlete, str]], only: set[str] | None) -> None:
        """Add a tab's people to the roster, optionally from some races only."""
        config = self._json(f"{tab}/config?lang=en")
        roster.races = races = self._races(config)
        roster.competition = _text(config.get("eventname")) or None
        for contest, table in self._tables(tab, config, only):
            for row in table.rows:
                source = table.person_name(row)
                key = table.value(row, table.person)
                if not source.strip(", ") or not key:
                    continue
                race = self._race(contest, table, row, races)
                if only is not None and race not in only:
                    continue
                if key in people:
                    athlete, known = people[key]
                    if known.casefold() != source.strip(", ").casefold():
                        # Team rankings can show the team in place of a runner.
                        continue
                else:
                    year = table.value(row, table.year)
                    if source.endswith(",") or (table.name is None and table.first is None):
                        # A relay team is entered as a surname without a given name.
                        name = source.strip(", ")
                        details = RosterName(source_name=name, order=NameOrder.AS_WRITTEN)
                    else:
                        order = roster.name_order
                        if order is NameOrder.AUTO:
                            order = table.name_order(source)
                        name, details = parse_name(source, order)
                    athlete = Athlete(
                        name=name,
                        bib=table.value(row, table.bib) or None,
                        club=table.value(row, table.club) or None,
                        year_birth=int(year) if re.fullmatch(r"(19|20)\d{2}", year) else None,
                    )
                    people[key] = athlete, source.strip(", ")
                    roster.athletes.append(athlete)
                    roster.name_parsing.append(details)
                if race and race not in athlete.entered_events:
                    athlete.entered_events.append(race)

    def results(self) -> EventResults:
        """Read each race's gender, age-group, and overall ranking."""
        year, country = self._event_details()
        config = self._json("results/config?lang=en")
        races = self._races(config)
        rankings: dict[tuple[str, RankingKind], str] = {}
        placings: dict[tuple[str, str, RankingKind], Placing] = {}
        birth_years: dict[str, list[int]] = {}
        for contest, table in self._tables("results", config):
            if table.rank is None or table.bib is None:
                continue
            expression = table.expression(table.rank)
            for row in table.rows:
                race = self._race(contest, table, row, races)
                bib = table.value(row, table.bib)
                rank = re.fullmatch(r"([1-9]\d{0,5})\.?", table.value(row, table.rank))
                names = {item.source_name.casefold() for item in races}
                groups = tuple(group for group in row.groups if group.casefold() not in names)
                # Team rankings carry the team and its time in the group title.
                if not race or not bib or rank is None or any("///" in group for group in groups):
                    continue
                kind = _ranking_kind(expression, groups)
                # A race can rank a championship separately. Keep its first, general ranking.
                if kind is None or rankings.setdefault((race, kind), expression) != expression:
                    continue
                last = groups[-1] if groups else ""
                category = ""
                if kind is RankingKind.GENDER:
                    category = _gender(last) or _gender(table.value(row, table.gender)) or ""
                elif kind is RankingKind.AGE_GROUP:
                    category = last or table.value(row, table.age_group)
                    category = _gender(category) or category
                if kind is not RankingKind.OVERALL and not category:
                    continue
                birth = table.value(row, table.year)
                if re.fullmatch(r"(19|20)\d{2}", birth):
                    birth_years.setdefault(race, []).append(int(birth))
                placing = Placing(bib=bib, race=race, kind=kind, rank=int(rank[1]), category=category)
                placings.setdefault((bib, race, kind), placing)
        for placing in placings.values():
            births = birth_years.get(placing.race)
            title = next((race.source_name for race in races if race.id == placing.race), "")
            young = bool(year and births and year - min(births) < _CHILD_AGE)
            if young or re.search(_CHILD_RACE, title, re.I):
                placing.category = {"men": "boys", "women": "girls"}.get(placing.category, placing.category)
        return EventResults(list(placings.values()), country)

    def _event_details(self) -> tuple[int | None, str | None]:
        """The year and country from the event page; both are optional."""
        try:
            page = self._fetch(f"{self._base}/home").decode("utf-8", errors="replace")
        except WorkflowError:
            return None, None
        year = re.search(r'"startDate"\s*:\s*"(\d{4})-', page)
        country = re.search(r'"addressCountry"\s*:\s*"([A-Za-z]{2})"', page)
        return int(year[1]) if year else None, country[1].upper() if country else None


__all__ = ["EventResults", "RaceResultEvent", "event_id", "is_raceresult"]
