"""An invented my.raceresult.com event, answering like the public site."""

import json
from urllib.parse import parse_qs, urlparse

from startnummer.core.batch import WorkflowError

EVENT_URL = "https://my.raceresult.com/123456/home"


def table(fields, data):
    """Fields are (expression, label); the site always adds BIB and ID first."""
    names = ["BIB", "ID", *(expression for expression, _ in fields if expression != "BIB")]
    return {
        "DataFields": names,
        "list": {"Fields": [{"Expression": expression, "Label": label} for expression, label in fields]},
        "data": data,
    }


PEOPLE = [
    ('if([BIB]<4000;[BIB];"")', "Startnr."),
    ("AnzeigeName", "Name"),
    ("YEAR", "Jg."),
    ("CLUB", "Verein"),
]
RANKED = [("BIB", "Startnr."), ("AnzeigeName", "Name"), ("YEAR", "Jg."), ("CLUB", "Verein")]


class FakeEvent:
    def __init__(self, country="DE"):
        self.country = country
        self.requests = []
        self.contests = {"1": "Halbmarathon", "2": "Kinderlauf", "3": "Staffellauf"}
        self.lists = {
            "participants": {
                ("Online|Teilnehmer", "0"): table(
                    PEOPLE,
                    {
                        "#1_Halbmarathon": [
                            ["12", "1", "12", "Example, Alex", "1990", "Example Club"],
                            ["15", "2", "15", "Sample, Sam", "1985", "[img:/flag.svg]Sample &amp; Co"],
                            ["9001", "3", "", "Hidden, Kim", "1970", ""],
                        ],
                        "#2_Kinderlauf": [["40", "4", "40", "Little, Mia", "2018", ""]],
                        "#3_Staffellauf": [["201", "5", "201", "FAST Racing, ", "", ""]],
                    },
                )
            },
            "results": {
                ("Ergebnisse|MW", "1"): self.ranking(
                    "MWPl",
                    {"#1_Männlich": [("2.", "12", "Example, Alex", "1990"), ("1.", "15", "Sample, Sam", "1985")]},
                ),
                ("Ergebnisse|AK", "1"): self.ranking(
                    "AKPl",
                    {
                        "#1_Master M30": [("1.", "12", "Example, Alex", "1990")],
                        "#2_Master M40": [("DNF", "15", "Sample, Sam", "1985")],
                    },
                ),
                ("Meisterschaft|MW", "1"): self.ranking(
                    "CupMW", {"#1_Männlich": [("1.", "12", "Example, Alex", "1990")]}
                ),
                ("Ergebnisse|Mannschaft", "1"): self.ranking(
                    "MWPl", {"#1_1.///Example Club///9:99:99": [("1.", "15", "Sample, Sam", "1985")]}
                ),
                ("Ergebnisse|MW", "2"): self.ranking(
                    "MWPl", {"#1_Weiblich": [("1.", "40", "Little, Mia", "2018")]}, "Kinderlauf"
                ),
                ("Ergebnisse|Staffel", "3"): self.ranking("GesPl", [("3.", "201", "FAST Racing", "")], "Staffellauf"),
            },
        }

    @staticmethod
    def ranking(rank, groups, contest="Halbmarathon"):
        def rows(values):
            return [[bib, bib, place, name, year, ""] for place, bib, name, year in values]

        data = {key: rows(values) for key, values in groups.items()} if isinstance(groups, dict) else rows(groups)
        return table([(f"MitStatus([{rank}.p])", "Platz"), *RANKED], {f"#1_{contest}": data})

    def __call__(self, url, *, roster=False):
        self.requests.append(url)
        parsed = urlparse(url)
        assert parsed.scheme == "https" and parsed.netloc == "my.raceresult.com"
        _, event, *path = parsed.path.split("/")
        assert event == "123456"
        if path == ["home"]:
            return f'{{"startDate":"2026-05-02","address":{{"addressCountry":"{self.country}"}}}}'.encode()
        tab, action = path
        if tab not in self.lists:
            raise WorkflowError("Could not open the roster page.")
        if action == "config":
            lists = [{"Name": name, "Contest": contest, "Live": 0} for name, contest in self.lists[tab]]
            document = {
                "key": "k",
                "eventname": "Example Run 2026",
                "contests": self.contests,
                "TabConfig": {"Lists": lists},
            }
        else:
            query = {key: values[0] for key, values in parse_qs(parsed.query).items()}
            assert query["key"] == "k" and query["r"] == "all"
            document = self.lists[tab][query["listname"], query["contest"]]
        return json.dumps(document).encode()
