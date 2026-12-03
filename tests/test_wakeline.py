import io
import json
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


def test_install_keeps_other_hooks(tmp_path):
    settings = tmp_path / ".claude" / "settings.local.json"
    settings.parent.mkdir()
    other = {"type": "command", "command": "echo hi"}
    settings.write_text(json.dumps({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": [other]}]}, "model": "x"}))
    install.install(tmp_path, agents=["claude"])
    install.install(tmp_path, agents=["claude"])  # idempotent
    d = json.loads(settings.read_text())
    cmds = [h["command"] for g in d["hooks"]["PreToolUse"] for h in g["hooks"]]
    assert cmds.count("wakeline hook pre-edit") == 1 and "echo hi" in cmds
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
