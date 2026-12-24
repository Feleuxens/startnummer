"""Every supported roster source, with the links, files, and sports it covers.

Sources share this folder because some cover several sports. Add a source here to
offer it in the import form; the first sport listed is the one its links select.
"""

from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

from startnummer.adapters.entrylist import handball4all, raceresult
from startnummer.adapters.entrylist.ergebnisse_leichtathletik_de import (
    LeichtathletikDeEntryListParser,
    UnsupportedRosterPage,
)
from startnummer.core.batch import WorkflowError
from startnummer.core.enums import NameOrder, Sport
from startnummer.core.interfaces import EntryList

Fetch = Callable[[str], bytes]


class UnreadableRoster(WorkflowError):
    """A roster problem with a message for the photographer."""


@dataclass(frozen=True)
class RosterSource:
    host: str
    sports: tuple[Sport, ...]
    link_help: str
    example_url: str
    read_link: Callable[[str, Fetch, NameOrder], EntryList]
    file_type: str | None = None  # "HTML" or "PDF"; None if saved files don't contain the roster
    file_help: str | None = None
    read_file: Callable[[bytes, NameOrder], EntryList] | None = None


def _leichtathletik_file(data: bytes, order: NameOrder) -> EntryList:
    try:
        return LeichtathletikDeEntryListParser().parse_content(data.decode("utf-8-sig"), name_order=order)
    except (UnsupportedRosterPage, UnicodeError) as exc:
        raise UnreadableRoster(
            "Use a Competitoroverview or Resultoverview page, upload its HTML, or choose No roster."
        ) from exc
    except ValueError as exc:
        raise UnreadableRoster(
            "Could not read the roster entries. Try the competition's other roster page or choose No roster."
        ) from exc


def _raceresult_link(url: str, fetch: Fetch, order: NameOrder) -> EntryList:
    try:
        return raceresult.RaceResultEvent(url, fetch).roster(name_order=order)
    except ValueError as exc:
        raise UnreadableRoster(
            "Could not read this event's lists on my.raceresult.com. Try again or choose No roster."
        ) from exc


def _handball4all_file(data: bytes, order: NameOrder) -> EntryList:
    try:
        return handball4all.parse_report(data, name_order=order)
    except handball4all.UnsupportedReport as exc:
        raise UnreadableRoster(f"{exc} Or choose No roster.") from exc


LEICHTATHLETIK = RosterSource(
    host="ergebnisse.leichtathletik.de",
    sports=(Sport.ATHLETICS, Sport.RUNNING),
    link_help="a Competitoroverview or Resultoverview from ergebnisse.leichtathletik.de",
    example_url="https://ergebnisse.leichtathletik.de/…",
    read_link=lambda url, fetch, order: _leichtathletik_file(fetch(url), order),
    file_type="HTML",
    file_help="Competitoroverview or Resultoverview from ergebnisse.leichtathletik.de",
    read_file=_leichtathletik_file,
)
RACERESULT = RosterSource(
    host=raceresult.HOST,
    sports=(Sport.RUNNING, Sport.ATHLETICS),
    link_help="an event on my.raceresult.com",
    example_url="https://my.raceresult.com/123456/",
    read_link=_raceresult_link,
)
HANDBALL4ALL = RosterSource(
    host=handball4all.HOST,
    sports=(Sport.HANDBALL,),
    link_help="a match report from spo.handball4all.de",
    example_url="https://spo.handball4all.de/misc/sboPublicReports.php?sGID=…",
    read_link=lambda url, fetch, order: _handball4all_file(fetch(url), order),
    file_type="PDF",
    file_help="Match report (Presseinformation) from handball4all",
    read_file=_handball4all_file,
)
SOURCES = (LEICHTATHLETIK, RACERESULT, HANDBALL4ALL)

_SPORT_NAMES = {Sport.ATHLETICS: "Track and field", Sport.RUNNING: "Running", Sport.HANDBALL: "Handball"}


def read_roster(
    sport: Sport, *, url: str | None = None, file: bytes | None = None, fetch: Fetch, name_order: NameOrder
) -> EntryList:
    if url is not None:
        try:
            host = urlparse(url).hostname
        except ValueError:
            host = None
        source = next((source for source in SOURCES if source.host == host), None)
        if source is None:
            # An allowed host without its own source, such as a mirror of the sport's usual one.
            source = next(source for source in SOURCES if sport in source.sports and source.read_file)
        elif sport not in source.sports:
            sports = " or ".join(_SPORT_NAMES[item] for item in source.sports)
            raise UnreadableRoster(f"This link is for {sports}. Change Sport or use another link.")
        return source.read_link(url, fetch, name_order)
    if file is None:
        return EntryList(name_order=name_order)
    source = next(source for source in SOURCES if sport in source.sports and source.read_file)
    return source.read_file(file, name_order)
