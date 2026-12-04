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
from .detect import CHANGE, REVERT, authorship, change_kind, is_noise

SCHEMA = 6
MAX_TIPS = 40  # heads remembered, so that switching branches only reads what is new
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
    later_removed: int = 0  # every line the later commit removed: how much of it was about this origin

    def line_ids(self) -> set[tuple[str, int]]:
        return {(self.origin_path, n) for n in self.origin_lines}


@dataclass
class Scan:
    schema: int = SCHEMA
    head: str | None = None
    head_time: int = 0  # time of head: how long the newest agent code has been observed
    scanned_at: int = 0
    total_commits: int = 0
    processed: list[str] = field(default_factory=list)
    tips: list[str] = field(default_factory=list)  # heads scanned so far; `processed` holds their histories
    ai_paths: list[str] = field(default_factory=list)
    ai_commits: dict[str, AICommit] = field(default_factory=dict)
    skipped: dict[str, str] = field(default_factory=dict)  # agent commits left out, and why
    events: list[Event] = field(default_factory=list)
    shallow_boundaries: list[str] = field(default_factory=list)

    def to_json(self) -> dict:
        d = asdict(self)
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Scan":
        names = set(cls.__dataclass_fields__) - {"ai_commits", "events"}
        s = cls(**{k: v for k, v in d.items() if k in names})
        s.ai_commits = {k: AICommit(**v) for k, v in d.get("ai_commits", {}).items()}
        s.events = [Event(**e) for e in d.get("events", [])]
        return s


def data_dir(repo: Path) -> Path:
    """Lessons live in the repository, to be reviewed and committed."""
    return repo / ".wakeline"


def cache_root() -> Path:
    """Where the scans and the hooks' session state go: WAKELINE_CACHE, else the user's cache directory."""
    return Path(os.environ.get("WAKELINE_CACHE") or Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "wakeline")


def cache_dir(repo: Path) -> Path:
    """Scans are rebuilt from git at will, so they stay out of the repository."""
    key = hashlib.sha1(str(repo.resolve()).encode()).hexdigest()[:10]
    return cache_root() / "repos" / f"{repo.name}-{key}"


def cache_path(repo: Path) -> Path:
    """One scan for the repository and all its worktrees: commits are the same wherever they are checked out."""
    return cache_dir(gitio.shared_root(repo)) / "scan.json"


def load(repo: Path, boundaries: list[str] | None = None) -> Scan | None:
    p = cache_path(repo)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if boundaries is None:
        boundaries = gitio.shallow_boundaries(repo)
    if d.get("schema") != SCHEMA or d.get("shallow_boundaries") != boundaries:
        return None
    return Scan.from_json(d)


