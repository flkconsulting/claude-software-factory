import json
from pathlib import Path
import re
from datetime import datetime, timezone

import pytest

from sf_status import render
from sf_status.collect import State, StrandView

NOW = datetime(2026, 11, 22, 12, 0, 0, tzinfo=timezone.utc)


def make_state(**kw):
    s = State()
    s.strands["alpha/s1"] = StrandView("alpha", "s1", "running", "2026-11-22T10:00:00Z", "feature/x", "working", False)
    s.questions = [{"id": "s1-1", "question": "Which way?", "background": "Because.",
                    "recommendation": "Way A", "project": "alpha", "strand": "s1", "time": "2026-11-22T10:00:00Z"}]
    s.tasks = [{"id": "t-1", "title": "Do it", "why": "needed", "project": "alpha", "time": "2026-11-22T10:00:00Z"}]
    s.notices = [{"level": "warning", "title": "Careful", "text": "something", "project": "alpha",
                  "time": "2026-11-22T10:00:00Z"}]
    s.runs = [{"start": "2026-11-22T09:00:00Z", "end": "2026-11-22T09:05:00Z", "result": "ok", "triggers": ["safety"]}]
    s.recent = [{"time": "2026-11-22T10:00:00Z", "project": "alpha", "strand": "s1", "kind": "report", "text": "hi"}]
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def test_sections_in_order():
    md = render.render_markdown(make_state(usage={"day": "2026-11-22"}), NOW)
    heads = [h for h in re.findall(r"^## (.+)$", md, re.M)]
    assert heads == ["Needs you", "Waiting for local step", "Strands", "Stalls", "Supervisor", "Usage", "Recent events"]


def test_answer_line_present():
    md = render.render_markdown(make_state(), NOW)
    assert 'sf-status answer --project alpha --id s1-1 "..."' in md
    assert "Way A" in md and "Because." in md


def test_dismiss_line_present_in_both_formats():
    cmd = 'sf-status dismiss --project alpha --time 2026-11-22T10:00:00Z --title Careful'
    assert cmd in render.render_markdown(make_state(), NOW)
    assert cmd in render.render_html(make_state(), NOW)


def test_dismiss_line_quotes_title_and_skips_invalid_project():
    s = make_state()
    s.notices[0]["title"] = "it's $(x)"
    md = render.render_markdown(s, NOW)
    assert "--title 'it'\"'\"'s $(x)'" in md
    s.notices[0]["project"] = "Bad Project"
    assert "sf-status dismiss" not in render.render_markdown(s, NOW)


def test_dismiss_code_block_survives_backticks_and_newline():
    s = make_state()
    s.notices[0]["title"] = "a\n```\nb ````"
    md = render.render_markdown(s, NOW)
    lines = md.splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("`````"))
    assert lines[start] == "`````"
    end = lines.index("`````", start + 1)
    block = "\n".join(lines[start + 1:end])
    assert block.startswith("sf-status dismiss") and block.endswith("b ````'")
    assert "```" in "\n".join(lines[start + 1:end])


def test_pipes_and_newlines_escaped_in_table():
    s = make_state()
    s.strands["alpha/s1"].text = "a|b\nc\r\nd"
    md = render.render_markdown(s, NOW)
    row = [ln for ln in md.splitlines() if ln.startswith("| alpha | s1")]
    assert len(row) == 1
    assert "a\\|b c d" in row[0]


def test_html_escapes_script():
    s = make_state()
    s.strands["alpha/s1"].text = "<script>alert(1)</script>"
    s.questions[0]["question"] = "<script>x</script>"
    html = render.render_html(s, NOW)
    assert "<script" not in html
    assert "&lt;script&gt;" in html


def test_html_has_no_external_resources():
    html = render.render_html(make_state(usage={}), NOW)
    assert not re.search(r"(src|href)\s*=\s*[\"']?\s*http", html, re.I)
    assert "<script" not in html and "@import" not in html and "url(" not in html


def test_ansi_escapes_removed():
    s = make_state()
    s.strands["alpha/s1"].text = "\x1b[31mred\x1b[0m\x07 ok"
    for out in (render.render_markdown(s, NOW), render.render_html(s, NOW)):
        assert "\x1b" not in out and "\x07" not in out
        assert "red ok" in out


def test_long_text_truncated_in_table():
    s = make_state()
    s.strands["alpha/s1"].text = "x" * 500
    md = render.render_markdown(s, NOW)
    assert "x" * 201 not in md


