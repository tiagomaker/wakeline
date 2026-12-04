"""Trace what happened to every line an AI agent committed.

For each later commit, the lines it removes or rewrites are blamed in its parent
(the SZZ approach). When a line was last written by an agent's commit, that is an
*event*: the agent's work was changed later, by whom, how soon, and why.
"""

from __future__ import annotations

import hashlib
import json
import os
import time as _time
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import gitio
from .detect import REVERT, authorship, change_kind, is_noise

SCHEMA = 3
SNIPPET = 14  # lines of code kept per side of an event
# An agent commit this large is an import (a mirror, a scaffold, an initial dump), not authored code.
BULK_FILES, BULK_LINES = 200, 30000
# A file this large created in one go is vendored or generated.
BIG_NEW_FILE = 2000


@dataclass
class AICommit:
    sha: str
    agent: str
    model: str | None
    time: int
    subject: str
    lines_added: int
    files: list[str]
    # The lines that were measured, per file: [first line, count] in this commit's version.
    # Only these lines are traced, so the corrected lines are always a subset of the measured ones.
    ranges: dict[str, list[list[int]]] = field(default_factory=dict)

    def line_ids(self) -> set[tuple[str, int]]:
        return {(p, n) for p, rs in self.ranges.items() for start, count in rs for n in range(start, start + count)}


@dataclass
class Event:
    origin: str  # the agent's commit whose lines were changed
    later: str  # the commit that changed them
    path: str
    lines: int  # how many of the origin's lines this hunk removed or rewrote
    kind: str  # revert | fix | tweak | change
    later_agent: str | None  # None: the later commit has no agent marker (most likely a person)
    later_subject: str
    delay: int  # seconds between the two commits
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)
    explicit_revert: bool = False
    # Which of the origin's lines these are: the file's name in the origin commit and the line
    # numbers there. Two branches that fix the same line give the same ids, so it counts once.
    origin_path: str = ""
    origin_lines: list[int] = field(default_factory=list)

    def line_ids(self) -> set[tuple[str, int]]:
        return {(self.origin_path, n) for n in self.origin_lines}


