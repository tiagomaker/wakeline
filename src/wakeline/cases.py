"""Group raw events into *cases*: one agent commit, one later commit that corrected it."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from itertools import islice, zip_longest
from pathlib import PurePosixPath

from .detect import CHANGE, FIX, REVERT, TWEAK
from .mine import Event, Scan

DAY = 86400
_TRIVIAL = re.compile(r"^\s*([{}()\[\];,]|\)\s*;|<\?php|\?>|//|#|\*|/\*|\*/)?\s*$")


@dataclass
class Case:
    id: str  # <origin7>-<later7>
    origin: str
    later: str
    agent: str
    model: str | None
    origin_subject: str
    later_subject: str
    kind: str
    by_human: bool  # the later commit has no agent marker: most likely, but not surely, a person
    delay_days: float
    lines: int
    paths: list[str]
    hunks: list[tuple[str, list[str], list[str]]] = field(default_factory=list)  # path, removed, added
    path_lines: dict[str, int] = field(default_factory=dict)  # the agent's lines changed, per file
    later_removed: int = 0  # every measured or unmeasured source line the later commit removed

    @property
    def focus(self) -> float:
        """Share of the lines the later commit removed that were this agent commit's. A fix that
        removes 300 lines, one of them the agent's, is about something else."""
        return min(1.0, self.lines / self.later_removed) if self.later_removed else 1.0

    @property
    def weight(self) -> float:
        """How strongly this case says the agent got something wrong."""
        w = {REVERT: 3.0, FIX: 2.0, TWEAK: 1.0, CHANGE: 0.6}[self.kind]
        if self.by_human:
            w *= 1.5
        if self.delay_days <= 2:
            w *= 1.5
        elif self.delay_days > 30:
            w *= 0.4
        w *= 0.5 + 2 * min(self.focus, 0.5)  # 0.5 for a passing touch, 1.5 when half the commit is about it
        return w * min(1.0 + self.lines / 40, 2.0)


def _substantive(lines: list[str]) -> bool:
    return any(not _TRIVIAL.match(ln) for ln in lines)


def build(scan: Scan, max_change_days: float = 3, max_tweak_days: float = 30) -> list[Case]:
    """Cases worth learning from: every fix and revert, plus quick rework of other kinds."""
    groups: dict[tuple[str, str], list[Event]] = defaultdict(list)
    for e in scan.events:
        groups[(e.origin, e.later)].append(e)

    cases = []
    for (origin, later), evs in groups.items():
        o = scan.ai_commits.get(origin)
        if not o:
            continue
        first = evs[0]
        kind = first.kind
        days = first.delay / DAY
        if kind == CHANGE and days > max_change_days:
            continue
        if kind == TWEAK and days > max_tweak_days:
            continue
        hunks = [(e.path, e.removed, e.added) for e in evs if e.explicit_revert or _substantive(e.removed)]
        if not hunks:
            continue
        path_lines: dict[str, int] = defaultdict(int)
        for e in evs:
            path_lines[e.path] += e.lines
        cases.append(Case(
            id=f"{origin[:7]}-{later[:7]}",
            origin=origin, later=later, agent=o.agent, model=o.model,
            origin_subject=o.subject, later_subject=first.later_subject,
            kind=kind, by_human=first.later_agent is None,
            delay_days=round(days, 2),
            lines=sum(path_lines.values()),
            paths=sorted(path_lines),
            hunks=hunks,
            path_lines=dict(path_lines),
            later_removed=first.later_removed,
        ))
    cases.sort(key=lambda c: -c.weight)
    return cases


def _sample_hunks(c: Case, limit: int):
    if len(c.hunks) <= limit:
        return c.hunks
    by_file = defaultdict(list)
    for hunk in c.hunks:
        by_file[hunk[0]].append(hunk)
    source, tests, docs = [], [], []
    for path in by_file:
        p = PurePosixPath(path.lower())
        if p.suffix in {".md", ".rst", ".adoc"} or "docs" in p.parts:
            docs.append(path)
        elif ({"test", "tests", "spec", "__tests__"}.intersection(p.parts) or
              re.search(r"(^test_|[._](test|spec)\.|_test\.)", p.name)):
            tests.append(path)
        else:
            source.append(path)
    # Alternate file types, then take one block per file before taking another from any file.
    paths = [p for group in zip_longest(source, tests, docs) for p in group if p is not None]
    rounds = zip_longest(*(by_file[p] for p in paths))
    return list(islice((h for group in rounds for h in group if h is not None), limit))


def render(c: Case, max_hunks: int = 6) -> str:
    who = "a commit with no agent marker" if c.by_human else "an agent's commit"
    head = (
        f"### case {c.id}\n"
        f"agent commit ({c.agent}{', ' + c.model if c.model else ''}): {c.origin_subject}\n"
        f"changed {c.delay_days:g} days later in {who}, classified {c.kind}: {c.later_subject}\n"
        + (f"{c.lines} of the {c.later_removed} lines that commit removed were this agent commit's\n" if c.later_removed else "")
        + f"files: {', '.join(c.paths[:8])}{' ...' if len(c.paths) > 8 else ''}\n"
    )
    body = []
    for path, removed, added in _sample_hunks(c, max_hunks):
        body.append(f"--- {path}")
        body.extend("- " + ln for ln in removed)
        body.extend("+ " + ln for ln in added)
        if not added:
            body.append("  (nothing added in this block)")
    if len(c.hunks) > max_hunks:
        body.append(f"... {len(c.hunks) - max_hunks} more hunks")
    return head + ("```diff\n" + "\n".join(body) + "\n```\n" if body else "")