def test_deterministic():
    s = make_state(usage={"day": "d"})
    assert render.render_markdown(s, NOW) == render.render_markdown(s, NOW)
    assert render.render_html(s, NOW) == render.render_html(s, NOW)


def test_usage_section_omitted_when_none():
    md = render.render_markdown(make_state(usage=None), NOW)
    assert "## Usage" not in md
    assert "<h2>Usage</h2>" not in render.render_html(make_state(usage=None), NOW)


def test_usage_robust_and_disclaimer():
    md = render.render_markdown(make_state(usage={"by_model": "weird", "by_project": {"a": None}}), NOW)
    assert "list-price equivalent, not an invoice" in md
    assert "unknown" in md


def test_stalled_listed():
    s = make_state()
    s.strands["alpha/s1"].stalled = True
    md = render.render_markdown(s, NOW)
    assert "alpha/s1" in md.split("## Stalls")[1].split("## Supervisor")[0]


def test_triggers_rendered():
    s = make_state(triggers={"open": [{"id": "done:s1", "since": "t", "tries": 1}],
                             "parked": [{"id": "retry", "since": "t", "tries": 3}], "last_run": None})
    md = render.render_markdown(s, NOW)
    assert "done:s1" in md and "retry" in md


def test_write_atomic(tmp_path):
    (tmp_path / "supervisor").mkdir()
    (tmp_path / "supervisor" / "triggers.json").write_text(
        json.dumps({"open": [{"id": "safety", "since": "t", "tries": 0}], "parked": []}))
    render.write(tmp_path, make_state(), NOW)
    assert (tmp_path / "STATUS.md").exists() and (tmp_path / "status.html").exists()
    assert "safety" in (tmp_path / "STATUS.md").read_text()
    assert not list(tmp_path.glob("*.tmp"))


def test_write_without_triggers_file(tmp_path):
    render.write(tmp_path, make_state(), NOW)
    assert (tmp_path / "STATUS.md").exists()


def test_answer_line_only_for_valid_ids():
    s = make_state()
    s.questions = [{"id": 'x"; rm -rf ~; "', "project": "alpha", "question": "q"},
                   {"project": "alpha", "question": "no id"},
                   {"id": "s1-2", "project": "alpha", "question": "ok"}]
    md = render.render_markdown(s, NOW)
    assert "rm -rf" not in "".join(ln for ln in md.splitlines() if ln.startswith("sf-status"))
    assert md.count("sf-status answer") == 1
    assert 'sf-status answer --project alpha --id s1-2 "..."' in md
    assert md.count("id invalid") == 2


def test_markdown_html_defused():
    s = make_state()
    s.strands["alpha/s1"].text = '<img src=http://x/y> [a](http://z) `c`'
    s.questions[0]["question"] = "<script>x</script> & <a href=http://q>"
    md = render.render_markdown(s, NOW)
    assert "<img" not in md and "<script" not in md and "<a " not in md
    assert "&lt;script&gt;" in md and "&amp;" in md
    assert "\\[a\\](" in md and "[a](" not in md and "\\`c\\`" in md


def test_usage_by_model_row_shows_numbers_and_unknown_usd():
    u = {"day": "d", "by_model": {"m1": {"responses": 2, "usd": 1.5}, "m2": {"responses": 1, "usd": None}}}
    md = render.render_markdown(make_state(usage=u), NOW)
    assert "responses 2" in md and "usd 1.5" in md and "usd unknown" in md


def test_usage_helper_share_and_top_context_readable():
    u = {"day": "d", "helper_share": {"haiku": 0.25, "sonnet": 1.0},
         "top_context": [{"session": "abcd1234", "project": "alpha", "responses": 7, "cache_read": 900}]}
    md = render.render_markdown(make_state(usage=u), NOW)
    assert "Helper share: haiku 25%, sonnet 100%" in md
    assert "| session | project | responses | cache read |" in md
    assert "| abcd1234 | alpha | 7 | 900 |" in md
    assert "{" not in md.split("## Usage", 1)[1].split("## Recent", 1)[0]


def test_usage_helper_share_and_top_context_robust():
    u = {"day": "d", "helper_share": {"haiku": "x"}, "top_context": ["odd", {"session": "s"}]}
    md = render.render_markdown(make_state(usage=u), NOW)
    assert "Helper share: haiku unknown" in md
    assert "| s | unknown | unknown | unknown |" in md


