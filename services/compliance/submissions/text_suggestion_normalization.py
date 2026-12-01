"""Compare editor serialization without treating equivalent wrappers as formatting edits."""
from html.parser import HTMLParser


class EditorMarkup(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_starttag(self, tag, attrs):
        tag = {"div": "p", "b": "strong", "i": "em"}.get(tag, tag)
        if tag == "span":
            return
        # Only href affects safe link content; target/rel are sanitizer-owned behavior.
        attributes = tuple(sorted((name, value) for name, value in attrs if name == "href"))
        self.parts.append(("start", tag, attributes))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag != "br":
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = {"div": "p", "b": "strong", "i": "em"}.get(tag, tag)
        if tag not in ("span", "br"):
            self.parts.append(("end", tag))

    def handle_data(self, data):
        # Preserve all spacing; entity spellings and adjacent text nodes are equivalent.
        if self.parts and self.parts[-1][0] == "text":
            self.parts[-1] = ("text", self.parts[-1][1] + data)
        else:
            self.parts.append(("text", data))


def editor_markup(document):
    parser = EditorMarkup()
    parser.feed(document)
    return parser.parts
