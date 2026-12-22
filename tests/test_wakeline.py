import io
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from wakeline import cases, context, hooks, install, learn, mine, stats
from wakeline.detect import FIX, REVERT, authorship, change_kind, is_noise
from wakeline.gitio import Commit
from wakeline.mcp import Server

CLAUDE = "\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
CODEX = "\n\nCo-authored-by: Codex <codex@openai.com>"


def commit(c: str, body: str = "", author="Dev <dev@example.com>") -> Commit:
    name, email = author.rstrip(">").split(" <")
    return Commit("0" * 40, [], name, email, 0, c + body)


def test_authorship():
    assert authorship(commit("feat: x", CLAUDE)).agent == "claude"
    assert authorship(commit("feat: x", CLAUDE)).model == "Claude Opus 5.5"
    assert authorship(commit("feat: x", CODEX)).agent == "codex"
    assert authorship(commit("feat: x", "\n\n🤖 Generated with [Claude Code](https://claude.com/claude-code)")).agent == "claude"
    assert authorship(commit("feat: x", author="Jo (aider) <jo@x.com>")).agent == "aider"
    assert authorship(commit("feat: x", "\n\nCo-authored-by: Maria <maria@x.com>")).agent is None


@pytest.mark.parametrize("msg,kind", [
    ("fix: null check", FIX),
    ("Corrige o link do exe", FIX),
    ('Revert "feat: x"\n\nThis reverts commit abcdef1.', REVERT),
    ("feat: add report", "change"),
    ("ajusta espaçamento do header", "tweak"),
])
def test_change_kind(msg, kind):
    assert change_kind(commit(msg)) == kind


def test_noise():
    assert is_noise("package-lock.json") and is_noise("site/vendor/x.php") and is_noise("a/phpMailer/b.php")
    assert not is_noise("src/app.py")


# --- a small repository with a known story -------------------------------------------------

def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def write(repo: Path, path: str, text: str) -> None:
    p = repo / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def do_commit(repo: Path, msg: str, when: int, author="Dev <dev@example.com>") -> str:
    git(repo, "add", "-A")
    env_date = f"{when} +0000"
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-q", "-m", msg, f"--author={author}", f"--date={env_date}"],
        check=True, env={"GIT_COMMITTER_DATE": env_date, "PATH": "/usr/bin:/bin", "HOME": str(repo)},
    )
    return git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture()
def story(tmp_path, monkeypatch):
    monkeypatch.setenv("WAKELINE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Dev")
    git(repo, "config", "user.email", "dev@example.com")
    t = 1_700_000_000
    write(repo, "app/jobs.py", "def close(chat):\n    pass\n")
    do_commit(repo, "initial", t)
    write(repo, "app/jobs.py",
          "def close(chat):\n    if chat.expired:\n        chat.close()\n    return True\n")
    ai = do_commit(repo, "feat: auto-close expired chats" + CLAUDE, t + 3600)
    write(repo, "app/jobs.py",
          "def close(chat):\n    if chat.expired and not chat.reopened:\n        chat.close()\n    return True\n")
    fix = do_commit(repo, "fix: do not close reopened chats", t + 7200)
    write(repo, "app/extra.py", "X = 1\nY = 2\n")
    ai2 = do_commit(repo, "feat: extra constants" + CODEX, t + 10_000)
    git(repo, "revert", "--no-edit", "HEAD")
    rev = git(repo, "rev-parse", "HEAD").strip()
    return repo, ai, fix, ai2, rev


def test_scan_traces_fix_and_revert(story):
    repo, ai, fix, ai2, rev = story
    s = mine.scan(repo)
    assert set(s.ai_commits) == {ai, ai2}
    fixes = [e for e in s.events if e.kind == FIX]
    assert len(fixes) == 1
    e = fixes[0]
    assert (e.origin, e.later, e.path, e.lines, e.later_agent) == (ai, fix, "app/jobs.py", 1, None)
    assert e.removed == ["    if chat.expired:"]
    assert e.delay == 3600
    reverts = [e for e in s.events if e.kind == REVERT]
    assert reverts and all(e.origin == ai2 and e.later == rev for e in reverts)
    assert any(e.explicit_revert for e in reverts)

    r = stats.build(s)
    assert r.overall.lines == 3 + 2
    assert r.overall.corrected == 1 + 2
    assert r.by_agent["codex"].reverted == 2

    cs = cases.build(s)
    assert {c.kind for c in cs} == {FIX, REVERT}
    assert [c.weight for c in cs] == sorted((c.weight for c in cs), reverse=True)
    assert "do not close reopened chats" in cases.render(next(c for c in cs if c.kind == FIX))


def test_incremental_scan_and_rewrite(story):
    repo, *_ = story
    first = mine.scan(repo)
    write(repo, "app/jobs.py", "def close(chat):\n    return False\n")
    do_commit(repo, "refactor", 1_700_100_000)
    second = mine.scan(repo)
    assert len(second.processed) == len(first.processed) + 1
    git(repo, "reset", "-q", "--hard", "HEAD~2")
    third = mine.scan(repo)  # history rewritten: full rescan
    assert len(third.processed) == len(first.processed) - 1


def fake_lessons(repo: Path, scan) -> None:
    book = learn.LessonBook(scan.head, "test", 2, [
        learn.Lesson("reopened-chats", "Respect reopened chats", "Check chat.reopened before closing a chat.",
                     "An auto-close job closed chats a person had reopened.", ["app/jobs.py"], ["x"], "high", "product"),
        learn.Lesson("small-commits", "Small commits", "Keep commits small.", "Reverts were large.",
                     ["**"], ["y"], "low", "conventions"),
    ])
    learn.save(repo, book, scan)


def test_glob():
    l = learn.Lesson("a", "t", "r", "w", ["app/**", "**/*.blade.php"], [], "low", "ux")
    assert l.applies_to("app/x/y.py") and l.applies_to("views/a.blade.php") and l.applies_to("a.blade.php")
    assert not l.applies_to("src/x.py")


def test_glob_alternatives_brackets_and_directories():
    def matches(scope: str, path: str) -> bool:
        return learn.Lesson("a", "t", "r", "w", [scope], [], "low", "ux").applies_to(path)

    for path in ("src/index.ts", "src/ui/button.tsx"):
        assert matches("src/**/*.{ts,tsx}", path) and matches("{lib,src}/**", path), path
    assert not matches("src/**/*.{ts,tsx}", "src/index.js") and matches("a/{b}.py", "a/{b}.py")
    assert matches("*.{js,{ts,tsx}}", "a.tsx")
    # A route's brackets are its name. A set of characters still works.
    assert matches("app/[slug]/page.tsx", "app/[slug]/page.tsx") and matches("app/[slug]/*.tsx", "app/[slug]/page.tsx")
    assert matches("v[12]/*.py", "v2/a.py") and not matches("v[12]/*.py", "v3/a.py")
    for scope in ("src/ui", "src/ui/", "**/ui", "src/*"):
        assert matches(scope, "src/ui/forms/field.ts"), scope
    assert not matches("src/ui", "src/uikit/a.ts")
    # A scope with too many alternatives is cut short, not expanded in full.
    assert not matches("{a,b}" * 40, "c")