def test_md_escapes_backslash():
    s = make_state()
    s.strands["alpha/s1"].text = "a\\"
    md = render.render_markdown(s, NOW)
    row = [ln for ln in md.splitlines() if ln.startswith("| alpha | s1")]
    assert len(row) == 1 and "a\\\\" in row[0]
    lines = md.splitlines()
    header = lines[lines.index(row[0]) - 2]
    unescaped = re.compile(r"(?<!\\)\|")
    assert len(unescaped.findall(row[0])) == len(unescaped.findall(header))


def test_ctrl_strips_c1_and_bidi():
    s = make_state()
    s.strands["alpha/s1"].text = "a\x85b\u202ec\u2066d\u2069e\x9ff"
    for md in (render.render_markdown(s, NOW), render.render_html(s, NOW)):
        for ch in ("\x85", "\u202e", "\u2066", "\u2069", "\x9f"):
            assert ch not in md
        assert "abcdef" in md


LOCAL = {"project": "alpha", "id": "s1-l1", "strand": "s1", "step": "build-ext", "branch": "feature/x",
         "commit": "0123456789abcdef0123456789abcdef01234567", "since": "2026-11-22T11:00:00Z",
         "last_result": "failed: boom"}


def test_local_section_table():
    s = make_state(local=[dict(LOCAL)])
    md = render.render_markdown(s, NOW)
    row = [ln for ln in md.splitlines() if ln.startswith("| alpha | s1-l1")]
    assert len(row) == 1
    assert "| s1 | build-ext | feature/x | 0123456789ab | 2026-11-22T11:00:00Z | failed: boom |" in row[0]
    assert "0123456789abc" not in row[0]
    html = render.render_html(s, NOW)
    assert "<td>s1-l1</td>" in html and "<td>0123456789ab</td>" in html and "<td>build-ext</td>" in html
    assert "<td>failed: boom</td>" in html


def test_local_section_empty_says_none():
    md = render.render_markdown(make_state(local=[]), NOW)
    sec = md.split("## Waiting for local step")[1].split("## ")[0]
    assert "None." in sec


def test_local_section_escapes_free_text():
    e = dict(LOCAL, last_result="failed: a|b\nc\r\nd <script>x</script> \x1b[31mred\x1b[0m")
    s = make_state(local=[e])
    md = render.render_markdown(s, NOW)
    row = [ln for ln in md.splitlines() if ln.startswith("| alpha | s1-l1")]
    assert len(row) == 1
    assert "a\\|b c d" in row[0]
    assert "\x1b" not in md
    html = render.render_html(s, NOW)
    assert "<script" not in html and "&lt;script&gt;" in html and "\x1b" not in html


def test_recent_shows_local_request_step():
    s = make_state()
    s.recent = [{"time": "2026-11-22T10:00:00Z", "project": "alpha", "strand": "s1",
                 "kind": "local_request", "step": "build-ext"}]
    assert "build-ext" in render.render_markdown(s, NOW)


def test_attention_lists_what_needs_the_human():
    s = make_state()
    s.strands["alpha/s2"] = StrandView("alpha", "s2", "waiting", "2026-11-22T11:00:00Z", None, "needs answer", False)
    s.strands["beta/s3"] = StrandView("beta", "s3", "blocked", "2026-11-22T11:00:00Z", None, "stuck", False)
    s.notices = s.notices + [{"level": "info", "title": "FYI", "text": "x", "project": "alpha",
                              "time": "2026-11-22T10:01:00Z"},
                             {"level": "approval", "title": "Go?", "text": "y", "project": "beta",
                              "strand": "s3", "time": "2026-11-22T10:02:00Z"}]
    got = render.attention(s)
    assert got["questions"] == [{"project": "alpha", "id": "s1-1", "question": "Which way?"}]
    assert got["tasks"] == [{"project": "alpha", "id": "t-1", "title": "Do it"}]
    assert [n["level"] for n in got["notices"]] == ["warning", "approval"]
    assert got["notices"][1] == {"project": "beta", "strand": "s3", "time": "2026-11-22T10:02:00Z",
                                 "level": "approval", "title": "Go?"}
    assert got["strands"] == [{"project": "alpha", "strand": "s2", "state": "waiting"},
                              {"project": "beta", "strand": "s3", "state": "blocked"}]


