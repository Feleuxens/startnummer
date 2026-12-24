"""Rosters and rankings from organizer-configured raceresult lists."""

import pytest

from startnummer.adapters.entrylist.raceresult import RaceResultEvent, event_id
from startnummer.core.batch import WorkflowError
from startnummer.core.enums import NameOrder
from startnummer.core.models import RankingKind
from tests.raceresult_fixture import EVENT_URL, FakeEvent, table


def roster(event, **options):
    return RaceResultEvent(EVENT_URL, event).roster(**options)


def placings(event):
    return {(p.bib, p.kind.value): (p.rank, p.category) for p in RaceResultEvent(EVENT_URL, event).results().placings}


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://my.raceresult.com/123456/home", "123456"),
        ("https://my.raceresult.com/123456/results?lang=de#0_ABC", "123456"),
        (" http://my.raceresult.com/123456 ", "123456"),
        ("https://my.raceresult.com/", None),
        ("https://my.raceresult.com/events/123456", None),
        ("https://my.raceresult.com.example.test/123456/home", None),
        ("https://example.test/123456/home", None),
        ("file://my.raceresult.com/123456", None),
        ("https://[broken/123456", None),
    ],
)
def test_event_links(url, expected):
    assert event_id(url) == expected


def test_participants_keep_displayed_bibs_races_and_teams():
    event = FakeEvent()
    result = roster(event)
    assert result.competition == "Example Run 2026"
    assert [(race.id, race.source_name) for race in result.races] == [
        ("contest-1", "Halbmarathon"),
        ("contest-2", "Kinderlauf"),
        ("contest-3", "Staffellauf"),
    ]
    alex, sam, hidden, mia, team = result.athletes
    assert (alex.name, alex.bib, alex.club, alex.year_birth) == ("Alex Example", "12", "Example Club", 1990)
    assert sam.club == "Sample & Co"
    assert hidden.bib is None  # the organizer shows no number for this person
    assert alex.entered_events == ["contest-1"] and mia.entered_events == ["contest-2"]
    assert (team.name, team.bib, team.entered_events) == ("FAST Racing", "201", ["contest-3"])
    assert not any("/results/" in url for url in event.requests)
    assert len(result.name_parsing) == len(result.athletes)


def test_results_fill_races_without_participants():
    event = FakeEvent()
    people = event.lists["participants"]["Online|Teilnehmer", "0"]["data"]
    del people["#2_Kinderlauf"]
    result = roster(event)
    assert [a.name for a in result.athletes if a.entered_events == ["contest-2"]] == ["Mia Little"]
    assert [a.name for a in result.athletes].count("Alex Example") == 1
    # Lists limited to other races are not requested.
    assert sum("/results/list" in url for url in event.requests) == 1


def test_results_replace_participants_published_before_bibs():
    event = FakeEvent()
    event.lists["participants"] = {
        ("Entries", "0"): table([("AnzeigeName", "Name")], {"#1_Halbmarathon": [["9", "1", "Example, Alex"]]})
    }
    result = roster(event)
    assert {a.bib for a in result.athletes} == {"12", "15", "40", "201"}
    del event.lists["results"]
    assert [(a.name, a.bib) for a in roster(event).athletes] == [("Alex Example", None)]


def test_a_missing_participants_tab_uses_results_and_repeated_people_merge():
    event = FakeEvent()
    del event.lists["participants"]
    result = roster(event)
    assert sorted(a.bib for a in result.athletes) == ["12", "15", "201", "40"]


def test_unavailable_event_and_malformed_lists_are_errors():
    event = FakeEvent()
    event.lists = {}
    with pytest.raises(WorkflowError):
        roster(event)
    with pytest.raises(ValueError):
        roster(lambda url: b"<html>")
    assert roster(lambda url: b"{}").athletes == []


def test_columns_are_found_in_any_order_and_state_the_name_order():
    event = FakeEvent()
    fields = [("CONTEST.NAME", "Race"), ('[FIRSTNAME] & " " & [LASTNAME]', "Name"), ("DisplayBib", "Plate")]
    event.lists["participants"] = {
        ("All", "0"): table(fields, [["7", "1", "Halbmarathon", "Alex Example", "A7"]]),
    }
    event.contests = {"1": "Halbmarathon"}
    result = roster(event)
    athlete = result.athletes[0]
    assert (athlete.name, athlete.bib, athlete.entered_events) == ("Alex Example", "A7", ["contest-1"])
    assert not result.name_parsing[0].needs_review
    assert roster(event, name_order=NameOrder.SURNAME_FIRST).athletes[0].name == "Example Alex"


def test_rankings_by_gender_age_group_and_overall():
    event = FakeEvent()
    assert placings(event) == {
        ("12", "gender"): (2, "men"),  # not the first place of the separate championship
        ("15", "gender"): (1, "men"),  # nor of the team ranking
        ("12", "age_group"): (1, "Master M30"),
        ("40", "gender"): (1, "girls"),
        ("201", "overall"): (3, ""),
    }


def test_rank_without_a_known_group_is_not_guessed():
    event = FakeEvent()
    event.lists["results"] = {
        ("List", "1"): event.ranking("RANK7", {"#1_Company Cup": [("1.", "12", "Example, Alex", "1990")]})
    }
    assert placings(event) == {}
    event.lists["results"] = {("List", "1"): event.ranking("RANK7", [("1.", "12", "Example, Alex", "1990")])}
    assert placings(event) == {("12", RankingKind.OVERALL.value): (1, "")}


def test_childrens_races_are_recognized_by_name_or_age():
    event = FakeEvent()
    event.lists["results"] = {
        ("MW", "1"): event.ranking("MWPl", {"#1_Weiblich": [("1.", "40", "Little, Mia", "2018")]}, "Halbmarathon"),
        ("MW", "2"): event.ranking("MWPl", {"#1_Männlich": [("1.", "41", "Older, Ben", "2009")]}, "Kinderlauf"),
    }
    assert placings(event) == {("40", "gender"): (1, "girls"), ("41", "gender"): (1, "boys")}


def test_country_is_optional():
    assert RaceResultEvent(EVENT_URL, FakeEvent("at")).results().country == "AT"
    assert RaceResultEvent(EVENT_URL, FakeEvent("")).results().country is None
