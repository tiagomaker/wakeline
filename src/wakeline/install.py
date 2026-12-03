"""Wire wakeline into a repository's Claude Code settings."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

MARK = "wakeline hook"


def _command(sub: str) -> str:
    return f"wakeline hook {sub}"


def _hooks() -> dict:
    return {
        "SessionStart": [{
            "matcher": "startup|resume|clear|compact",
            "hooks": [{"type": "command", "command": _command("session-start"), "timeout": 30}],
        }],
        "PreToolUse": [{
            # Context from PreToolUse reaches Claude with the tool's result, so an Edit would only
            # learn after the fact. Claude Code reads a file before it may edit it: hook the Read too.
            "matcher": "Read|Edit|Write|MultiEdit|NotebookEdit",
            "hooks": [{"type": "command", "command": _command("pre-edit"), "timeout": 10}],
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


def settings_file(repo: Path, shared: bool) -> Path:
    return repo / ".claude" / ("settings.json" if shared else "settings.local.json")


def install(repo: Path, shared: bool = False, mcp: bool = False) -> list[str]:
    notes = []
    path = settings_file(repo, shared)
    settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    settings = _strip(settings)
    hooks = settings.setdefault("hooks", {})
    for event, groups in _hooks().items():
        hooks.setdefault(event, []).extend(groups)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    notes.append(f"hooks added to {path.relative_to(repo)}")

    if mcp:
        mp = repo / ".mcp.json"
        cfg = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
        cfg.setdefault("mcpServers", {})["wakeline"] = {"command": "wakeline", "args": ["mcp"]}
        mp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        notes.append("MCP server added to .mcp.json")

    if not shutil.which("wakeline"):
        notes.append("warning: `wakeline` is not on PATH, so the hooks cannot run yet. "
                     "Install it with `uv tool install wakeline` (or `uv tool install <path to the repo>`).")
    return notes


def uninstall(repo: Path) -> list[str]:
    notes = []
    for shared in (False, True):
        path = settings_file(repo, shared)
        if path.exists():
            before = json.loads(path.read_text(encoding="utf-8"))
            after = _strip(json.loads(json.dumps(before)))
            if after != before:
                path.write_text(json.dumps(after, indent=2) + "\n", encoding="utf-8")
                notes.append(f"hooks removed from {path.relative_to(repo)}")
    mp = repo / ".mcp.json"
    if mp.exists():
        cfg = json.loads(mp.read_text(encoding="utf-8"))
        if cfg.get("mcpServers", {}).pop("wakeline", None):
            mp.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
            notes.append("MCP server removed from .mcp.json")
    return notes or ["nothing to remove"]
