from sf_status import devops_text


def test_html_to_text_lists_and_entities():
    assert devops_text.html_to_text("<div>A &amp; B</div><ul><li>x</li><li>y</li></ul>") == "A & B\n- x\n- y"


def test_html_to_text_br_p_and_blank_lines():
    assert devops_text.html_to_text("a<br>b<p>c</p><div></div><div></div><p>d</p>") == "a\nb\nc\nd"


def test_text_to_html_escapes():
    out = devops_text.text_to_html("a <b>\n- x")
    assert "&lt;b&gt;" in out and "<ul><li>x</li></ul>" in out


def test_text_to_html_paragraphs():
    assert devops_text.text_to_html("one\n\ntwo") == "<p>one</p><p>two</p>"
