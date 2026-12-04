"""Who wrote a commit, and what kind of change a commit is."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .gitio import Commit

# Trailers and markers that coding agents leave in commits.
_COAUTHOR = re.compile(r"^co-authored-by:\s*(.+?)\s*<([^>]*)>\s*$", re.I | re.M)
_AGENT_NAMES = [
    ("claude", re.compile(r"\bclaude\b|anthropic", re.I)),
    ("codex", re.compile(r"\bcodex\b|openai", re.I)),
    ("copilot", re.compile(r"copilot", re.I)),
    ("cursor", re.compile(r"\bcursor\b", re.I)),
    ("aider", re.compile(r"\baider\b", re.I)),
    ("gemini", re.compile(r"\bgemini\b|jules", re.I)),
    ("devin", re.compile(r"\bdevin\b", re.I)),
]
_GENERATED = re.compile(r"generated with \[?(claude code|codex|cursor|aider|gemini)", re.I)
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
    candidates: list[str] = []
    for name, email in _COAUTHOR.findall(c.message):
        candidates.append(f"{name} {email}")
    g = _GENERATED.search(c.message)
    if g:
        candidates.append(g.group(1))
    # Agents that commit under their own identity (aider, bots).
    if re.search(r"\(aider\)|\[bot\]|copilot|codex|claude", c.author, re.I):
        candidates.append(f"{c.author} {c.email}")
    if "noreply@anthropic.com" in c.email:
        candidates.append("claude")
    for text in candidates:
        if _AUTOMATION.search(text):
            continue
        for agent, pat in _AGENT_NAMES:
            if pat.search(text):
                model = _model(text)
                return Authorship(agent, _title(model) if model else None)
    return Authorship(None, None)


def _title(model: str) -> str:
    if model.lower().startswith("gpt-"):
        return "GPT-" + model[4:]
    return " ".join(p if any(ch.isdigit() for ch in p) else p.capitalize() for p in model.split())


# Kinds of later change, strongest signal first.
REVERT, FIX, TWEAK, CHANGE = "revert", "fix", "tweak", "change"

_REVERT = re.compile(r"^revert\b|this reverts commit|\breverte\b|\bdesfaz", re.I | re.M)
_FIX = re.compile(
    r"\b(fix(es|ed)?|hot-?fix|bug|bugfix|broken|crash|regress\w*|wrong|incorrect|typo|"
    r"oops|patch|repair|restore|missing|forgot|"
    r"corrig\w*|corre[çc][ãa]o|conserta\w*|arruma\w*|erro|falha\w*|quebra\w*|bug)\b",
    re.I,
)
_TWEAK = re.compile(r"\b(adjust\w*|tweak\w*|ajust\w*|refin\w*|polish\w*|clean ?up|cleanup|limpa\w*)\b", re.I)


def change_kind(c: Commit) -> str:
    if _REVERT.search(c.message):
        return REVERT
    subject = c.subject
    if re.match(r"^(fix|hotfix|bugfix)(\(.+?\))?!?:", subject, re.I) or _FIX.search(subject):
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