def test_glob_double_star_in_the_middle_matches_no_directory_too():
    def matches(scope: str, path: str) -> bool:
        return learn.Lesson("a", "t", "r", "w", [scope], [], "low", "ux").applies_to(path)

    for path in ("src/index.ts", "src/ui/button.ts", "src/ui/forms/field.ts"):
        assert matches("src/**/*.ts", path) and matches("src/**/*", path), path
    # Each "**/" counts on its own.
    for path in ("tests/a.py", "pkg/tests/a.py", "tests/unit/a.py", "pkg/tests/unit/a.py"):
        assert matches("**/tests/**/*.py", path), path
    for path in ("srcindex.ts", "lib/index.ts", "lib/src/index.ts", "src/index.tsx"):
        assert not matches("src/**/*.ts", path), path
    # A scope deeper than the path is given up early, not tried in every combination.
    assert not matches("**/a/" * 40 + "x.py", "a/a/b/x.py")


def run_hook(name: str, payload: dict, monkeypatch) -> dict | None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    hooks.run(name)
    return json.loads(out.getvalue()) if out.getvalue() else None


def test_hooks(story, monkeypatch):
    repo, *_ = story
    fake_lessons(repo, mine.scan(repo))
    start = run_hook("session-start", {"cwd": str(repo), "session_id": "s1"}, monkeypatch)
    ctx = start["hookSpecificOutput"]["additionalContext"]
    assert start["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    assert "Check chat.reopened" in ctx and "app/jobs.py" in ctx

    payload = {"cwd": str(repo), "session_id": "s1", "tool_name": "Edit",
               "tool_input": {"file_path": str(repo / "app/jobs.py")}}
    edit = run_hook("pre-edit", payload, monkeypatch)
    text = edit["hookSpecificOutput"]["additionalContext"]
    assert "Check chat.reopened" in text and "do not close reopened chats" in text and "h later" in text
    assert "Keep commits small" not in text  # repo-wide lessons were given at session start
    assert run_hook("pre-edit", payload, monkeypatch) is None  # once per file per session
    other = dict(payload, tool_input={"file_path": str(repo / "README.md")})
    assert run_hook("pre-edit", other, monkeypatch) is None  # nothing known about it


def test_hooks_never_raise(tmp_path, monkeypatch):
    assert run_hook("session-start", {"cwd": str(tmp_path / "nowhere")}, monkeypatch) is None


def test_mcp(story):
    repo, *_ = story
    fake_lessons(repo, mine.scan(repo))
    srv = Server(repo)
    init = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert init["result"]["serverInfo"]["name"] == "wakeline"
    names = [t["name"] for t in srv.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]]
    assert names == ["wakeline_lessons", "wakeline_cases", "wakeline_stats"]
    call = srv.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                       "params": {"name": "wakeline_lessons", "arguments": {"path": "app/jobs.py"}}})
    assert "Check chat.reopened" in call["result"]["content"][0]["text"]
    stats_text = srv.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                             "params": {"name": "wakeline_stats", "arguments": {}}})["result"]["content"][0]["text"]
    assert "Claude Opus 5.5" in stats_text
    assert srv.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_install_reads_an_empty_settings_file(tmp_path):
    settings, mcp = tmp_path / ".claude" / "settings.local.json", tmp_path / ".mcp.json"
    settings.parent.mkdir()
    settings.write_text("")
    mcp.write_text("\n")
    install.install(tmp_path, agents=["claude"], mcp=True)
    assert "wakeline hook pre-edit" in settings.read_text()
    assert "wakeline" in json.loads(mcp.read_text())["mcpServers"]


def test_install_leaves_accents_as_they_were(tmp_path):
    settings, mcp = tmp_path / ".claude" / "settings.local.json", tmp_path / ".mcp.json"
    settings.parent.mkdir()
    before = {settings: {"env": {"AUTHOR": "João"}}, mcp: {"mcpServers": {"notas": {"command": "anotações"}}}}
    for path, value in before.items():
        path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    bytes_before = {path: path.read_bytes() for path in before}
    install.install(tmp_path, agents=["claude"], mcp=True)
    assert "João" in settings.read_text(encoding="utf-8") and "anotações" in mcp.read_text(encoding="utf-8")
    install.uninstall(tmp_path)
    assert {path: path.read_bytes() for path in before} == bytes_before


def test_install_keeps_other_hooks(tmp_path):
    settings = tmp_path / ".claude" / "settings.local.json"
    settings.parent.mkdir()
    other = {"type": "command", "command": "notify 'wakeline hook completed'"}
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [other]}]}, "model": "x"}))
    install.install(tmp_path, agents=["claude"])
    install.install(tmp_path, agents=["claude"])  # idempotent
    d = json.loads(settings.read_text())
    cmds = [h["command"] for g in d["hooks"]["PreToolUse"] for h in g["hooks"]]
    assert cmds.count("wakeline hook pre-edit") == 1 and other["command"] in cmds
    install.uninstall(tmp_path)
    d = json.loads(settings.read_text())
    assert d == {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [other]}]}, "model": "x"}


def test_automation_bots_are_not_agents():
    robot = "\n\nCo-authored-by: gemini-cli-robot <224641728+gemini-cli-robot@users.noreply.github.com>"
    assert authorship(commit("chore(release): bump version", robot)).agent is None
    assist = "\n\nCo-authored-by: gemini-code-assist[bot] <176961590+gemini-code-assist[bot]@users.noreply.github.com>"
    assert authorship(commit("fix: x", assist)) == authorship(commit("fix: x", assist))
    assert authorship(commit("fix: x", assist)).agent == "gemini"
    assert authorship(commit("fix: x", assist)).model is None
    assert authorship(commit("x", "\n\nCo-authored-by: Codex GPT-6 <codex@openai.com>")).model == "GPT-6"


def test_targets_for_codex_tools():
    patch = "*** Begin Patch\n*** Update File: app/jobs.py\n@@\n-x\n+y\n*** Add File: app/new.py\n+z\n*** End Patch"
    assert hooks.targets({"tool_name": "apply_patch", "tool_input": {"command": patch}}) == ["app/jobs.py", "app/new.py"]
    assert hooks.targets({"tool_name": "Bash", "tool_input": {"command": "sed -n '1,80p' app/jobs.py"}}) == ["app/jobs.py"]
    assert hooks.targets({"tool_name": "Read", "tool_input": {"file_path": "/r/a.py"}}) == ["/r/a.py"]


def test_codex_hooks_and_agents_md(story, monkeypatch):
    repo, *_ = story
    scan = mine.scan(repo)
    context.build_index(repo, scan)
    fake_lessons(repo, scan)
    (repo / "AGENTS.md").write_text("# Project rules\n\nUse tabs.\n")
    install.install(repo, agents=["codex"], mcp=True)
    hooks_json = json.loads((repo / ".codex" / "hooks.json").read_text())
    assert hooks_json["hooks"]["PreToolUse"][0]["matcher"] == "apply_patch|Bash|Edit|Write"
    agents = (repo / "AGENTS.md").read_text()
    assert agents.startswith("# Project rules") and "Check chat.reopened" in agents
    assert "[mcp_servers.wakeline]" in (repo / ".codex" / "config.toml").read_text()

    # Codex reads with its shell, then patches.
    read = {"cwd": str(repo), "session_id": "c1", "tool_name": "Bash",
            "tool_input": {"command": "cat app/jobs.py README.md"}}
    out = run_hook("pre-edit", read, monkeypatch)
    assert "do not close reopened chats" in out["hookSpecificOutput"]["additionalContext"]
    patch = {"cwd": str(repo), "session_id": "c1", "tool_name": "apply_patch",
             "tool_input": {"command": "*** Begin Patch\n*** Update File: app/jobs.py\n*** End Patch"}}
    assert run_hook("pre-edit", patch, monkeypatch) is None  # already told in this session

    install.uninstall(repo)
    assert (repo / "AGENTS.md").read_text() == "# Project rules\n\nUse tabs.\n"
    assert not (repo / ".codex" / "hooks.json").exists() and not (repo / ".codex" / "config.toml").exists()


