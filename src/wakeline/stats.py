"""Numbers that summarise how an agent's code fared after it was committed."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from statistics import median

from .detect import FIX, REVERT, TWEAK
from .mine import AICommit, Event, Scan

DAY = 86400
EARLY = 14 * DAY  # a correction this soon most likely fixes the original change


def is_correction(e: Event) -> bool:
    return e.kind in (FIX, REVERT)


@dataclass
class Bucket:
    commits: int = 0
    lines: int = 0
    corrected: int = 0  # lines later removed by a fix or a revert
    reverted: int = 0
    tweaked: int = 0
    by_human: int = 0  # corrected lines whose fix came in a commit with no agent marker
    # The two-week rates only count commits that have been observed for two weeks: code written
    # yesterday has had no time to be fixed, and would make a newly adopted model look better.
    settled_commits: int = 0
    settled_lines: int = 0
    early: int = 0  # settled lines removed by a fix or a revert within EARLY
    rewritten: int = 0  # settled lines changed for any reason within EARLY
    delays: list[int] = field(default_factory=list)

    @property
    def corrected_pct(self) -> float:
        return 100 * self.corrected / self.lines if self.lines else 0.0

    @property
    def early_pct(self) -> float | None:
        return 100 * self.early / self.settled_lines if self.settled_lines else None

    @property
    def rewritten_pct(self) -> float | None:
        return 100 * self.rewritten / self.settled_lines if self.settled_lines else None

    @property
    def median_days(self) -> float | None:
        return median(self.delays) / DAY if self.delays else None

    def merge(self, other: "Bucket") -> None:
        for k in ("commits", "lines", "corrected", "reverted", "tweaked", "by_human",
                  "settled_commits", "settled_lines", "early", "rewritten"):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        self.delays += other.delays


@dataclass
class Report:
    total_commits: int
    overall: Bucket
    by_agent: dict[str, Bucket]
    by_model: dict[str, Bucket]
    fragile: list[tuple[str, int, int]]  # path, corrected lines, correcting commits
    worst: list[tuple[str, int, list[str]]]  # origin sha, corrected lines, fix subjects


def measure(commit: AICommit, events: list[Event], head_time: int) -> Bucket:
    """One agent commit's numbers. Lines are counted as sets of line ids, so a line two branches
    both fixed, or a revert plus the hunks it touched, counts once, and only measured lines count."""
    measured = commit.line_ids()
    sets = {k: set() for k in ("corrected", "early", "rewritten", "reverted", "tweaked", "by_human")}
    b = Bucket(commits=1, lines=commit.lines_added)
    for e in events:
        ids = measured if e.explicit_revert else e.line_ids() & measured
        if not ids:
            continue
        if e.delay <= EARLY:
            sets["rewritten"] |= ids
        if is_correction(e):
            sets["corrected"] |= ids
            b.delays.append(e.delay)
            if e.delay <= EARLY:
                sets["early"] |= ids
            if e.later_agent is None:
                sets["by_human"] |= ids
        if e.kind == REVERT:
            sets["reverted"] |= ids
        elif e.kind == TWEAK:
            sets["tweaked"] |= ids
    b.corrected, b.reverted, b.tweaked, b.by_human = (len(sets[k]) for k in ("corrected", "reverted", "tweaked", "by_human"))
    if head_time - commit.time >= EARLY:
        b.settled_commits, b.settled_lines = 1, commit.lines_added
        b.early, b.rewritten = len(sets["early"]), len(sets["rewritten"])
    return b


def build(scan: Scan) -> Report:
    per_origin: dict[str, list[Event]] = defaultdict(list)
    for e in scan.events:
        per_origin[e.origin].append(e)

    head_time = scan.head_time or max((c.time for c in scan.ai_commits.values()), default=0)
    overall = Bucket()
    by_agent: dict[str, Bucket] = defaultdict(Bucket)
    by_model: dict[str, Bucket] = defaultdict(Bucket)
    for sha, c in scan.ai_commits.items():
        b = measure(c, per_origin.get(sha, []), head_time)
        overall.merge(b)
        by_agent[c.agent].merge(b)
        by_model[c.model or f"{c.agent} (model not named)"].merge(b)

    files: dict[str, set] = defaultdict(set)
    fixers: dict[str, set[str]] = defaultdict(set)
    worst: dict[str, list] = defaultdict(lambda: [set(), []])
    for e in scan.events:
        if not is_correction(e) or e.origin not in scan.ai_commits:
            continue
        ids = scan.ai_commits[e.origin].line_ids() if e.explicit_revert else e.line_ids()
        if e.path != "*":
            files[e.path] |= {(e.origin, *i) for i in ids}
            fixers[e.path].add(e.later)
        w = worst[e.origin]
        w[0] |= ids
        if e.later_subject not in w[1]:
            w[1].append(e.later_subject)
    fragile = sorted(((p, len(v), len(fixers[p])) for p, v in files.items()), key=lambda t: (-t[2], -t[1]))
    worst_list = sorted(((k, len(v[0]), v[1]) for k, v in worst.items()), key=lambda t: -t[1])

    return Report(scan.total_commits, overall, dict(by_agent), dict(by_model), fragile[:15], worst_list[:10])
