"""Wire wakeline into a repository for Claude Code and for Codex."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import agents_md, learn

MARK = "wakeline hook"
CODEX_MCP_BEGIN = "# wakeline:begin"
CODEX_MCP_END = "# wakeline:end"


def _command(sub: str) -> str:
    return f"wakeline hook {sub}"


def _session_start() -> dict:
    return {
        "matcher": "startup|resume|clear|compact",
        "hooks": [{"type": "command", "command": _command("session-start"), "timeout": 30}],
    }


def claude_hooks() -> dict:
    return {
        "SessionStart": [_session_start()],
        "PreToolUse": [{
            # Context from PreToolUse reaches Claude with the tool's result, so an Edit would only
            # learn after the fact. Claude Code reads a file before it may edit it: hook the Read too.
            "matcher": "Read|Edit|Write|MultiEdit|NotebookEdit",
            "hooks": [{"type": "command", "command": _command("pre-edit"), "timeout": 10}],
        }],
    }


def codex_hooks() -> dict:
    return {
        "SessionStart": [_session_start()],
        "PreToolUse": [{
            # Codex edits with apply_patch and reads through its shell.
            "matcher": "apply_patch|Bash|Edit|Write",
            "hooks": [{"type": "command", "command": _command("pre-edit"), "timeout": 10,
                       "statusMessage": "wakeline"}],
        }],
    }


def _strip(settings: dict) -> dict:
    hooks = settings.get("hooks", {})
    for event in list(hooks):
        groups = []
        for g in hooks[event]:
            g = dict(g)
            g["hooks"] = [h for h in g.get("hooks", []) if MARK not in h.get("command", "")]
            if g["hooks"]:
                groups.append(g)
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    if not hooks:
        settings.pop("hooks", None)
    return settings


def _merge_hooks(path: Path, hooks: dict) -> None:
    settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    settings = _strip(settings)
    target = settings.setdefault("hooks", {})
    for event, groups in hooks.items():
        target.setdefault(event, []).extend(groups)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")


def _unmerge_hooks(path: Path) -> bool:
    if not path.exists():
        return False
    before = json.loads(path.read_text(encoding="utf-8"))
    after = _strip(json.loads(json.dumps(before)))
    if after == before:
        return False
    if after:
        path.write_text(json.dumps(after, indent=2) + "\n", encoding="utf-8")
    else:
        path.unlink()
    return True


def claude_settings(repo: Path, shared: bool) -> Path:
    return repo / ".claude" / ("settings.json" if shared else "settings.local.json")


def codex_hooks_file(repo: Path) -> Path:
    return repo / ".codex" / "hooks.json"


def codex_config(repo: Path) -> Path:
    return repo / ".codex" / "config.toml"


def detect_agents() -> list[str]:
    found = [a for a, exe in (("claude", "claude"), ("codex", "codex")) if shutil.which(exe)]
    return found or ["claude"]


def install(repo: Path, agents: list[str] | None = None, shared: bool = False, mcp: bool = False,
            agents_file: bool = True) -> list[str]:
    agents = agents or detect_agents()
    notes = []
    if "claude" in agents:
        path = claude_settings(repo, shared)
        _merge_hooks(path, claude_hooks())
        notes.append(f"Claude Code: hooks added to {path.relative_to(repo)}")
        if mcp:
            mp = repo / ".mcp.json"
            cfg = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
            cfg.setdefault("mcpServers", {})["wakeline"] = {"command": "wakeline", "args": ["mcp"]}
            mp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
            notes.append("Claude Code: MCP server added to .mcp.json")
    if "codex" in agents:
        path = codex_hooks_file(repo)
        _merge_hooks(path, codex_hooks())
        notes.append(f"Codex: hooks added to {path.relative_to(repo)}. Codex runs project hooks only in a "
                     "trusted project, with hooks enabled, after you approve them once in `/hooks`.")
        if agents_file:
            try:
                agents_md.write(repo, learn.load(repo))
                notes.append("Codex: lessons block added to AGENTS.md (refreshed by every `wakeline learn`)")
            except agents_md.BlockError as exc:
                notes.append(f"warning: {exc}")
        if mcp:
            cfg = codex_config(repo)
            text = cfg.read_text(encoding="utf-8") if cfg.exists() else ""
            if CODEX_MCP_BEGIN not in text:
                block = (f"{CODEX_MCP_BEGIN}\n[mcp_servers.wakeline]\ncommand = \"wakeline\"\n"
                         f"args = [\"mcp\"]\n{CODEX_MCP_END}\n")
                cfg.parent.mkdir(parents=True, exist_ok=True)
                cfg.write_text((text.rstrip() + "\n\n" if text.strip() else "") + block, encoding="utf-8")
            notes.append("Codex: MCP server added to .codex/config.toml")

    if not shutil.which("wakeline"):
        notes.append("warning: `wakeline` is not on PATH, so the hooks cannot run yet. "
                     "Install it with `uv tool install git+https://github.com/tiagomaker/wakeline`.")
    return notes


def uninstall(repo: Path) -> list[str]:
    notes = []
    for path in (claude_settings(repo, False), claude_settings(repo, True), codex_hooks_file(repo)):
        if _unmerge_hooks(path):
            notes.append(f"hooks removed from {path.relative_to(repo)}")
    mp = repo / ".mcp.json"
    if mp.exists():
        cfg = json.loads(mp.read_text(encoding="utf-8"))
        if cfg.get("mcpServers", {}).pop("wakeline", None):
            mp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
            notes.append("MCP server removed from .mcp.json")
    cfg = codex_config(repo)
    if cfg.exists():
        text = cfg.read_text(encoding="utf-8")
        start, end = text.find(CODEX_MCP_BEGIN), text.find(CODEX_MCP_END)
        if start >= 0 and end > start:
            rest = (text[:start] + text[end + len(CODEX_MCP_END):]).strip()
            if rest:
                cfg.write_text(rest + "\n", encoding="utf-8")
            else:
                cfg.unlink()
            notes.append("MCP server removed from .codex/config.toml")
    try:
        if agents_md.remove(repo):
            notes.append("lessons block removed from AGENTS.md")
    except agents_md.BlockError as exc:
        notes.append(f"warning: {exc}")
    return notes or ["nothing to remove"]
