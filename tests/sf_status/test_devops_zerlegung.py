import json

import pytest

from sf_status.devops_zerlegung import (
    EVIDENCE, Decomposition, Entry, ZerlegungError, known_ids, load_evidence, parse, save_evidence, set_id,
)

EXAMPLE = """# Zerlegung: Export fuer kunde-a
Elternteil: #4711            <!-- bestehendes Kunden-Epic, optional -->

## Feature: Export nach Buchhaltung        <!-- id: 5012 -->
Beschreibung fuer proj-a.
Zweite Zeile.

### Story: Buchungen exportieren      <!-- id: 5013 -->
Eine Story fuer kunde-a.
Bewerten: ja                          <!-- setzt FLK-bewerten -->
Akzeptanzkriterien:
- Export enthaelt alle Buchungen
- Datei ist valide

### Story: Neue Story
"""


def test_parse_example_from_spec():
    d = parse(EXAMPLE)
    assert isinstance(d, Decomposition)
    assert d.title == "Export fuer kunde-a"
    assert d.parent == 4711
    assert len(d.roots) == 1
    feat = d.roots[0]
    assert (feat.level, feat.title, feat.id, feat.line) == ("feature", "Export nach Buchhaltung", 5012, 4)
    assert feat.description == "Beschreibung fuer proj-a.\nZweite Zeile."
    assert feat.assess is False and feat.criteria == ""
    assert len(feat.children) == 2
    story, new = feat.children
    assert isinstance(story, Entry)
    assert (story.level, story.id, story.assess, story.line) == ("story", 5013, True, 8)
    assert story.description == "Eine Story fuer kunde-a."
    assert story.criteria == "- Export enthaelt alle Buchungen\n- Datei ist valide"
    assert new.id is None and new.title == "Neue Story" and new.assess is False


def test_parse_epic_hierarchy_by_word_not_hashes():
    d = parse("# Zerlegung: x\n## Epic: E\n### Feature: F\n#### Story: S\n## Feature: F2\n")
    assert d.parent is None
    assert [e.level for e in d.roots] == ["epic"]
    assert [c.title for c in d.roots[0].children] == ["F", "F2"]
    assert d.roots[0].children[0].children[0].title == "S"


@pytest.mark.parametrize("text,line,reason", [
    ("# Zerlegung: x\n## Task: a\n", 2, "unknown type"),
    ("# Zerlegung: x\n## feature: a\n", 2, "unknown type"),
    ("# Zerlegung: x\n## Story: a\n", 2, "story without feature"),
    ("# Zerlegung: x\n## Epic: e\n### Story: a\n", 3, "story without feature"),
    ("# Zerlegung: x\n## Feature: f\n### Story: s\n#### Feature: g\n", 4, "feature under story"),
    ("# Zerlegung: x\n## Feature: f <!-- id: 7 -->\n## Feature: g <!-- id: 7 -->\n", 3, "duplicate id"),
    ("# Zerlegung: x\n## Feature: f <!-- id: abc -->\n", 2, "id is not an integer"),
    ("# Zerlegung: x\n## Feature: f <!-- id: 1.5 -->\n", 2, "id is not an integer"),
    ("# Zerlegung: x\n## Feature:   <!-- id: 7 -->\n", 2, "empty title"),
    ("# Zerlegung: x\n## Feature:\n", 2, "empty title"),
    ("# Zerlegung:\n", 1, "empty title"),
    ("## Feature: f\n", 1, "missing"),
    ("# Zerlegung: x\nElternteil: 12\n", 2, "parent"),
    ("# Zerlegung: x\n## Feature: f\nBewerten: vielleicht\n", 3, "Bewerten"),
    ("# Zerlegung: x\n## Feature: f\nAkzeptanzkriterien:\n\n", 3, "empty criteria"),
    ("# Zerlegung: x\n## Feature: f\nAkzeptanzkriterien:\n### Story: s\n", 3, "empty criteria"),
    ("# Zerlegung: x\n## Feature: f\n# Other\n", 3, "heading"),
])
def test_parse_errors(text, line, reason):
    with pytest.raises(ZerlegungError) as ei:
        parse(text)
    assert ei.value.line == line
    assert reason in ei.value.reason


def test_heading_in_code_fence_is_description():
    d = parse("# Zerlegung: x\n## Feature: f\n```\n## Task: no\n```\n")
    assert d.roots[0].description == "```\n## Task: no\n```"


def test_set_id_adds_and_replaces():
    text = "# Zerlegung: x\n## Feature: f\nbody\n## Feature: g   <!-- id: 5 -->\n"
    added = set_id(text, 2, 42)
    assert added.splitlines()[1] == "## Feature: f  <!-- id: 42 -->"
    replaced = set_id(text, 4, 9)
    assert replaced.splitlines()[3] == "## Feature: g   <!-- id: 9 -->"
    assert added.endswith("\n") and added.splitlines()[0] == "# Zerlegung: x"
    assert [e.id for e in parse(set_id(added, 4, 9)).roots] == [42, 9]
    with pytest.raises(ZerlegungError):
        set_id(text, 99, 1)


def test_evidence_roundtrip(tmp_path):
    data = {"files": {"docs/zerlegung/x.md": {"5013": {"rev": 3, "revs": [2, 3],
            "written": {"title": "T"}, "parent": 5012}, "5012": {"rev": 1, "revs": [1], "written": {}, "parent": None}}}}
    save_evidence(tmp_path, data)
    assert (tmp_path / EVIDENCE).is_file()
    assert load_evidence(tmp_path) == data
    raw = (tmp_path / EVIDENCE).read_text()
    assert raw == json.dumps(data, indent=2, sort_keys=True) + "\n"
    assert not list((tmp_path / ".factory").glob("*.tmp"))
    assert known_ids(data) == {5012, 5013}


def test_evidence_missing_is_empty(tmp_path):
    assert load_evidence(tmp_path) == {"files": {}}
    assert known_ids({"files": {}}) == set()
    assert known_ids({}) == set()


@pytest.mark.parametrize("text,line", [
    ("# Zerlegung: x\n## Feature: f <!-- versteckt -->\n", 2),
    ("# Zerlegung: x\n## Feature: f <!-- x --> <!-- id: 7 -->\n", 2),
    ("# Zerlegung: x\n## Feature: f\nText <!-- versteckt -->\n", 3),
    ("# Zerlegung: x\n## Feature: f\n<!--\nmehrzeilig\n-->\n", 3),
    ("# Zerlegung: x\n## Feature: f\nAkzeptanzkriterien:\n- a <!-- x -->\n", 4),
    ("# Zerlegung: x\n## Feature: f\nAkzeptanzkriterien: a <!-- x -->\n", 3),
])
def test_other_html_comments_refused(text, line):
    with pytest.raises(ZerlegungError) as ei:
        parse(text)
    assert ei.value.line == line and "comment" in ei.value.reason


def test_id_comment_and_comments_in_fence_or_control_lines_stay_allowed():
    d = parse("# Zerlegung: x\n## Feature: f  <!-- id: 7 -->\nBewerten: ja <!-- setzt Tag -->\n```\n<!-- code -->\n```\n")
    assert d.roots[0].id == 7 and d.roots[0].assess