def test_attention_is_stable_when_only_volatile_fields_change():
    a = make_state()
    b = make_state()
    b.strands["alpha/s1"].since = "2026-11-22T11:59:00Z"
    b.strands["alpha/s1"].text = "other"
    b.recent = []
    assert render.attention(a) == render.attention(b)


def test_write_writes_attention_json(tmp_path):
    render.write(tmp_path, make_state(), NOW)
    got = json.loads((tmp_path / "attention.json").read_text())
    assert got == render.attention(make_state())


def _overview(project="alpha", **kw):
    o = {"project": project, "bugs": [{"nr": "T-3", "rank": "critical", "state": "new", "version": "",
                                       "summary": "crash"}],
         "next": [{"version": "2.1.0", "line": "main", "state": "planned", "tickets": ["T-2", "T-4"]}],
         "new": [{"nr": "T-3", "kind": "bug", "rank": "critical", "summary": "crash"}]}
    o.update(kw)
    return o


def test_tickets_section_between_local_and_strands():
    s = make_state(tickets=[_overview()])
    md = render.render_markdown(s, NOW)
    assert re.findall(r"^## (.+)$", md, re.M)[:4] == ["Needs you", "Waiting for local step", "Tickets", "Strands"]
    for text in ("### alpha", "Open bugs", "Next versions", "New, not assessed", "T-3", "2.1.0", "T-2, T-4"):
        assert text in md
    html = render.render_html(s, NOW)
    assert html.index("<h2>Waiting for local step</h2>") < html.index("<h2>Tickets</h2>") < html.index("<h2>Strands</h2>")
    assert "<h3>Open bugs (1)</h3>" in html and "<td>T-2, T-4</td>" in html


def test_tickets_section_escapes_free_text():
    bad = "a|b\nc\r\nd <script>x</script>\x1b[31mred"
    s = make_state(tickets=[_overview(bugs=[{"nr": "T-3", "rank": "critical", "state": "new", "version": "",
                                             "summary": bad}], new=[])])
    md = render.render_markdown(s, NOW)
    row = [ln for ln in md.splitlines() if ln.startswith("| T-3")]
    assert len(row) == 1
    assert "a\\|b c d" in row[0] and "\x1b" not in md and "<script" not in md
    html = render.render_html(s, NOW)
    assert "<script" not in html and "&lt;script&gt;" in html and "\x1b" not in html


def test_attention_tickets_key_only_when_critical():
    assert "tickets" not in render.attention(make_state())
    assert "tickets" not in render.attention(make_state(tickets=[_overview(bugs=[
        {"nr": "T-2", "rank": "high", "state": "new", "version": "", "summary": "x"}])]))
    got = render.attention(make_state(tickets=[_overview()]))
    assert got["tickets"] == [{"project": "alpha", "nr": "T-3"}]


def test_attention_tickets_drops_free_text_numbers_and_ignores_rank_case():
    bug = lambda nr, rank: {"nr": nr, "rank": rank, "state": "new", "version": "", "summary": "x"}  # noqa: E731
    got = render.attention(make_state(tickets=[_overview(bugs=[
        bug("T-5", "Critical"), bug("free text", "critical"), bug("", "critical")])]))
    assert got["tickets"] == [{"project": "alpha", "nr": "T-5"}]


def _train(**kw):
    e = {"project": "alpha", "date": "2026-12-01", "skipped": False, "in": 3, "working": 1, "waiting": 2,
         "on_test": ["3.0.0 (feature/v3.0)"], "question": None}
    e.update(kw)
    return e


def test_headline_above_first_section():
    s = make_state(train=[_train()])
    md = render.render_markdown(s, NOW)
    assert md.index("Generated:") < md.index("Next train: 2026-12-01 - 3 in / 1 in progress / 2 waiting for you") \
        < md.index("On the test environment: 3.0.0 (feature/v3.0)") < md.index("## Needs you")
    h = render.render_html(s, NOW)
    assert h.index("Generated:") < h.index("Next train: 2026-12-01") < h.index("On the test environment") \
        < h.index("<h2>Needs you")


def test_no_headline_without_train():
    s = make_state()
    assert "Next train" not in render.render_markdown(s, NOW)
    assert render.render_markdown(s, NOW) == render.render_markdown(make_state(train=[]), NOW)
    assert render.render_markdown(s, NOW).startswith("# Status\n\nGenerated: 2026-11-22T12:00:00Z\n\n## Needs you")
    assert "<p>Generated: 2026-11-22T12:00:00Z</p>\n<h2>Needs you" in render.render_html(s, NOW)


