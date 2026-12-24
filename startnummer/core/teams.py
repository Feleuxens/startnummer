"""Decide which team's player wears a number that both teams use.

Runs after face grouping on rosters with team numbers. All reads of a face group count
together; if they still fit players of both teams, the shirt colour can point to one.
Shirt descriptions are transient, like face embeddings.
"""

from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from math import sqrt
from typing import NamedTuple

from startnummer.core.analysis_setup import DEFAULT_THRESHOLDS
from startnummer.core.entrytable import ATHLETE_AUTO, EXACT, EXACT_NAME_CONFIRMED, PARTIAL_UNIQUE, may_be_cut_off
from startnummer.core.enums import Source
from startnummer.core.interfaces import EntryList
from startnummer.core.models import Athlete, Confident, Subject

Shirt = Sequence[float]

GROUP_DISCOUNT = 0.9  # a member without its own read relies on the face match
SHIRT_COLOUR = 0.8  # enough for a caption suggestion; the photo still needs review

# Placeholders until tuned against real matches.
_MIN_PLAYERS = 3  # differently numbered players needed to learn a team's shirt
_MAX_WRONG = 0.1  # share of known players the colours may misjudge


class ColourLimits(NamedTuple):
    similarity: float = DEFAULT_THRESHOLDS.shirt_similarity  # to the team's typical shirt
    margin: float = DEFAULT_THRESHOLDS.shirt_margin  # over the other team's


_DEFAULT_LIMITS = ColourLimits()


@dataclass
class TeamSubject:
    subject: Subject
    number: str | None = None  # uncontested, confident roster number read on this person
    contested: bool = False
    shirt: Shirt | None = None


def numbers_exclude(a: str, b: str, entries: EntryList) -> bool:
    """Whether two reads cannot come from one player's shirt."""
    if a == b or any({a, b} <= athlete.numbers for athlete in entries.athletes):
        return False
    short, long = sorted((a, b), key=len)
    return not (may_be_cut_off(short, entries) and short in long)


def _similarity(a: Shirt, b: Shirt) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def _mean(shirts: Sequence[Shirt]) -> Shirt:
    total = [sum(values) for values in zip(*shirts, strict=True)]
    length = sqrt(sum(value * value for value in total))
    return [value / length for value in total] if length else total


def _team_shirt(players: Sequence[Shirt], limits: ColourLimits) -> Shirt | None:
    """The shirt most players share, leaving out the goalkeepers' different one."""
    if not players:
        return None
    typical = max(players, key=lambda shirt: sum(_similarity(shirt, other) for other in players))
    alike = [shirt for shirt in players if _similarity(shirt, typical) >= limits.similarity]
    return _mean(alike) if len(alike) >= _MIN_PLAYERS else None


def _closest(shirt: Shirt, teams: Mapping[str, Shirt], limits: ColourLimits) -> str | None:
    ranked = sorted(((_similarity(shirt, team), name) for name, team in teams.items()), reverse=True)
    if ranked[0][0] < limits.similarity or ranked[0][0] - ranked[1][0] < limits.margin:
        return None
    return ranked[0][1]


def learn_team_shirts(
    subjects: Sequence[TeamSubject], entries: EntryList, limits: ColourLimits = _DEFAULT_LIMITS
) -> dict[str, Shirt]:
    """Both teams' shirts, from players whose number only one team uses; empty if unreliable."""
    worn: dict[str, dict[str, list[Shirt]]] = {a.club: {} for a in entries.athletes if a.club}
    for item in subjects:
        if item.shirt is None or item.number is None or may_be_cut_off(item.number, entries):
            continue
        clubs = {athlete.club for athlete in entries.with_number(item.number)}
        if len(clubs) == 1 and (club := clubs.pop()):
            worn[club].setdefault(item.number, []).append(item.shirt)
    if len(worn) != 2:
        return {}
    # Average per player first, so one often photographed player does not decide.
    players = {club: [_mean(shirts) for shirts in numbers.values()] for club, numbers in worn.items()}
    teams = {club: shirt for club, shirts in players.items() if (shirt := _team_shirt(shirts, limits)) is not None}
    if len(teams) != 2:
        return {}
    # Similar kits or poor light: known players must be told apart first.
    judged = wrong = 0
    for club, shirts in players.items():
        for index, shirt in enumerate(shirts):
            own = _team_shirt(shirts[:index] + shirts[index + 1 :], limits)
            closest = _closest(shirt, teams | {club: own} if own is not None else teams, limits)
            judged += closest is not None
            wrong += closest not in (None, club)
    return teams if judged and wrong / judged <= _MAX_WRONG else {}


