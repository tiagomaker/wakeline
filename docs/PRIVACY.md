# Privacy and files

## Contents

- [In short](#in-short)
- [What wakeline reads](#what-wakeline-reads)
- [What wakeline writes](#what-wakeline-writes)
- [What wakeline sends, and when](#what-wakeline-sends-and-when)
- [Programs wakeline runs](#programs-wakeline-runs)
- [How to remove everything](#how-to-remove-everything)

## In short

- Every command except `wakeline learn` works offline. That includes the hooks and the MCP server.
- `wakeline learn` sends the selected cases to the engine you chose, and nothing else.
- wakeline has no telemetry, no analytics and no account.

## What wakeline reads

| What | When | How |
| --- | --- | --- |
| Git history: commit messages, authors, dates, diffs and blame | `scan`, and every command that needs a scan | The `git` CLI, read-only |
| `.wakeline/lessons.json` | Hooks, MCP server, `lessons`, `brief`, `learn` | File read |
| Hook input from Claude Code or Codex (session id, working directory, tool name and input) | When an agent calls a hook | Standard input |

wakeline does not read your files outside git, your environment variables or your agents' conversation logs. It reads its own settings and the agents' settings only to merge its entries during `install` and `uninstall`.

## What wakeline writes

| Where | What | When |
| --- | --- | --- |
| `~/.cache/wakeline/repos/<name>-<hash>/` | Scan cache (`scan.json`) and per-file index (`index.json`) | `scan` and the hooks |
| `~/.cache/wakeline/sessions/` | Which files were already briefed in each agent session; files older than 7 days are deleted | File hook |
| `<repo>/.wakeline/lessons.json`, `<repo>/.wakeline/LESSONS.md` | The lessons | `learn` |
| `<repo>/.claude/settings.local.json` (or `settings.json` with `--shared`) | Two hook entries | `install` with Claude Code |
| `<repo>/.mcp.json` | One MCP server entry | `install --mcp` with Claude Code |
| `<repo>/.wakeline/managed-claude-mcp` | Ownership record for the default Claude MCP entry, noting whether `install` also created `.mcp.json` | Created alongside a new entry and removed on uninstall |
| `<repo>/.codex/hooks.json` | Two hook entries | `install` with Codex |
| `<repo>/.codex/config.toml` | One `[mcp_servers.wakeline]` block between `# wakeline:begin` and `# wakeline:end` | `install --mcp` with Codex |
| `<repo>/AGENTS.md` | One block between `<!-- wakeline:begin -->` and `<!-- wakeline:end -->` | `install` with Codex, refreshed by `learn` |

Wakeline recognizes its hook commands, its Claude MCP install record and its generated Codex MCP block. Existing MCP registrations and user-edited server settings are preserved on uninstall.

The cache location follows `XDG_CACHE_HOME`. `WAKELINE_CACHE` overrides it.

## What wakeline sends, and when

Only `wakeline learn` sends data, and only to the engine you chose:

| Engine | Sent to | Sent |
| --- | --- | --- |
| `claude-code` | Anthropic, through your local Claude Code | The prompt below |
| `codex` | OpenAI (or the provider your Codex is set up for), through your local Codex | The prompt below |
| `api` | The Anthropic API | The prompt below |

The prompt contains instructions, plus up to `--max-cases` cases. Each case has the commit subjects, the file paths, and the changed lines: at most 14 lines per side of each change and 6 changes per case. If the repository already has lessons, they are included too. Run `wakeline learn --dry-run` to print the instructions and the cases that would be sent. The only other thing sent is the answer format, a fixed JSON schema with nothing from your repository.

The Claude Code and Codex engines run in an empty temporary directory, with no tools (Claude Code) or a read-only sandbox (Codex), so the model can't read or change your repository while it writes the lessons.

## Programs wakeline runs

| Program | When |
| --- | --- |
| `git` | Always, read-only |
| `claude` | `learn --engine claude-code` |
| `codex` | `learn --engine codex` |

## How to remove everything

1. In each repository, run `wakeline uninstall`. It removes the hooks, the MCP entries and the `AGENTS.md` block.
2. Delete `<repo>/.wakeline/` if you don't want to keep the lessons.
3. Delete `~/.cache/wakeline/`.
4. Uninstall the tool: `uv tool uninstall wakeline`, or `pipx uninstall wakeline`.