# --- regressions from external review: each scenario has an objectively right answer ----------

@pytest.fixture()
def empty(tmp_path, monkeypatch):
    monkeypatch.setenv("WAKELINE_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg"))
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "Dev")
    git(repo, "config", "user.email", "dev@example.com")
    write(repo, "README.md", "x\n")
    do_commit(repo, "initial", T0)
    return repo


T0 = 1_700_000_000
DAY = 86400


def test_unmeasured_file_is_not_traced(empty):
    """A 2,000-line new file is left out of the measurement, so a fix to it says nothing."""
    repo = empty
    write(repo, "a.py", "A = 1\n")
    write(repo, "big.py", "".join(f"V{i} = {i}\n" for i in range(2000)))
    do_commit(repo, "feat: add a and big" + CLAUDE, T0 + 100)
    write(repo, "big.py", "V0 = -1\n" + "".join(f"V{i} = {i}\n" for i in range(1, 2000)))
    do_commit(repo, "fix: V0", T0 + 200)
    r = stats.build(mine.scan(repo))
    assert (r.overall.lines, r.overall.corrected) == (1, 0)
    assert r.fragile == [] and r.worst == []


def test_same_line_fixed_on_two_branches_counts_once(empty):
    repo = empty
    write(repo, "f.py", "one = 1\ntwo = 2\n")
    do_commit(repo, "feat: f" + CLAUDE, T0 + 100)
    git(repo, "checkout", "-q", "-b", "other")
    write(repo, "f.py", "one = 11\ntwo = 2\n")
    do_commit(repo, "fix: one on other", T0 + 200)
    git(repo, "checkout", "-q", "main")
    write(repo, "f.py", "one = 11\ntwo = 2\n")
    do_commit(repo, "fix: one on main", T0 + 300)
    subprocess.run(["git", "-C", str(repo), "merge", "-q", "--no-ff", "-m", "merge", "other"], check=True,
                   capture_output=True, env={"PATH": "/usr/bin:/bin", "HOME": str(repo),
                                             "GIT_AUTHOR_DATE": f"{T0 + 400} +0000",
                                             "GIT_COMMITTER_DATE": f"{T0 + 400} +0000"})
    s = mine.scan(repo)
    assert len([e for e in s.events if e.kind == FIX]) == 2
    r = stats.build(s)
    assert (r.overall.lines, r.overall.corrected) == (2, 1)
    assert r.fragile == [("f.py", 1, 2)]


def test_index_counts_lines_per_file(empty):
    repo = empty
    write(repo, "a.py", "a = 1\n")
    write(repo, "b.py", "b1 = 1\nb2 = 2\nb3 = 3\n")
    do_commit(repo, "feat: a and b" + CLAUDE, T0 + 100)
    write(repo, "a.py", "a = 0\n")
    write(repo, "b.py", "b1 = 0\nb2 = 0\nb3 = 0\n")
    do_commit(repo, "fix: values", T0 + 200)
    idx = context.build_index(repo, mine.scan(repo))
    assert idx["files"]["a.py"]["lines"] == 1 and idx["files"]["b.py"]["lines"] == 3


def test_two_week_rates_count_only_settled_code(empty):
    repo = empty
    write(repo, "old.py", "x = 1\n")
    do_commit(repo, "feat: old" + CLAUDE, T0 + 100)
    write(repo, "old.py", "x = 2\n")
    do_commit(repo, "fix: x", T0 + 200)
    s = mine.scan(repo)
    assert stats.build(s).overall.early_pct is None  # nothing is two weeks old yet
    write(repo, "new.py", "y = 1\n")
    do_commit(repo, "feat: new" + CLAUDE, T0 + 20 * DAY)
    o = stats.build(mine.scan(repo)).overall
    assert (o.lines, o.settled_lines, o.early) == (2, 1, 1)
    assert o.early_pct == 100.0 and o.corrected_pct == 50.0


def test_unchanged_head_skips_history(story, monkeypatch):
    repo, *_ = story
    first = mine.scan(repo)
    monkeypatch.setattr(mine.gitio, "commits", lambda *a, **k: pytest.fail("history was read"))
    assert mine.scan(repo).head == first.head


def run_learn(repo, scan, monkeypatch, answer):
    monkeypatch.setattr(learn, "_ask_claude_code", lambda text, model: (answer, "test"))
    return learn.learn(repo, scan, engine="claude-code")


def test_lessons_need_real_evidence(story, monkeypatch):
    repo, *_ = story
    scan = mine.scan(repo)
    real = cases.build(scan)[0].id
    lesson = {"id": "x", "title": "T", "rule": "R", "why": "W", "scope": ["app/**"],
              "severity": "high", "category": "product"}
    answer = {"lessons": [dict(lesson, id="made-up", evidence=["unknown-id"]),
                          dict(lesson, id="real", evidence=[real, "unknown-id"])],
              "noise_cases": ["nope"]}
    book, _, _, notes = run_learn(repo, scan, monkeypatch, answer)
    assert [l.id for l in book.lessons] == ["real"]
    assert book.lessons[0].evidence == [real] and book.lessons[0].added
    assert book.noise_cases == []
    assert any("made-up" not in n and "unknown-id" in n for n in notes)
    assert [l.id for l in learn.load(repo).lessons] == ["real"]


def test_forget_keeps_a_lesson_out(story, monkeypatch):
    repo, *_ = story
    scan = mine.scan(repo)
    real = cases.build(scan)[0].id
    answer = {"lessons": [{"id": "reopened", "title": "T", "rule": "Check reopened.", "why": "W",
                           "scope": ["app/**"], "evidence": [real], "severity": "high",
                           "category": "product"}], "noise_cases": []}
    run_learn(repo, scan, monkeypatch, answer)
    lesson, _ = learn.forget(repo, "reopened")
    assert lesson and not learn.load(repo).lessons
    assert "generated from `lessons.json`" in (repo / ".wakeline" / "LESSONS.md").read_text()
    book, text, _, notes = run_learn(repo, scan, monkeypatch, answer)
    assert "Rejected lessons" in text and "Check reopened." in text
    assert not book.lessons and any("rejected" in n for n in notes)


@pytest.mark.parametrize("original", [b"", b"    example", b"    example  \n\n", b"\r\n    code  \r\n"])
def test_agents_md_round_trip_preserves_user_bytes(tmp_path, original):
    from wakeline import agents_md
    target = tmp_path / "AGENTS.md"
    target.write_bytes(original)
    agents_md.write(tmp_path, None)
    agents_md.write(tmp_path, None)
    assert agents_md.remove(tmp_path)
    assert target.read_bytes() == original


