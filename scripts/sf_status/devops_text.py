"""Conversion between the HTML of Azure DevOps text fields and plain text."""
import html
from html.parser import HTMLParser

_BLOCK = {"p", "div", "br", "ul", "ol", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "li":
            self.parts.append("\n- ")
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _BLOCK or tag == "li":
            self.parts.append("\n")

    def handle_data(self, data):
        self.parts.append(data)


def html_to_text(text: str) -> str:
    """Plain text: <li> becomes `- `, block tags line breaks, entities resolved, blank lines collapsed."""
    parser = _Text()
    parser.feed(text or "")
    parser.close()
    text = "".join(parser.parts).replace("\xa0", " ")
    lines = [ln.strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def text_to_html(text: str) -> str:
    """Escaped HTML: paragraphs (blank-line separated) become <p>, lines starting with `- ` a <ul>."""
    out: list[str] = []
    items: list[str] = []
    para: list[str] = []

    def flush_items():
        if items:
            out.append("<ul>" + "".join(f"<li>{i}</li>" for i in items) + "</ul>")
            items.clear()

    def flush_para():
        if para:
            out.append("<p>" + "<br>".join(para) + "</p>")
            para.clear()

    for line in (text or "").splitlines():
        if line.startswith("- "):
            flush_para()
            items.append(html.escape(line[2:].strip()))
        elif line.strip() == "":
            flush_items()
            flush_para()
        else:
            flush_items()
            para.append(html.escape(line.strip()))
    flush_items()
    flush_para()
    return "".join(out)