def test_headline_none_on_test_and_skipped():
    md = render.render_markdown(make_state(train=[_train(on_test=[], skipped=True)]), NOW)
    assert "Next train: 2026-12-01 (skipped) - 3 in" in md
    assert "On the test environment: none" in md


def test_headline_multiple_projects_prefixed():
    md = render.render_markdown(make_state(train=[_train(), _train(project="beta", on_test=[])]), NOW)
    assert "alpha: Next train: 2026-12-01" in md and "beta: Next train: 2026-12-01" in md
    assert "beta: On the test environment: none" in md


def test_headline_escapes_free_text():
    s = make_state(train=[_train(project="a<script>", on_test=["1.0.0 (<script>x</script>\x1b[31m)"])])
    assert "<script>" not in render.render_markdown(s, NOW)
    assert "<script>" not in render.render_html(s, NOW)
    assert "\x1b" not in render.render_markdown(s, NOW) and "\x1b" not in render.render_html(s, NOW)


def _watch_state():
    s = make_state()
    s.strands["alpha/s2"] = StrandView("alpha", "s2", "done", "2026-11-22T09:00:00Z", None, "finished", False)
    s.strands["alpha/s3"] = StrandView("alpha", "s3", "waiting", "2026-11-22T11:00:00Z", "b", "needs you", True,
                                       "human")
    s.local = [{"project": "alpha", "id": "l-1", "strand": "s1", "step": "build", "branch": "feature/x",
                "commit": "abc123", "since": "2026-11-22T11:30:00Z", "last_result": "old"}]
    return s


def test_watch_data_lists_all_strands_and_local():
    got = render.watch_data(_watch_state(), NOW)
    assert got["format"] == 1 and got["generated"] == "2026-11-22T12:00:00Z"
    by = {s["strand"]: s for s in got["strands"]}
    assert set(by) == {"s1", "s2", "s3"}
    assert [s["strand"] for s in got["strands"]] == ["s1", "s2", "s3"]
    assert by["s3"]["waiting_for"] == "human" and by["s3"]["stalled"] is True
    assert by["s2"]["branch"] == "" and by["s1"]["branch"] == "feature/x"
    assert {"project", "strand", "state", "since", "branch", "waiting_for", "text", "stalled"} <= set(by["s1"])
    assert list(got["local"][0]) == ["project", "id", "strand", "step", "branch", "commit", "since"]
    assert got["attention"] == render.attention(_watch_state())


def test_watch_data_cuts_text():
    s = make_state()
    s.strands["alpha/s1"].text = "<b>x</b>\n" + "y" * 5000
    text = render.watch_data(s, NOW)["strands"][0]["text"]
    assert len(text) <= 200 and "\n" not in text


def test_write_writes_watch_json(tmp_path):
    render.write(tmp_path, make_state(), NOW)
    got = json.loads((tmp_path / "watch.json").read_text())
    assert got == render.watch_data(make_state(), NOW)


def test_watch_data_questions_with_background():
    s = make_state()
    s.questions = [{"id": "s1-1", "question": "Which way?", "background": "a\nb",
                    "recommendation": "git tag v1.2.3", "project": "alpha", "strand": "s1"}]
    got = render.watch_data(s, NOW)
    assert got["questions"] == [{"project": "alpha", "id": "s1-1", "strand": "s1", "question": "Which way?",
                                 "background": "a\nb", "recommendation": "git tag v1.2.3"}]


def test_watch_data_long_fields_cut():
    s = make_state()
    s.questions[0]["background"] = "x" * 5000
    s.questions[0]["recommendation"] = "\n".join(["y" * 500] * 5)
    s.questions[0]["question"] = "q" * 500
    s.tasks[0]["why"] = "z" * 5000
    got = render.watch_data(s, NOW)
    q = got["questions"][0]
    assert q["recommendation"] == "\n".join(["y" * 500] * 5)  # taken over as the answer: never shortened
    assert len(q["background"]) <= 1000 and len(q["question"]) <= 200
    assert len(got["tasks"][0]["why"]) <= 1000


def test_watch_data_tasks_with_strand_and_why():
    s = make_state()
    s.tasks = [{"id": "t-1", "title": "Do it", "why": "needed\nreally", "project": "alpha", "strand": "watcher"}]
    assert render.watch_data(s, NOW)["tasks"] == [
        {"project": "alpha", "id": "t-1", "strand": "watcher", "title": "Do it", "why": "needed\nreally",
         "priority": "normal", "link": "", "link_text": ""}]


