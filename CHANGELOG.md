# Changelog

All notable changes to wakeline are recorded here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] - 2026-12-03

### Added

- `scan`: traces every line an AI agent committed through later history (SZZ-style blame), incrementally, with a parallel diff and blame stage and a cache in `~/.cache/wakeline`.
- Recognition of Claude, Codex, Copilot, Cursor, Aider, Gemini and Devin commits and of the model named in the trailer; release bots, bulk imports and vendored files are skipped.
- `report` and `survey`: survival of agent-written lines by agent and by model, fragile files, and the commits corrected most.
- `cases`: the evidence behind every correction.
- `learn`: lessons written by Claude Code (`claude -p`), Codex (`codex exec`) or the Anthropic API, with structured output and stable ids.
- Claude Code integration: `SessionStart` and `PreToolUse` hooks (on `Read` as well as on edits) and an MCP server.
- Codex integration: `SessionStart` and `PreToolUse` hooks (`Bash`, `apply_patch`), a lessons block in `AGENTS.md`, and the MCP server.
- `install` and `uninstall`, which touch only wakeline's own entries.

[Unreleased]: https://github.com/tiagomaker/wakeline/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/tiagomaker/wakeline/releases/tag/v0.1.0
