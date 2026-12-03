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

## How wakeline reduces risk

- The core uses only the Python standard library.
- Git is called with argument lists, never through a shell.
- Hooks only add context. They never approve, deny or rewrite a tool call.
- The `learn` engines run in an empty temporary directory, with no tools (Claude Code) or in a read-only sandbox (Codex).
- Network access happens only in `wakeline learn`. See [docs/PRIVACY.md](docs/PRIVACY.md).
