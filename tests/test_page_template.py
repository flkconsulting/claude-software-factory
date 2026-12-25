import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HTML = (ROOT / "templates" / "page" / "index.html").read_text(encoding="utf-8")


def test_template_uses_only_schema_collections():
    used = set(re.findall(r'(?:collection|doc)\("([a-z]+)(?:/[a-z]*)?"', HTML))
    assert used == {"board", "strands", "questions", "tasks", "notices", "reviews", "approvals", "messages"}
    assert {"board/state", "board/tomorrow", "board/machines"} <= set(re.findall(r'doc\("(board/[a-z]+)"\)', HTML))


def test_template_writes_only_page_fields():
    written = set(re.findall(r"\.update\(\{\s*([a-z_]+)", HTML))
    assert written == {"answer", "done", "dismissed", "decision", "message"}


def test_template_has_no_source_names():
    # source schema terms only; real names are caught by scripts/blocklist_check.py
    for word in ("straenge", "aufgaben", "abnahme", "mitteilungen"):
        assert word not in HTML, word


def test_template_is_self_contained_and_https_only():
    assert "<script src" not in HTML and '<link rel="stylesheet"' not in HTML and "http://" not in HTML
    assert 'lang="de"' in HTML and "<title>Software Factory</title>" in HTML


def test_template_filters_open_and_shows_decision_buttons():
    for needle in ('where("open", "==", true)', "Freigeben", "Ablehnen", "Passt so",
                   "Anmerkungen senden", "Wegklicken", "Erledigt"):
        assert needle in HTML
    assert HTML.count('where("open", "==", true)') == 3  # approvals: decided ones stay with their result


def test_template_german_ui_texts_are_escaped_not_literal():
    # umlauts are written as entities / \u escapes (tracked-file rule); the rendered text is German
    assert not re.search(r"[\u00e4\u00f6\u00fc\u00c4\u00d6\u00dc\u00df]", HTML)
    for needle in ("Nur auf claude.ai mit Daten", "Bild wird geladen", "Gesendet \u2013 der Strang korrigiert",
                   "h\\u00e4ngt", "sp\\u00e4ter", "Hilfsagenten: "):
        assert needle in HTML, needle


def test_template_reads_page_fields_only():
    for needle in ("board/state", "board/tomorrow", "waiting_for", "link_text", "asset_id", "/_blob/"):
        assert needle in HTML, needle


def test_template_ignores_page_fields_older_than_the_request():
    # a re-asked question or re-requested approval shows its input again; the server writes `since`
    assert "const aktuell = (at, since) =>" in HTML
    for needle in ("aktuell(x.answered_at, x.since)", "aktuell(a.decision.at, a.since)"):
        assert needle in HTML, needle


def test_template_uses_no_browser_dialogs():
    # the claude.ai viewer frame refuses alert, confirm and prompt: confirm() returns false at once
    assert not re.search(r"\b(?:alert|confirm|prompt)\(", HTML)
    assert "Wirklich freigeben?" in HTML


def test_template_renders_host_cards_from_board_state():
    # one dark card per host, built from board/state.hosts, drawn before the strand list
    for needle in ("zustand.state.hosts", "zeichneHosts", 'id="hosts"', "Werkbank nicht erreichbar",
                   "keine Starts, wartet", "min_free_gb", "free_gb", "total_gb"):
        assert needle in HTML, needle
    assert HTML.index('id="hosts"') < HTML.index('id="wellen"')
    assert "hostMarke" in HTML and "s.host" in HTML and "s.unreachable" in HTML
    assert "innerHTML" not in HTML


def test_template_no_external_loads_still():
    assert not re.search(r'(?:src|href)\s*=\s*["\']?https?:', HTML)
    assert "@import" not in HTML and "url(http" not in HTML


def test_template_without_hosts_unchanged_structure():
    # the hosts block is hidden until board/state carries hosts; the card is drawn only for a non-empty list
    assert re.search(r'<section[^>]*id="hosts"[^>]*hidden', HTML)
    assert "Array.isArray(h) && h.length" in HTML
    assert "zeichneHosts();" in HTML.split("function alles()")[1].split("\n")[0]


