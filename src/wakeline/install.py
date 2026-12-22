"""Wire wakeline into a repository for Claude Code and for Codex."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from . import agents_md, learn

CODEX_MCP_BEGIN = "# wakeline:begin"
CODEX_MCP_END = "# wakeline:end"
CODEX_BLOCK = (f"{CODEX_MCP_BEGIN}\n[mcp_servers.wakeline]\n"
               f'command = "wakeline"\nargs = ["mcp"]\n{CODEX_MCP_END}\n')
MCP_ENTRY = {"command": "wakeline", "args": ["mcp"]}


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
            g["hooks"] = [h for h in g.get("hooks", []) if h.get("command") not in
                          (_command("session-start"), _command("pre-edit"))]
            if g["hooks"]:
                groups.append(g)
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    if not hooks:
        settings.pop("hooks", None)
    return settings


def _read_json(path: Path) -> dict:
    """The settings in a file that may be there and still be empty."""
    text = path.read_text(encoding="utf-8")
    return json.loads(text) if text.strip() else {}


def _write_json(path: Path, value: dict) -> None:
    # The user's file: accents stay readable, not \u escapes.
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _merge_hooks(path: Path, hooks: dict) -> None:
    settings = _read_json(path) if path.exists() else {}
    settings = _strip(settings)
    target = settings.setdefault("hooks", {})
    for event, groups in hooks.items():
        target.setdefault(event, []).extend(groups)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_json(path, settings)


def _unmerge_hooks(path: Path) -> bool:
    if not path.exists():
        return False
    before = _read_json(path)
    after = _strip(json.loads(json.dumps(before)))
    if after == before:
        return False
    if after:
        _write_json(path, after)
    else:
        path.unlink()
    return True


def claude_settings(repo: Path, shared: bool) -> Path:
    return repo / ".claude" / ("settings.json" if shared else "settings.local.json")


def codex_hooks_file(repo: Path) -> Path:
    return repo / ".codex" / "hooks.json"


def codex_config(repo: Path) -> Path:
    return repo / ".codex" / "config.toml"


def _claude_mcp(repo: Path, *, remove: bool) -> str:
    mp = repo / ".mcp.json"
    marker = repo / ".wakeline" / "managed-claude-mcp"
    existed = mp.exists()
    cfg = _read_json(mp) if existed else {}
    servers = cfg.get("mcpServers", {})
    if remove:
        if not marker.exists():
            return "Kept existing Claude MCP entry (no install record)." if "wakeline" in servers else ""
        note = "Kept edited Claude MCP configuration." if "wakeline" in servers else ""
        if servers.get("wakeline") == MCP_ENTRY:
            # What install added besides the entry. A record from before this was written says
            # nothing, and an empty file is then taken as install's own.
            made = marker.read_text(encoding="utf-8").partition("created: ")[2].strip() or "file"
            del servers["wakeline"]
            if not servers and made != "entry":
                del cfg["mcpServers"]
            if cfg or made != "file":
                _write_json(mp, cfg)
            else:
                mp.unlink()  # install created it and nothing else is in it
            note = "MCP server removed from .mcp.json"
        marker.unlink(missing_ok=True)
        return note
    if "wakeline" in servers:
        return "Claude Code: using existing wakeline entry in .mcp.json"
    made = "entry" if "mcpServers" in cfg else "key" if existed else "file"
    marker.parent.mkdir(parents=True, exist_ok=True)
    cfg.setdefault("mcpServers", {})["wakeline"] = MCP_ENTRY
    _write_json(mp, cfg)
    marker.write_text(f"wakeline manages the default .mcp.json entry\ncreated: {made}\n", encoding="utf-8")
    return "Claude Code: MCP server added to .mcp.json"


def _codex_mcp(repo: Path, *, remove: bool) -> str:
    cfg = codex_config(repo)
    text = cfg.read_bytes().decode("utf-8") if cfg.exists() else ""  # as on disk, CRLF included
    nl = "\r\n" if "\r\n" in text else "\n"
    block = CODEX_BLOCK.replace("\n", nl)
    if remove:
        # The file's line endings may have changed since install: take the block as it is on disk.
        block = next((b for b in (CODEX_BLOCK.replace("\n", "\r\n"), CODEX_BLOCK) if b in text), "")
        if not block:
            return ""
    try:
        import tomllib
    except ImportError:  # Python 3.10
        import tomli as tomllib

    try:
        before = tomllib.loads(text)
        servers = before.get("mcp_servers", {})
        if not isinstance(servers, dict):
            return "Kept Codex config: mcp_servers already has a non-table value."
        if remove:
            if servers.get("wakeline") != MCP_ENTRY:
                return "Kept edited Codex MCP configuration."
            updated = text.replace(block, "", 1)
            # Removing a table may change which table later user settings belong to.
            del servers["wakeline"]
            after = tomllib.loads(updated)
            if not servers and "mcp_servers" not in after:
                before.pop("mcp_servers")
            if before != after:
                return "Kept Codex MCP block: removal would affect other settings."
        else:
            if "wakeline" in servers:
                return "Codex: using existing mcp_servers.wakeline configuration"
            updated = text + (nl if text and not text.endswith("\n") else "") + block
            tomllib.loads(updated)  # An existing inline table may be sealed.
    except tomllib.TOMLDecodeError:
        return "Kept Codex config: cannot edit the MCP table as valid TOML."
    if updated.strip():
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(updated, encoding="utf-8", newline="")
    else:
        cfg.unlink()
    return ("MCP server removed from .codex/config.toml" if remove else
            "Codex: MCP server added to .codex/config.toml")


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
            notes.append(_claude_mcp(repo, remove=False))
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
            notes.append(_codex_mcp(repo, remove=False))

    if not shutil.which("wakeline"):
        notes.append("warning: `wakeline` is not on PATH, so the hooks cannot run yet. "
                     "Install it with `uv tool install git+https://github.com/tiagomaker/wakeline`.")
    return notes


def uninstall(repo: Path) -> list[str]:
    notes = []
    for path in (claude_settings(repo, False), claude_settings(repo, True), codex_hooks_file(repo)):
        if _unmerge_hooks(path):
            notes.append(f"hooks removed from {path.relative_to(repo)}")
    for edit in (_claude_mcp, _codex_mcp):
        note = edit(repo, remove=True)
        if note:
            notes.append(note)
    try:
        if agents_md.remove(repo):
            notes.append("lessons block removed from AGENTS.md")
    except agents_md.BlockError as exc:
        notes.append(f"warning: {exc}")
    return notes or ["nothing to remove"]
