"""Failure injection. A `Faults` object raises (or hard-kills the process) at a named point."""
from __future__ import annotations

import os

POINTS = ("after_docs_commit", "mid_embed", "mid_apply", "before_apply_commit", "before_switch")


class InjectedCrash(Exception):
    pass


class Faults:
    def __init__(self, point: str | None = None, after: int = 1, hard: bool = False) -> None:
        if point is not None and point not in POINTS:
            raise ValueError(f"unknown fault point {point!r}")
        self.point, self.after, self.hard, self.n = point, after, hard, 0

    def hit(self, point: str) -> None:
        if point != self.point:
            return
        self.n += 1
        if self.n == self.after:
            if self.hard:
                os._exit(137)  # no cleanup, no rollback call: like kill -9
            raise InjectedCrash(point)

    @classmethod
    def from_env(cls) -> "Faults":
        spec = os.environ.get("RAGSYNC_CRASH_AT", "")
        if not spec:
            return cls()
        point, _, after = spec.partition(":")
        return cls(point, int(after or 1), hard=True)
