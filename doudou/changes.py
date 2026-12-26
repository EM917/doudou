"""A set of changes, as the owner sees it on a card. The runner says what the format is."""
import base64
import difflib
import hashlib
import json
import re

DIFF_LINES = 4_000  # comparing more can take minutes
MEMORY = "about.md"  # in small letters, because on a Mac all spellings are one file
KINDS = "deleted", "folder deleted", "changed", "new", "moved", "folder made"  # in the order of the card


def quote(path):
    return json.dumps(path, ensure_ascii=False)  # a line break in a name must not start a new line on the card


def text_side(text, mode):
    data = text.encode()
    return {"mode": mode, "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "text": text}


def swapped(changes):
    return [{"path": change["path"], "old": change["new"], "new": change["old"]} for change in changes]


def text_of(side):
    """The text of a file, or None if it is not text. A few odd bytes must not hide the rest from the owner."""
    data = base64.b64decode(side.get("base64", ""))
    odd = data.count(b"\0") + data.decode("utf-8", "replace").count("\ufffd")
    if not data or odd * 10 > len(data):
        return side.get("text")
    return ("(not plain text: wrong bytes are shown as \\x.., and \\ as \\\\)\n"
            + data.replace(b"\\", b"\\\\").decode("utf-8", "backslashreplace"))


def diff(old, new):
    before, after = old.split("\n"), new.split("\n")
    if len(before) + len(after) > DIFF_LINES:
        return "\n".join(["(too long to compare: all lines of the file now, then all lines after)"]
                         + [f"-{line}" for line in before] + [f"+{line}" for line in after])
    return "\n".join(difflib.unified_diff(before, after, "now", "after", lineterm=""))


def size(side):
    return f"{side['size']} bytes" if side["size"] < 10_000 else f"{side['size'] / 1e6:.2f} MB"


def dots(path):
    """The part of a path from the first name with a dot on. Settings and hooks are in such places."""
    return found[1] if (found := re.search(r"(?:^|/)(\..*)", path)) else None


def is_folder(side):
    return bool(side) and side["sha256"] == "folder"


def describe(changes):
    """The card's words for a set: a line that counts, one line for each change, all of it with the contents, and how
    many files go. What can run later, or is read without being asked for, comes first and with a "!"."""
    before = {change["path"]: change["old"] for change in changes}
    gone = {change["path"] for change in changes if not change["new"] or is_folder(change["new"])}
    entries, moved, folders = [], set(), 0
    for change in changes:
        path, old, new = change["path"], change["old"], change["new"]
        for side, kind in (old, "folder deleted"), (new, "folder made"):
            if is_folder(side) and not (is_folder(old) and is_folder(new)):
                folders += 1
                rights = f", permissions {side['mode']:03o}" if side["mode"] != 0o755 else ""
                entries.append((True, KINDS.index(kind), path, kind, f"{kind}: {quote(path)}{rights}", ""))
        old, new = (None if is_folder(side) else side for side in (old, new))
        if not old and not new:
            continue
        source, text, was, body, about = (new or {}).get("from"), new and text_of(new), old and text_of(old), "", ""
        kind = "deleted" if not new else "changed" if old else "moved" if source in gone - moved else "new"
        if kind == "moved":
            moved.add(source)
        usual = (before[source] if kind == "moved" else old or {"mode": 0o644})["mode"]
        runs = new and new["mode"] & 0o111 and (not usual & 0o111 or old and old["sha256"] != new["sha256"])
        first = bool(runs or path.casefold() == MEMORY or dots(path) or new and (
            re.match(r"(\(not plain text.*\n)?#!", text or "") or was is not None and text is None))
        if kind == "deleted":
            about = f", still in {quote(old['from'])}" if "from" in old else ""
        elif old and old["sha256"] == new["sha256"]:
            about = ", the same content"
        elif text is None:
            about = f", the content of {quote(source)}" if source else f", not text, SHA-256 {new['sha256'][:12]}"
        elif kind != "moved" or runs or path.casefold() == MEMORY or dots(path) != dots(source):
            body = diff(was, text) if was else text  # indented, so that no line of it can pass for one of these
            body = "".join(f"\n  {line}" for line in body.split("\n"))
        if old and (not new or old["sha256"] != new["sha256"]):
            if new and was is None:
                about += f", in place of {size(old)} that are not shown"
            if not old["mode"] & 0o200:
                about += ", was read-only"
        line = f"{kind}: {quote(path)} ({size(new or old)}{about})"
        if kind == "moved":
            line = f"moved: {quote(source)} to {quote(path)}"
        if new and new["mode"] != usual:
            line += f", permissions {new['mode']:03o} in place of {usual:03o}"
        entries.append((not first, KINDS.index(kind), path, kind, line, body))
    entries = sorted(entry for entry in entries if not (entry[3] == "deleted" and entry[2] in moved))
    count = {kind: sum(entry[3] == kind for entry in entries) for kind in ("deleted", "changed", "new", "moved")}
    head = ", ".join([f"{number} {kind}" for kind, number in count.items() if number]
                     + [f"{folders} folder{'s' * (folders > 1)}"] * bool(folders))
    lines = ["! " * (not entry[0]) + entry[4] for entry in entries]
    full = "\n".join(line + entry[5] for line, entry in zip(lines, entries))
    if not all(quote(change["path"]) in "\n".join(lines) for change in changes):
        raise ValueError("a change is not on the card")
    return head, lines, full, count["deleted"]
