"""Source adapters. Both produce `Change` objects; the sync engine does not care where they come from."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class Change:
    op: str                 # "upsert" | "delete"
    id: str
    lsn: int
    ts: str
    source: str             # "folder" | "feed"
    text: str = ""
    acl: tuple[str, ...] = field(default_factory=tuple)


def parse_doc(raw: str) -> tuple[str, tuple[str, ...]]:
    """Optional front matter: a first line `---`, `acl: finance, hr`, then `---`. Only `acl` is read.

    It carries the access rule, so it fails closed: a document that opens with `---` but whose block is never closed, or
    whose `acl` is empty, raises ValueError. Reading it as "no front matter" would publish a restricted document."""
    raw = raw.replace("\r\n", "\n").removeprefix("\ufeff")   # BOM: Notepad and PowerShell 5.1 write one
    lines = raw.lstrip().split("\n")
    if lines[0].rstrip() != "---":
        return raw, ()
    end = next((i for i, line in enumerate(lines) if i and line.rstrip() == "---"), None)
    if end is None:
        raise ValueError("front matter opened with `---` is never closed")
    acl: tuple[str, ...] = ()
    for line in lines[1:end]:
        key, _, val = line.partition(":")
        if key.strip().lower() == "acl":
            acl = tuple(a.strip() for a in val.split(",") if a.strip())
            if not acl:
                raise ValueError("`acl` is empty: write `acl: finance, hr`, or remove the line for a public document")
    return "\n".join(lines[end + 1:]), acl


def folder_snapshot(root: str | Path) -> dict[str, tuple[str, tuple[str, ...]]]:
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"not a folder: {root}")
    snap = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix.lower() in (".md", ".txt"):
            name = p.relative_to(root).as_posix()
            try:
                snap[name] = parse_doc(p.read_text(encoding="utf-8"))
            except ValueError as e:   # stop: skipping the file would look like a deletion, indexing it like "public"
                raise ValueError(f"{name}: {e}") from e
    return snap


def parse_feed(path: str | Path) -> tuple[list[Change], list[tuple[int, str]]]:
    """Read a JSONL change feed: {op, id, ts, lsn, doc: {text, acl}} (doc only for upserts).
    Bad lines are rejected with a reason: never silently dropped and never fatal."""
    changes: list[Change] = []
    rejects: list[tuple[int, str]] = []
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError as e:
            rejects.append((n, f"invalid JSON: {e.msg}"))
            continue
        if not isinstance(ev, dict):
            rejects.append((n, "event is not an object"))
            continue
        op, id_, lsn, ts = ev.get("op"), ev.get("id"), ev.get("lsn"), ev.get("ts")
        if op not in ("upsert", "delete"):
            rejects.append((n, f"unknown op {op!r}"))
            continue
        if not isinstance(id_, str) or not id_:
            rejects.append((n, "missing id"))
            continue
        if not isinstance(lsn, int) or isinstance(lsn, bool) or lsn < 0:
            rejects.append((n, "lsn must be a non-negative integer"))
            continue
        if not isinstance(ts, str):
            rejects.append((n, "ts must be a string"))
            continue
        text, acl = "", ()
        if op == "upsert":
            doc = ev.get("doc")
            if not isinstance(doc, dict) or not isinstance(doc.get("text"), str):
                rejects.append((n, "upsert needs doc.text"))
                continue
            text = doc["text"]
            raw_acl = doc.get("acl", [])
            if isinstance(raw_acl, str):
                raw_acl = raw_acl.split(",")
            if not isinstance(raw_acl, list) or not all(isinstance(a, str) for a in raw_acl):
                rejects.append((n, "doc.acl must be a list of strings"))
                continue
            acl = tuple(raw_acl)
        changes.append(Change(op, id_, lsn, ts, "feed", text, acl))
    return changes, rejects
