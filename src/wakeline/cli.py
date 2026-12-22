"""wakeline command line."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__


def _progress(i: int, n: int) -> None:
    if sys.stderr.isatty() and (i == n or i % 20 == 0):
        print(f"\r  scanning commits {i}/{n}", end="\n" if i == n else "", file=sys.stderr, flush=True)


def _repo(args) -> Path:
    from .gitio import GitError, repo_root
    try:
        return repo_root(Path(args.repo).expanduser())
    except GitError:
        sys.exit(f"wakeline: {args.repo} is not inside a git repository")


def cmd_scan(args) -> int:
    from . import context, mine
    from .report import text_report
    repo = _repo(args)
    scan = mine.scan(repo, full=args.full, progress=_progress)
    context.build_index(repo, scan)
    print(text_report(repo, scan))
    return 0


def cmd_report(args) -> int:
    from . import mine
    from .report import text_report
    repo = _repo(args)
    print(text_report(repo, mine.scan(repo, progress=_progress)))
    return 0


def _typed_path(repo: Path, typed: str) -> str:
    """The repository's name for a path given on the command line."""
    from . import gitio
    path = Path(typed)
    if not path.is_absolute() and repo.resolve() in (Path.cwd(), *Path.cwd().parents):
        here = Path.cwd() / path
        # Typed inside the repository: relative to the current directory, unless only the root has it.
        if here.exists() or not (repo / path).exists():
            path = here
    return gitio.repo_path(repo, str(path))


def cmd_cases(args) -> int:
    from . import cases, mine
    repo = _repo(args)
    found = cases.build(mine.scan(repo, progress=_progress))
    if args.fixes:
        found = [c for c in found if c.kind in ("fix", "revert")]
    if args.path:
        rel = _typed_path(repo, args.path)
        # The start of a name also counts, as typed: `--path src/ap` finds src/app.py.
        found = [c for c in found
                 if any(rel == "." or p == rel or p.startswith((rel + "/", args.path)) for p in c.paths)]
    if args.case:
        found = [c for c in found if c.id.startswith(args.case)]
    print(f"{len(found)} cases\n")
    for c in found[: args.limit]:
        print(cases.render(c))
    return 0


def cmd_learn(args) -> int:
    from . import context, learn, mine
    repo = _repo(args)
    scan = mine.scan(repo, progress=_progress)
    try:
        book, text, usage, notes = learn.learn(repo, scan, max_cases=args.max_cases, model=args.model,
                                               dry_run=args.dry_run, engine=args.engine)
    except RuntimeError as exc:  # no engine to ask, or the engine failed: the message says which
        sys.exit(f"wakeline: {exc}")
    if args.dry_run:
        if not text:
            print("No cases to learn from yet: nothing would be sent.")
            return 0
        text = learn.SYSTEM + "\n\n" + text  # the instructions are sent too
        print(text)
        print(f"\n(dry run: nothing was sent; the text above is {len(text)} characters)", file=sys.stderr)
        return 0
    if usage is None:
        print("No cases to learn from yet.")
        return 0
    context.build_index(repo, scan)
    print(f"{len(book.lessons)} lessons from {book.cases_seen} cases "
          f"({len(book.noise_cases)} judged ordinary evolution) -> .wakeline/LESSONS.md")
    print(usage)
    for l in book.ranked():
        print(f"  [{l.severity:6}] {l.title}  ({l.id})")
    for n in notes:
        print(f"  note: {n}")
    print("Review them in .wakeline/LESSONS.md; drop one for good with `wakeline forget <id>`.")
    return 0


def cmd_forget(args) -> int:
    from . import learn
    repo = _repo(args)
    lesson, notes = learn.forget(repo, args.id)
    if not lesson:
        book = learn.load(repo)
        ids = ", ".join(l.id for l in book.lessons) if book and book.lessons else "none"
        print(f"No lesson with id {args.id!r}. Lessons: {ids}", file=sys.stderr)
        return 1
    print(f"Forgot \"{lesson.title}\". `wakeline learn` will not write it again.")
    for n in notes:
        print(f"note: {n}")
    return 0


def cmd_lessons(args) -> int:
    from . import context, learn, mine
    repo = _repo(args)
    book = learn.load(repo)
    if args.path:
        scan = mine.scan(repo)
        rel = _typed_path(repo, args.path)
        print(context.file_brief(repo, rel, context.build_index(repo, scan), book) or f"Nothing recorded for {rel}.")
        return 0
    if not book:
        print("No lessons yet: run `wakeline learn`.")
        return 0
    print(learn.markdown(book))  # from lessons.json: LESSONS.md may be older than an edit to it
    return 0


def cmd_brief(args) -> int:
    from . import context, learn, mine
    repo = _repo(args)
    scan = mine.scan(repo, progress=_progress)
    print(context.session_brief(repo, context.build_index(repo, scan), learn.load(repo)) or "(nothing to say)")
    return 0


