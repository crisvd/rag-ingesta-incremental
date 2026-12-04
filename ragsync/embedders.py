"""Embedders. The default is a deterministic hashing embedder with a call counter.

It is NOT a semantic model: it exists so cost (calls, characters) and equivalence can be
measured exactly, offline and for free. `OllamaEmbedder` is a thin adapter for a real local
model; it is NOT exercised by the tests or CI (no model is available there).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import urllib.request

_TOKEN = re.compile(r"\w+")


def pack(vec) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack(blob: bytes) -> tuple[float, ...]:
    return struct.unpack(f"<{len(blob) // 4}f", blob)


def quantize(vec) -> tuple[float, ...]:
    """Round-trip through float32 so a stored and a fresh vector are bit-identical."""
    return unpack(pack(vec))


class Embedder:
    id = "abstract"

    def __init__(self) -> None:
        self.calls = 0   # texts embedded
        self.chars = 0   # characters embedded (a proxy for tokens billed)

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = self._embed(texts)
        self.calls += len(texts)
        self.chars += sum(len(t) for t in texts)
        return out

    def _embed(self, texts):  # pragma: no cover
        raise NotImplementedError


class HashingEmbedder(Embedder):
    def __init__(self, id: str, dim: int, salt: str) -> None:
        super().__init__()
        self.id, self.dim, self.salt = id, dim, salt

    def _one(self, text: str) -> list[float]:
        toks = _TOKEN.findall(text.lower())
        feats = toks + [f"{a} {b}" for a, b in zip(toks, toks[1:])]
        v = [0.0] * self.dim
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f"{self.salt}|{f}".encode(), digest_size=8).digest(), "big")
            v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def _embed(self, texts):
        return [self._one(t) for t in texts]


class OllamaEmbedder(Embedder):
    """Adapter for a local Ollama server (`/api/embed`). Untested here: needs a running model."""

    def __init__(self, model: str, url: str = "http://localhost:11434") -> None:
        super().__init__()
        self.id, self.model, self.url = f"ollama:{model}", model, url

    def _embed(self, texts):
        req = urllib.request.Request(
            f"{self.url}/api/embed",
            data=json.dumps({"model": self.model, "input": texts}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=120) as r:  # noqa: S310 (local URL)
            vecs = json.load(r)["embeddings"]
        out = []
        for v in vecs:
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


def get_embedder(embedder_id: str) -> Embedder:
    if embedder_id == "hash-v1":
        return HashingEmbedder("hash-v1", 128, "v1")
    if embedder_id == "hash-v2":
        return HashingEmbedder("hash-v2", 256, "v2")
    if embedder_id.startswith("ollama:"):
        return OllamaEmbedder(embedder_id.split(":", 1)[1])
    raise ValueError(f"unknown embedder {embedder_id!r} (hash-v1, hash-v2, ollama:<model>)")
