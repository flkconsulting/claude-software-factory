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
    "siehe \uff24-12", "dauert \uff13 h", "kostet $5", "3 hours",
    "siehe D-12.", "siehe D\u201312", "D\u201412", "D\u201012", "D\u221212", "D\u200b-12", "D\\-12", "(Q-3)",
    "dauert 1h30", "2h30m", "ca. 2 weeks", "dauert 2 Tage", "Aufwand ca. 3 Tage", "~2d", "takes 3 days", "5 min",
    "unter planning/", "planning/tickets", "12.000 Tokens", "token usage hoch", "input tokens",
    "| Aufgabe | Stunden |\n| --- | --- |\n| A | 3 |", "| Task | PT |\n|---|---|\n| A | 2,5 |",
])
def test_internals_blocked(text):
    assert devops_guard.check_internals(text), text


@pytest.mark.parametrize("text", ["Ticket T-12", "Ticketnummer 7", "Version 1.4.0", "Aufwand: M", "Die Datei ist gut",
    "Access token expired", "Q3 Release", "F5 dr\u00fccken", "d3", "3D-Ansicht", "Sprint planning / review",
    "30 days retention", "Frist 10 Tage", "Sprint planning/review", "| Aufgabe | Status |\n| --- | --- |\n| A | 3 |",
    "Version 1.4.0."])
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


def test_render_normalizes_like_check():
    full = DE.replace("Aufwand: M", "Aufwand： M")
    assert devops_guard.check_assessment(full, "de") == []
    has, effort = devops_map.assessment([{"text": devops_guard.render_comment(full, "de")}])
    assert has and effort == "M"


def test_check_file_internals():
    from sf_status.devops_guard import check_file_internals
    for bad in ("3,5 PT", "1.200 €", "40 USD", "| Task | Std |\n| - | - |\n| a | 4 |",
                "effort 2 days", "approx. 3 weeks", "20 tokens"):
        assert check_file_internals(bad), bad
    for ok in ("D-12", "Sonnet", "docs/plan.md"):
        assert check_file_internals(ok) == [], ok


def test_file_rules_names_exist():
    from sf_status.devops_guard import _FILE_RULES, _INTERNAL_RULES
    known = {name for name, _ in _INTERNAL_RULES}
    assert [n for n in _FILE_RULES if n not in known] == []
