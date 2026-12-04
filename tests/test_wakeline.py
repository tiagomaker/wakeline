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


def test_reverting_a_merge_reverts_the_agent_commits_it_brought(empty):
    repo = empty
    git(repo, "checkout", "-q", "-b", "feat")
    write(repo, "f.py", "x = 1\ny = 2\n")
    agent = do_commit(repo, "feat: f" + CLAUDE, T0 + 100)
    git(repo, "checkout", "-q", "main")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(repo), "GIT_AUTHOR_DATE": f"{T0 + 200} +0000",
           "GIT_COMMITTER_DATE": f"{T0 + 200} +0000"}
    subprocess.run(["git", "-C", str(repo), "merge", "-q", "--no-ff", "-m", "Merge feat", "feat"], check=True, env=env)
    subprocess.run(["git", "-C", str(repo), "revert", "--no-edit", "-m", "1", "HEAD"], check=True, env=env,
                   capture_output=True)
    s = mine.scan(repo)
    assert [(e.origin, e.kind, e.lines) for e in s.events] == [(agent, REVERT, 2)]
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
