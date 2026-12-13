from sf_status import effects, pane

SEP = "\u2500" * 20


def test_input_field_ignores_dim_text():
    screen = f"{SEP}\n\u276f \x1b[2mRead follow-up 3 in /x.md\x1b[0m\n{SEP}\n"
    assert pane.input_field(screen) == ""


def test_input_field_reads_typed_text():
    assert pane.input_field(f"{SEP} s1 \u2500\n\u276f Read follow-up 3\n in /x.md\n{SEP}\n") == "Read follow-up 3 in /x.md"


def test_input_field_needs_two_separators():
    assert pane.input_field(f"text\n{SEP}\n\u276f typed\n") == ""


def test_input_field_uses_last_two_separators():
    assert pane.input_field(f"{SEP}\nold\n{SEP}\nanswer\n{SEP}\n\u276f new\n{SEP}\n") == "new"


def test_strip_dim_state_carries_and_resets():
    assert pane.strip_dim("a\x1b[90mgrey", False) == ("a", True)
    assert pane.strip_dim("still grey\x1b[39m plain", True) == (" plain", False)


def test_strip_dim_skips_extended_colours():
    # 38;5;2 must not be read as SGR 2 (dim)
    assert pane.strip_dim("\x1b[38;5;2mgreen\x1b[0m", False) == ("green", False)
    assert pane.strip_dim("\x1b[38;2;1;2;3mrgb", False) == ("rgb", False)


def test_idle():
    assert pane.idle("done\n" * 3)
    assert not pane.idle("work\nesc to interrupt\n")
    assert pane.idle("esc to interrupt\n" + "x\n" * 12)


def test_child_process_names_walks_down(monkeypatch):
    class R:
        def __init__(self, out, rc=0):
            self.stdout, self.returncode = out, rc

    def run(args, **kw):
        if args[0] == "tmux":
            return R("10\n")
        return R("10 1 100 0.0 bash\n11 10 100 0.0 claude\n12 11 100 0.0 node\n13 99 100 0.0 other\n")
    monkeypatch.setattr(effects, "_run", run)
    assert effects.child_process_names("s") == ["claude", "node"]
    monkeypatch.setattr(effects, "_run", lambda *a, **k: None)
    assert effects.child_process_names("s") == []