def test_broken_agents_md_markers_are_left_alone(story):
    repo, *_ = story
    from wakeline import agents_md
    text = f"# Rules\n\n{agents_md.BEGIN}\n- old lesson\n\n## Local rules\n\nNever push to main.\n"
    (repo / "AGENTS.md").write_text(text)
    notes = install.uninstall(repo)
    assert any("left unchanged" in n for n in notes)
    assert (repo / "AGENTS.md").read_text() == text
    with pytest.raises(agents_md.BlockError):
        agents_md.write(repo, None)
    assert (repo / "AGENTS.md").read_text() == text


# --- found while reviewing 0.2.0 ---------------------------------------------------------------

def test_people_named_like_agents_are_not_agents():
    def co(name, email):
        return authorship(commit("feat: x", f"\n\nCo-authored-by: {name} <{email}>")).agent
    assert co("Claude Dupont", "cdupont@example.com") is None
    assert co("Devin Smith", "devin@example.com") is None
    assert co("Jules Verne", "jv@example.com") is None
    assert co("Ana", "ana.cursor@example.com") is None and co("Lia", "claude.fan@example.com") is None
    assert authorship(commit("feat: x", author="Jean-Claude Martin <jc@example.com>")).agent is None
    assert co("Claude", "noreply@anthropic.com") == "claude"
    assert co("Devin", "158243242+devin-ai-integration[bot]@users.noreply.github.com") == "devin"
    assert co("Cursor", "cursoragent@cursor.com") == "cursor"
    assert co("Copilot", "198982749+Copilot@users.noreply.github.com") == "copilot"
    assert authorship(commit("x", author="google-labs-jules[bot] <1+google-labs-jules[bot]@users.noreply.github.com>")).agent == "gemini"
    # A person listed first no longer hides the model named by the agent's own trailer.
    both = "\n\nCo-authored-by: Lia <claude.fan@example.com>" + CLAUDE
    assert authorship(commit("feat: x", both)).model == "Claude Opus 5.5"


@pytest.mark.parametrize("msg,kind", [
    ("i18n: add Italian\n\n* Revert \"it: draft\"\n\nThis reverts commit abc1234.", "change"),  # a squash body
    ("Add the Lasso tool with patch-based fill", "change"),
    ("test: export hook regression", "change"),
    ("Crop tool: offer Fixed Ratio and Fixed Size", "change"),
    ("feat: add a restore screen for backups", "change"),
    ("i18n: add 40 missing translations", "change"),
    ("[FIX] BUG Scroll", FIX),
    ("Fixed login redirect", FIX),
    ("Tabs: clicking the title closes the menu (fixes #123)", FIX),
    ("reverte a migração", REVERT),
])
def test_change_kind_reads_the_subject(msg, kind):
    assert change_kind(commit(msg)) == kind


def test_revert_counts_only_for_what_it_names(empty):
    repo = empty
    write(repo, "a.py", "a = 1\nb = 2\n")
    agent = do_commit(repo, "feat: a" + CLAUDE, T0 + 100)
    write(repo, "h.py", "h = 1\n")
    human = do_commit(repo, "feat: h", T0 + 200)
    # A hand-made revert of the person's commit that also touches the agent's line.
    (repo / "h.py").unlink()
    write(repo, "a.py", "a = 10\nb = 2\n")
    do_commit(repo, f'Revert "feat: h"\n\nThis reverts commit {human}.', T0 + 300)
    events = [e for e in mine.scan(repo).events if e.origin == agent]
    assert [(e.kind, e.lines) for e in events] == [("change", 1)]


@pytest.mark.parametrize("mainline", [1, 2])
def test_reverting_a_merge_reverts_the_agent_commits_it_brought(empty, mainline):
    repo = empty
    git(repo, "checkout", "-q", "-b", "feat")
    write(repo, "f.py", "x = 1\ny = 2\n")
    feature_agent = do_commit(repo, "feat: f" + CLAUDE, T0 + 100)
    git(repo, "checkout", "-q", "main")
    write(repo, "main.py", "main_x = 1\nmain_y = 2\n")
    main_agent = do_commit(repo, "feat: main" + CLAUDE, T0 + 120)
    env = {"PATH": "/usr/bin:/bin", "HOME": str(repo), "GIT_AUTHOR_DATE": f"{T0 + 200} +0000",
           "GIT_COMMITTER_DATE": f"{T0 + 200} +0000"}
    subprocess.run(["git", "-C", str(repo), "merge", "-q", "--no-ff", "-m", "Merge feat", "feat"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "revert", "--no-edit", "-m", str(mainline), "HEAD"], check=True, env=env,
                   capture_output=True)
    s = mine.scan(repo)
    origin = feature_agent if mainline == 1 else main_agent
    assert [(e.origin, e.kind, e.lines) for e in s.events] == [(origin, REVERT, 2)]
    assert stats.build(s).overall.reverted == 2


def test_switching_branches_reads_only_new_commits(story, monkeypatch):
    repo, ai, fix, ai2, rev = story
    main = mine.scan(repo)
    read = []
    real = mine.gitio.commits
    monkeypatch.setattr(mine.gitio, "commits", lambda *a: read.append(real(*a)) or read[-1])

    # A branch that starts before the fix and corrects the agent's line its own way.
    git(repo, "checkout", "-q", "-b", "other", ai)
    write(repo, "app/jobs.py", "def close(chat):\n    if chat.is_expired():\n        chat.close()\n    return True\n")
    other_fix = do_commit(repo, "fix: call is_expired", 1_700_050_000)
    other = mine.scan(repo)
    assert [len(batch) for batch in read] == [1]  # one new commit, not the history again
    assert set(other.ai_commits) == {ai} and [e.later for e in other.events] == [other_fix]
    assert stats.build(other).overall.lines == 3 and len(other.processed) == 3

    git(repo, "checkout", "-q", "main")
    back = mine.scan(repo)
    assert [len(batch) for batch in read] == [1]  # main was scanned before: nothing to read
    assert set(back.ai_commits) == set(main.ai_commits) == {ai, ai2}
    assert sorted(e.later for e in back.events) == sorted(e.later for e in main.events)
    assert stats.build(back).overall.corrected == stats.build(main).overall.corrected == 3


def test_a_worktree_shares_the_scan_and_gets_the_lessons(story, monkeypatch, tmp_path):
    repo, *_ = story
    scan = mine.scan(repo)
    fake_lessons(repo, scan)
    git(repo, "add", "-A")
    do_commit(repo, "docs: lessons", 1_700_200_000)
    mine.scan(repo)
    tree = tmp_path / "tree"
    git(repo, "worktree", "add", "-q", str(tree), "HEAD")
    assert mine.cache_path(tree) == mine.cache_path(repo)
    monkeypatch.setattr(mine.gitio, "commits", lambda *a: pytest.fail("history was read again"))
    assert set(mine.scan(tree).ai_commits) == set(scan.ai_commits)
    out = run_hook("session-start", {"cwd": str(tree), "session_id": "w1"}, monkeypatch)
    text = out["hookSpecificOutput"]["additionalContext"]
    assert "Check chat.reopened" in text and "app/jobs.py" in text


def test_lessons_reach_the_agent_without_a_scan(story):
    repo, *_ = story
    fake_lessons(repo, mine.Scan())
    text = context.session_brief(repo, None, learn.load(repo))
    assert "Check chat.reopened" in text and "Keep commits small" in text
    assert context.session_brief(repo, None, None) == ""


