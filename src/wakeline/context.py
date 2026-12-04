"""What wakeline tells an agent: at the start of a session, and before it edits a file.

Kept fast and stdlib-only: these run inside Claude Code hooks on every session and edit.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from . import cases as cases_mod
from . import learn, stats
from .detect import FIX, REVERT
from .mine import Scan, cache_dir

MAX_SESSION_LESSONS = 8
MAX_FILE_LESSONS = 4


def index_path(repo: Path) -> Path:
    return cache_dir(repo) / "index.json"


def build_index(repo: Path, scan: Scan) -> dict:
    """Per-file history of corrections, plus the headline numbers."""
    files: dict[str, dict] = defaultdict(lambda: {"cases": 0, "lines": 0, "recent": []})
    for c in cases_mod.build(scan):
        if c.kind not in (FIX, REVERT):
            continue
        for p in c.paths:
            f = files[p]
            f["cases"] += 1
            f["lines"] += c.path_lines.get(p, 0)
            f["recent"].append({
                "agent_commit": c.origin_subject[:100],
                "fix": c.later_subject[:100],
                "days": c.delay_days,
                "by": "unmarked" if c.by_human else "agent",
                "case": c.id,
            })
    for f in files.values():
        f["recent"] = sorted(f["recent"], key=lambda r: r["days"])[:3]
    r = stats.build(scan)
    idx = {
        "head": scan.head,
        "summary": {
            "ai_commits": r.overall.commits,
            "ai_lines": r.overall.lines,
            "corrected_pct": round(r.overall.corrected_pct, 1),
            "early_pct": None if r.overall.early_pct is None else round(r.overall.early_pct, 1),
            "rewritten_pct": None if r.overall.rewritten_pct is None else round(r.overall.rewritten_pct, 1),
        },
        "files": dict(files),
    }
    p = index_path(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
    return idx


def load_index(repo: Path) -> dict | None:
    try:
        return json.loads(index_path(repo).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _n(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _ago(days: float) -> str:
    if days < 1:
        return f"{max(1, round(days * 24))} h later"
    return f"{days:.0f} days later" if days >= 2 else "1 day later"


def session_brief(repo: Path, idx: dict | None, book: learn.LessonBook | None) -> str:
    if not idx:
        return ""
    s = idx["summary"]
    if not s["ai_commits"]:
        return ""
    head = (f"{_n(s['ai_commits'], 'commit')} with an AI agent marker, {_n(s['ai_lines'], 'line')}. "
            f"{s['corrected_pct']}% of those lines were later removed by a commit classified as a fix or revert")
    if s.get("early_pct") is not None:
        head += (f" ({s['early_pct']}% within two weeks); {s['rewritten_pct']}% were rewritten within two weeks "
                 "for any reason (two-week rates count code at least two weeks old).")
    else:
        head += "."
    lines = ["wakeline: what happened to code AI agents committed in this repository.", head]
    if book and book.lessons:
        lines.append("Lessons learned from those corrections (follow them; full text in .wakeline/LESSONS.md):")
        for l in book.ranked()[:MAX_SESSION_LESSONS]:
            where = "" if l.repo_wide else f" [{', '.join(l.scope[:3])}]"
            lines.append(f"- ({l.severity}) {l.rule}{where}")
        rest = len(book.lessons) - MAX_SESSION_LESSONS
        if rest > 0:
            lines.append(f"- ... {rest} more in .wakeline/LESSONS.md")
    hot = sorted(idx["files"].items(), key=lambda kv: (-kv[1]["cases"], -kv[1]["lines"]))[:5]
    if hot:
        lines.append("Files where agent code was corrected most: "
                     + ", ".join(f"{p} ({v['cases']}x)" for p, v in hot)
                     + ". You will get their history before editing them.")
    return "\n".join(lines)


def file_brief(repo: Path, rel: str, idx: dict | None, book: learn.LessonBook | None) -> str:
    out = []
    lessons = [l for l in (book.ranked() if book else []) if not l.repo_wide and l.applies_to(rel)]
    for l in lessons[:MAX_FILE_LESSONS]:
        out.append(f"- lesson ({l.severity}): {l.rule} Why: {l.why}")
    f = (idx or {}).get("files", {}).get(rel)
    if f:
        out.append(f"- agent code in this file was corrected {_n(f['cases'], 'time')} ({_n(f['lines'], 'line')}). Recent:")
        for r in f["recent"]:
            who = "an agent" if r["by"] == "agent" else "a commit with no agent marker"
            out.append(f"  - \"{r['agent_commit']}\" was fixed {_ago(r['days'])} by {who}: \"{r['fix']}\" (case {r['case']})")
    if not out:
        return ""
    return f"wakeline: {rel} has a history. Before you change it, see what happened to earlier agent changes to it:\n" + "\n".join(out)
