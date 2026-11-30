"""Keep overlapping proposals as attributed alternatives when the creator accepts an edit."""
from datetime import datetime, timezone
from . import text_suggestion_diff as rich


def intersects(left, right):
    a, b, c, d = left["start"], left["end"], right["start"], right["end"]
    if a == b and c == d:
        return a == c
    if a == b:
        return c < a < d
    if c == d:
        return a < c < b
    return max(a, c) < min(b, d)


def rebase_after_accept(before, after, chosen, pending):
    start, end = chosen["start"], chosen["end"]
    delta = len(chosen["after_html"]) - (end - start)
    old_hash, new_hash = rich.fingerprint(before), rich.fingerprint(after)
    for item in pending:
        if item["id"] == chosen["id"] or item.get("document_hash", old_hash) != old_hash:
            continue
        if intersects(item, chosen):
            left, right = min(start, item["start"]), max(end, item["end"])
            replacement = before[left:item["start"]] + item["after_html"] + before[item["end"]:right]
            current = before[left:start] + chosen["after_html"] + before[end:right]
            item.setdefault("original_before_text", item.get("before_text", rich.plain(item["before_html"])))
            item.setdefault("original_after_text", item.get("after_text", rich.plain(item["after_html"])))
            item.update(start=left, end=left + len(current), before_html=current, after_html=replacement,
                        before_text=rich.plain(current), after_text=rich.plain(replacement),
                        formatting="<" in current or "<" in replacement)
            if current == replacement:
                item.update(status="ACCEPTED", resolved_via=chosen["id"], resolved_at=datetime.now(timezone.utc).isoformat(),
                            resolution_note="Included in another accepted suggestion.")
            else:
                item["resolution_note"] = "This passage was updated. This alternative is now compared with the current text."
        elif item["start"] >= end:
            item["start"] += delta
            item["end"] += delta
        item["document_hash"] = new_hash


def retain_authorship(items, proposed, user_id):
    """Editing your own proposal at the same anchor updates its thread instead of duplicating it."""
    saved = []
    for item in proposed:
        own = next((old for old in items if old["status"] == "PENDING" and old["author_id"] == str(user_id)
                    and all(old.get(key) == item.get(key) for key in ("version", "platform", "start", "end", "document_hash"))), None)
        if own:
            own.update(after_html=item["after_html"], after_text=item["after_text"], formatting=item["formatting"],
                       edited_at=item["created_at"], operation_grouped=True)
            saved.append(own)
        else:
            items.append(item)
            saved.append(item)
    return saved