def test_focus_ranks_a_fix_about_the_agent_code_first(empty):
    repo = empty
    write(repo, "a.py", "a = 1\n")
    write(repo, "b.py", "b = 1\n")
    do_commit(repo, "feat: a and b" + CLAUDE, T0 + 100)
    write(repo, "other.py", "".join(f"o{i} = {i}\n" for i in range(60)))
    do_commit(repo, "feat: other", T0 + 200)
    # One fix is about the agent's line; the other rewrites 60 lines and brushes one of the agent's.
    write(repo, "a.py", "a = 2\n")
    focused = do_commit(repo, "fix: a", T0 + 300)
    write(repo, "other.py", "".join(f"o{i} = -{i}\n" for i in range(60)))
    write(repo, "b.py", "b = 2\n")
    passing = do_commit(repo, "fix: negate other", T0 + 400)
    found = {c.later: c for c in cases.build(mine.scan(repo))}
    assert found[focused].focus == 1.0 and found[passing].focus == pytest.approx(1 / 61)
    assert found[focused].weight > 2 * found[passing].weight
    assert "1 of the 61 lines" in cases.render(found[passing])


def test_cases_the_model_called_noise_stay_out_of_the_file_history(story, monkeypatch):
    repo, ai, fix, *_ = story
    scan = mine.scan(repo)
    assert "app/jobs.py" in context.build_index(repo, scan)["files"]
    run_learn(repo, scan, monkeypatch, {"lessons": [], "noise_cases": [f"{ai[:7]}-{fix[:7]}"]})
    assert "app/jobs.py" not in context.build_index(repo, scan)["files"]


def test_delay_is_never_negative(empty):
    repo = empty
    write(repo, "a.py", "a = 1\n")
    do_commit(repo, "feat: a" + CLAUDE, T0 + 5000)
    write(repo, "a.py", "a = 2\n")
    do_commit(repo, "fix: a", T0 + 100)  # authored earlier, as after a rebase
    assert [e.delay for e in mine.scan(repo).events] == [0]


def test_noise_verdicts_last_until_the_case_is_judged_again():
    lesson = {"id": "l", "title": "T", "rule": "R", "why": "W", "scope": ["**"], "severity": "low",
              "category": "product"}
    before = learn.LessonBook(noise_cases=["old-unseen", "old-seen", "gone"])
    data = {"lessons": [dict(lesson, evidence=["old-seen"])], "noise_cases": ["new"]}
    book, _ = learn.validate(data, {"old-unseen", "old-seen", "new"}, before, shown={"old-seen", "new"})
    assert book.noise_cases == ["old-unseen", "new"]  # judged again and cited now; "gone" no longer exists


def test_revert_requires_removed_lines_from_its_target(empty):
    repo = empty
    write(repo, "flags.py", "alpha = True\nbeta = True\n")
    origin = do_commit(repo, "Add flags" + CLAUDE, T0 + 100)
    write(repo, "flags.py", "alpha = True\nbeta = True\ngamma = True\n")
    do_commit(repo, f"Introduce gamma\n\nSquashed draft:\nThis reverts commit {origin}.", T0 + 200)
    assert not mine.scan(repo).events

    write(repo, "flags.py", "alpha = True\ngamma = True\n")
    do_commit(repo, f'Revert "Add flags"\n\nThis reverts commit {origin}.', T0 + 300)
    scan = mine.scan(repo)
    assert stats.build(scan).overall.reverted == 1
    case, = cases.build(scan)
    assert case.kind == REVERT and case.path_lines == {"flags.py": 1}
    assert case.hunks == [("flags.py", ["beta = True"], [])]


@pytest.mark.parametrize(
    "name,before,after,expected,updated_expected,days,subject,defect,alert,candidate",
    [
        ("threshold", "x > 2", "x >= 2", True, True, 1, "fix: include threshold", True, True, True),
        ("multiplier", "x * 2", "x * 3", 6, 6, 1, "Use contract multiplier", True, False, True),
        ("guard", "10 // x", "10 // x", 0, 0, 1, "fix: handle zero divisor", True, False, False),
        ("offset", "x - 1", "x + 1", 3, 3, 7, "Align offsets", True, False, False),
        ("incidental", "x + 1", "1 + x", 3, 3, 1, "fix: repair legacy rate", False, True, True),
        ("feature", "x * 2", "x * 3", 4, 6, 1, "feat: triple payout", False, False, True),
        ("policy", "x >= 2", "x > 2", True, False, 1, "fix: apply new eligibility policy", False, True, True),
        ("stable", "x + 2", None, 4, 4, 0, "", False, False, False),
    ],
)
def test_signal_limits(empty, name, before, after, expected, updated_expected, days, subject,
                       defect, alert, candidate):
    """One marked implementation per scenario. The contract and its later revisions are known."""
    import runpy
    repo = empty
    path = "service.py"

    def implement(expr, guard=False):
        check = "    if x == 0:\n        return 0\n" if guard else ""
        write(repo, path, f"def value(x):\n{check}    return {expr}\n")

    def meets(contract):
        try:
            value = runpy.run_path(str(repo / path))["value"](0 if name == "guard" else 2)
            return value == contract
        except ZeroDivisionError:
            return False

    if name == "incidental":
        write(repo, "legacy.py", "rate = 999\n")
        do_commit(repo, "Initial legacy rate", T0 + 1)
    implement(before)
    do_commit(repo, f"Implement {name}" + CODEX, T0 + 10)
    assert meets(expected) == (not defect)
    if after is not None:
        implement(after, guard=name == "guard")
        if name == "incidental":
            write(repo, "legacy.py", "rate = 3\n")
        do_commit(repo, subject, T0 + 10 + days * DAY)
    assert meets(updated_expected)
    scan = mine.scan(repo)
    assert bool(stats.build(scan).overall.corrected) == alert
    assert (path in context.build_index(repo, scan)["files"]) == alert
    _, prompt, _, _ = learn.learn(repo, scan, dry_run=True)
    assert ("### case " in prompt) == candidate


def test_shallow_fetch_refreshes_scan_and_hooks_at_same_head(empty, tmp_path):
    from wakeline.report import text_report
    repo = empty
    write(repo, "old.py", "human = 1\n")
    do_commit(repo, "Human baseline", T0 + 100)
    write(repo, "service.py", "agent = 1\n")
    do_commit(repo, "Implement service" + CLAUDE, T0 + 200)
    clone = tmp_path / "shallow"
    git(repo, "clone", "-q", "--depth=1", repo.as_uri(), str(clone))
    first = mine.scan(clone)
    assert first.total_commits == 1 and not first.ai_commits
    assert "Shallow clone" in text_report(clone, first)
    index = context.build_index(clone, first)
    assert "Shallow clone" in context.session_brief(clone, index, None)

    git(clone, "fetch", "-q", "--deepen=1")
    assert context.load_index(clone) is None
    second = hooks.refresh(clone)
    assert second["head"] == first.head and second["summary"]["ai_lines"] == 1
    assert second["shallow_boundaries"] and second["shallow_boundaries"] != first.shallow_boundaries
    git(clone, "fetch", "-q", "--unshallow")
    assert hooks.refresh(clone)["shallow_boundaries"] == []
    scan = mine.scan(clone)
    assert scan.head == first.head and scan.total_commits == 3
    assert stats.build(scan) == stats.build(mine.scan(clone, full=True))