@dataclass
class Scan:
    schema: int = SCHEMA
    head: str | None = None
    head_time: int = 0  # commit time of head: how long the newest agent code has been observed
    scanned_at: int = 0
    total_commits: int = 0
    processed: list[str] = field(default_factory=list)
    ai_paths: list[str] = field(default_factory=list)
    ai_commits: dict[str, AICommit] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)  # agent commits left out, and why
    events: list[Event] = field(default_factory=list)

    def to_json(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Scan":
        s = cls(**{k: v for k, v in d.items() if k not in ("ai_commits", "events")})
        s.ai_commits = {k: AICommit(**v) for k, v in d.get("ai_commits", {}).items()}
        s.events = [Event(**e) for e in d.get("events", [])]
        return s


def data_dir(repo: Path) -> Path:
    """Lessons live in the repository, to be reviewed and committed."""
    return repo / ".wakeline"


def cache_dir(repo: Path) -> Path:
    """Scans are rebuilt from git at will, so they stay out of the repository."""
    base = Path(os.environ.get("WAKELINE_CACHE") or Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "wakeline")
    key = hashlib.sha1(str(repo.resolve()).encode()).hexdigest()[:10]
    return base / "repos" / f"{repo.name}-{key}"


def cache_path(repo: Path) -> Path:
    return cache_dir(repo) / "scan.json"


def load(repo: Path) -> Scan | None:
    p = cache_path(repo)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if d.get("schema") != SCHEMA:
        return None
    return Scan.from_json(d)


def save(repo: Path, scan: Scan) -> None:
    p = cache_path(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(scan.to_json(), ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _clip(lines: list[str]) -> list[str]:
    out = [ln[:200] for ln in lines[:SNIPPET]]
    if len(lines) > SNIPPET:
        out.append(f"... ({len(lines) - SNIPPET} more lines)")
    return out


def scan(repo: Path, full: bool = False, progress=None, workers: int | None = None) -> Scan:
    """Scan the repository, reusing the previous scan when history only grew."""
    repo = gitio.repo_root(repo)
    head = gitio.head(repo)
    prev = None if full else load(repo)
    if prev and prev.head == head:
        return prev  # nothing new: no need to read the history at all
    if prev and prev.head and not (head and gitio.is_ancestor(repo, prev.head, head)):
        prev = None  # history was rewritten, or another branch is checked out: start over

    s = prev or Scan()
    done = set(s.processed)
    if not head:
        todo = []
    elif prev and prev.head:
        todo = [c for c in gitio.commits(repo, head, f"^{prev.head}") if c.sha not in done]
    else:
        todo = gitio.commits(repo, head)
    by_sha = {c.sha: c for c in todo}
    if not todo:
        s.head = head
        return s
    touched = gitio.touched_files(repo, [head] + ([f"^{prev.head}"] if prev and prev.head else []))

    # 1. A cheap chronological pass over file names: which commits are agents', which paths
    #    hold agent lines (following renames), and which later commits touch those paths.
    ai_paths = set(s.ai_paths)
    authors = {}
    candidates = []  # later commits that may rewrite agent lines
    seen_ai = bool(s.ai_commits)
    for c in todo:
        if len(c.parents) > 1:
            continue
        a = authorship(c)
        files = touched.get(c.sha, [])
        written = sum(1 for _, new in files if new and not is_noise(new))
        if a.agent:
            if written >= BULK_FILES:
                s.skipped[c.sha] = f"bulk commit: {written} files"
            else:
                authors[c.sha] = a
        if c.parents and (seen_ai or a.agent) and any(old in ai_paths for old, _ in files):
            candidates.append(c)
        if a.agent:
            seen_ai = True
            if written < BULK_FILES:
                ai_paths.update(new for _, new in files if new and not is_noise(new))
        for old, new in files:
            if old in ai_paths and new:
                ai_paths.add(new)

    pool = ThreadPoolExecutor(max_workers=workers or min(8, (os.cpu_count() or 2)))
    total = len(authors) + len(candidates)  # bulk commits are not in authors
    count = 0

    def tick():
        nonlocal count
        count += 1
        if progress:
            progress(count, total)

    # 2. Measure each agent commit (in parallel).
    def measure(sha: str):
        c = by_sha[sha]
        diff = gitio.commit_diff(repo, sha, c.parents[0] if c.parents else None)
        ranges, added = {}, 0
        for fd in diff:
            if fd.binary or fd.new_path is None or is_noise(fd.new_path):
                continue
            n = sum(len(h.added) for h in fd.hunks)
            if fd.old_path is None and n >= BIG_NEW_FILE:
                continue
            if n:
                ranges[fd.new_path] = [[h.new_start, h.new_count] for h in fd.hunks if h.added]
                added += n
        return sha, ranges, added

    measured = [sha for sha in authors if sha not in s.skipped]
    for sha, ranges, added in pool.map(measure, measured):
        tick()
        c, a = by_sha[sha], authors[sha]
        if len(ranges) >= BULK_FILES or added >= BULK_LINES:
            s.skipped[sha] = f"bulk commit: {added} lines in {len(ranges)} files"
        elif added:
            s.ai_commits[sha] = AICommit(sha, a.agent, a.model, c.time, c.subject, added, list(ranges), ranges)

    measured_lines = _Measured(s.ai_commits)

    # 3. Blame what each candidate commit removed (in parallel).
    def trace(c: gitio.Commit):
        parent = c.parents[0]
        diff = gitio.commit_diff(repo, c.sha, parent)
        agent = authors[c.sha].agent if c.sha in authors else None
        return _trace(repo, c, parent, diff, s, ai_paths, agent, measured_lines)

    for evs in pool.map(trace, candidates):
        tick()
        s.events.extend(evs)
    pool.shutdown()

    s.processed.extend(c.sha for c in todo)
    s.ai_paths = sorted(ai_paths)
    s.head = head
    s.head_time = by_sha[head].time if head in by_sha else gitio.commit_time(repo, head)
    s.total_commits = gitio.count_commits(repo, head)
    s.scanned_at = int(_time.time())
    save(repo, s)
    return s


class _Measured:
    """Answers "was this line of that agent commit measured?" quickly, by binary search."""

    def __init__(self, ai_commits: dict[str, AICommit]):
        self.starts: dict[tuple[str, str], tuple[list[int], list[int]]] = {}
        for sha, c in ai_commits.items():
            for path, rs in c.ranges.items():
                rs = sorted(rs)
                self.starts[(sha, path)] = ([r[0] for r in rs], [r[0] + r[1] for r in rs])

    def __contains__(self, key: tuple[str, str, int]) -> bool:
        sha, path, line = key
        found = self.starts.get((sha, path))
        if not found:
            return False
        starts, ends = found
        i = bisect_right(starts, line) - 1
        return i >= 0 and line < ends[i]


def _trace(repo: Path, c: gitio.Commit, parent: str, diff, s: Scan, ai_paths: set[str], agent: str | None,
           measured: _Measured) -> list[Event]:
    kind = change_kind(c)
    events: list[Event] = []

    # `git revert` names its target: the whole commit was undone.
    explicit = {t for t in gitio.reverted_shas(c.message)}
    reverted = set()
    for short in explicit:
        target = next((sha for sha in s.ai_commits if sha.startswith(short)), None)
        if target:
            o = s.ai_commits[target]
            reverted.add(target)
            events.append(Event(target, c.sha, "*", o.lines_added, REVERT, agent, c.subject,
                                c.time - o.time, explicit_revert=True))

    for fd in diff:
        path = fd.old_path
        if fd.binary or path is None or is_noise(path) or path not in ai_paths:
            continue
        hunks = [h for h in fd.hunks if h.old_count > 0]
        if not hunks:
            continue
        ranges = [(h.old_start, h.old_start + h.old_count - 1) for h in hunks]
        blame = gitio.blame_lines(repo, parent, path, ranges)
        for h in hunks:
            # Keep only lines that an agent commit wrote and that its measurement counted.
            owners = []
            for k in range(h.old_count):
                b = blame.get(h.old_start + k)
                owners.append(b if b and b[0] != c.sha and b[0] not in reverted and b in measured else None)
            groups: dict[tuple[str, str], list[int]] = {}
            for b in owners:
                if b:
                    groups.setdefault((b[0], b[1]), []).append(b[2])
            for (origin, origin_path), lines in groups.items():
                removed = [h.removed[k] for k, b in enumerate(owners)
                           if b and b[:2] == (origin, origin_path) and k < len(h.removed)]
                events.append(Event(
                    origin, c.sha, path, len(lines), kind, agent, c.subject,
                    c.time - s.ai_commits[origin].time,
                    _clip(removed), _clip(h.added),
                    origin_path=origin_path, origin_lines=lines,
                ))
    return events
