"""Numbers that summarise how an agent's code fared after it was committed."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from statistics import median

from .detect import FIX, REVERT, TWEAK
from .mine import Event, Scan

DAY = 86400
EARLY = 14 * DAY  # a correction this soon most likely fixes the original change


def is_correction(e: Event) -> bool:
    return e.kind in (FIX, REVERT)


@dataclass
class Bucket:
    commits: int = 0
    lines: int = 0
    corrected: int = 0  # lines later removed by a fix or a revert
    early: int = 0  # ... within EARLY of being written
    reverted: int = 0
    tweaked: int = 0
    rewritten: int = 0  # changed for any reason within EARLY
    by_human: int = 0  # corrected lines whose fix a human wrote
    delays: list[int] = field(default_factory=list)

    @property
    def corrected_pct(self) -> float:
        return 100 * self.corrected / self.lines if self.lines else 0.0

    @property
    def early_pct(self) -> float:
        return 100 * self.early / self.lines if self.lines else 0.0

    @property
    def rewritten_pct(self) -> float:
        return 100 * self.rewritten / self.lines if self.lines else 0.0

    @property
    def median_days(self) -> float | None:
        return median(self.delays) / DAY if self.delays else None


@dataclass
class Report:
    total_commits: int
    overall: Bucket
    by_agent: dict[str, Bucket]
    by_model: dict[str, Bucket]
    fragile: list[tuple[str, int, int]]  # path, corrected lines, correcting commits
    worst: list[tuple[str, int, list[str]]]  # origin sha, corrected lines, fix subjects


_COUNTED = ("corrected", "early", "rewritten", "reverted", "tweaked", "by_human")


def _add(b: Bucket, events: list[Event], lines: int) -> None:
    c = dict.fromkeys(_COUNTED, 0)
    for e in events:
        n = e.lines
        if e.delay <= EARLY:
            c["rewritten"] += n
        if is_correction(e):
            c["corrected"] += n
            b.delays.append(e.delay)
            if e.delay <= EARLY:
                c["early"] += n
            if e.later_agent is None:
                c["by_human"] += n
        if e.kind == REVERT:
            c["reverted"] += n
        elif e.kind == TWEAK:
            c["tweaked"] += n
    b.commits += 1
    b.lines += lines
    # A line rewritten twice, or a revert plus its hunks, would count more than once.
    for k, v in c.items():
        setattr(b, k, getattr(b, k) + min(v, lines))


def build(scan: Scan) -> Report:
    per_origin: dict[str, list[Event]] = defaultdict(list)
    for e in scan.events:
        per_origin[e.origin].append(e)

    overall = Bucket()
    by_agent: dict[str, Bucket] = defaultdict(Bucket)
    by_model: dict[str, Bucket] = defaultdict(Bucket)
    for sha, c in scan.ai_commits.items():
        evs = per_origin.get(sha, [])
        _add(overall, evs, c.lines_added)
        _add(by_agent[c.agent], evs, c.lines_added)
        _add(by_model[c.model or f"{c.agent} (model not named)"], evs, c.lines_added)

    files: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    fixers: dict[str, set[str]] = defaultdict(set)
    worst: dict[str, list] = defaultdict(lambda: [0, []])
    for e in scan.events:
        if not is_correction(e):
            continue
        if e.path != "*":
            files[e.path][0] += e.lines
            fixers[e.path].add(e.later)
        w = worst[e.origin]
        w[0] += e.lines
        if e.later_subject not in w[1]:
            w[1].append(e.later_subject)
    fragile = sorted(((p, v[0], len(fixers[p])) for p, v in files.items()), key=lambda t: (-t[2], -t[1]))
    worst_list = sorted(((k, v[0], v[1]) for k, v in worst.items()), key=lambda t: -t[1])

    return Report(scan.total_commits, overall, dict(by_agent), dict(by_model), fragile[:15], worst_list[:10])
