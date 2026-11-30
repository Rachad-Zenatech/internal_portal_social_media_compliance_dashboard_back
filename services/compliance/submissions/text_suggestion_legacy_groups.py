"""Read old word-fragment suggestions as one phrase without discarding IDs or replies."""
from . import text_suggestion_diff as rich


def combine(items, row, document_for):
    result, documents = [], {}
    for original in items:
        item = dict(original)
        previous = result[-1] if result else None
        if previous and mergeable(previous, item, row):
            platform = item.get("platform")
            if platform not in documents:
                documents[platform] = document_for(row, platform)[1]
            document = documents[platform]
            gap = document[previous["end"]:item["start"]]
            if item.get("document_hash") == rich.fingerprint(document) and previous["end"] <= item["start"] and gap.isspace():
                previous.update(end=item["end"], before_html=previous["before_html"] + gap + item["before_html"],
                                after_html=previous["after_html"] + gap + item["after_html"])
                previous.update(before_text=rich.plain(previous["before_html"]), after_text=rich.plain(previous["after_html"]))
                previous["merged_ids"] = [*previous.get("merged_ids", [previous["id"]]), *item.get("merged_ids", [item["id"]])]
                previous["replies"] = sorted([*previous.get("replies", []), *item.get("replies", [])], key=lambda reply: (reply["created_at"], reply["id"]))
                continue
        result.append(item)
    return result


def mergeable(left, right, row):
    required = ("id", "start", "end", "before_html", "after_html", "document_hash", "author_id", "created_at")
    if not all(key in left and key in right for key in required):
        return False
    if left.get("operation_grouped") or right.get("operation_grouped") or left.get("formatting") or right.get("formatting"):
        return False
    if right.get("version") != row.get("current_version") or right.get("status") != "PENDING":
        return False
    if right.get("platform") and right["platform"] not in (row.get("platforms") or []):
        return False
    return all(left.get(key) == right.get(key) for key in ("status", "version", "platform", "author_id", "created_at", "document_hash"))


def matches(item, suggestion_id):
    return str(suggestion_id) == item["id"] or str(suggestion_id) in item.get("merged_ids", [])
