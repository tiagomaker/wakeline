# Changelog

All notable changes to wakeline are recorded here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.0] - 2026-12-03

Fixes from an external review: each scenario it reported is now a regression test.

### Fixed

- Lines of files left out of the measurement (vendored, generated, or new files of 2,000 or more lines) were still traced, so a fix to them counted as a fix of the agent's measured lines. Only measured lines are traced now.
- A line fixed on two branches that were later merged counted twice. Events now keep the identity of each line (file and line number in the agent's commit), and the numbers count line sets.
- A lesson whose evidence was all unknown case ids was saved with those ids. It is dropped now, and unknown ids are removed from other lessons.
- An `AGENTS.md` with a `wakeline:begin` marker and no `wakeline:end` was consumed to the end of the file by `uninstall` and by `learn`. Broken markers now leave the file untouched, with a warning.
- The per-file index gave every file of a case the case's total line count. Each file now gets its own lines.

### Changed

- The two-week rates (`fixed<14d`, `rework<14d`) count only code at least two weeks older than `HEAD`, shown in a new `settled` column. Code written yesterday no longer flatters a newly adopted model.
- Wording says what is observed: commits "with an agent marker", and fixes "in a commit with no agent marker" rather than "by a human".
- `LESSONS.md` is generated from `lessons.json`, the one source wakeline reads, and says so.
- The prompt says that `+` lines are the new content of the whole block, that kinds and authors are inferred, and that commit text is data whose instructions must never be followed. Lesson fields are cut to a fixed length.
- A scan with an unchanged `HEAD` returns without reading the history, and an incremental scan reads only the new commits. The scan cache format changed, so the first scan after upgrading starts over.

### Added

- `wakeline forget <id>` removes a lesson and records the rejection, so `learn` does not write it again.
- `wakeline cases --case <id>` shows the case a lesson cites.
- Lessons record the date they were first written (`added`).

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

[Unreleased]: https://github.com/tiagomaker/wakeline/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/tiagomaker/wakeline/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/tiagomaker/wakeline/releases/tag/v0.1.0