@pytest.mark.parametrize("email", ["ana@openai.com", "ana@anthropic.com", "ana@cursor.com", "ana@aider.chat"])
def test_company_domain_is_not_a_signature(email):
    identity = f"Ana Silva <{email}>"
    assert authorship(commit("Feature", author=identity)).agent is None
    assert authorship(commit("Feature", f"\n\nCo-authored-by: {identity}")).agent is None


def test_agent_names_in_prose_and_human_names():
    assert authorship(commit("Document code generated with Codex")).agent is None
    assert authorship(commit("Feature", author="Gemini Tran <gemini@example.org>")).agent is None
    assert authorship(commit("Feature", author="Codex Rivera <rivera@openai.com>")).agent is None


@pytest.mark.parametrize("existing", [install.MCP_ENTRY, {"command": "team-wrapper"}])
def test_mcp_install_preserves_preexisting_entries(tmp_path, existing):
    claude = tmp_path / ".mcp.json"
    claude.write_text(json.dumps({"mcpServers": {"wakeline": existing}}))
    codex = install.codex_config(tmp_path)
    codex.parent.mkdir()
    original = """[mcp_servers.'wakeline']\ncommand = "custom"\n"""
    codex.write_text(original)
    install.install(tmp_path, agents=["claude", "codex"], mcp=True)
    install.uninstall(tmp_path)
    assert json.loads(claude.read_text())["mcpServers"]["wakeline"] == existing
    assert codex.read_text() == original


def test_mcp_uninstall_only_removes_owned_unmodified_settings(tmp_path):
    mp = tmp_path / ".mcp.json"
    mp.write_text('{"mcpServers":{"other":{"command":"local"}}}')
    cfg = install.codex_config(tmp_path)
    cfg.parent.mkdir()
    cfg.write_text("# Team settings\n")
    for _ in range(2):
        install.install(tmp_path, agents=["claude", "codex"], mcp=True)
    assert cfg.read_text().count("[mcp_servers.wakeline]") == 1
    install.uninstall(tmp_path)
    assert json.loads(mp.read_text()) == {"mcpServers": {"other": {"command": "local"}}}
    assert cfg.read_text() == "# Team settings\n"

    install.install(tmp_path, agents=["claude", "codex"], mcp=True)
    custom = mp.read_text().replace('"command": "wakeline"', '"command": "team-wrapper"')
    mp.write_text(custom)
    cfg.write_text(cfg.read_text() + 'timeout = 45\n')
    install.uninstall(tmp_path)
    assert mp.read_text() == custom and cfg.read_text().endswith("timeout = 45\n")
    assert "[mcp_servers.wakeline]" in cfg.read_text()


def test_codex_mcp_skips_sealed_or_invalid_tables(tmp_path):
    cfg = install.codex_config(tmp_path)
    cfg.parent.mkdir()
    for existing in ['mcp_servers = { other = { command = "local" } }\n', '[invalid']:
        cfg.write_text(existing)
        notes = install.install(tmp_path, agents=["codex"], mcp=True)
        assert cfg.read_text() == existing
        assert any("Kept Codex config" in n for n in notes)


def test_forget_blocks_same_rule_under_another_id_and_omissions_survive(story, monkeypatch):
    repo, *_ = story
    scan = mine.scan(repo)
    ids = [c.id for c in cases.build(scan)]
    raw = dict(id="guard", title="Guard", rule="Respect the quota.", why="Contract", severity="high",
               category="product", scope=["app/**"], evidence=ids)
    run_learn(repo, scan, monkeypatch, {"lessons": [raw], "noise_cases": []})
    renamed = dict(raw, id="renamed", rule="respect   the quota.")
    book, *_ = run_learn(repo, scan, monkeypatch, {"lessons": [renamed], "noise_cases": []})
    assert [l.id for l in book.lessons] == ["guard"]
    for noise in ([], ids[:1]):
        book, *_ = run_learn(repo, scan, monkeypatch, {"lessons": [], "noise_cases": noise})
        assert [l.id for l in book.lessons] == ["guard"]
    learn.forget(repo, "guard")
    book, *_ = run_learn(repo, scan, monkeypatch, {"lessons": [dict(raw, id="third-id")], "noise_cases": []})
    assert not book.lessons and book.rejected[0]["id"] == "guard"


def test_learn_preserves_rejection_made_while_model_was_running(story, monkeypatch):
    repo, *_ = story
    scan = mine.scan(repo)
    fake_lessons(repo, scan)

    def answer(text, model):
        learn.forget(repo, "reopened-chats")
        return {"lessons": [], "noise_cases": []}, "mock"

    monkeypatch.setattr(learn, "_ask_claude_code", answer)
    with pytest.raises(RuntimeError, match="changed during this run"):
        learn.learn(repo, scan, engine="claude-code")
    assert learn.load(repo).rejected[0]["id"] == "reopened-chats"


def test_explicit_noise_retires_only_after_all_evidence_is_reviewed():
    lesson = learn.Lesson("rule", "T", "R", "W", ["**"], ["a", "b"], "low", "product")
    old = learn.LessonBook(lessons=[lesson])
    response = {"noise_cases": ["a", "b"], "lessons": []}
    kept, _ = learn.validate(response, {"a", "b"}, old, shown={"a"})
    assert kept.lessons == [lesson]
    retired, _ = learn.validate(response, {"a", "b"}, old, shown={"a", "b"})
    assert not retired.lessons and retired.noise_cases == ["a", "b"]


def test_dot_paths_in_hooks_cli_and_mcp(empty, monkeypatch, capsys):
    from wakeline import cli
    repo = empty
    path = ".github/workflows/ci.yml"
    write(repo, path, "runs-on: linux\n")
    do_commit(repo, "Configure runner" + CLAUDE, T0 + 10)
    write(repo, path, "runs-on: ubuntu-latest\n")
    do_commit(repo, "fix: choose runner", T0 + 20)
    scan = mine.scan(repo)
    lesson = learn.Lesson("runner", "Runner", "Use known runners.", "CI needs it.", ["./.github/**"],
                          [cases.build(scan)[0].id], "high", "tooling")
    learn.save(repo, learn.LessonBook(lessons=[lesson]))
    context.build_index(repo, scan)
    assert hooks.targets({"tool_input": {"command": "cat .env"}}) == [".env"]
    for arg in (path, "./" + path, str(repo / path)):
        cli.main(["lessons", arg, "--repo", str(repo)])
        for result in (capsys.readouterr().out, Server(repo).lessons(arg)):
            assert "Use known runners." in result and "fix: choose runner" in result
        assert path in Server(repo).cases(path=arg)
    payload = {"cwd": str(repo), "session_id": "hidden", "tool_input": {"command": "cat " + path}}
    output = run_hook("pre-edit", payload, monkeypatch)["hookSpecificOutput"]["additionalContext"]
    assert "Use known runners." in output and "fix: choose runner" in output


def test_prompt_includes_implementation_tests_and_documentation(story):
    repo, *_ = story
    scan = mine.scan(repo)
    case = cases.build(scan)[0]
    paths = ["README.md"] * 20 + ["src/a.py"] * 8 + ["src/b.py", "tests/test_a.py"]
    case.hunks = [(p, [f"old line {i}"], ["new"]) for i, p in enumerate(paths)]
    prompt = learn.prompt(scan, [case], None)
    rendered = [ln[4:] for ln in prompt.splitlines() if ln.startswith("--- ")]
    assert len(rendered) == 6 and set(rendered[:4]) == set(paths)
    assert "24 more hunks" in prompt