def save(repo: Path, scan: Scan) -> None:
    p = cache_path(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(f".{os.getpid()}.tmp")  # two worktrees may scan at once
    tmp.write_text(json.dumps(scan.to_json(), ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def _clip(lines: list[str]) -> list[str]:
    out = [ln[:200] for ln in lines[:SNIPPET]]
    if len(lines) > SNIPPET:
        out.append(f"... ({len(lines) - SNIPPET} more lines)")
    return out


def _known(s: Scan) -> list[str]:
    return [f"^{t}" for t in (s.tips or ([s.head] if s.head else []))]


def pending(repo: Path, head: str | None) -> int:
    """How many commits a scan would have to read now."""
    if not head:
        return 0
    s = load(repo)
    return gitio.count_commits(repo, head, *(_known(s) if s else []))


def scan(repo: Path, full: bool = False, progress=None, workers: int | None = None) -> Scan:
    """What happened to agent code in the history of HEAD.

    The cache holds facts about commits (what an agent commit added, which agent lines a later
    commit removed), and a commit's facts are the same on every branch. So a scan reads only the
    commits no earlier scan has seen, whichever branch or worktree asks, and the answer is the
    part of the cache that HEAD can reach.
    """
    repo = gitio.repo_root(repo)
    head = gitio.head(repo)
    boundaries = gitio.shallow_boundaries(repo)
    if not head:
        return Scan(shallow_boundaries=boundaries)
    s = None if full else load(repo, boundaries)
    if s and s.head == head and len(s.processed) == s.total_commits:
        return s  # nothing new, and nothing from other branches to leave out
    s = s or Scan(shallow_boundaries=boundaries)
    if head not in s.tips:
        done = set(s.processed)
        todo = [c for c in gitio.commits(repo, head, *_known(s)) if c.sha not in done]
        if todo:
            _process(repo, s, todo, gitio.touched_files(repo, [head, *_known(s)]), progress, workers)
        s.tips = ([head] + s.tips)[:MAX_TIPS]
    elif s.head == head:
        return _view(repo, s, head)
    s.head = head
    s.head_time = gitio.author_time(repo, head)
    s.total_commits = gitio.count_commits(repo, head)
    s.scanned_at = int(_time.time())
    if len(s.processed) > 2 * s.total_commits + 1000:
        s = _view(repo, s, head)  # branches long gone: keep what HEAD reaches
        s.tips = [head]
    save(repo, s)
    return _view(repo, s, head)


def _view(repo: Path, s: Scan, head: str) -> Scan:
    """The part of the cache that `head` can reach."""
    if len(s.processed) == s.total_commits:
        return s
    reach = set(gitio.rev_list(repo, head))
    return Scan(
        head=head, head_time=s.head_time, scanned_at=s.scanned_at, total_commits=s.total_commits,
        processed=[sha for sha in s.processed if sha in reach], tips=s.tips, ai_paths=s.ai_paths,
        ai_commits={k: v for k, v in s.ai_commits.items() if k in reach},
        skipped={k: v for k, v in s.skipped.items() if k in reach},
        events=[e for e in s.events if e.later in reach and e.origin in reach],
        shallow_boundaries=s.shallow_boundaries,
    )


def _process(repo: Path, s: Scan, todo: list[gitio.Commit], touched: dict, progress, workers: int | None) -> None:
    by_sha = {c.sha: c for c in todo}

    # 1. A cheap chronological pass over file names: which commits are agents', which paths
    #    hold agent lines (following renames), and which later commits touch those paths. Paths
    #    from other branches only make this filter let more commits through; blame decides.
    ai_paths = set(s.ai_paths)
    authors = {}
    candidates = []  # later commits that may rewrite agent lines
    seen_ai = bool(s.ai_commits)
    boundaries = set(s.shallow_boundaries)
    for c in todo:
        if len(c.parents) > 1 or c.sha in boundaries:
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
    removed_total = sum(h.old_count for fd in diff if not fd.binary and not is_noise(fd.old_path or fd.new_path)
                        for h in fd.hunks)

    # The message identifies the target. Blame below measures how much was actually undone.
    named = gitio.revert_references(c.message) if kind == REVERT else []
    targets: dict[str, str | None] = {}
    for ref, mainline_ref in named:
        target = gitio.resolve(repo, ref)
        if target and gitio.is_ancestor(repo, target, parent):
            parents = gitio.git(repo, "show", "-s", "--format=%P", target).split()
            mainline = parents[0] if len(parents) > 1 else None
            if mainline_ref:
                mainline = gitio.resolve(repo, mainline_ref)
            if mainline_ref and mainline not in parents:
                continue
            targets[target] = mainline
    kinds: dict[str, str] = {}

    def kind_of(origin: str) -> str:
        if not named:
            return kind
        if origin not in kinds:
            covered = origin in targets or any(
                mainline and gitio.is_ancestor(repo, origin, target) and not gitio.is_ancestor(repo, origin, mainline)
                for target, mainline in targets.items()
            )
            kinds[origin] = REVERT if covered else CHANGE
        return kinds[origin]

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
                owners.append(b if b and b[0] != c.sha and b in measured else None)
            groups: dict[tuple[str, str], list[int]] = {}
            for b in owners:
                if b:
                    groups.setdefault((b[0], b[1]), []).append(b[2])
            for (origin, origin_path), lines in groups.items():
                removed = [h.removed[k] for k, b in enumerate(owners)
                           if b and b[:2] == (origin, origin_path) and k < len(h.removed)]
                events.append(Event(
                    origin, c.sha, path, len(lines), kind_of(origin), agent, c.subject,
                    max(0, c.time - s.ai_commits[origin].time),  # author dates: a rebase can put them out of order
                    _clip(removed), _clip(h.added),
                    explicit_revert=origin in targets, origin_path=origin_path, origin_lines=lines,
                    later_removed=removed_total,
                ))
    return events