def _full_numbers(values: set[str]) -> set[str]:
    """Drop single digits that a longer read of the same player explains."""
    return {v for v in values if not (len(v) == 1 and any(v != other and v in other for other in values))}


def _named(members: Sequence[TeamSubject]) -> list[Athlete]:
    found: list[Athlete] = []
    for member in members:
        match = member.subject.athlete
        if match is None or match.source is not Source.ROSTER or match.confidence < EXACT_NAME_CONFIRMED:
            continue
        if not any(match.value.same_person(athlete) for athlete in found):
            found.append(match.value)
    return found


def resolve_teams(
    subjects: Mapping[Hashable, TeamSubject],
    groups: Sequence[Sequence[Hashable]],
    entries: EntryList,
    limits: ColourLimits = _DEFAULT_LIMITS,
) -> set[Hashable]:
    """Match each face group to one player; returns the subjects decided by shirt colour.

    Subjects without a face count as groups of one. Groups that still fit several players
    keep their number and stay unmatched for review.
    """
    teams = learn_team_shirts(list(subjects.values()), entries, limits)
    grouped = {key for group in groups for key in group}
    by_colour: set[Hashable] = set()
    for group in [*groups, *([key] for key in subjects if key not in grouped)]:
        members = {key: subjects[key] for key in group}
        reads = {key: member.number for key, member in members.items() if member.number}
        numbers = _full_numbers(set(reads.values()))
        if not numbers:
            continue
        candidates = [athlete for athlete in entries.athletes if numbers <= athlete.numbers]
        named = _named(list(members.values()))
        if len(named) > 1:
            continue
        if named:
            candidates = [athlete for athlete in candidates if athlete.same_person(named[0])]
        colour = False
        if len(candidates) > 1 and teams:
            votes = {_closest(m.shirt, teams, limits) for m in members.values() if m.shirt is not None} - {None}
            if len(votes) == 1:
                club = votes.pop()
                same_club = [athlete for athlete in candidates if athlete.club == club]
                colour = len(same_club) == 1
                candidates = same_club if colour else candidates
        if not candidates:
            continue
        # One glimpse of a single digit is weak; the same digit in several photos is not.
        number = next(iter(numbers))
        doubtful = (
            not named
            and len(numbers) == 1
            and may_be_cut_off(number, entries)
            and sum(value == number for value in reads.values()) < 2
        )
        for key, member in members.items():
            _assign(member, reads.get(key), numbers, candidates, colour=colour, doubtful=doubtful)
            match = member.subject.athlete
            if colour and match is not None and "shirt colour" in (match.note or ""):
                by_colour.add(key)
    return by_colour


def _assign(
    member: TeamSubject,
    read: str | None,
    numbers: set[str],
    candidates: Sequence[Athlete],
    *,
    colour: bool,
    doubtful: bool,
) -> None:
    subject = member.subject
    if member.contested or (subject.athlete is not None and subject.athlete.confidence >= ATHLETE_AUTO):
        return
    if doubtful and read is None:
        return
    direct = read in numbers
    player = candidates[0] if len(candidates) == 1 else None
    if read is None:
        # Shows why this person was matched, or which players remain to choose from.
        number = player.bib if player and player.bib in numbers else sorted(numbers)[0]
        subject.bibs.append(
            Confident(
                value=number,
                confidence=EXACT * GROUP_DISCOUNT,
                source=Source.FACE_MATCH,
                note="propagated from face match within album",
            )
        )
    if player is None:
        subject.athlete = None
        return
    confidence = EXACT if direct else EXACT * GROUP_DISCOUNT
    note = f"number {read} in the team list" if direct else "same face as a player with a readable number"
    if colour:
        confidence, note = SHIRT_COLOUR, f"number in both teams; shirt colour matches {player.club}"
    if doubtful:
        confidence, note = PARTIAL_UNIQUE, f"number {read} could be part of a longer number"
    worn = player.wearing([read] if direct else [bib.value for bib in subject.bibs])
    subject.athlete = Confident(value=worn, confidence=confidence, source=Source.ROSTER, note=note)
