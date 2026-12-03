"""Claude Code hook entry points. They never fail the session: on any error they stay silent."""

from __future__ import annotations

import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

from . import context, gitio, learn, mine

MAX_HOOK_COMMITS = 300  # beyond this, leave the rescan to `wakeline scan`


def _state_dir() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "wakeline" / "sessions"


def _emit(event: str, text: str) -> None:
    if text:
        json.dump({"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}, sys.stdout)


def _repo(cwd: str | None) -> Path | None:
    try:
        root = gitio.repo_root(Path(cwd or os.getcwd()))
    except (gitio.GitError, OSError):
        return None
    return root


def refresh(repo: Path) -> dict | None:
    """Bring the scan and the index up to date with HEAD, when that is cheap."""
    idx = context.load_index(repo)
    head = gitio.head(repo)
    if idx and idx.get("head") == head:
        return idx
    prev = mine.load(repo)
    if prev is not None and prev.head != head:
        since = [f"^{prev.head}"] if prev.head else []
        new = gitio.git(repo, "rev-list", "--count", head, *since, check=False).strip()
        if int(new or 0) > MAX_HOOK_COMMITS:
            return idx
        prev = mine.scan(repo)
    elif prev is None:
        if int(gitio.git(repo, "rev-list", "--count", "HEAD", check=False).strip() or 0) > MAX_HOOK_COMMITS:
            return idx
        prev = mine.scan(repo)
    return context.build_index(repo, prev)


def session_start(payload: dict) -> None:
    repo = _repo(payload.get("cwd"))
    if not repo:
        return
    idx = refresh(repo)
    _emit("SessionStart", context.session_brief(repo, idx, learn.load(repo)))


MAX_FILES_PER_CALL = 3
_PATCH_FILE = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.M)


def targets(payload: dict) -> list[str]:
    """The files a tool call is about to read or change.

    Claude Code names them (Read, Edit, Write: file_path). Codex edits through apply_patch, whose
    patch text names them, and reads through its shell, so a shell command is searched for paths.
    """
    tool_input = payload.get("tool_input") or {}
    if isinstance(tool_input, str):
        tool_input = {"command": tool_input}
    direct = tool_input.get("file_path") or tool_input.get("notebook_path") or tool_input.get("path")
    if direct:
        return [direct]
    command = tool_input.get("command") or tool_input.get("cmd") or ""
    if isinstance(command, list):
        command = " ".join(map(str, command))
    if "*** Begin Patch" in command or payload.get("tool_name") == "apply_patch":
        return [m.group(1) or m.group(2) for m in _PATCH_FILE.finditer(command)]
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    return [w for w in words if "/" in w or "." in w.lstrip(".")]


def pre_edit(payload: dict) -> None:
    found = targets(payload)
    if not found:
        return
    repo = _repo(payload.get("cwd"))
    if not repo:
        return
    cwd = Path(payload.get("cwd") or repo)
    idx = context.load_index(repo)
    book = learn.load(repo)
    known = set((idx or {}).get("files", {}))
    rels = []
    for t in found:
        p = Path(t) if Path(t).is_absolute() else cwd / t
        try:
            rel = p.resolve().relative_to(repo.resolve()).as_posix()
        except (ValueError, OSError):
            continue
        # A shell command names many words; keep only files wakeline has something to say about.
        if rel in known or any(not l.repo_wide and l.applies_to(rel) for l in (book.lessons if book else [])):
            if rel not in rels:
                rels.append(rel)
    if not rels:
        return

    # Say it once per file per session; the agent keeps it in context after that.
    sid = payload.get("session_id") or "nosession"
    state = _state_dir()
    state.mkdir(parents=True, exist_ok=True)
    state_file = state / f"{re.sub(r'[^A-Za-z0-9_.-]', '_', sid)}.json"
    seen = set(json.loads(state_file.read_text())) if state_file.exists() else set()
    fresh = [r for r in rels if r not in seen][:MAX_FILES_PER_CALL]
    if not fresh:
        return
    texts = [context.file_brief(repo, rel, idx, book) for rel in fresh]
    seen.update(fresh)
    state_file.write_text(json.dumps(sorted(seen)))
    _prune()
    _emit("PreToolUse", "\n\n".join(t for t in texts if t))


def _prune(days: int = 7) -> None:
    cutoff = time.time() - days * 86400
    for f in _state_dir().glob("*.json"):
        try:
            if f.stat().st_mtime < cutoff:
                f.unlink()
        except OSError:
            pass


def run(name: str) -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        payload = {}
    try:
        {"session-start": session_start, "pre-edit": pre_edit}[name](payload)
    except Exception as exc:  # a hook must never break the session
        if os.environ.get("WAKELINE_DEBUG"):
            raise
        print(f"wakeline: {exc}", file=sys.stderr)
    return 0
