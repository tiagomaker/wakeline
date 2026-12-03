"""Plain-text report of how agent-written code fared."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from . import learn, stats
from .mine import Scan


def _c(code: str, s: str, on: bool) -> str:
    return f"\033[{code}m{s}\033[0m" if on else s


def use_color() -> bool:
    return sys.stdout.isatty() and not os.environ.get("NO_COLOR")


def _row(name: str, b: stats.Bucket) -> str:
    md = f"{b.median_days:.1f}d" if b.median_days is not None else "-"
    return (f"  {name[:30]:30} {b.commits:5} {b.lines:8} {b.corrected_pct:8.1f}% {b.early_pct:8.1f}% "
            f"{b.rewritten_pct:9.1f}% {md:>7}")


HEADER = f"  {'':30} {'commits':>5} {'lines':>8} {'fixed':>9} {'fixed<14d':>9} {'rework<14d':>10} {'median':>7}"


def text_report(repo: Path, scan: Scan, color: bool | None = None) -> str:
    on = use_color() if color is None else color
    r = stats.build(scan)
    o = r.overall
    out = [_c("1", f"wakeline · {repo.name}", on),
           f"{r.total_commits} commits, {o.commits} by AI agents ({o.lines} lines they added)."]
    if scan.skipped:
        out.append(f"Left out {len(scan.skipped)} bulk agent commit(s) (imports and scaffolds).")
    if not o.commits:
        out.append("No agent commits found. wakeline recognises Co-Authored-By trailers from Claude, Codex, "
                   "Copilot, Cursor, Aider and Gemini.")
        return "\n".join(out)
    out += ["", _c("1", "Survival of agent-written lines", on), HEADER, _row("all agents", o)]
    if len(r.by_agent) > 1:
        out += [_row(a, b) for a, b in sorted(r.by_agent.items(), key=lambda kv: -kv[1].lines)]
    out += ["", _c("1", "By model", on), HEADER]
    out += [_row(m, b) for m, b in sorted(r.by_model.items(), key=lambda kv: -kv[1].lines)]
    out += ["", "  fixed: share of lines later removed by a commit that fixes or reverts; rework: removed for any reason."]
    if r.fragile:
        out += ["", _c("1", "Files where agent code was corrected most", on)]
        out += [f"  {n:3}x  {lines:5} lines  {p}" for p, lines, n in r.fragile[:10]]
    if r.worst:
        out += ["", _c("1", "Agent commits with the most corrected lines", on)]
        for sha, lines, fixes in r.worst[:6]:
            c = scan.ai_commits[sha]
            out.append(f"  {sha[:7]} {lines:5} lines  {c.subject[:70]}")
            out += [f"           ↳ {f[:80]}" for f in fixes[:2]]
    book = learn.load(repo)
    out += [""]
    if book and book.lessons:
        out.append(f"{len(book.lessons)} lessons in .wakeline/LESSONS.md")
    else:
        out.append("No lessons yet: run `wakeline learn` to distil them with Claude.")
    return "\n".join(out)
