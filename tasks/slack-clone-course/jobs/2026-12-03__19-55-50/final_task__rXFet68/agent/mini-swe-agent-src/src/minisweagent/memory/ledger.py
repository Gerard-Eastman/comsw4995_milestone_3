"""The requirement ledger: the task's contract split into numbered items, with a status per item.

State lives in one JSON file outside /app, so it survives restarts of the app and is never graded:
  {"items": [{"n", "section", "text", "routes"}], "status": {"<n>": "done"|"skip"}, "notes": [...]}
The `mem` command (cli.py) changes the status and notes; the harness side (__init__.py) reads the
file after every command and shows a short summary.
"""

import json
import os
import re
from pathlib import Path

HOME = Path("/tmp/memory")
STATE = HOME / "ledger.json"
FIRST_SECTION = "## Overview"
ROUTE = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE)\s+(/api/[^\s`?]+)")
MAX_NOTES = 8


def parse(task: str) -> list[dict]:
    """One item per top-level bullet (nested bullets join their parent) and per Overview paragraph."""
    start = task.find(FIRST_SECTION)
    lines = task[start:].splitlines() if start >= 0 else []
    items: list[dict] = []
    section, overview = "", False
    for line in lines:
        if line.startswith("#"):
            section = line.lstrip("#").strip()
            overview = line.startswith(FIRST_SECTION)
            continue
        if line.startswith("- ") or (overview and line.strip()):
            items.append({"section": section, "text": line.removeprefix("- ").strip()})
        elif line.startswith(("  ", "\t")) and line.strip() and items:
            items[-1]["text"] += " " + line.strip().removeprefix("- ")
    for n, item in enumerate(items, 1):
        item["n"] = n
        item["routes"] = [f"{m} {p}" for m, p in ROUTE.findall(item["text"])]
    return items


def load() -> dict:
    return json.loads(STATE.read_text())


def save(state: dict) -> None:
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False))
    tmp.replace(STATE)


def init(task: str) -> dict:
    HOME.mkdir(parents=True, exist_ok=True)
    if not STATE.exists():
        save({"items": parse(task), "status": {}, "notes": []})
    return load()


def route_in_code(route: str, source: str) -> bool:
    """True if the route's fixed path segments appear in the app source, in order (ids are wildcards)."""
    parts = [p for p in route.split(" ", 1)[1].strip("/").split("/") if p and not p.startswith("{")]
    # literal segments in order on one line; ids, groups like (archive|unarchive) and separators may sit between
    pattern = r"[^\n]{0,40}?".join(re.escape(p) for p in parts)
    return re.search(pattern, source) is not None


def app_source(root: Path = Path("/app"), limit: int = 3_000_000) -> str:
    """All text the app is made of (skipping data, venvs and big files), for route_in_code."""
    chunks, total = [], 0
    skip = {"data", "venv", ".venv", "node_modules", "__pycache__", ".git", "site-packages"}
    suffixes = {".py", ".js", ".mjs", ".ts", ".html", ".go", ".rs", ".rb", ".sh", ".lua"}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip and not d.startswith("."))
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix not in suffixes or not path.is_file():
                continue
            if (size := path.stat().st_size) > 2_000_000 or total + size > limit:
                continue
            chunks.append(path.read_text(errors="ignore"))
            total += size
    return "\n".join(chunks)


def open_items(state: dict) -> list[dict]:
    return [i for i in state["items"] if str(i["n"]) not in state["status"]]


def missing_routes(item: dict, source: str) -> list[str]:
    return [r for r in item["routes"] if not route_in_code(r, source)]


def short(text: str, width: int = 90) -> str:
    return text if len(text) <= width else text[: width - 1] + "…"


def summary(state: dict, source: str, full: bool) -> str:
    """The text shown after a command: a one-line count, the open sections and, if `full`, every open item."""
    items, status = state["items"], state["status"]
    opened = open_items(state)
    done = sum(v == "done" for v in status.values())
    skipped = sum(v == "skip" for v in status.values())
    no_code = [i for i in opened if missing_routes(i, source)]
    lines = [f"Ledger: {done}/{len(items)} requirements done, {skipped} skipped, {len(opened)} open"
             f" ({len(no_code)} open items name a route that is not in /app yet)."]
    if opened:
        sections: dict[str, list[int]] = {}
        for i in opened:
            sections.setdefault(i["section"], []).append(i["n"])
        lines.append("Open: " + "; ".join(f"{s} {_ranges(ns)}" for s, ns in sections.items()))
        if full:
            lines.append("Open items (`mem show N` prints the full text):")
            lines += [f"  {i['n']}. {short(i['text'])}" + ("  [route not in code]" if i in no_code else "") for i in opened]
    unbuilt = [i["n"] for i in items if status.get(str(i["n"])) == "done" and missing_routes(i, source)]
    if unbuilt:
        lines.append(f"Marked done but its route is not in /app: {_ranges(unbuilt)} (check, then `mem todo` them if needed).")
    if state["notes"]:
        lines.append("Notes: " + " | ".join(state["notes"][-MAX_NOTES:]))
    return "\n".join(lines)


def _ranges(ns: list[int]) -> str:
    out, start = [], ns[0]
    for a, b in zip(ns, ns[1:] + [None]):
        if b != a + 1:
            out.append(str(start) if start == a else f"{start}-{a}")
            start = b
    return ",".join(out)