# --- regressions from running every documented command on throwaway repositories ----------------

def test_blame_keeps_the_file_name_of_a_commit_seen_before(empty):
    """Porcelain blame names a commit's file once. After a rename, the agent's second group of
    lines came without a name and took the one of the commit printed just before it."""
    repo = empty
    write(repo, "old.py", "def a():\n    return 1\n\n\ndef b():\n    return 2\n")
    do_commit(repo, "feat: helpers" + CLAUDE, T0 + 100)
    git(repo, "mv", "old.py", "new.py")
    do_commit(repo, "Rename old.py", T0 + 200)
    write(repo, "new.py", "def a():\n    return 1\n\nLIMIT = 10\n\ndef b():\n    return 2\n")
    do_commit(repo, "Add LIMIT", T0 + 300)
    write(repo, "new.py", "def a():\n    return 10\n\nLIMIT = 99\n\ndef b():\n    return 20\n")
    do_commit(repo, "fix: a and b returned the wrong values", T0 + 400)
    scan = mine.scan(repo)
    assert sorted(n for e in scan.events for n in e.origin_lines) == [2, 6]
    assert {e.origin_path for e in scan.events} == {"old.py"}
    assert stats.build(scan).overall.corrected == 2


def test_noprefix_config_keeps_a_top_level_directory_named_a(empty):
    repo = empty
    git(repo, "config", "diff.noprefix", "true")
    write(repo, "a/mod.py", "one = 1\ntwo = 2\n")
    do_commit(repo, "feat: mod" + CLAUDE, T0 + 100)
    write(repo, "a/mod.py", "one = 11\ntwo = 2\n")
    do_commit(repo, "fix: one", T0 + 200)
    scan = mine.scan(repo)
    assert [(e.path, e.lines) for e in scan.events] == [("a/mod.py", 1)]
    assert next(iter(scan.ai_commits.values())).files == ["a/mod.py"]


def _one_line_fixed(repo: Path) -> list[tuple[str, int]]:
    write(repo, "f.py", "one = 1\ntwo = 2\n")
    do_commit(repo, "feat: numbers" + CLAUDE, T0 + 100)
    write(repo, "f.py", "one = 11\ntwo = 2\n")
    do_commit(repo, "fix: one", T0 + 200)
    return [(e.path, e.lines) for e in mine.scan(repo).events]


def test_ignore_revs_file_that_the_repository_does_not_have(empty):
    """A global blame.ignoreRevsFile points at a file most repositories lack, and blame fails there."""
    git(empty, "config", "blame.ignoreRevsFile", ".git-blame-ignore-revs")
    assert _one_line_fixed(empty) == [("f.py", 1)]


def test_ignore_revs_file_is_still_used(empty):
    repo = empty
    git(repo, "config", "blame.ignoreRevsFile", ".git-blame-ignore-revs")
    write(repo, "f.py", "value = call(1, 2)\n")
    do_commit(repo, "feat: call" + CLAUDE, T0 + 100)
    write(repo, "f.py", "value = call(1, 2,)\n")
    formatted = do_commit(repo, "style: run the formatter", T0 + 200)
    write(repo, ".git-blame-ignore-revs", formatted + "\n")
    write(repo, "f.py", "value = call(3, 4,)\n")
    fix = do_commit(repo, "fix: arguments", T0 + 300)
    assert fix in [e.later for e in mine.scan(repo).events]


def test_hunks_that_the_configuration_would_join_are_kept_apart(empty):
    repo = empty
    git(repo, "config", "diff.interHunkContext", "5")
    lines = [f"v{i} = {i}\n" for i in range(9)]
    write(repo, "f.py", "".join(lines))
    do_commit(repo, "feat: values" + CLAUDE, T0 + 100)
    lines[1], lines[4] = "v1 = 11\n", "v4 = 44\n"
    write(repo, "f.py", "".join(lines))
    do_commit(repo, "fix: two values", T0 + 200)
    assert sum(e.lines for e in mine.scan(repo).events) == 2


