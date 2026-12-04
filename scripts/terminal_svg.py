"""Render the README's terminal pictures from made-up data.

    python scripts/terminal_svg.py

Writes docs/assets/report.svg and docs/assets/brief.svg. The repository, files, commits and
numbers below are invented; nothing here comes from a real project.
"""

from html import escape
from pathlib import Path

REPORT = """\
$ wakeline report
[b]wakeline · acme-shop[/b]
1,284 commits, 212 with an AI agent marker (31,960 lines added in them).

[b]Survival of agent-written lines[/b]
                       commits    lines     fixed  settled  fixed<14d  rework<14d  median
  all agents               212    31960      [y]4.1%[/y]    28420       3.0%        9.6%    0.6d
  claude                   171    27410      3.6%    24300       2.7%        8.8%    0.5d
  codex                     41     4550      [r]7.3%[/r]     4120       5.1%       14.2%    1.1d

[b]Files where agent code was corrected most[/b]
   11x    164 lines  app/Billing/InvoiceService.php
    8x     97 lines  app/Jobs/CloseExpiredTickets.php
    6x     41 lines  resources/js/checkout/cart.ts

[b]Agent commits with the most corrected lines[/b]
  4e1b9c2    88 lines  feat: monthly invoices with prorated upgrades
             [d]↳ fix: prorate by billing day, not calendar month[/d]
  a73f0d5    52 lines  feat: auto-close tickets after 48h without reply
             [d]↳ fix: skip tickets a customer reopened[/d]

[g]14 lessons in .wakeline/LESSONS.md[/g]
"""

BRIEF = """\
[d]# what the agent sees the first time it opens the file[/d]
[g]wakeline:[/g] app/Jobs/CloseExpiredTickets.php has a history. Before you change it,
see what happened to earlier agent changes to it:
- lesson (high): Re-read the ticket inside the job and skip it when
  reopened_at is newer than the last reply; never close from a cached list.
  Why: the agent's job closed tickets customers had reopened; a person
  added the check 2 h later.
- 8 later commits that read as fixes changed agent-written lines here
  (97 lines). Judge from the subjects whether they concern your change:
  - lines from "feat: auto-close tickets after 48h without reply" were
    changed 2 h later by a commit with no agent marker:
    "fix: skip tickets a customer reopened" (case a73f0d5-9c1e2b4)
"""

COLORS = {"b": "#f8fafc", "y": "#fbbf24", "r": "#f87171", "g": "#5eead4", "d": "#94a3b8"}


def render(text: str, out: Path, title: str) -> None:
    lines = text.rstrip("\n").split("\n")
    cw, lh, pad, top = 8.4, 20, 22, 46
    width = int(max(len(l.replace("[", "").replace("]", "")) for l in lines) * cw * 0.93 + pad * 2)
    width = max(width, 640)
    height = top + len(lines) * lh + pad
    body = []
    for i, line in enumerate(lines):
        y = top + 14 + i * lh
        spans, rest = [], line
        while rest:
            start = rest.find("[")
            tag = rest[start + 1:start + 2] if start >= 0 else ""
            if start >= 0 and rest[start:start + 3] == f"[{tag}]" and tag in COLORS:
                if start:
                    spans.append(("", rest[:start]))
                end = rest.find(f"[/{tag}]", start)
                spans.append((tag, rest[start + 3:end]))
                rest = rest[end + 4:]
            else:
                spans.append(("", rest))
                rest = ""
        bold = ' font-weight="700"'
        tspans = "".join(
            f'<tspan fill="{COLORS.get(t, "#e2e8f0")}"{bold if t == "b" else ""}>{escape(s)}</tspan>'
            for t, s in spans
        )
        body.append(f'<text x="{pad}" y="{y}" xml:space="preserve">{tspans}</text>')
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">
  <rect width="{width}" height="{height}" rx="12" fill="#0b1220"/>
  <circle cx="22" cy="20" r="6" fill="#f87171"/><circle cx="42" cy="20" r="6" fill="#fbbf24"/><circle cx="62" cy="20" r="6" fill="#34d399"/>
  <text x="{width / 2}" y="24" text-anchor="middle" font-family="Inter, Segoe UI, sans-serif" font-size="12" fill="#64748b">{escape(title)}</text>
  <g font-family="JetBrains Mono, SFMono-Regular, Menlo, Consolas, monospace" font-size="13.5" fill="#e2e8f0">
    {chr(10).join(body)}
  </g>
</svg>
"""
    out.write_text(svg, encoding="utf-8")


if __name__ == "__main__":
    assets = Path(__file__).resolve().parent.parent / "docs" / "assets"
    render(REPORT, assets / "report.svg", "wakeline report (made-up data)")
    render(BRIEF, assets / "brief.svg", "context given to the agent (made-up data)")
