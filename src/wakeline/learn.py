"""Turn cases into lessons with Claude, and keep them in the repository."""

from __future__ import annotations

import fnmatch
import json
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import cases as cases_mod
from .mine import Scan, data_dir

MODEL = "claude-opus-5-5"
MAX_CASES = 150

SYSTEM = """\
You study what happened to code that AI coding agents committed to one repository, so that \
the next agent working here does not repeat the same mistakes.

Each case is one agent commit and one later commit that removed or rewrote lines the agent \
wrote, with the diff of exactly those lines (`-` the agent's lines, `+` what replaced them). \
The later commit may have been made by a human or by an agent.

Write lessons an agent should read before it edits this repository. Good lessons:
- come from cases where the agent's code was wrong, incomplete, insecure, against this \
project's conventions, or not what the owner wanted. Ordinary evolution (a new requirement, \
a feature that grew, a rename, a rewrite for unrelated reasons) teaches nothing: list those \
case ids in `noise_cases` and write no lesson from them;
- are specific to this repository: name the files, functions, APIs, conventions or product \
rules involved. "Write tests" or "handle errors" is not a lesson; "Background jobs in \
app/Jobs must skip records a person reopened; CloseExpiredTickets closed live tickets" \
is;
- say what to do, in one or two imperative sentences addressed to the agent (`rule`), and \
why, citing what actually happened (`why`);
- are scoped with path globs to the files they concern (use ["**"] only for repo-wide rules);
- cite every supporting case id in `evidence`.
Merge lessons that say the same thing. Prefer fewer, sharper lessons over many vague ones; \
zero lessons is a valid answer. Keep the `id` of an existing lesson you keep or refine; drop \
existing lessons the cases no longer support only if they are contradicted.
Write in English."""

SCHEMA = {
    "type": "object",
    "properties": {
        "lessons": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "short kebab-case slug"},
                    "title": {"type": "string"},
                    "rule": {"type": "string"},
                    "why": {"type": "string"},
                    "scope": {"type": "array", "items": {"type": "string"}},
                    "evidence": {"type": "array", "items": {"type": "string"}},
                    "severity": {"type": "string", "enum": ["high", "medium", "low"]},
                    "category": {
                        "type": "string",
                        "enum": ["correctness", "security", "conventions", "product",
                                 "data", "performance", "ux", "tooling"],
                    },
                },
                "required": ["id", "title", "rule", "why", "scope", "evidence", "severity", "category"],
                "additionalProperties": False,
            },
        },
        "noise_cases": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["lessons", "noise_cases"],
    "additionalProperties": False,
}


@dataclass
class Lesson:
    id: str
    title: str
    rule: str
    why: str
    scope: list[str]
    evidence: list[str]
    severity: str
    category: str

    def applies_to(self, path: str) -> bool:
        return any(_glob(path, g) for g in self.scope)

    @property
    def repo_wide(self) -> bool:
        return any(g in ("**", "*", "**/*") for g in self.scope)


@dataclass
class LessonBook:
    head: str | None = None
    model: str = MODEL
    cases_seen: int = 0
    lessons: list[Lesson] = field(default_factory=list)
    noise_cases: list[str] = field(default_factory=list)

    def ranked(self) -> list[Lesson]:
        order = {"high": 0, "medium": 1, "low": 2}
        return sorted(self.lessons, key=lambda l: (order.get(l.severity, 3), -len(l.evidence)))


def _glob(path: str, pattern: str) -> bool:
    pattern = pattern.lstrip("./")
    if fnmatch.fnmatch(path, pattern):
        return True
    # "dir/**" should match the directory's files; "**/x" should match x at the root.
    if pattern.endswith("/**") and path.startswith(pattern[:-3] + "/"):
        return True
    return pattern.startswith("**/") and fnmatch.fnmatch(path, pattern[3:])


def lessons_path(repo: Path) -> Path:
    return data_dir(repo) / "lessons.json"


def load(repo: Path) -> LessonBook | None:
    p = lessons_path(repo)
    if not p.exists():
        return None
    d = json.loads(p.read_text(encoding="utf-8"))
    book = LessonBook(**{k: v for k, v in d.items() if k != "lessons"})
    book.lessons = [Lesson(**l) for l in d.get("lessons", [])]
    return book