def cmd_install(args) -> int:
    from . import context, install, mine
    repo = _repo(args)
    scan = mine.scan(repo, progress=_progress)
    context.build_index(repo, scan)
    agents = None if args.agent == "auto" else (["claude", "codex"] if args.agent == "both" else [args.agent])
    for note in install.install(repo, agents=agents, shared=args.shared, mcp=args.mcp,
                                agents_file=not args.no_agents_md):
        print(note)
    print("Next: `wakeline learn` writes the lessons your agents will receive.")
    return 0


def cmd_uninstall(args) -> int:
    from . import install
    for note in install.uninstall(_repo(args)):
        print(note)
    return 0


def cmd_survey(args) -> int:
    from . import mine, stats
    from .gitio import GitError
    from .report import pct
    rows = []
    for d in args.dirs:
        p = Path(d).expanduser()
        if not (p / ".git").exists():
            continue
        try:
            s = mine.scan(p)
        except GitError:
            continue
        name = p.resolve().name  # `.` has no name of its own
        if s.shallow_boundaries:
            print(f"{name}: shallow history, counts exclude the boundary commits.", file=sys.stderr)
        b = stats.build(s).overall
        if b.commits:
            rows.append((name, b))
    rows.sort(key=lambda r: -r[1].lines)
    print(f"{'repository':28} {'commits':>7} {'lines':>8} {'fixed':>7} {'settled':>8} {'<14d':>7} {'rework':>7}")
    total = stats.Bucket()

    def line(name, b):
        print(f"{name[:28]:28} {b.commits:7} {b.lines:8} {pct(b.corrected_pct, 7)} {b.settled_lines:8} "
              f"{pct(b.early_pct, 7)} {pct(b.rewritten_pct, 7)}")
    for name, b in rows:
        line(name, b)
        total.merge(b)
    line("all", total)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="wakeline", description="Learn from what happened to the code your AI agents committed.")
    ap.add_argument("--version", action="version", version=f"wakeline {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help):
        p = sub.add_parser(name, help=help)
        p.add_argument("--repo", default=".", help="repository (default: current directory)")
        p.set_defaults(fn=fn)
        return p

    p = add("scan", cmd_scan, "trace every agent-written line through later history")
    p.add_argument("--full", action="store_true", help="ignore the cache and rescan everything")
    add("report", cmd_report, "survival numbers by agent and model")
    p = add("cases", cmd_cases, "show the evidence: agent lines that later commits rewrote")
    p.add_argument("--fixes", action="store_true", help="only fixes and reverts")
    p.add_argument("--path", help="only cases touching this path prefix")
    p.add_argument("--case", help="only the case with this id, as cited in a lesson's evidence")
    p.add_argument("--limit", type=int, default=20)
    p = add("learn", cmd_learn, "ask Claude to turn the cases into lessons")
    p.add_argument("--max-cases", type=int, default=150)
    p.add_argument("--model", help="model for the engine (default: claude-opus-5-5 for Claude, Codex's own default for codex)")
    p.add_argument("--dry-run", action="store_true", help="print the prompt instead of calling Claude")
    p.add_argument("--engine", choices=["auto", "api", "claude-code", "codex"], default="auto",
                   help="claude-code / codex: your local CLI and its subscription; api: Anthropic SDK "
                        "(ant auth login or ANTHROPIC_API_KEY). auto picks api, then claude-code, then codex")
    p = add("lessons", cmd_lessons, "print the lessons, or what applies to one file")
    p.add_argument("path", nargs="?")
    p = add("forget", cmd_forget, "remove a lesson and keep `learn` from writing it again")
    p.add_argument("id", help="the lesson's id, as shown in LESSONS.md")
    add("brief", cmd_brief, "print what Claude Code sees at session start")
    p = add("install", cmd_install, "wire wakeline into Claude Code and/or Codex for this repository")
    p.add_argument("--agent", choices=["auto", "claude", "codex", "both"], default="auto",
                   help="which agents to set up (default: every one found on PATH)")
    p.add_argument("--shared", action="store_true", help="Claude Code: write .claude/settings.json (committed) instead of settings.local.json")
    p.add_argument("--mcp", action="store_true", help="also register the MCP server (.mcp.json, .codex/config.toml)")
    p.add_argument("--no-agents-md", action="store_true", help="Codex: do not add the lessons block to AGENTS.md")
    add("uninstall", cmd_uninstall, "remove everything install added")
    p = sub.add_parser("survey", help="survival numbers across many repositories")
    p.add_argument("dirs", nargs="+")
    p.set_defaults(fn=cmd_survey)
    p = sub.add_parser("hook", help="Claude Code hook entry point (reads the hook JSON on stdin)")
    p.add_argument("name", choices=["session-start", "pre-edit"])
    p.set_defaults(fn=lambda a: __import__("wakeline.hooks", fromlist=["run"]).run(a.name))
    p = sub.add_parser("mcp", help="run the MCP server on stdio")
    p.add_argument("--repo", default=".")
    p.set_defaults(fn=lambda a: __import__("wakeline.mcp", fromlist=["serve"]).serve(_repo(a)))

    args = ap.parse_args(argv)
    try:
        code = args.fn(args) or 0
        sys.stdout.flush()
        return code
    except BrokenPipeError:  # the reader (`head`, `less`) went away
        import os
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


if __name__ == "__main__":
    sys.exit(main())
