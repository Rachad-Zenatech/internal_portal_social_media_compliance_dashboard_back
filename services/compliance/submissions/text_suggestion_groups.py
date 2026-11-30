"""Validate editor operation groups against complete sanitized HTML; never trust partial client diffs."""
import re
from html import unescape
from . import text_suggestion_diff as rich

CHARACTERS = re.compile(r"<[^>]*>|&(?:#\d+|#x[\da-fA-F]+|\w+);|[^<&]|[<&]")


def text_positions(document):
    positions = []
    for token in CHARACTERS.finditer(document):
        if token.group().startswith("<"):
            continue
        for _ in unescape(token.group()):
            positions.append((token.start(), token.end()))
    return positions


def html_range(positions, start, end, document):
    if start > end or end > len(positions):
        raise ValueError("Invalid text range")
    left = positions[start][0] if start < len(positions) else (positions[-1][1] if positions else len(document))
    right = positions[end - 1][1] if end > start else left
    return left, right


def grouped_changes(before, after, groups):
    if not groups:
        return merge_whitespace(rich.diff(before, after), before)
    a, b = text_positions(before), text_positions(after)
    changes = []
    try:
        last_before = last_after = -1
        for group in groups:
            start, end = html_range(a, group.before_start, group.before_end, before)
            added_start, added_end = html_range(b, group.after_start, group.after_end, after)
            if start <= last_before or added_start <= last_after:
                raise ValueError("Overlapping edit groups")
            removed, added = before[start:end], after[added_start:added_end]
            if "<" in removed or "<" in added:
                raise ValueError("Structural changes must remain balanced")
            last_before, last_after = end, added_end
            if removed != added:
                changes.append(dict(start=start, end=end, before_html=removed, after_html=added, formatting=False))
        rebuilt = before
        for item in reversed(changes):
            rebuilt = rebuilt[:item["start"]] + item["after_html"] + rebuilt[item["end"]:]
        if equivalent_markup(rebuilt) != equivalent_markup(after):
            raise ValueError("The supplied groups do not cover the complete edit")
        return changes
    except (ValueError, IndexError):
        return merge_whitespace(rich.diff(before, after), before)


def equivalent_markup(document):
    # Tiptap normalizes these equivalent marks when serializing an unchanged document.
    aliases = {"b": "strong", "i": "em"}
    document = re.sub(r"<(\/?)(b|i)>", lambda match: "<" + match[1] + aliases[match[2]] + ">", document)
    return re.sub(r"<\/?span>", "", document)


def merge_whitespace(changes, before):
    merged = []
    for item in changes:
        gap = before[merged[-1]["end"]:item["start"]] if merged else None
        if merged and gap is not None and (not gap or gap.isspace()) and not item["formatting"] and not merged[-1]["formatting"]:
            last = merged[-1]
            last.update(end=item["end"], before_html=last["before_html"] + gap + item["before_html"],
                        after_html=last["after_html"] + gap + item["after_html"])
        else:
            merged.append(dict(item))
    return merged
