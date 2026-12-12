import pytest

from sf_status import devops_guard, devops_map

DE = """## Verst\u00e4ndnis
Der Fehler tritt beim Speichern auf.

## L\u00f6sungsweg
Validierung vor dem Speichern erg\u00e4nzen.

## Risiken
Betrifft Ticket T-12 und Version 1.4.0.

## Aufwand
Aufwand: M
"""

EN = """## Understanding
Saving fails.

## Approach
Validate before saving.

## Risks
None known.

## Effort
Effort: L
"""


@pytest.mark.parametrize("text", [
    "siehe D-12", "siehe d 12", "Frage Q-3", "Punkt F-7", "in planning/TICKETS.md", "in planning\\RELEASES.md",
    "dauert 3,5 h", "dauert 3.5 Stunden", "dauert 2 PT", "mit opus erledigt", "kostet 0,40 USD",
    "siehe \uff24\u30fc12".replace("\u30fc", "-"), "dauert \uff13 h", "kostet $5", "3 hours", "2 Tage",
])
def test_internals_blocked(text):
    assert devops_guard.check_internals(text), text


@pytest.mark.parametrize("text", ["Ticket T-12", "Ticketnummer 7", "Version 1.4.0", "Aufwand: M", "Die Datei ist gut"])
def test_internals_harmless(text):
    assert devops_guard.check_internals(text) == []


def test_assessment_structure():
    assert devops_guard.check_assessment(DE, "de") == []
    assert devops_guard.check_assessment(EN, "en") == []
    assert devops_guard.check_assessment(DE.replace("## Risiken\nBetrifft Ticket T-12 und Version 1.4.0.\n\n", ""), "de")
    swapped = DE.replace("## Verst\u00e4ndnis", "## X").replace("## L\u00f6sungsweg", "## Verst\u00e4ndnis").replace("## X", "## L\u00f6sungsweg")
    assert devops_guard.check_assessment(swapped, "de")
    assert devops_guard.check_assessment(DE.replace("Aufwand: M", "Aufwand: XXL"), "de")
    assert devops_guard.check_assessment(DE.replace("Aufwand: M", "Aufwand: 4h"), "de")
    assert devops_guard.check_assessment(DE.replace("Aufwand: M", ""), "de")
    assert devops_guard.check_assessment(DE.replace("Aufwand: M", "Aufwand: M\nAufwand: S"), "de")
    assert devops_guard.check_assessment("Vorwort\n" + DE, "de")


def test_language_must_match():
    reasons = devops_guard.check_assessment(EN, "de")
    assert reasons and "language" in reasons[0]


def test_render_round_trip_and_escape():
    for text, lang, size in ((DE, "de", "M"), (EN, "en", "L")):
        html = devops_guard.render_comment(text, lang)
        assert "Agenten der FLK" in html
        has, effort = devops_map.assessment([{"text": html, "createdDate": "2026-12-12"}])
        assert has and effort == size
    html = devops_guard.render_comment(DE.replace("Der Fehler", "Ein <script>x</script> & Fehler"), "de")
    assert "<script>" not in html and "&lt;script&gt;" in html and "&amp;" in html
