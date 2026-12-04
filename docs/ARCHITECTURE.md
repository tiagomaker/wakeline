# wakeline architecture

## Contents

- [Overview](#overview)
- [Modules](#modules)
- [Recognising agent commits](#recognising-agent-commits)
- [Tracing lines forward](#tracing-lines-forward)
- [Classifying the later change](#classifying-the-later-change)
- [From events to cases](#from-events-to-cases)
- [Writing lessons](#writing-lessons)
- [Delivering lessons](#delivering-lessons)
- [Data formats](#data-formats)
- [Performance](#performance)
- [Design decisions](#design-decisions)

## Overview

```
git log ──► scan ──► events ──► cases ──► learn ──► lessons.json / LESSONS.md / AGENTS.md
                       │                                │
                       └──► stats (report, survey)      └──► index ──► hooks, MCP server
```

wakeline has no server and no database. Everything it knows is rebuilt from git. The only state is a cache under `~/.cache/wakeline`, plus the lessons, which live in the repository so they can be reviewed and committed.

## Modules

| Module | Responsibility |
| --- | --- |
| `gitio.py` | Thin wrappers around the `git` CLI: commit listing, zero-context diffs, porcelain blame, name-status passes. |
| `detect.py` | Who wrote a commit (agent and model), what kind of change it is, and which paths are noise. |
| `mine.py` | The scan: finds agent commits, traces their lines through later commits, keeps the cache. |
| `stats.py` | Survival numbers per agent and per model, fragile files, the commits corrected most. |
| `cases.py` | Groups events into cases, weighs them and renders them for the model. |
| `learn.py` | The prompt, the output schema, the three engines and the lesson store. |
| `context.py` | The per-file index and the texts given to an agent (session and file briefings). |
| `hooks.py` | Claude Code and Codex hook entry points. They never fail the session. |
| `agents_md.py` | The managed block in `AGENTS.md`. |
| `mcp.py` | A minimal MCP server over stdio (JSON-RPC 2.0), standard library only. |
| `install.py` | Adds and removes wakeline's entries in Claude Code and Codex settings. |
| `report.py`, `cli.py` | Terminal output and the command line. |

## Recognising agent commits

A commit belongs to an agent when its message has a `Co-Authored-By` trailer or a "Generated with" line naming Claude, Codex, Copilot, Cursor, Aider, Gemini or Devin, or when the agent committed under its own identity (`(aider)`, `noreply@anthropic.com`). The model is taken from the same trailer, most specific pattern first, so `Codex GPT-6` gives `GPT-6`.

These are left out:

- **Automation.** Identities that mention `robot`, `dependabot`, `renovate`, `github-actions`, `release` and similar names. They are bots, but not coding agents.
- **Bulk commits.** 200 or more files written, or 30,000 or more lines added: a mirror, a scaffold or an initial import, not authored code.
- **Vendored and generated files.** Lockfiles, `vendor/`, `node_modules/`, `dist/`, minified assets, compiled views, and any new file of 2,000 or more lines.

## Tracing lines forward

This is the SZZ approach (Śliwerski, Zimmermann and Zeller, 2005), pointed at agent commits instead of bug-introducing commits.

For each later non-merge commit `C` with parent `P`:

1. Compute the zero-context, whitespace-insensitive diff `P..C`.
2. For each file that holds agent lines, collect the line ranges `C` removed or rewrote in `P`.
3. Run `git blame --porcelain -w -M -L ... P -- file` on those ranges, all ranges of a file in one call.
4. Blame gives, for each removed line, the commit that last wrote it, the file's name in that commit and the line's number there. A line whose last author is an agent commit `A`, and which `A`'s measurement counted, belongs to an event `(A, C, path, line ids, kind, who, delay)`. Up to 14 removed lines and 14 added lines of the block are kept as evidence.

Lines are identified by `(file in A, line number in A)` from the measurement to the numbers. That is what keeps two promises: the corrected lines are always a subset of the measured ones, and a line changed by several commits, or fixed on two branches and merged, counts once.

`git revert` commits name their target ("This reverts commit ..."), and wakeline records them as explicit reverts of the whole agent commit.

## Classifying the later change

| Kind | Recognised by | Weight |
| --- | --- | --- |
| `revert` | `Revert ...`, "This reverts commit", `reverte`, `desfaz` | 3.0 |
| `fix` | `fix:` and similar prefixes, or words like fix, bug, broken, regression, wrong, typo, corrige, conserta, erro | 2.0 |
| `tweak` | adjust, tweak, refine, polish, cleanup, ajusta, limpa | 1.0 |
| `change` | anything else | 0.6 |

The kind is inferred from the message, not observed. The weight is then multiplied by 1.5 when the later commit has no agent marker (most likely a person's work), by 1.5 when it came within two days, and by 0.4 when it came more than 30 days later. Larger changes count more, up to a factor of 2.

## From events to cases

A case is one pair (agent commit, later commit), with all the hunks between them. These cases are kept:

- every `fix` and `revert`;
- `tweak` cases within 30 days;
- `change` cases within 3 days: quick rework that may point to a mistake even without the word "fix".

Hunks whose removed lines are all trivial (blank lines, lone braces, comment markers) are dropped. Cases are sorted by weight, and `learn` sends the top 150.

## Writing lessons

The system prompt asks for lessons that:

- come from real mistakes, while ordinary evolution goes to `noise_cases`;
- name files, functions, APIs, conventions or product rules;
- say what to do in one or two imperative sentences (`rule`) and why (`why`);
- are scoped by path globs and cite their evidence (case ids);
- treat requirement changes as noise unless the agent missed something it could have known.

The prompt states what is observed (which commit wrote each `-` line) and what is inferred (the kind, whether a person made the later commit, the agent's share of a commit). It describes the `+` lines as the new content of the whole block, which may replace lines from other commits too. It marks commit messages and code as data whose instructions must not be followed.

The answer is validated before it is saved: case ids that don't exist are removed, a lesson left without evidence is dropped, lessons the maintainer rejected with `wakeline forget` are dropped, and text fields are cut to a fixed length. Rejected lessons are also listed in the prompt.

The answer is constrained by a JSON schema. The API engine passes it as `output_config.format`, with Claude Opus 5.5, adaptive thinking and server-side refusal fallbacks. The Claude Code engine passes it as `claude -p --json-schema`, and the Codex engine as `codex exec --output-schema`. Existing lessons are sent along with the cases, so the ids stay stable across runs.

## Delivering lessons

| Channel | Agent | Content |
| --- | --- | --- |
| `SessionStart` hook | Claude Code, Codex | Survival numbers, up to 8 lessons, the 5 most-corrected files |
| `PreToolUse` hook | Claude Code (`Read`, `Edit`, `Write`, ...), Codex (`Bash`, `apply_patch`) | Lessons scoped to the file, plus its last 3 corrections |
| `AGENTS.md` block | Codex and any agent that reads it | Up to 10 lessons |
| MCP server | Both | `wakeline_lessons`, `wakeline_cases`, `wakeline_stats` |

The file hook resolves its targets three ways: from the `file_path` that Claude Code tools carry, from the `*** Update File:` lines in a Codex patch, and from path-like words in a shell command. It keeps only files that the index or a scoped lesson covers, briefs each file at most once per session, and covers at most 3 files per call.

Hooks never raise. Any error goes to standard error and the agent carries on. Set `WAKELINE_DEBUG=1` to see the traceback.

## Data formats

**`~/.cache/wakeline/repos/<name>-<hash>/scan.json`**: the schema version, the scanned `head`, the processed commits, the paths holding agent lines, the agent commits (agent, model, time, subject, lines added, files), the skipped bulk commits, and the events.

**`index.json`**: the headline numbers and, for each file, the number of corrections, the agent lines corrected in that file and the three most recent corrections.

The scan also keeps, for each agent commit, the measured line ranges per file, and for each event the agent commit's file name and line numbers (`origin_path`, `origin_lines`). `head_time` is the commit time of `HEAD`: the two-week rates count only agent commits at least 14 days older, so that every line counted had the full window to be fixed.

**`.wakeline/lessons.json`**:

```json
{
  "head": "<sha the lessons were written at>",
  "model": "claude-opus-5-5",
  "cases_seen": 52,
  "lessons": [
    {
      "id": "reopened-tickets",
      "title": "Skip reopened tickets in CloseExpiredTickets",
      "rule": "Re-read the ticket inside the job and skip it when reopened_at is newer than the last reply.",
      "why": "The job closed tickets customers had reopened; a person added the check 2 h later.",
      "scope": ["app/Jobs/CloseExpiredTickets.php"],
      "evidence": ["a73f0d5-9c1e2b4"],
      "severity": "high",
      "category": "product",
      "added": "2026-12-03"
    }
  ],
  "noise_cases": ["..."],
  "rejected": [{"id": "small-commits", "rule": "Keep commits small.", "date": "2026-12-03"}]
}
```

`lessons.json` is the source of truth. `LESSONS.md` and the `AGENTS.md` block are generated from it.

## Performance

A scan whose cached `HEAD` matches the current one returns without reading the history. Otherwise, if the cached `HEAD` is an ancestor of the current one, only the new commits are read; if not, the scan starts over.

A scan makes one cheap pass over file names (`git log --name-status`) to pick out the commits that can touch agent lines. Only those are diffed and blamed, and that work runs on a thread pool. Bulk commits are dropped before their diff is computed.

| History | First scan |
| --- | --- |
| 800 commits | about 2 s |
| 5,400 commits | about 10 s |
| 7,900 commits | about 64 s |

Hooks read only `index.json` and `lessons.json`, about 40 ms per call. At session start, a scan of new commits runs first if HEAD moved, unless there are more than 300 of them.

## Design decisions

- **Git is the source of truth.** The scan cache is disposable, so it lives outside the repository. The lessons are reviewed knowledge, so they live inside it.
- **Standard library only in the core.** The hooks run on every session and file, and must start fast and never break because of a dependency.
- **The agent's own subscription.** Most people who use coding agents have a Claude Code or Codex plan, not an API key.
- **Advice, not enforcement.** Hooks add context and never block a tool call. The lessons can be wrong, and an agent that can't edit a file because of one would be worse off.
