"""Deterministic paragraph chunking. Chunk identity = hash of its text.

No overlap and no cross-chunk context on purpose: an edit then changes only the chunk
it touches, and the same paragraph anywhere (another position, another document) is the
same chunk and shares one embedding. See docs/DECISIONS.md for the retrieval trade-off.
"""
from __future__ import annotations

import hashlib
import re

CHUNKER = "para-v1/800"
MAX_CHARS = 800
_PARA = re.compile(r"\n\s*\n")
_SENT = re.compile(r"(?<=[.!?])\s+")


def normalize(text: str) -> str:
    t = text.replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in t.split("\n")).strip()


def content_hash(text: str) -> str:
    return hashlib.sha256(normalize(text).encode("utf-8")).hexdigest()


def chunk_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def split(text: str, max_chars: int = MAX_CHARS) -> list[str]:
    pieces: list[str] = []
    for para in _PARA.split(normalize(text)):
        para = para.strip()
        if not para:
            continue
        if len(para) <= max_chars:
            pieces.append(para)
            continue
        cur = ""
        for sent in _SENT.split(para):
            if cur and len(cur) + 1 + len(sent) > max_chars:
                pieces.append(cur)
                cur = sent
            else:
                cur = f"{cur} {sent}" if cur else sent
        if cur:
            pieces.append(cur)
    out: list[str] = []
    for piece in pieces:
        while len(piece) > max_chars:
            out.append(piece[:max_chars])
            piece = piece[max_chars:]
        out.append(piece)
    return out


def chunks_of(text: str) -> list[tuple[str, str]]:
    return [(chunk_hash(c), c) for c in split(text)]
