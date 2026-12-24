"""An invented handball match report, laid out like a handball4all Presseinformation."""

REPORT_URL = "https://spo.handball4all.de/misc/sboPublicReports.php?sGID=1"
HOME = ("Example Club 2", [("1", "Kim Keeper"), ("3", "Alex Example (4->3)"), ("7", "Sam Sample"), ("17", "Jo Müller")])
GUEST = ("Sample Club", [("7", "Robin Guest"), ("20", "Toni Visitor"), ("21", "N.N. N.N."), ("22", "Chris Away")])


def pdf(pages):
    """Encode pages of (x, y, text) as a minimal PDF."""
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b""]
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    kids = []
    for texts in pages:
        content = "BT /F1 8 Tf\n"
        for x, y, text in texts:
            escaped = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
            content += f"1 0 0 1 {x} {y} Tm ({escaped}) Tj\n"
        stream = (content + "ET").encode("cp1252")
        objects.append(b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream))
        kids.append(len(objects) + 1)
        objects.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents %d 0 R "
            b"/Resources << /Font << /F1 3 0 R >> >> >>" % len(objects)
        )
    objects[1] = b"<< /Type /Pages /Count %d /Kids [%s] >>" % (len(kids), b" ".join(b"%d 0 R" % kid for kid in kids))
    data, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    table = b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    size = len(objects) + 1
    return data + b"xref\n0 %d\n0000000000 65535 f \n%strailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (
        size,
        table,
        size,
        len(data),
    )


def _team(side, team, top):
    name, players = team
    texts = [(60, top, f"{side}: {name}"), (61, top - 20, "Nr."), (80, top - 20, "Name"), (207, top - 20, "Jahrgang")]
    texts += [(290, top - 14, "Tore"), (385, top - 14, "Hinausstellungen")]
    y = top - 36
    for number, player in players:
        texts += [(62, y, number), (80, y + 1, player), (297, y, "5"), (380, y, "16:34")]
        y -= 12
    for letter, official in (("A", "Pat Official"), ("B", "N.N. N.N."), ("C", "")):
        texts += [(62, y, letter)] + ([(80, y, official)] if official else [])
        y -= 12
    return texts


def report(home=HOME, guest=GUEST, *, separate_pages=False):
    heading = [(58, 780, "Presseinformation - lang"), (58, 765, "M-XX, Spiel Nr. 123456 am 01.02.26")]
    footer = [(60, 30, "Seite 2/4")]
    cover = [*heading, (60, 700, "Heim - Gast"), (170, 700, f"{home[0]} - {guest[0]}"), (170, 688, "34:27")]
    teams = [*heading, (61, 735, "Mannschaftslisten"), *_team("Heim", home, 705)]
    away = _team("Gast", guest, 705 if separate_pages else 410)
    course = [*heading, (61, 735, "Spielverlauf"), (62, 700, "99"), (90, 700, "Tor durch Sam Sample (7, Example Cl.)")]
    middle = [teams + footer, heading + away] if separate_pages else [teams + away + footer]
    return pdf([cover, *middle, course])