def save(repo: Path, book: LessonBook, scan: Scan) -> None:
    p = lessons_path(repo)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(asdict(book), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (data_dir(repo) / "LESSONS.md").write_text(markdown(book, scan), encoding="utf-8")


def markdown(book: LessonBook, scan: Scan) -> str:
    out = [
        "# Lessons from what happened to agent code in this repository",
        "",
        f"Written by [wakeline](https://github.com/tiagomaker/wakeline) from {book.cases_seen} cases "
        f"where a later commit rewrote lines an AI agent had committed. Edit freely; "
        f"`wakeline learn` keeps the ids you leave.",
        "",
    ]
    if not book.lessons:
        out.append("_No lessons yet: the cases looked like ordinary evolution of the code._")
    for l in book.ranked():
        out += [
            f"## {l.title}",
            "",
            f"**{l.severity}** · {l.category} · `{'`, `'.join(l.scope)}`",
            "",
            l.rule,
            "",
            f"_Why:_ {l.why}",
            "",
            f"_Evidence:_ {', '.join('`' + e + '`' for e in l.evidence)}",
            "",
        ]
    return "\n".join(out).rstrip() + "\n"


def prompt(scan: Scan, picked: list[cases_mod.Case], previous: LessonBook | None) -> str:
    parts = []
    if previous and previous.lessons:
        parts.append("Existing lessons (JSON):\n```json\n"
                     + json.dumps([asdict(l) for l in previous.lessons], indent=1, ensure_ascii=False)
                     + "\n```\n")
    parts.append(f"{len(picked)} cases, strongest signal first:\n")
    parts.extend(cases_mod.render(c) for c in picked)
    return "\n".join(parts)


ENGINES = ("api", "claude-code", "codex")


def engine_for(engine: str) -> str:
    """auto: the Anthropic API when credentials are configured, else the local Claude Code CLI,
    else the local Codex CLI. The two CLIs run on the subscription they are signed in with."""
    if engine != "auto":
        return engine
    import os
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN") \
            or (Path.home() / ".config" / "anthropic").exists():
        return "api"
    if shutil.which("claude"):
        return "claude-code"
    if shutil.which("codex"):
        return "codex"
    raise RuntimeError("No model to write lessons with: install Claude Code or Codex and sign in, "
                       "or run `ant auth login` (or set ANTHROPIC_API_KEY).")


def _ask_api(text: str, model: str) -> tuple[dict, str]:
    import anthropic

    client = anthropic.Anthropic()
    with client.beta.messages.stream(
        model=model,
        max_tokens=32000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        thinking={"type": "adaptive"},
        output_config={"effort": "high", "format": {"type": "json_schema", "schema": SCHEMA}},
        system=SYSTEM,
        messages=[{"role": "user", "content": text}],
    ) as stream:
        msg = stream.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude declined to analyse these cases.")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("The answer was cut off; try fewer cases with --max-cases.")
    raw = next(b.text for b in msg.content if b.type == "text")
    return json.loads(raw), f"{msg.usage.input_tokens} input tokens, {msg.usage.output_tokens} output tokens"


def _ask_claude_code(text: str, model: str) -> tuple[dict, str]:
    """Use the local Claude Code CLI (and its sign-in) in print mode, with no tools."""
    import subprocess
    import tempfile

    cmd = ["claude", "-p", "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
           "--system-prompt", SYSTEM, "--tools", "", "--no-session-persistence", "--model", model]
    # Run outside the repository so its own hooks (wakeline's included) stay out of the analysis.
    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run(cmd, input=text, capture_output=True, text=True, cwd=tmp, timeout=1800)
    try:
        out = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"claude -p failed: {(proc.stderr or proc.stdout).strip()[:500]}")
    if out.get("is_error") or "structured_output" not in out:
        raise RuntimeError(f"claude -p failed: {str(out.get('result'))[:500]}")
    cost = out.get("total_cost_usd")
    return out["structured_output"], f"via Claude Code{f', ${cost:.2f} at API list prices' if cost else ''}"


def _ask_codex(text: str, model: str | None) -> tuple[dict, str]:
    """Use the local Codex CLI (and its sign-in) non-interactively, read-only, outside the repo."""
    import subprocess
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        schema = Path(tmp) / "schema.json"
        answer = Path(tmp) / "answer.json"
        schema.write_text(json.dumps(SCHEMA))
        cmd = ["codex", "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
               "--cd", tmp, "--output-schema", str(schema), "--output-last-message", str(answer)]
        if model:
            cmd += ["--model", model]
        cmd.append("-")  # read the prompt from stdin
        proc = subprocess.run(cmd, input=SYSTEM + "\n\n" + text, capture_output=True, text=True,
                              cwd=tmp, timeout=1800)
        raw = answer.read_text(encoding="utf-8") if answer.exists() else ""
    if proc.returncode != 0 or not raw.strip():
        raise RuntimeError(f"codex exec failed: {(proc.stderr or proc.stdout).strip()[-500:]}")
    try:
        return json.loads(raw), "via Codex"
    except json.JSONDecodeError:
        raise RuntimeError(f"codex exec did not return JSON: {raw[:300]}")


def learn(repo: Path, scan: Scan, max_cases: int = MAX_CASES, model: str | None = None,
          dry_run: bool = False, engine: str = "auto"):
    """Ask Claude for lessons. Returns (book, prompt_text, usage summary or None)."""
    all_cases = cases_mod.build(scan)
    picked = all_cases[:max_cases]
    previous = load(repo)
    text = prompt(scan, picked, previous)
    if dry_run or not picked:
        return previous or LessonBook(), text, None

    chosen = engine_for(engine)
    if chosen == "codex":
        data, usage = _ask_codex(text, model)
        model = model or "codex default model"
    else:
        model = model or MODEL
        data, usage = {"api": _ask_api, "claude-code": _ask_claude_code}[chosen](text, model)

    known = {c.id for c in picked}
    lessons = []
    for l in data["lessons"]:
        l["evidence"] = [e for e in l["evidence"] if e in known] or l["evidence"]
        lessons.append(Lesson(**l))
    book = LessonBook(scan.head, model, len(picked), lessons, data["noise_cases"])
    save(repo, book, scan)
    from . import agents_md
    if agents_md.has_block(repo):
        agents_md.write(repo, book)
    return book, text, usage