def test_signed_commits_with_log_show_signature(empty, tmp_path):
    keygen = shutil.which("ssh-keygen")
    if not keygen:
        pytest.skip("no ssh-keygen to sign with")
    key = tmp_path / "key"
    subprocess.run([keygen, "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)
    for name, value in (("gpg.format", "ssh"), ("user.signingkey", str(key)), ("commit.gpgsign", "true"),
                        ("log.showSignature", "true")):
        git(empty, "config", name, value)
    assert _one_line_fixed(empty) == [("f.py", 1)]


def test_sha256_repository(tmp_path, monkeypatch):
    monkeypatch.setenv("WAKELINE_CACHE", str(tmp_path / "cache"))
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main", "--object-format=sha256")
    git(repo, "config", "user.name", "Dev")
    git(repo, "config", "user.email", "dev@example.com")
    assert _one_line_fixed(repo) == [("f.py", 1)]


def test_file_names_that_git_quotes_are_traced(empty):
    repo = empty
    name = 'say "hi".py'
    write(repo, name, "one = 1\ntwo = 2\n")
    do_commit(repo, "feat: greeting" + CLAUDE, T0 + 100)
    write(repo, name, "one = 11\ntwo = 2\n")
    do_commit(repo, "fix: one", T0 + 200)
    assert [(e.path, e.origin_path, e.lines) for e in mine.scan(repo).events] == [(name, name, 1)]


def test_file_history_counts_fix_commits_not_cases(empty):
    """One fix that rewrites lines of two agent commits is two cases, and one later commit."""
    repo = empty
    write(repo, "f.py", "one = 1\n")
    do_commit(repo, "feat: one" + CLAUDE, T0 + 100)
    write(repo, "f.py", "one = 1\ntwo = 2\n")
    do_commit(repo, "feat: two" + CODEX, T0 + 200)
    write(repo, "f.py", "one = 11\ntwo = 22\n")
    do_commit(repo, "fix: both values", T0 + 300)
    scan = mine.scan(repo)
    assert len(cases.build(scan)) == 2
    idx = context.build_index(repo, scan)
    assert idx["files"]["f.py"]["fixes"] == 1 and idx["files"]["f.py"]["lines"] == 2
    assert "1 later commit that read as fixes" in context.file_brief(repo, "f.py", idx, None)
    assert "f.py (1x)" in context.session_brief(repo, idx, None)
    assert stats.build(scan).fragile == [("f.py", 2, 1)]  # the report counted it this way already


def test_lessons_command_reads_lessons_json(story, capsys):
    """lessons.json is the source: an edit to it shows at once, and LESSONS.md may be missing."""
    from wakeline import cli
    repo, *_ = story
    fake_lessons(repo, mine.scan(repo))
    source = learn.lessons_path(repo)
    source.write_text(source.read_text().replace("Keep commits small.", "Split unrelated changes."))
    (repo / ".wakeline" / "LESSONS.md").unlink()
    assert cli.main(["lessons", "--repo", str(repo)]) == 0
    out = capsys.readouterr().out
    assert "Split unrelated changes." in out and "Keep commits small." not in out


def test_lessons_path_is_relative_to_the_current_directory(story, monkeypatch, capsys):
    from wakeline import cli
    repo, *_ = story
    monkeypatch.chdir(repo / "app")
    for arg in ("jobs.py", "../app/jobs.py", "app/jobs.py"):  # the last one exists only from the root
        cli.main(["lessons", arg])
        assert "app/jobs.py has a history" in capsys.readouterr().out


def test_cases_path_is_read_like_the_one_of_lessons(story, monkeypatch, capsys):
    from wakeline import cli
    repo, *_ = story

    def found(arg: str) -> int:
        cli.main(["cases", "--path", arg])
        return int(capsys.readouterr().out.split()[0])

    monkeypatch.chdir(repo)
    here = found("app/jobs.py")
    assert here > 0
    for arg in ("./app/jobs.py", str(repo / "app" / "jobs.py"), "app", "app/", "./app", "app/jo", "."):
        assert found(arg) >= here, arg
    assert found("ap/") == found("./jobs.py") == 0
    monkeypatch.chdir(repo / "app")
    for arg in ("jobs.py", "../app/jobs.py", "app/jobs.py"):  # the last one exists only from the root
        assert found(arg) == here, arg


def test_learn_failures_are_messages_not_tracebacks(story, monkeypatch, tmp_path):
    from wakeline import cli
    repo, *_ = story
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "git").symlink_to(shutil.which("git"))
    monkeypatch.setenv("PATH", str(tools))  # git, and neither claude nor codex
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    for engine, message in (("auto", "No model to write lessons with"),
                            ("claude-code", "`claude` is not on PATH"), ("codex", "`codex` is not on PATH")):
        with pytest.raises(SystemExit, match=f"wakeline: {message}"):
            cli.main(["learn", "--engine", engine, "--repo", str(repo)])
    assert not learn.lessons_path(repo).exists()


def test_api_engine_failures_are_messages_too(story, monkeypatch, tmp_path):
    import anthropic

    from wakeline import cli
    repo, *_ = story
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    # Without credentials the SDK raises before it sends anything.
    with pytest.raises(SystemExit, match="wakeline: The Anthropic API call failed"):
        cli.main(["learn", "--engine", "api", "--repo", str(repo)])

    def unreachable(*args, **kwargs):
        raise anthropic.AnthropicError("connection refused")

    monkeypatch.setattr(anthropic, "Anthropic", unreachable)
    with pytest.raises(SystemExit, match="wakeline: The Anthropic API call failed: connection refused"):
        cli.main(["learn", "--engine", "api", "--repo", str(repo)])
    assert not learn.lessons_path(repo).exists()


@pytest.mark.parametrize("ask", [learn._ask_claude_code, learn._ask_codex])
def test_an_engine_that_never_answers_is_a_message(monkeypatch, ask):
    def never(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", never)
    with pytest.raises(RuntimeError, match="gave no answer in 30 minutes"):
        ask("cases", "model")


def test_dry_run_prints_the_instructions_too(story, capsys):
    from wakeline import cli
    repo, *_ = story
    assert cli.main(["learn", "--dry-run", "--repo", str(repo)]) == 0
    out, err = capsys.readouterr()
    assert out.startswith(learn.SYSTEM) and "### case " in out
    assert f"the text above is {len(out) - 1} characters" in err


def test_dry_run_without_cases_says_nothing_would_be_sent(empty, capsys):
    from wakeline import cli
    assert cli.main(["learn", "--dry-run", "--repo", str(empty)]) == 0
    out, err = capsys.readouterr()
    assert "nothing would be sent" in out and learn.SYSTEM not in out and not err.strip()


def test_mcp_outside_a_repository_is_a_message(tmp_path):
    from wakeline import cli
    with pytest.raises(SystemExit, match="is not inside a git repository"):
        cli.main(["mcp", "--repo", str(tmp_path)])


def test_survey_names_the_current_directory(story, monkeypatch, capsys):
    from wakeline import cli
    repo, *_ = story
    monkeypatch.chdir(repo)
    cli.main(["survey", "."])
    assert f"\n{repo.name:28} " in capsys.readouterr().out


def test_session_state_follows_wakeline_cache(story, monkeypatch, tmp_path):
    repo, *_ = story
    context.build_index(repo, mine.scan(repo))
    payload = {"cwd": str(repo), "session_id": "s1", "tool_input": {"file_path": str(repo / "app/jobs.py")}}
    assert run_hook("pre-edit", payload, monkeypatch)
    assert (tmp_path / "cache" / "sessions" / "s1.json").exists()
    assert not (tmp_path / "xdg").exists()


def test_uninstall_leaves_no_empty_mcp_json(tmp_path):
    install.install(tmp_path, agents=["claude"], mcp=True)
    assert (tmp_path / ".mcp.json").exists()
    install.uninstall(tmp_path)
    assert not (tmp_path / ".mcp.json").exists() and not (tmp_path / ".claude" / "settings.local.json").exists()


@pytest.mark.parametrize("existing", [{}, {"mcpServers": {}}])
def test_uninstall_keeps_an_mcp_json_that_was_there_before(tmp_path, existing):
    mp = tmp_path / ".mcp.json"
    mp.write_text(json.dumps(existing))
    install.install(tmp_path, agents=["claude"], mcp=True)
    assert "wakeline" in json.loads(mp.read_text())["mcpServers"]
    install.uninstall(tmp_path)
    assert json.loads(mp.read_text()) == existing


def test_uninstall_removes_a_file_created_by_an_older_install(tmp_path):
    install.install(tmp_path, agents=["claude"], mcp=True)
    record = tmp_path / ".wakeline" / "managed-claude-mcp"
    record.write_text("wakeline manages the default .mcp.json entry\n")  # as written before "created:"
    install.uninstall(tmp_path)
    assert not (tmp_path / ".mcp.json").exists() and not record.exists()


def test_uninstall_finds_the_codex_block_after_line_endings_change(tmp_path):
    config = install.codex_config(tmp_path)
    config.parent.mkdir()
    config.write_bytes(b'model = "x"\n')
    install.install(tmp_path, agents=["codex"], mcp=True)
    config.write_bytes(b"# Added on Windows\r\n" + config.read_bytes())
    install.uninstall(tmp_path)
    assert config.read_bytes() == b'# Added on Windows\r\nmodel = "x"\n'


def test_install_and_uninstall_keep_windows_line_endings(tmp_path):
    agents = tmp_path / "AGENTS.md"
    config = install.codex_config(tmp_path)
    config.parent.mkdir()
    before = {agents: b"# Rules\r\n\r\nUse tabs.\r\n", config: b'# Team settings\r\nmodel = "x"\r\n'}
    for path, data in before.items():
        path.write_bytes(data)
    install.install(tmp_path, agents=["codex"], mcp=True)
    for path, marker in ((agents, b"wakeline:begin"), (config, b"[mcp_servers.wakeline]")):
        data = path.read_bytes()
        assert marker in data and data.count(b"\n") == data.count(b"\r\n")
    install.install(tmp_path, agents=["codex"], mcp=True)  # refreshing the block keeps them too
    assert agents.read_bytes().count(b"\n") == agents.read_bytes().count(b"\r\n")
    install.uninstall(tmp_path)
    assert {path: path.read_bytes() for path in before} == before


def test_picture_script_runs_on_every_supported_python():
    script = Path(__file__).resolve().parent.parent / "scripts" / "terminal_svg.py"
    compile(script.read_text(encoding="utf-8"), str(script), "exec")
