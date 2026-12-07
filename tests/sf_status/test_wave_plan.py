import hashlib

from sf_status.wave_plan import parse_wave_plan, set_cell

HEADER = ("| short | strand | approval | starts when | branch | migrations | may change |\n"
          "| --- | --- | --- | --- | --- | --- | --- |\n")


def test_parse_columns():
    row = "| w1 | api | yes | after w0 | feature/api | none | src/api |"
    rows = parse_wave_plan(HEADER + row + "\n")
    assert len(rows) == 1
    r = rows[0]
    assert (r.short, r.strand, r.approved, r.starts_when, r.branch) == ("w1", "api", True, "after w0", "feature/api")
    assert r.row_hash == hashlib.sha1(row.encode()).hexdigest()[:12]


def test_approval_yes_with_quote():
    text = HEADER + '| a | s | yes ("go ahead") | now | b | - | - |\n| b | s | no | now | b | - | - |\n'
    rows = parse_wave_plan(text)
    assert [r.approved for r in rows] == [True, False]


def test_header_and_separator_skipped():
    text = "# Plan\n\nSome prose | with a pipe\n" + HEADER + "|:--|:-:|--:|---|---|---|---|\n"
    assert parse_wave_plan(text) == []


BASE_HEADER = ("| short | strand | approval | starts when | branch | base | migrations | may change |\n"
               "| --- | --- | --- | --- | --- | --- | --- | --- |\n")


def test_base_column_read_by_header():
    text = BASE_HEADER + "| b | s | yes | after a | feature/b | feature/a | none | src/ |\n"
    r = parse_wave_plan(text)[0]
    assert (r.short, r.branch, r.base) == ("b", "feature/b", "feature/a")


def test_base_empty_without_column_or_value():
    old = parse_wave_plan(HEADER + "| a | s | yes | now | feature/a | none | src |\n")[0]
    assert old.base == "" and old.branch == "feature/a"
    new = parse_wave_plan(BASE_HEADER + "| a | s | yes | now | feature/a |  | none | src |\n")[0]
    assert new.base == ""


def test_columns_follow_header_order():
    text = ("| short | approval | strand | branch | starts when |\n| --- | --- | --- | --- | --- |\n"
            "| x | yes | title | feature/x | now |\n")
    r = parse_wave_plan(text)[0]
    assert (r.short, r.strand, r.approved, r.starts_when, r.branch) == ("x", "title", True, "now", "feature/x")


def test_tickets_column_optional():
    row = "| w1 | api | no | now | feature/api | none | src |"
    assert parse_wave_plan(HEADER + row + "\n")[0].tickets == ""
    h = "| short | strand | approval | starts when | branch | migrations | may change | tickets |\n| --- | --- | --- | --- | --- | --- | --- | --- |\n"
    row2 = row + " T-1, T-2 |"
    r = parse_wave_plan(h + row2 + "\n")[0]
    assert r.tickets == "T-1, T-2"
    assert r.row_hash == hashlib.sha1(row2.encode()).hexdigest()[:12]
    again = parse_wave_plan("# other plan\n\n" + h + row2 + "\n")[0]
    assert again.row_hash == r.row_hash


PLAN = ("| short | strand | approval | review | branch |\n| --- | --- | --- | --- | --- |\n"
        "| A1 | One | requested | yes | feature/a |\n")


def test_review_and_requested_columns():
    (row,) = parse_wave_plan(PLAN)
    assert row.review and row.requested and not row.approved


def test_review_and_requested_default_false():
    (row,) = parse_wave_plan(HEADER + "| w1 | api | yes | after w0 | feature/api | none | src/api |\n")
    assert not row.review and not row.requested
    (row,) = parse_wave_plan(PLAN.replace("requested", "Requested (supervisor)").replace("yes", "no"))
    assert row.requested and not row.review


def test_row_hash_unchanged_by_new_columns():
    row_text = "| A1 | One | requested | yes | feature/a |"
    (row,) = parse_wave_plan(PLAN)
    assert row.row_hash == hashlib.sha1(row_text.encode()).hexdigest()[:12]


def test_set_cell_changes_one_cell_only():
    out = set_cell(PLAN, "A1", "approval", "yes (human, 2026-12-01, watcher)")
    assert out == PLAN.replace("| requested |", "| yes (human, 2026-12-01, watcher) |")
    assert set_cell(PLAN, "B9", "approval", "yes") is None
    assert set_cell(PLAN, "A1", "nope", "yes") is None
    (row,) = parse_wave_plan(out)
    assert row.approved and not row.requested


def test_set_cell_keeps_line_endings_and_other_rows():
    plan = PLAN.replace("\n", "\r\n") + "| A2 | Two | requested | no | feature/b |\r\n"
    out = set_cell(plan, "A2", "approval", "yes")
    assert out == plan.replace("| A2 | Two | requested |", "| A2 | Two | yes |")
    assert set_cell(plan, "A1", "approval", "no") == plan.replace("| requested | yes |", "| no | yes |", 1)


def test_set_cell_refuses_table_breaking_value():
    import pytest
    with pytest.raises(ValueError):
        set_cell(PLAN, "A1", "approval", "yes | no")


SERVER_HEADER = ("| short | strand | approval | starts when | branch | migrations | may change | server |\n"
                 "| --- | --- | --- | --- | --- | --- | --- | --- |\n")


def test_server_column_read_by_header():
    rows = parse_wave_plan(SERVER_HEADER + "| w1 | api | yes | now | b | - | - | server-b |\n")
    assert rows[0].server == "server-b"


def test_old_plan_without_server_column_unchanged():
    row = "| w1 | api | yes | after w0 | feature/api | none | src/api |"
    r = parse_wave_plan(HEADER + row + "\n")[0]
    assert r.server == ""
    assert r.row_hash == hashlib.sha1(row.encode()).hexdigest()[:12] == "32ee0e947b39"


def test_empty_server_cell_is_empty_string():
    rows = parse_wave_plan(SERVER_HEADER + "| w1 | api | yes | now | b | - | - |  |\n")
    assert rows[0].server == ""


def test_set_cell_server_column():
    text = SERVER_HEADER + "| w1 | api | yes | now | b | - | - |  |\n| w2 | x | no | now | c | - | - |  |\n"
    out = set_cell(text, "w1", "server", "server-b")
    assert out == text.replace("| w1 | api | yes | now | b | - | - |  |", "| w1 | api | yes | now | b | - | - | server-b |")
    assert parse_wave_plan(out)[0].server == "server-b"