def test_watch_data_task_priority_and_link():
    s = make_state()
    s.tasks = [{"id": "t-1", "title": "T", "why": "w", "project": "alpha", "strand": "s1",
                "priority": "high", "link": "https://example.org/x", "link_text": "Open"}]
    t = render.watch_data(s, NOW)["tasks"][0]
    assert (t["priority"], t["link"], t["link_text"]) == ("high", "https://example.org/x", "Open")


def test_watch_data_board_and_info():
    s = make_state()
    s.board = [{"project": "alpha", "note": "hello", "note_time": "2026-11-22T10:00:00Z",
                "quota": "50 percent", "tomorrow": ["a", "b"]}]
    s.info = [{"project": "alpha", "kind": "ignored", "time": "2026-11-22T11:00:00Z", "strand": "server",
               "text": "question:a-1: already answered (page)"}]
    got = render.watch_data(s, NOW)
    assert got["board"] == s.board and got["info"] == s.info
    empty = render.watch_data(make_state(), NOW)
    assert empty["board"] == [] and empty["info"] == []


def test_watch_data_train_candidates_from_marker():
    s = make_state()
    s.questions = [{"id": "train-2026-12-01", "question": "Train?", "project": "proj-a", "strand": "train"},
                   {"id": "s1-1", "question": "Other", "project": "proj-a", "strand": "s1"}]
    marker = {"proj-a": {"questions": {"train-2026-12-01": {"state": "open", "candidates": ["2.1.0", 5, "3.0.0"]}}}}
    got = render.watch_data(s, NOW, marker)
    assert got["train"] == [{"project": "proj-a", "id": "train-2026-12-01", "candidates": ["2.1.0", "3.0.0"]}]
    assert render.watch_data(s, NOW)["train"] == []
    assert render.watch_data(s, NOW, {})["train"] == []


def test_write_watch_json_includes_train(tmp_path):
    (tmp_path / "markers").mkdir()
    (tmp_path / "markers" / "train.json").write_text(json.dumps(
        {"proj-a": {"questions": {"train-2026-12-01": {"state": "open", "candidates": ["2.1.0"]}}}}))
    s = make_state()
    s.questions = [{"id": "train-2026-12-01", "question": "Train?", "project": "proj-a", "strand": "train"}]
    render.write(tmp_path, s, NOW)
    got = json.loads((tmp_path / "watch.json").read_text())
    assert got["train"] == [{"project": "proj-a", "id": "train-2026-12-01", "candidates": ["2.1.0"]}]


def test_watch_data_old_reader_ignores_new_fields():
    got = render.watch_data(_watch_state(), NOW)
    s1 = {s["strand"]: s for s in got["strands"]}["s1"]
    assert (s1["project"], s1["state"], s1["branch"], s1["waiting_for"], s1["stalled"]) == (
        "alpha", "running", "feature/x", "", False)
    new = {"topic", "wave", "order", "model", "progress", "usd"}
    assert new <= set(s1) and s1["progress"] is None and s1["usd"] is None
    assert [k for k in got if k in ("format", "generated", "strands", "local", "questions", "tasks", "train",
                                    "attention")] == ["format", "generated", "strands", "local", "questions",
                                                      "tasks", "train", "attention"]
    assert got["projects"] == [] and len(got["runs"]) == 1 and "cost" not in got


def test_watch_data_projects_runs_cost():
    from sf_status.projects import Project
    s = make_state()
    s.usage = {"by_model": {"claude-opus-5-5": {"usd": 3.0}, "claude-sonnet-5-5": {"usd": 1.5},
                            "claude-x": {"usd": None}},
               "by_project": {"alpha": {"usd": 4.5}}}
    s.runs = [{"start": f"2026-11-22T0{i}:00:00Z", "end": "e", "result": "ok", "exit": 0} for i in range(7)]
    items = [Project(name="alpha", title="A", folder="/w/alpha", supervisor=True, budget_usd_day=5.0),
             Project(name="beta", title="B", folder="/w/beta")]
    got = render.watch_data(s, NOW, items=items)
    assert got["cost"] == {"usd_today": 4.5, "opus_usd": 3.0}
    assert got["projects"] == [
        {"project": "alpha", "supervisor": True, "budget_usd_day": 5.0, "usd_today": 4.5},
        {"project": "beta", "supervisor": False, "budget_usd_day": None, "usd_today": None}]
    assert len(got["runs"]) == 5 and set(got["runs"][0]) == {"start", "end", "result"}


