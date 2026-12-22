"""Thin wrappers around the git CLI. Everything wakeline knows comes from here."""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

FIELD = "\x1f"
RECORD = "\x1e"


class GitError(RuntimeError):
    pass


def git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        # Settings of the user's that would change the output read here: escaped file names, and
        # signature checks printed among the commits.
        ["git", "-C", str(repo), "-c", "core.quotepath=off", "-c", "log.showSignature=false", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args[:3])}: {proc.stderr.strip()}")
    return proc.stdout


def repo_root(path: Path) -> Path:
    return Path(git(path, "rev-parse", "--show-toplevel").strip())


def repo_path(repo: Path, path: str) -> str:
    """Use Git's spelling of a path, including the leading dot in hidden names."""
    p = Path(path)
    if p.is_absolute():
        try:
            p = p.resolve().relative_to(repo.resolve())
        except ValueError:
            pass
    return p.as_posix()


def shallow_boundaries(repo: Path) -> list[str]:
    path = repo / git(repo, "rev-parse", "--git-path", "shallow").strip()
    try:
        return sorted(path.read_text(encoding="ascii").split())
    except FileNotFoundError:
        return []


def head(repo: Path) -> str | None:
    out = git(repo, "rev-parse", "--verify", "-q", "HEAD", check=False).strip()
    return out or None


@dataclass
class Commit:
    sha: str
    parents: list[str]
    author: str
    email: str
    time: int
    message: str

    @property
    def subject(self) -> str:
        return self.message.split("\n", 1)[0].strip()


def commits(repo: Path, *revs: str) -> list[Commit]:
    """All commits reachable from the revisions (default HEAD; `^X` excludes X's history), oldest first."""
    fmt = FIELD.join(["%H", "%P", "%an", "%ae", "%at", "%B"]) + RECORD
    out = git(repo, "log", "--reverse", "--topo-order", "--ignore-missing", f"--format={fmt}", *(revs or ("HEAD",)))
    result = []
    for rec in out.split(RECORD):
        rec = rec.strip("\n")
        if not rec:
            continue
        sha, parents, an, ae, at, body = rec.split(FIELD, 5)
        result.append(Commit(sha, parents.split(), an, ae, int(at), body.strip()))
    return result


@dataclass
class Hunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    removed: list[str] = field(default_factory=list)
    added: list[str] = field(default_factory=list)


@dataclass
class FileDiff:
    old_path: str | None
    new_path: str | None
    hunks: list[Hunk] = field(default_factory=list)
    binary: bool = False


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _unquote(raw: str) -> str:
    """A path as git prints it, without its quotes. core.quotepath=off leaves UTF-8 alone; a name
    with a quote, a backslash or a control character still comes quoted and escaped."""
    if len(raw) > 1 and raw.startswith('"') and raw.endswith('"'):
        return raw[1:-1].encode("utf-8").decode("unicode_escape").encode("latin-1").decode("utf-8", "replace")
    return raw


def _diff_path(raw: str, prefix: str) -> str | None:
    raw = raw.rstrip("\t")
    if raw == "/dev/null":
        return None
    raw = _unquote(raw)
    return raw[len(prefix):] if raw.startswith(prefix) else raw


def commit_diff(repo: Path, sha: str, parent: str | None = None) -> list[FileDiff]:
    """Zero-context diff of a commit against its first parent, ignoring whitespace."""
    # The prefixes are spelled out: with diff.noprefix set, a top-level directory `a/` would be cut off.
    # So is the space between hunks: diff.interHunkContext would join them, unchanged lines included.
    opts = ["--no-color", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/", "-U0",
            "--inter-hunk-context=0", "-w", "-M"]
    if parent:
        out = git(repo, "diff", *opts, parent, sha)
    else:
        out = git(repo, "show", *opts, "--format=", sha)
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    hunk: Hunk | None = None
    for line in out.split("\n"):
        if line.startswith("diff --git "):
            cur = FileDiff(None, None)
            files.append(cur)
            hunk = None
        elif cur is None:
            continue
        elif hunk is None and line.startswith("--- "):
            cur.old_path = _diff_path(line[4:], "a/")
        elif hunk is None and line.startswith("+++ "):
            cur.new_path = _diff_path(line[4:], "b/")
        elif line.startswith("Binary files"):
            cur.binary = True
        elif line.startswith("@@"):
            m = _HUNK.match(line)
            if not m:
                continue
            hunk = Hunk(
                int(m.group(1)),
                int(m.group(2)) if m.group(2) is not None else 1,
                int(m.group(3)),
                int(m.group(4)) if m.group(4) is not None else 1,
            )
            cur.hunks.append(hunk)
        elif hunk is not None and line.startswith("-"):
            hunk.removed.append(line[1:])
        elif hunk is not None and line.startswith("+"):
            hunk.added.append(line[1:])
    return files


