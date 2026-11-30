"""Safe, independent HTML text changes; structural edits are one atomic formatting suggestion."""
import hashlib
import json
import re
from difflib import SequenceMatcher
from html.parser import HTMLParser
from fastapi import HTTPException
from .review_caption_format import saved_html

TOKENS = re.compile(r"<[^>]+>|&(?:#\d+|#x[\da-fA-F]+|\w+);|\s+|[^\s<&]+|[<&]")


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag == "br":
            self.parts.append("\n")
        elif tag in {"p", "div", "li", "h2", "h3", "blockquote"} and self.parts:
            self.parts.append("\n\n" if tag == "p" else "\n")


def plain(html):
    parser = PlainText()
    parser.feed(html)
    return "".join(parser.parts).replace("\xa0", " ").strip("\n")


def canonical(text, html):
    return saved_html(text, html) if html is not None else saved_html(text, None)


def fingerprint(document):
    return hashlib.sha256(document.encode()).hexdigest()


def revision(row, document, suggestions):
    # Replies must never invalidate an open text draft or an accept/reject action.
    fields = ("id", "status", "start", "end", "before_html", "after_html", "document_hash", "version", "platform")
    value = [row["current_version"], document, [{key: item.get(key) for key in fields} for item in suggestions]]
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def diff(before, after):
    changes = token_changes(before, after)
    if not any(item["formatting"] for item in changes):
        return changes
    # Keep a structural/formatting change within its paragraph where possible,
    # so an unrelated wording change elsewhere remains independently decidable.
    a, b = blocks(before), blocks(after)
    if len(a) != len(b):
        return changed_blocks(a, b, before)
    if len(a) < 2:
        return changes
    result = []
    for left, right in zip(a, b):
        for item in token_changes(left[1], right[1]):
            result.append(dict(item, start=item["start"] + left[0], end=item["end"] + left[0]))
    if len(result) > 100:
        raise HTTPException(422, "Please suggest fewer than 100 changes at a time.")
    return result


def changed_blocks(before_blocks, after_blocks, before):
    matcher = SequenceMatcher(None, [part for _, part in before_blocks], [part for _, part in after_blocks], autojunk=False)
    changes = []
    for kind, i, j, k, l in matcher.get_opcodes():
        if kind == "equal":
            continue
        start = before_blocks[i][0] if i < len(before_blocks) else len(before)
        removed = "".join(part for _, part in before_blocks[i:j])
        added = "".join(part for _, part in after_blocks[k:l])
        changes.append(dict(start=start, end=start + len(removed), before_html=removed, after_html=added, formatting=True))
    if len(changes) > 100:
        raise HTTPException(422, "Please suggest fewer than 100 changes at a time.")
    return changes


class BlockSpans(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.lines = [0] + [match.end() for match in re.finditer("\n", html)]
        self.depth = 0
        self.start = 0
        self.spans = []

    def source_position(self):
        line, column = self.getpos()
        return self.lines[line - 1] + column

    def handle_starttag(self, tag, attrs):
        if not self.depth:
            self.start = self.source_position()
        if tag != "br":
            self.depth += 1

    def handle_endtag(self, tag):
        self.depth -= 1
        if self.depth == 0:
            end = self.html.index(">", self.source_position()) + 1
            self.spans.append((self.start, self.html[self.start:end]))


def blocks(html):
    parser = BlockSpans(html)
    parser.feed(html)
    # Unwrapped text or standalone breaks require one atomic structural change.
    return parser.spans if "".join(part for _, part in parser.spans) == html else [(0, html)]


def token_changes(before, after):
    a, b = list(TOKENS.finditer(before)), list(TOKENS.finditer(after))
    if len(a) * len(b) > 4_000_000:
        return [] if before == after else [{"start": 0, "end": len(before), "before_html": before, "after_html": after, "formatting": True}]
    matcher = SequenceMatcher(None, [m.group() for m in a], [m.group() for m in b], autojunk=False)
    changes = []
    for kind, i, j, k, l in matcher.get_opcodes():
        if kind == "equal":
            continue
        start = a[i].start() if i < len(a) else len(before)
        end = a[j - 1].end() if j > i else start
        removed, added = before[start:end], "".join(m.group() for m in b[k:l])
        # Splitting tag changes could leave invalid markup after accepting only one half.
        if "<" in removed or "<" in added:
            return [{"start": 0, "end": len(before), "before_html": before, "after_html": after, "formatting": True}]
        changes.append({"start": start, "end": end, "before_html": removed, "after_html": added, "formatting": False})
    if len(changes) > 100:
        raise HTTPException(422, "Please suggest fewer than 100 changes at a time.")
    return changes


def overlaps(left, right):
    # Shared boundaries are ambiguous for adjacent insertions; keep their ordering explicit.
    return left["start"] <= right["end"] and right["start"] <= left["end"]


def apply_change(document, change, pending):
    start, end = change["start"], change["end"]
    if document[start:end] != change["before_html"]:
        raise HTTPException(409, "This passage has changed. Reject this suggestion and ask for a new one.")
    result = document[:start] + change["after_html"] + document[end:]
    if not plain(result).strip():
        raise HTTPException(422, "The post cannot be empty. Reject this suggestion or keep some text.")
    from .text_suggestion_alternatives import rebase_after_accept
    rebase_after_accept(document, result, change, pending)
    return result
