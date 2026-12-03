# Contributing

Thanks for helping. wakeline is small on purpose, so the best contributions are focused ones.

## Contents

- [Report a problem](#report-a-problem)
- [Suggest an idea](#suggest-an-idea)
- [Send a pull request](#send-a-pull-request)
- [Project rules](#project-rules)
- [Versions](#versions)

## Report a problem

Open an issue with:

- `wakeline --version`, your OS, and your Python and git versions;
- the command you ran and its full output;
- if attribution looks wrong, the agent commit and the later commit (or a small repository that shows the problem).

Never paste private code or lessons from a private repository. A minimal reproduction is better.

## Suggest an idea

Open an issue that describes the problem first and the solution second. A new agent to recognise, a new commit-message language, or a new integration are all welcome.

## Send a pull request

```bash
git clone https://github.com/tiagomaker/wakeline
cd wakeline
uv run pytest
```

1. Branch from `main`.
2. Add or update a test in `tests/` for every behaviour change. The tests build small git repositories with a known story, so the expected events are exact.
3. Run `uv run pytest`. CI runs the suite on Python 3.10, 3.12 and 3.13.
4. Update `README.md`, `docs/` and `CHANGELOG.md` when user-visible behaviour changes.

### Commit messages

Use the imperative mood and say why, not only what: `Skip release bots when detecting agents`. If an AI agent helped, keep its `Co-Authored-By` trailer. wakeline itself depends on those trailers.

## Project rules

- **The core stays standard library only.** Hooks run on every session and file; a new dependency must be optional and imported only where it is needed.
- **Hooks never fail the session.** Any error goes to standard error and the agent carries on.
- **Hooks advise; they do not block.** No `deny` decisions.
- **Never send data outside `wakeline learn`.** Any new network use needs its own explicit command and a section in `docs/PRIVACY.md`.
- **Settings files belong to the user.** `install` and `uninstall` touch only wakeline's own entries.
- **Pictures and examples use made-up data.** Nothing from a real private repository.

## Versions

wakeline follows [Semantic Versioning](https://semver.org/). Changes are recorded in [CHANGELOG.md](CHANGELOG.md) under `Unreleased` and moved to a version heading at release time. A release is a tag `vX.Y.Z` on `main`, with the version bumped in `pyproject.toml` and `src/wakeline/__init__.py`.
