# wakeline

**Your coding agent never finds out what happened to its code. wakeline tells it.**

An agent writes a feature, the session ends, and two hours later someone commits
`fix: do not close reopened chats`. The agent never sees that fix. Next week it makes the
same mistake, just as confident. Human engineers learn from consequences. Agents don't,
because the consequences happen after the session is over.

The consequences are already recorded in git. Agent commits carry `Co-Authored-By` trailers,
and git history shows which of those lines were later fixed, reverted or rewritten, by whom,
and how soon. wakeline reads that history and works out what went wrong. It hands the result
back to Claude Code at the moments it matters: when a session starts, and when the agent
opens a file whose agent-written code was corrected before.

```
git history ─► trace ─────────────────► cases ─────────────────► lessons ────────────► Claude Code
               every line an agent       "agent wrote X; 2 h       "Check chat.reopened   session start +
               committed: was it later   later a human replaced    before closing a       before touching a
               fixed, reverted, redone?  it with Y: 'fix: ...'"    chat (CloseChats job)" file with a history
```

## What it measures

```
$ wakeline report
wakeline · my-app
799 commits, 67 by AI agents (8849 lines they added).

Survival of agent-written lines
                                 commits    lines     fixed fixed<14d rework<14d  median
  all agents                        67     8849      3.7%      2.4%       7.7%    0.8d

By model
  Claude Fable 5.1                  15     3222      1.7%      1.7%      13.5%    0.8d
  Claude Fable 5                    28     2854      6.7%      4.1%       6.9%    0.3d
  Claude Opus 4.8                   20     2213      2.0%      0.3%       0.4%   66.0d

Files where agent code was corrected most
    6x     26 lines  app/Services/Messaging.php
    5x     61 lines  app/Models/Contact.php
```

- **fixed**: the share of agent-written lines that a later commit removed or rewrote while fixing or reverting something.
- **rework**: the share removed for any reason within two weeks.
- **median**: the median time from an agent's commit to the fix of its lines.

## What it learns

`wakeline learn` sends the strongest cases to Claude, each with the exact lines the agent
wrote and what replaced them. Claude writes lessons that are specific to the repository. It
also discards cases that were just ordinary evolution of the code: a new requirement, a
rename, a feature that grew.

```markdown
## Campaign report metrics must come from messages actually sent in the period
**high** · data · `app/Http/Controllers/ReportsController.php`

Filter and count from `messages` joined to `campaigns`, using `m.sent_at` inside the period
and `m.status IN (2,3,4)`. Do not use the campaign's `created_at` or its denormalized counters.

_Why:_ The agent filtered by created_at and then summed the campaign counters. A human
rewrote both versions to count per message, because campaigns that were only created or
scheduled were showing up in the report.

_Evidence:_ `106f937-e387e97`, `4d4854b-e387e97`
```

The lessons are saved to `.wakeline/lessons.json` and `.wakeline/LESSONS.md` inside the
repository. Review them and commit them, so the whole team and every agent shares them.
You can edit them freely: the next `learn` keeps the ids of lessons you keep.

## What the agent sees

With the hooks installed, Claude Code gets:

- **at session start**: the survival numbers, the top lessons, and the files where agent code was corrected most;
- **the first time it reads or edits one of those files**: the lessons scoped to that file and its correction history, once per file per session.

```
wakeline: app/Services/Messaging.php has a history. Before you change it, see what
happened to earlier agent changes to it:
- lesson (high): Take the window length from App\Support\MessagingWindow. Never hardcode 72h ...
- agent code in this file was corrected 8 times (61 lines). Recent:
  - "feat: track ad referrals and the free window" was fixed 19 h later by a human:
    "fix: extend the free messaging window to seven days"
```

The hook also fires on `Read`, and that is deliberate. Context from a `PreToolUse` hook
reaches Claude together with the tool's result, so a warning attached to an `Edit` arrives
after the edit is done. Claude Code requires reading a file before editing it, so hooking
`Read` puts the history in front of the agent before it writes anything.

There is also an MCP server for agents that want to ask on their own. Its tools are
`wakeline_lessons`, `wakeline_cases` and `wakeline_stats`.

## Install

```bash
uv tool install git+https://github.com/tiagomaker/wakeline   # or: pipx install ...

cd your-repo
wakeline install          # hooks in .claude/settings.local.json (add --shared for settings.json, --mcp for .mcp.json)
wakeline learn            # writes .wakeline/LESSONS.md
```

`wakeline learn` reaches Claude in one of two ways:

- `--engine api` uses the Anthropic SDK. Sign in with `ant auth login`, or set `ANTHROPIC_API_KEY`.
- `--engine claude-code` runs your local `claude -p` in print mode, with no tools, so it uses your Claude Code sign-in.

`auto`, the default, uses the API when credentials are configured and falls back to Claude
Code otherwise. One run sends up to 150 cases. `--dry-run` prints the exact prompt instead
of sending it.

## Commands

| command | does |
|---|---|
| `wakeline scan` | trace every agent-written line through later history (incremental, cached in `~/.cache/wakeline`) |
| `wakeline report` | survival by agent and model, fragile files, the commits corrected the most |
| `wakeline cases [--fixes] [--path p]` | the evidence: agent lines and what replaced them |
| `wakeline learn [--dry-run] [--engine ...]` | turn cases into lessons |
| `wakeline lessons [path]` | all lessons, or what applies to one file |
| `wakeline brief` | exactly what Claude Code sees at session start |
| `wakeline survey ~/code/*` | survival numbers across many repositories |
| `wakeline install / uninstall` | wire the hooks (and optionally the MCP server) into Claude Code |

## How it works

1. **Find agent commits.** wakeline looks for `Co-Authored-By` trailers and "Generated with"
   lines from Claude, Codex, Copilot, Cursor, Aider, Gemini and Devin. It also reads the model
   name when the trailer has one (`Claude Opus 5.5`). It skips bulk commits, such as mirrors,
   scaffolds and initial dumps, and it skips vendored or generated files, because nobody
   authored those.
2. **Trace lines forward.** For every later commit, it blames the lines that commit removed
   or rewrote, in the commit's parent. This is the SZZ algorithm from software-defect
   research. When the owner of such a line is an agent commit, that pair of commits is an
   event. `git revert` messages count as explicit reverts of the whole commit.
3. **Classify.** Each later commit is labelled revert, fix, tweak or change from its message,
   in English or Portuguese. Corrections by a human, and corrections that come quickly,
   weigh more.
4. **Learn.** The strongest cases go to Claude with a structured-output schema. The prompt
   asks for lessons that name files, functions and rules, scoped by path glob and citing
   their evidence.
5. **Deliver.** Claude Code hooks and the MCP server serve the lessons from a small
   per-file index, so they add almost no latency.

Everything except `learn` runs offline and uses only the Python standard library.

## Limits

- The signal is only as good as the commit messages. A fix committed as `update` counts as a
  change, not a correction.
- In a repository where every commit is made by an agent, "fixed by a human" never happens.
  The fixes are still there; they are self-corrections.
- Blame follows renames (`-M`) but not code moved between files.

## Roadmap

- Lessons across repositories: the habits of one agent or model, wherever it works.
- Assumption tracking: record what an agent assumed during a session and check it against what happened.
- A live view inside [Pulso](https://github.com/tiagomaker/pulso-desktop): each agent's survival rate next to its usage.

## License

MIT
