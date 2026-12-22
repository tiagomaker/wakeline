# Changelog

All notable changes to wakeline are recorded here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.1] - 2026-12-22

### Fixed

- Reverts count the measured lines they actually remove. Partial rollbacks keep their diff evidence, and squashed commit messages can quote a revert without inflating the totals.
- Shallow clones skip attribution at the history boundary and invalidate both scan and briefing caches after a fetch changes it.
- MCP installation preserves existing registrations. Uninstall checks ownership and preserves customized entries.
- A new learning run retains omitted lessons and blocks previously rejected rule text even when the model proposes a different ID.
- Scoped lessons and file history now agree for hidden paths such as `.github/workflows/ci.yml` across CLI, MCP and hooks.
- Personal addresses at AI vendors no longer label their authors as agents merely because of the company domain.
- After a rename, a fix could go uncounted. Blame names a commit's file only the first time the commit appears, and the agent's later lines took the file name of whichever commit was printed before them. Each commit now keeps its own file name.
- The file and session briefings counted cases as later commits: one fix that rewrote lines of four agent commits in a file read as "4 later commits". They now count the fix commits, as the report does.
- `wakeline lessons` printed `LESSONS.md`, so an edit to `lessons.json` did not show until the next `learn`, and a missing `LESSONS.md` ended in a traceback. It now renders `lessons.json`.
- `wakeline lessons <path>` run from a subdirectory reads the path from that directory, not from the repository root. A path that exists only from the root is still read from there.
- `wakeline learn` ends with a one-line message, not a traceback, when there is no engine to use, the chosen CLI is not installed, or the engine fails or gives no answer in 30 minutes. That includes the `api` engine without credentials or without a connection. So does `wakeline mcp` outside a git repository.
- `uninstall` left a `.mcp.json` holding an empty `mcpServers` after removing the entry `install` had created. The file is removed when `install` created it and nothing else is in it. A `.mcp.json` that was there before stays, even an empty one.
- `AGENTS.md` and `.codex/config.toml` with Windows line endings were rewritten with Unix ones, and stayed that way after `uninstall`. They keep their line endings now.
- `WAKELINE_CACHE` moved the scan cache but not the per-session state of the file hook. It moves both, as `docs/PRIVACY.md` says.
- `wakeline survey .` showed an empty repository name.
- With `diff.noprefix` set, a file under a top-level directory named `a` or `b` lost that directory and its fixes were not traced. Files whose names git quotes (a double quote, a backslash, a tab) were measured but never traced.
- `scripts/terminal_svg.py` was a syntax error on Python 3.10 and 3.11.
- Installing and then uninstalling changed `AGENTS.md`. `install` trimmed the trailing blank lines and spaces before adding the lessons block, and `uninstall` also removed the indentation of the first line. The file now gets back exactly the bytes it had before.
- A lesson scoped `src/**/*.ts` was not given for `src/index.ts`, only for files in a subdirectory of `src`. A `**/` in the middle of a scope now also matches no directory, as one at the start already did, in the file hook, `wakeline lessons <path>` and MCP.
- With `blame.ignoreRevsFile` in the global git configuration, a repository without that file showed no surviving lines at all and no error. Its lines are now traced without the setting.
- With `diff.interHunkContext` set, git joined nearby changes and the unchanged lines between them counted as rewritten.
- With `log.showSignature` set, a repository with signed commits could not be read.
- In a SHA-256 repository no line was ever traced to its commit, so every survival rate was 0%.
- `wakeline cases --path` reads the path as `wakeline lessons` does: `./src/app.py`, an absolute path and one typed from a subdirectory found nothing before. The start of a name still works.
- `install` stopped with a traceback when `.claude/settings.json` or `.mcp.json` was there but empty.
- `install` and `uninstall` rewrote accents and other non-ASCII text in those files as `\u` escapes.
- A lesson scoped `src/**/*.{ts,tsx}`, `app/[slug]/page.tsx` or `src/api` was never given for any file. Alternatives in braces, names with brackets and plain directories now match.

### Changed

- Long case diffs share the six available excerpts across implementation, tests and documentation.
- Reports describe `fixed` as an observed edit rate. The accuracy section includes a reproducible eight-scenario exercise covering both missed defects and incidental edits.
- `wakeline learn --dry-run` prints the instructions before the cases. Besides them, only the fixed answer format (a JSON schema with nothing from the repository) is sent. With no cases it says that nothing would be sent.
- The scan cache format changed, so the first scan after upgrading starts over and picks up the fixes above. In a repository with more than 300 commits, run `wakeline scan` once after upgrading: the hooks leave a rescan that large to the command and stay quiet until it is done.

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

[Unreleased]: https://github.com/tiagomaker/wakeline/compare/v0.2.1...HEAD
[0.2.1]: https://github.com/tiagomaker/wakeline/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/tiagomaker/wakeline/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/tiagomaker/wakeline/releases/tag/v0.1.0