def test_write_passes_items(tmp_path):
    from sf_status.projects import Project
    render.write(tmp_path, make_state(), NOW, [Project(name="alpha", title="A", folder="/w/alpha")])
    assert json.loads((tmp_path / "watch.json").read_text())["projects"][0]["project"] == "alpha"


def test_watch_data_reviews():
    rev = {"project": "alpha", "strand": "s1", "round": 1, "title": "T", "since": "2026-11-22T10:00:00Z",
           "images": [{"name": "01.png", "caption": "c"}]}
    assert render.watch_data(make_state(reviews=[rev]), NOW)["reviews"] == [rev]
    assert render.watch_data(make_state(), NOW)["reviews"] == []


def test_watch_data_approvals():
    app = {"project": "alpha", "short": "a", "strand": "s1", "why": "w", "since": "2026-11-22T10:00:00Z"}
    assert render.watch_data(make_state(approvals=[app]), NOW)["approvals"] == [app]
    assert render.watch_data(make_state(), NOW)["approvals"] == []


def test_watch_data_has_host_and_hosts():
    s = make_state()
    s.strands["alpha/s2"] = StrandView("alpha", "s2", "running", "2026-11-22T11:00:00Z", None, "far away",
                                       host="server-b", unreachable=True)
    s.hosts = [{"name": "server-a", "role": "main", "free_gb": 12.0, "total_gb": 16.0, "reserved_gb": 0.0,
                "min_free_gb": 8, "brake": "ok", "strands": 1}]
    got = render.watch_data(s, NOW)
    by = {x["strand"]: x for x in got["strands"]}
    assert (by["s1"]["host"], by["s1"]["unreachable"]) == ("", False)
    assert (by["s2"]["host"], by["s2"]["unreachable"]) == ("server-b", True)
    assert got["hosts"] == s.hosts
    assert render.watch_data(make_state(), NOW)["hosts"] == []


# --- hosts (memory first, variant C) ---

FIXTURES = Path(__file__).parent / "fixtures"


def host_row(name, role="workbench", free=20.0, total=32.0, brake="ok", strands=1, **kw):
    return {"name": name, "role": role, "free_gb": free, "total_gb": total, "reserved_gb": 0,
            "min_free_gb": 8, "brake": brake, "strands": strands, "slots": strands, "max_strands": 4, **kw}


def two_hosts_state(**kw):
    s = make_state(hosts=[host_row("server-a", "main", 21.4, 32.0, "ok"),
                          host_row("server-b", "workbench", 6.2, 16.0, "low", 2)], **kw)
    s.strands["alpha/s1"].host = "server-a"
    s.strands["alpha/s2"] = StrandView("alpha", "s2", "running", "2026-11-22T11:00:00Z", None, "busy", False, host="server-b")
    return s


def test_status_without_workbench_unchanged():
    assert render.render_markdown(make_state(), NOW) == (FIXTURES / "status_no_workbench.md").read_text()
    assert render.render_html(make_state(), NOW) == (FIXTURES / "status_no_workbench.html").read_text()


def test_hosts_section_before_needs_you():
    md = render.render_markdown(two_hosts_state(), NOW)
    heads = re.findall(r"^## (.+)$", md, re.M)
    assert heads[:2] == ["Hosts", "Needs you"]
    assert "| host | free GB | total GB | min | brake | slots |" in md
    assert "| server-b | 6.2 | 16.0 | 8 | low | 2/4 |" in md
    html_out = render.render_html(two_hosts_state(), NOW)
    assert html_out.index("<h2>Hosts</h2>") < html_out.index("<h2>Needs you</h2>")


def test_host_card_shows_slots():
    got = render._host_card(host_row("server-b", slots=2))
    assert "2/4 strands." in got
    assert "?/4 strands." in render._host_card(host_row("server-b", slots=None))
    assert "1 strand." in render._host_card(host_row("server-b", max_strands=None))  # old state file


def test_host_column_in_strands_table_only_with_workbench():
    with_hosts = render.render_markdown(two_hosts_state(), NOW)
    assert "| project | strand | host | state |" in with_hosts
    assert "| alpha | s2 | server-b | running |" in with_hosts
    assert "| project | strand | state |" in render.render_markdown(make_state(), NOW)


