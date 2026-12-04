"""Who wrote a commit, and what kind of change a commit is."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .gitio import Commit

# Trailers and markers that coding agents leave in commits.
_COAUTHOR = re.compile(r"^co-authored-by:\s*(.+?)\s*<([^>]*)>\s*$", re.I | re.M)
_GENERATED = re.compile(r"^[ \t]*(?:🤖[ \t]*)?generated with \[?(claude code|codex|cursor|aider|gemini)\b", re.I | re.M)
_CLAUDE_NAME = re.compile(r"^claude(\s+code)?(\s*\[bot\])?$|^claude[\s-]+(opus|sonnet|haiku|fable|mythos|\d)", re.I)


def _agent_of(name: str, email: str) -> str | None:
    """The agent an identity belongs to. Claude, Devin and Jules are also people's names, and an
    address can contain any word, so a name alone is not enough: the identity must look like the
    one the agent signs with, such as its service mailbox, bot account or model name."""
    n, e = name.strip().lower(), email.strip().lower()
    local, _, domain = e.rpartition("@")
    account = re.sub(r"^\d+\+", "", local) if domain == "users.noreply.github.com" else ""
    if (e in {"noreply@anthropic.com", "claude@anthropic.com"} or account == "claude[bot]"
            or (_CLAUDE_NAME.search(n) and n != "claude")):
        return "claude"
    if (e == "codex@openai.com" or account == "chatgpt-codex-connector[bot]" or
            re.fullmatch(r"(?:openai )?codex(?:[ -]cli|\[bot\]| gpt-[\w.-]+)?|gpt-[\w.-]+|chatgpt", n)):
        return "codex"
    if n in {"copilot", "github copilot", "copilot[bot]"} or account in {"copilot", "copilot[bot]", "copilot-swe-agent[bot]"}:
        return "copilot"
    if e == "cursoragent@cursor.com" or n in ("cursor", "cursor agent", "cursoragent"):
        return "cursor"
    if n == "aider" or n.endswith("(aider)") or e == "aider@aider.chat":
        return "aider"
    if (re.fullmatch(r"gemini(?:[ -]cli|[ -]\d[\w. -]*)?", n) or
            {n, account}.intersection({"gemini-code-assist[bot]", "google-labs-jules[bot]"})):
        return "gemini"
    if {n, account}.intersection({"devin ai", "devin-ai[bot]", "devin-ai-integration[bot]"}):
        return "devin"
    return None


# Most specific first: "Codex GPT-6" names the model GPT-6, not "Codex".
_MODELS = [
    re.compile(r"claude\s+(?:opus|sonnet|haiku|fable|mythos)\s*[\d.]+", re.I),
    re.compile(r"gpt-\d[\w.\-]*", re.I),
    re.compile(r"gemini[ -]\d[\d.]*(?:[ -](?:pro|flash|ultra))?", re.I),
    re.compile(r"codex[\w.\-]*(?=\s|$)", re.I),
]


def _model(text: str) -> str | None:
    for pat in _MODELS:
        m = pat.search(text)
        if m:
            return m.group(0).strip()
    return None


# Release and dependency automation: bots, but not coding agents.
_AUTOMATION = re.compile(r"robot|dependabot|renovate|github-actions|release|mergify|changeset|semantic|snyk", re.I)


@dataclass(frozen=True)
class Authorship:
    agent: str | None  # claude, codex, ... or None when no agent marker is found
    model: str | None  # "Claude Opus 5.5" when the trailer names it


def authorship(c: Commit) -> Authorship:
    identities = [(name, email) for name, email in _COAUTHOR.findall(c.message)]
    g = _GENERATED.search(c.message)
    if g:
        identities.append((g.group(1), ""))
    identities.append((c.author, c.email))  # agents that commit under their own identity
    for name, email in identities:
        text = f"{name} {email}"
        if _AUTOMATION.search(text):
            continue
        agent = _agent_of(name, email)
        if agent:
            model = _model(text)
            return Authorship(agent, _title(model) if model else None)
    return Authorship(None, None)


def _title(model: str) -> str:
    if model.lower().startswith("gpt-"):
        return "GPT-" + model[4:]
    return " ".join(p if any(ch.isdigit() for ch in p) else p.capitalize() for p in model.split())


# Kinds of later change, strongest signal first.
REVERT, FIX, TWEAK, CHANGE = "revert", "fix", "tweak", "change"

# Only the subject says what a commit is. A squashed pull request lists the commits it merged
# in its body, reverts of its own drafts included, and that does not make it a revert.
_REVERT = re.compile(r"^\W*(revert\w*|desfaz\w*)\b", re.I)
# Words that say a defect was corrected. Words that are just as often plain nouns in a feature's
# name ("patch method", "missing translations", "regression tests", "Fixed Ratio", "restore screen")
# were tried and labelled too many ordinary commits as fixes.
_FIX_START = re.compile(r"^\W*(fix(es|ed)?|hot-?fix(es)?|bug-?fix(es)?)\b", re.I)
_FIX = re.compile(
    r"\b(fix(es)?|hot-?fix|bug-?fix|bug(?!-\d)|broken|crash\w*|incorrect|typo|oops|repair\w*|forgot\w*|"
    r"corrig\w*|corre[çc][ãa]o|conserta\w*|arruma\w*|erro|falha\w*|quebrad\w*)\b",
    re.I,
)
_TWEAK = re.compile(r"\b(adjust\w*|tweak\w*|ajust\w*|refin\w*|polish\w*|clean ?up|cleanup|limpa\w*)\b", re.I)


def change_kind(c: Commit) -> str:
    subject = c.subject
    if _REVERT.search(subject):
        return REVERT
    if _FIX_START.search(subject) or _FIX.search(subject):
        return FIX
    if _TWEAK.search(subject):
        return TWEAK
    return CHANGE


# Files whose churn says nothing about the quality of the code.
_NOISE = re.compile(
    r"(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|Cargo\.lock|poetry\.lock|uv\.lock|"
    r"composer\.lock|Gemfile\.lock|go\.sum|bun\.lockb)$"
    r"|(^|/)(dist|build|out|vendor|node_modules|target|\.next|coverage|third[_-]?party|bower_components)/"
    r"|(^|/)storage/framework/|(^|/)phpmailer/|\.generated\.\w+$|_pb2\.py$"
    r"|\.(min\.js|min\.css|map|svg|png|jpe?g|gif|ico|webp|pdf|zip|woff2?|ttf|lock)$"
    r"|(^|/)(CHANGELOG|changelog)(\.md)?$",
    re.I,
)


def is_noise(path: str | None) -> bool:
    return path is None or bool(_NOISE.search(path))
