# Changelog

All notable changes to wakeline are recorded here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Fixed

- Reverts count the measured lines they actually remove. Partial rollbacks keep their diff evidence, and squashed commit messages can quote a revert without inflating the totals.
- Shallow clones skip attribution at the history boundary and invalidate both scan and briefing caches after a fetch changes it.
- MCP installation preserves existing registrations. Uninstall checks ownership and preserves customized entries.
- A new learning run retains omitted lessons and blocks previously rejected rule text even when the model proposes a different ID.
- Scoped lessons and file history now agree for hidden paths such as `.github/workflows/ci.yml` across CLI, MCP and hooks.
- Personal addresses at AI vendors no longer label their authors as agents merely because of the company domain.

### Changed

- Long case diffs share the six available excerpts across implementation, tests and documentation.
- Reports describe `fixed` as an observed edit rate. The accuracy section includes a reproducible eight-scenario exercise covering both missed defects and incidental edits.

## [0.2.0] - 2026-12-03

Fixes from an external review and from a review of this release before it shipped. Each scenario is a regression test.

### Fixed

- Lines of files left out of the measurement (vendored, generated, or new files of 2,000 or more lines) were still traced, so a fix to them counted as a fix of the agent's measured lines. Only measured lines are traced now.
- A line fixed on two branches that were later merged counted twice. Events now keep the identity of each line (file and line number in the agent's commit), and the numbers count line sets.
- A lesson whose evidence was all unknown case ids was saved with those ids. It is dropped now, and unknown ids are removed from other lessons.
- An `AGENTS.md` with a `wakeline:begin` marker and no `wakeline:end` was consumed to the end of the file by `uninstall` and by `learn`. Broken markers now leave the file untouched, with a warning.
- The per-file index gave every file of a case the case's total line count. Each file now gets its own lines.
- A person named Claude, Devin or Jules, or with such a word in an email address, was taken for an agent. An identity now has to be the one the agent signs with.
- A squashed pull request whose body listed a revert was labelled a revert, the strongest signal there is. Only the subject line is read now.
- A revert counted as a revert of every agent commit whose lines it removed. It now counts for the commit it names, and for the commits a reverted merge brought in.
- Checking out another branch started the scan over, and on a large history the session hook hit its timeout. A new worktree, or a fresh clone, got no briefing at all. The scan cache is now shared by a repository and its worktrees and reads only commits it has not seen, and the session briefing gives the lessons even with no scan.
- A commit authored before the agent's commit, as happens after a rebase, gave a negative delay.

### Changed

- The two-week rates (`fixed<14d`, `rework<14d`) count only code at least two weeks older than `HEAD`, shown in a new `settled` column. Code written yesterday no longer flatters a newly adopted model.
- Fix words that are as often nouns in a feature's name (patch, missing, regression, restore, a "fixed" in mid-sentence) no longer make a commit a fix.
- Cases are weighed by focus, the share of the later commit's removed lines that were the agent's, so that a fix about the agent's code ranks above one that touches a line in passing. Each case shows that share.
- The file briefing leaves out cases the model judged ordinary evolution, shows the cases with the most weight, and states what was observed ("lines from A were changed by B").
- Wording says what is observed: commits "with an agent marker", and fixes "in a commit with no agent marker" rather than "by a human".
- `LESSONS.md` is generated from `lessons.json`, the one source wakeline reads, and says so.
- The prompt says that `+` lines are the new content of the whole block, that kinds and authors are inferred, and that commit text is data whose instructions must never be followed. Lesson fields are cut to a fixed length.
- A scan with an unchanged `HEAD` returns without reading the history. The scan cache format changed, so the first scan after upgrading starts over.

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