def touched_files(repo: Path, rev_args: list[str]) -> dict[str, list[tuple[str | None, str | None]]]:
    """For each non-merge commit in range: the (old path, new path) pairs it touched. One cheap git call."""
    out = git(repo, "log", "--no-merges", "-M", "--name-status", "--ignore-missing", "--format=@%H", *rev_args)
    result: dict[str, list[tuple[str | None, str | None]]] = {}
    cur: list | None = None
    for line in out.split("\n"):
        if line.startswith("@"):
            cur = result.setdefault(line[1:].strip(), [])
        elif line and cur is not None:
            parts = [_unquote(part) for part in line.split("\t")]
            st = parts[0]
            if st.startswith(("R", "C")) and len(parts) >= 3:
                cur.append((parts[1] if st[0] == "R" else None, parts[2]))
            elif st == "A" and len(parts) >= 2:
                cur.append((None, parts[1]))
            elif st == "D" and len(parts) >= 2:
                cur.append((parts[1], None))
            elif len(parts) >= 2:
                cur.append((parts[1], parts[1]))
    return result


_BLAME_HEADER = re.compile(r"^([0-9a-f]{40}|[0-9a-f]{64}) (\d+) (\d+)(?: (\d+))?$")


def blame_lines(repo: Path, rev: str, path: str, ranges: list[tuple[int, int]]) -> dict[int, tuple[str, str, int]]:
    """For each line number (in `rev`) of the given inclusive ranges: the commit that last wrote it,
    the file's name in that commit and the line's number there. Together they identify the line."""
    if not ranges:
        return {}
    args = ["--porcelain", "-w", "-M"]
    for start, end in ranges:
        args += ["-L", f"{start},{end}"]
    args += [rev, "--", path]
    # Blame prints nothing when blame.ignoreRevsFile names a file this repository does not have, as a
    # global setting does in most of them. The lines are then traced without it.
    out = git(repo, "blame", *args, check=False) or git(repo, "blame", "--no-ignore-revs-file", *args, check=False)
    result: dict[int, tuple[str, str, int]] = {}
    # Porcelain names a commit's file after the first line of a group, and only the first time the
    # commit appears: its later groups come without a name and take the one remembered for it.
    names: dict[str, str] = {}
    first = 0  # the final line number that opened the current group
    for line in out.split("\n"):
        m = _BLAME_HEADER.match(line)
        if m:
            sha, final = m.group(1), int(m.group(3))
            if m.group(4) is not None:
                first = final
            result[final] = (sha, names.get(sha, path), int(m.group(2)))
        elif line.startswith("filename ") and first in result:
            sha, _, orig = result[first]
            names[sha] = _unquote(line[9:])
            result[first] = (sha, names[sha], orig)
    return result


def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", older, newer],
                          capture_output=True).returncode == 0


def count_commits(repo: Path, *revs: str) -> int:
    return int(git(repo, "rev-list", "--count", "--ignore-missing", *revs, check=False).strip() or 0)


def rev_list(repo: Path, *revs: str) -> list[str]:
    return git(repo, "rev-list", "--ignore-missing", *revs, check=False).split()


def resolve(repo: Path, rev: str) -> str | None:
    return git(repo, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}", check=False).strip() or None


def author_time(repo: Path, rev: str) -> int:
    return int(git(repo, "log", "-1", "--format=%at", rev, check=False).strip() or 0)


def shared_root(repo: Path) -> Path:
    """The main checkout a worktree belongs to (the repository itself when it is not a worktree)."""
    common = git(repo, "rev-parse", "--git-common-dir", check=False).strip()
    if not common:
        return repo
    p = (repo / common).resolve()
    return p.parent if p.name == ".git" else p


def file_count_lines(repo: Path, rev: str, path: str) -> int:
    out = git(repo, "cat-file", "-p", f"{rev}:{path}", check=False)
    return out.count("\n")


def revert_references(message: str) -> list[tuple[str, str]]:
    """Return each Git revert target and its selected mainline parent, if present."""
    return re.findall(r"^This reverts commit ([0-9a-f]{7,64})"
                      r"(?:,\s+reversing\s+changes made to ([0-9a-f]{7,64}))?\.$", message, re.M)
