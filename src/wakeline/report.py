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


def pct(v: float | None, width: int) -> str:
    return f"{v:{width - 1}.1f}%" if v is not None else f"{'-':>{width}}"


def _row(name: str, b: stats.Bucket) -> str:
    md = f"{b.median_days:.1f}d" if b.median_days is not None else "-"
    return (f"  {name[:30]:30} {b.commits:5} {b.lines:8} {pct(b.corrected_pct, 9)} {b.settled_lines:8} "
            f"{pct(b.early_pct, 9)} {pct(b.rewritten_pct, 10)} {md:>7}")


HEADER = (f"  {'':30} {'commits':>5} {'lines':>8} {'fixed':>9} {'settled':>8} {'fixed<14d':>9} "
          f"{'rework<14d':>10} {'median':>7}")


def text_report(repo: Path, scan: Scan, color: bool | None = None) -> str:
    on = use_color() if color is None else color
    r = stats.build(scan)
    o = r.overall
    out = [_c("1", f"wakeline · {repo.name}", on),
           f"{r.total_commits} commits, {o.commits} marked agent commits with measured additions ({o.lines} lines)."]
    if scan.shallow_boundaries:
        out.append("Shallow clone: attribution skips the history boundary. Fetch the full history for complete counts.")
    if scan.skipped:
        out.append(f"Left out {len(scan.skipped)} bulk agent commit(s) (imports and scaffolds).")
    if not o.commits:
        out.append("No marked commits with measurable added lines in this history.")
        return "\n".join(out)
    out += ["", _c("1", "Survival of agent-written lines", on), HEADER, _row("all agents", o)]
    if len(r.by_agent) > 1:
        out += [_row(a, b) for a, b in sorted(r.by_agent.items(), key=lambda kv: -kv[1].lines)]
    out += ["", _c("1", "By model", on), HEADER]
    out += [_row(m, b) for m, b in sorted(r.by_model.items(), key=lambda kv: -kv[1].lines)]
    out += ["",
            "  fixed: share of measured lines removed in apparent fixes or reverts. Unrelated edits can count,",
            "  while fixes with neutral subjects or only added lines can go uncounted.",
            "  settled: lines at least 14 days older than HEAD; the two 14-day rates count only these, so recent",
            "  code, which has had no time to be fixed, does not flatter a model. rework: removed for any reason.",
            "  An agent marker (Co-Authored-By and similar) says an agent took part in the commit, not that it",
            "  wrote every line."]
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
