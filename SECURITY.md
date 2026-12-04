# Security policy

## Supported versions

Only the latest release receives fixes.

## How to report a vulnerability

Please do not open a public issue. Use GitHub's private reporting instead: **Security → Report a vulnerability** on [the repository](https://github.com/tiagomaker/wakeline/security/advisories/new).

Include what an attacker could do, the steps to reproduce it, and the version you tested.

## What to expect

You'll get an acknowledgement within a few days. Once the issue is confirmed, a fix is released and the advisory is published with credit to you, unless you prefer otherwise.

## Scope

In scope:

- A hook or the MCP server running commands, writing files or sending data it shouldn't.
- `install` or `uninstall` damaging settings that aren't wakeline's.
- Content from a repository (commit messages, file names, diffs) that makes wakeline do something beyond producing text for the agent.

Out of scope: what a model writes in a lesson. Lessons are advice; review them before you commit them.

## Prompt injection through the history

Anyone who can commit can put text in a commit message or in code, and `wakeline learn` shows that text to a model. A crafted message could try to steer the lessons, and through them the next agent. wakeline limits this, but cannot rule it out:

- The prompt marks the cases as data written by other people and tells the model never to follow instructions inside them.
- A lesson must cite cases that exist, or it is dropped. Its text is cut to a fixed length.
- Lessons reach agents only after `learn` writes them to `.wakeline/`, where they show up in `git diff` for review. Hooks deliver them as context; they never approve or block a tool call.
- `wakeline forget <id>` removes a lesson for good.

Review lessons before you commit them, above all in repositories that accept outside contributions.

## How wakeline reduces risk

- The core uses only the Python standard library.
- Git is called with argument lists, never through a shell.
- Hooks only add context. They never approve, deny or rewrite a tool call.
- `AGENTS.md` is changed only between a well-formed pair of wakeline markers; anything else leaves the file untouched.
- The `learn` engines run in an empty temporary directory, with no tools (Claude Code) or in a read-only sandbox (Codex).
- Network access happens only in `wakeline learn`. See [docs/PRIVACY.md](docs/PRIVACY.md).
