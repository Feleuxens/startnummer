"""Both teams' players from a handball4all match report (Presseinformation) in PDF."""

import re
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from unicodedata import normalize

from startnummer.adapters.entrylist.names import parse_name
from startnummer.core.enums import NameOrder
from startnummer.core.interfaces import EntryList
from startnummer.core.models import Athlete

HOST = "spo.handball4all.de"
MAX_PAGES = 20
_ROW_TOLERANCE = 3  # points between the text of one row

_PDFIUM = threading.Lock()  # PDFium is not thread-safe


class UnsupportedReport(ValueError):
    """The message tells the photographer what to use instead."""


@dataclass
class _Text:
    left: float
    right: float
    middle: float
    value: str


@dataclass
class _Row:
    texts: list[_Text]

    @property
    def value(self) -> str:
        return " ".join(text.value for text in self.texts)

    def between(self, left: float, right: float) -> str:
        return " ".join(text.value for text in self.texts if left <= (text.left + text.right) / 2 < right)


def _rows(data: bytes) -> list[_Row]:
    import pypdfium2 as pdfium  # deferred: only reading a report needs it

    rows: list[_Row] = []
    with _PDFIUM:
        try:
            document = pdfium.PdfDocument(data)
        except pdfium.PdfiumError as exc:
            raise UnsupportedReport("Could not open this PDF. Download the match report again.") from exc
        try:
            if len(document) > MAX_PAGES:
                raise UnsupportedReport("This PDF is too long for a match report. Choose the report of one match.")
            for index in range(len(document)):
                page = document[index]
                text_page = page.get_textpage()
                try:
                    rows.extend(_page_rows(text_page))
                finally:
                    text_page.close()
                    page.close()
        except pdfium.PdfiumError as exc:
            raise UnsupportedReport("Could not read this PDF. Download the match report again.") from exc
        finally:
            document.close()
    return rows


def _page_rows(text_page) -> Iterator[_Row]:
    texts = []
    for index in range(text_page.count_rects()):
        left, bottom, right, top = text_page.get_rect(index)
        value = " ".join(normalize("NFC", text_page.get_text_bounded(left, bottom, right, top)).split())
        if value:
            texts.append(_Text(left, right, (bottom + top) / 2, value))
    texts.sort(key=lambda text: -text.middle)
    row: list[_Text] = []
    for text in texts:
        if row and row[0].middle - text.middle > _ROW_TOLERANCE:
            yield _Row(sorted(row, key=lambda item: item.left))
            row = []
        row.append(text)
    if row:
        yield _Row(sorted(row, key=lambda item: item.left))


def _numbers(name: str) -> tuple[str, list[str]]:
    """Split "Alex Example (4->3)" into the name and the numbers worn, in order."""
    changed = re.search(r"\s*\((\d{1,3}(?:\s*->\s*\d{1,3})+)\)$", name)
    if changed is None:
        return name, []
    return name[: changed.start()].strip(), re.findall(r"\d+", changed[1])


def parse_report(data: bytes, *, name_order: NameOrder = NameOrder.AUTO) -> EntryList:
    if not data.lstrip()[:5].startswith(b"%PDF"):
        raise UnsupportedReport("This is not a PDF match report. Use the link or PDF of one match on handball4all.")
    # Reports print the given name first; there is nothing to detect.
    order = NameOrder.GIVEN_FIRST if name_order is NameOrder.AUTO else name_order
    roster = EntryList(name_order=order, team_numbers=True)
    teams: dict[str, int] = {}
    team: str | None = None
    columns: tuple[float, float, float] | None = None  # number, name, and next column
    for row in _rows(data):
        if heading := re.match(r"(Heim|Gast):\s*(\S.*)$", row.value):
            # The heading can repeat when a team continues on the next page.
            team = heading[2].strip()
            teams.setdefault(team, 0)
            columns = None
            continue
        if row.value.startswith("Spielverlauf"):
            team = None
        if team is None:
            continue
        header = {text.value: text.left for text in row.texts}
        if {"Nr.", "Name"} <= header.keys():
            after = [left for left in header.values() if left > header["Name"]]
            columns = header["Nr."] - 5, header["Name"] - 3, min(after, default=float("inf")) - 3
            continue
        if columns is None:
            continue
        number = row.between(columns[0], columns[1])
        listed = row.between(columns[1], columns[2])
        if not number and (joined := re.match(r"(\d{1,3})\s+(\D.*)$", listed)):
            number, listed = joined.groups()  # PDFium can merge neighbouring columns
        name, worn = _numbers(listed)
        # Officials are listed under letters; "N.N." stands for an unnamed person.
        if not re.fullmatch(r"\d{1,3}", number) or not name.replace("N.N.", "").strip():
            continue
        parsed, details = parse_name(name, order)
        others = list(dict.fromkeys(value for value in worn if value != number))
        roster.athletes.append(Athlete(name=parsed, bib=number, other_bibs=others, club=team))
        roster.name_parsing.append(details)
        teams[team] += 1
    if len(teams) != 2:
        raise UnsupportedReport(
            "This PDF does not list two teams. Use a handball4all match report that contains Mannschaftslisten."
        )
    if missing := next((name for name, players in teams.items() if not players), None):
        raise UnsupportedReport(f"The report lists no players for {missing}. Try again when the report is complete.")
    roster.competition = " – ".join(teams)
    return roster
