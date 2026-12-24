import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "hooks"))
from chat_closing import closing_state  # noqa: E402


@pytest.mark.parametrize("text,want", [
    ("Done.\n\n**WARTET AUF DICH:** Soll ich pushen?\n**Ohne Antwort:** bleibt liegen", "question"),
    ("WARTET AUF DICH (2):\n1. a\n2. b", "question"),
    ("> - **WARTET AUF DICH**: x", "question"),
    ("Soll das so?\n\n**NICHTS OFFEN:** Du musst nichts tun.", "done"),      # line beats text
    ("**NICHTS OFFEN:** alt\n\n**WARTET AUF DICH:** neu", "question"),        # last line wins
    ("**WARTET AUF DICH:** alt\n\n**NICHTS OFFEN:** neu", "done"),
    ("C-12 ist abgenommen.\n\n**DU BIST DRAN:** Pr\u00fcfe C-14. Passt das?", "turn"),  # next step, no question
    ("**WARTET AUF DICH:** alt\n\n**DU BIST DRAN:** neu", "turn"),
    ("**DU BIST DRAN:** alt\n\n**WARTET AUF DICH:** neu", "question"),
    ("Du bist dran.\n\nAlles erledigt.", "done"),                             # capitals only
    ("```\nWARTET AUF DICH: x\n```\nFertig.", "done"),                         # code block ignored
    ("Die Zeile WARTET AUF DICH ist neu.\n\nAlles erledigt.", "done"),         # not at line start
    ("Alles erledigt.", "done"),
    ("Tests sind gruen.\n\nSoll ich pushen?", "question"),
    ("Sag mir Bescheid, welche Variante du willst.", "question"),
    ("Let me know which one you prefer.", "question"),
    ("Bitte best\u00e4tige den Plan.", "question"),
    ("Warum?\n\nDarum.\n\nGebaut.\n\nGetestet.", "done"),                      # early question, answered
    ("Siehe https://example.com/?a=1", "done"),                                # "?" inside a URL
    ("", "question"), ("   ", "question"), (None, "question"), (5, "question"),
])
def test_closing_state(text, want):
    assert closing_state(text) == want