def test_unreachable_host_row_and_strand_marked():
    s = two_hosts_state()
    s.hosts[1] = host_row("server-b", brake="unreachable", free=None, total=None, strands=1, slots=None)
    s.strands["alpha/s2"].unreachable = True
    md = render.render_markdown(s, NOW)
    assert "| server-b | unknown | unknown | 8 | unreachable | ?/4 |" in md
    assert "| alpha | s2 | server-b (workbench unreachable) | running |" in md
    out = render.render_html(s, NOW)
    assert "workbench unreachable" in out and 'class="bar stale"' in out


def test_host_text_escaped_in_html():
    s = two_hosts_state()
    s.hosts[1]["name"] = "<script>alert(1)</script>"
    s.strands["alpha/s2"].host = "<script>alert(1)</script>"
    out = render.render_html(s, NOW)
    assert "<script>" not in out and "&lt;script&gt;" in out


def test_low_memory_row_shows_brake_low():
    out = render.render_html(two_hosts_state(), NOW)
    assert 'class="bar low"' in out and "no starts, waiting" in out
    assert "6.2" in out and "GB free of 16 GB" in out


MACHINES = {
    "v": 1, "time": "2026-11-22T11:58:00Z",
    "hosts": [{
        "name": "server-a", "role": "main", "mem_total_gb": 16.0, "mem_used_gb": 9.4, "cpu_pct": 38,
        "other_gb": 6.4,
        "strands": [{
            "project": "proj-a", "strand": "strang-a", "state": "working", "since": "2026-11-22T11:13:00Z",
            "last": "2026-11-22T11:59:00Z",
            "activity": {"tool": "Edit", "target": "liste.py", "time": "2026-11-22T11:59:00Z"},
            "recent": [], "lane": "", "rss_gb": 1.9, "cpu_pct": 5, "context_pct": 58, "cost_usd": 2.4,
            "branch": "feature/a",
            "helpers": [{"type": "Explore", "since": "2026-11-22T11:56:00Z", "tools": 7}],
        }],
    }],
    "subscription": {"five_hour_pct": 62, "seven_day_pct": 41, "time": "2026-11-22T11:58:00Z"},
}


def test_machines_text():
    assert render.machines_text(MACHINES, NOW).splitlines() == [
        "server-a  RAM 9.4/16 GB  CPU 38%  (Stand vor 2 min)",
        "  proj-a/strang-a  working seit 47 min  Edit liste.py vor 1 min  feature/a  1.9 GB  ctx 58%  ~2.40 USD",
        "    Hilfsagent Explore  seit 4 min  7 Aufrufe",
        "  System und Sonstiges  6.4 GB",
        "Abo: 5 h 62%  7 Tage 41%  (Stand vor 2 min)",
    ]


@pytest.mark.parametrize("five, seven, line", [
    ("2026-11-22T14:30:00Z", "2026-11-26T15:00:00Z", "Abo: 5 h 62% (noch 2 h 30 min)  7 Tage 41% (noch 4 Tage 3 h)"),
    ("2026-11-22T11:00:00Z", "2026-11-23T13:00:00Z", "Abo: 5 h 62%  7 Tage 41% (noch 1 Tag 1 h)"),
    (None, "x", "Abo: 5 h 62%  7 Tage 41%")])
def test_machines_text_time_left_of_a_window(five, seven, line):
    import copy
    data = copy.deepcopy(MACHINES)
    data["subscription"].update(five_hour_resets_at=five, seven_day_resets_at=seven)
    assert render.machines_text(data, NOW).splitlines()[-1] == line + "  (Stand vor 2 min)"


def test_machines_text_hides_subscription_older_than_one_hour():
    import copy
    data = copy.deepcopy(MACHINES)
    data["subscription"]["time"] = "2026-11-22T10:59:00Z"
    assert "Abo:" not in render.machines_text(data, NOW)


def test_machines_text_without_status_fields():
    import copy
    data = copy.deepcopy(MACHINES)
    row = data["hosts"][0]["strands"][0]
    row.update(context_pct=None, cost_usd=None, branch=None, activity=None, rss_gb=None, helpers=[])
    data["hosts"][0].update(mem_total_gb=None, mem_used_gb=None, cpu_pct=None, other_gb=None)
    data["subscription"] = None
    text = render.machines_text(data, NOW)
    assert "None" not in text
    assert text.splitlines() == ["server-a  (Stand vor 2 min)", "  proj-a/strang-a  working seit 47 min"]