def test_template_reads_board_machines():
    assert 'db.doc("board/machines")' in HTML
    assert 'id="maschinen"' in HTML and "Was l&auml;uft wo" in HTML
    assert HTML.index('id="maschinen"') < HTML.index('id="hosts"')


def test_template_falls_back_without_machines():
    # Abnahme 7: without board/machines the view stays hidden and the old hosts card is unchanged
    assert re.search(r'<section[^>]*id="maschinen"[^>]*hidden', HTML)
    handler = HTML.split('db.doc("board/machines")')[1].split("\n")[0]
    assert "s.exists" in handler
    zeichne = HTML.split("function zeichneMaschinen()")[1].split("\nfunction ")[0]
    assert "hidden = false" in zeichne and "hosts" in zeichne and "hidden = true" in zeichne
    assert "zeichneMaschinen();" in HTML.split("function alles()")[1].split("\n")[0]


def test_template_detail_dialog_has_lane_and_close():
    assert 'id="strang-detail"' in HTML and "<dialog" in HTML
    for needle in ("Schlie\\u00dfen", "Tests", "Bearbeiten", "Lesen", "Warten", "Leerlauf", "System und Sonstiges"):
        assert needle in HTML, needle
    for letter in ('"T"', '"E"', '"L"', '"W"'):
        assert letter in HTML, letter
    assert "showModal" in HTML and "focus()" in HTML


def test_template_no_stop_button():
    assert "anhalten" not in HTML.lower()


def test_template_dialog_focus_survives_redraw():
    # every snapshot rebuilds the buttons; focus goes back to the button found again by strand key
    assert "letzterSchluessel" in HTML and "letzterKnopf" not in HTML
    assert "b.dataset.strang = key(r)" in HTML
    assert "b.dataset.strang === letzterSchluessel" in HTML
    assert "if (!iso) return null;" in HTML


def test_template_recommendation_names_question_id_and_keeps_text():
    assert '"Einverstanden mit der Empfehlung" + (x.id ? " zu Frage " + x.id : "") + ": " + x.recommendation' in HTML
    assert '"Einverstanden mit der Empfehlung: "' not in HTML


def test_template_has_chat_answered_button_but_not_for_train_questions():
    assert 'senden("Im Chat beantwortet.")' in HTML
    assert "!/^train-/.test(String(x.id || \"\"))" in HTML
    hint = re.search(r"So antwortest du:.*?</p>", HTML, re.S).group(0)
    assert "Im Chat beantwortet" in hint


def test_template_subscription_shows_stand_and_hides_after_one_hour():
    body = HTML[HTML.index("function abozeile"):HTML.index("function serverBlock")]
    assert "minuten(sub.time)" in body and "> 60" in body
    assert '"Stand " + zeit(sub.time)' in body


def test_template_subscription_shows_the_window_of_each_limit():
    body = HTML[HTML.index("function limitFenster"):HTML.index("function serverBlock")]
    assert "sub.five_hour_resets_at, 5)" in body and "sub.seven_day_resets_at, 168)" in body
    assert "e <= jetzt) return null" in body and "% der Zeit vorbei" in body


def test_template_shows_what_became_of_an_approval():
    from sf_status import approvals
    import inspect
    reasons = set(re.findall(r'"waiting", (?:reason|"([a-z-]+)")', inspect.getsource(approvals.outcome))) - {""} | {"memory", "slot"}
    table = HTML.split("const GRUND = {")[1].split("};")[0]
    for reason in reasons:
        assert re.search(rf'"?{reason}"?: "', table), reason
    assert "Freigegeben und gestartet." in HTML and "a.ready !== false" in HTML


def test_template_message_box_says_it_is_no_approval():
    box = HTML.split('id="nachricht-kasten"')[1].split("</section>")[0]
    assert "nie &uuml;ber eine Nachricht" in box
    assert "update({ message: text, sent_at:" in HTML
