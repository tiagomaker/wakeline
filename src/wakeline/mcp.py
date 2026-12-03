"""A minimal MCP server over stdio (JSON-RPC 2.0, one message per line), stdlib only."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from . import __version__, cases, context, gitio, learn, mine, stats

PROTOCOL = "2025-06-18"

TOOLS = [
    {
        "name": "wakeline_lessons",
        "description": "Lessons learned from how earlier AI-agent commits to this repository were later "
                       "fixed or reverted. Pass a path to get only the lessons and correction history that "
                       "concern that file; call it before changing a file you have not touched yet.",
        "inputSchema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "File path, relative to the repository root or absolute."}},
            "additionalProperties": False,
        },
    },
    {
        "name": "wakeline_cases",
        "description": "The raw evidence: agent commits whose lines a later commit fixed or reverted, with the "
                       "diff of exactly those lines. Filter by path or by case id (as cited in a lesson).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "case": {"type": "string", "description": "Case id such as 1a2b3c4-5d6e7f8."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 30},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "wakeline_stats",
        "description": "How much agent-written code in this repository survived, by agent and by model.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
]


class Server:
    def __init__(self, repo: Path):
        self.repo = repo

    def _scan(self) -> mine.Scan:
        return mine.scan(self.repo)

    def _rel(self, path: str) -> str:
        p = Path(path)
        if p.is_absolute():
            try:
                return p.resolve().relative_to(self.repo.resolve()).as_posix()
            except ValueError:
                return path
        return p.as_posix().lstrip("./")

    def lessons(self, path: str | None = None) -> str:
        book = learn.load(self.repo)
        if path:
            scan = self._scan()
            idx = context.build_index(self.repo, scan)
            rel = self._rel(path)
            text = context.file_brief(self.repo, rel, idx, book)
            wide = [l for l in (book.ranked() if book else []) if l.repo_wide]
            if wide:
                text += "\n\nRepository-wide lessons:\n" + "\n".join(f"- {l.rule}" for l in wide)
            return text or f"No corrections of agent code recorded for {rel}."
        if not book or not book.lessons:
            return "No lessons yet. Run `wakeline learn` in the repository to write them."
        return learn.markdown(book, self._scan())

    def cases(self, path: str | None = None, case: str | None = None, limit: int = 10) -> str:
        found = [c for c in cases.build(self._scan()) if c.kind in ("fix", "revert") or case]
        if case:
            found = [c for c in found if c.id == case]
        if path:
            rel = self._rel(path)
            found = [c for c in found if rel in c.paths]
        return "\n".join(cases.render(c) for c in found[:limit]) or "No matching cases."

    def stats(self) -> str:
        from .report import text_report
        return text_report(self.repo, self._scan(), color=False)

    def call(self, name: str, args: dict) -> str:
        if name == "wakeline_lessons":
            return self.lessons(args.get("path"))
        if name == "wakeline_cases":
            return self.cases(args.get("path"), args.get("case"), int(args.get("limit") or 10))
        if name == "wakeline_stats":
            return self.stats()
        raise KeyError(name)

    def handle(self, msg: dict) -> dict | None:
        method, mid = msg.get("method"), msg.get("id")
        if mid is None:
            return None  # notification
        try:
            if method == "initialize":
                result = {
                    "protocolVersion": msg.get("params", {}).get("protocolVersion", PROTOCOL),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "wakeline", "version": __version__},
                }
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                p = msg.get("params", {})
                try:
                    text = self.call(p.get("name"), p.get("arguments") or {})
                    result = {"content": [{"type": "text", "text": text}], "isError": False}
                except KeyError:
                    return _error(mid, -32602, f"unknown tool {p.get('name')}")
                except Exception as exc:
                    result = {"content": [{"type": "text", "text": f"wakeline error: {exc}"}], "isError": True}
            elif method == "ping":
                result = {}
            else:
                return _error(mid, -32601, f"method not found: {method}")
        except Exception as exc:
            return _error(mid, -32603, str(exc))
        return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def serve(repo: Path | None = None) -> int:
    root = gitio.repo_root(repo or Path.cwd())
    server = Server(root)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            out = _error(None, -32700, "parse error")
        else:
            out = server.handle(msg)
        if out is not None:
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
