"""Lecture de la configuration (variables d'environnement remplies par le manifest MCPB)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

ENV_REPO_PATH = "GIT_SAFE_REPO_PATH"
ENV_REMOTE = "GIT_SAFE_REMOTE"
ENV_PROTECTED = "GIT_SAFE_PROTECTED_BRANCHES"
ENV_ALLOW_PROTECTED = "GIT_SAFE_ALLOW_PUSH_PROTECTED"
ENV_GIT_EXECUTABLE = "GIT_SAFE_GIT_EXECUTABLE"

DEFAULT_PROTECTED = ("main", "master")


@dataclass(frozen=True)
class Config:
    repo_path: str
    remote: str = "origin"
    protected_branches: tuple[str, ...] = field(default=DEFAULT_PROTECTED)
    allow_push_protected: bool = False
    git_executable: str | None = None


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "" or value.strip().startswith("${"):
        return default
    return value.strip().lower() in {"1", "true", "yes", "on", "oui", "vrai"}


def parse_branch_list(value: str | None) -> tuple[str, ...]:
    """Accepte "main,master", "main master" ou '["main", "master"]'."""
    if value is None or value.strip() == "" or value.strip().startswith("${"):
        return DEFAULT_PROTECTED
    items = [x for x in re.split(r"[\s,;\[\]\"']+", value) if x]
    return tuple(dict.fromkeys(items)) or DEFAULT_PROTECTED


def _clean(value: str | None) -> str | None:
    # Une substitution ${user_config.x} non remplie arrive telle quelle : on l'ignore.
    if value is None:
        return None
    value = value.strip()
    if not value or value.startswith("${"):
        return None
    return value


def load_from_env(environ: dict[str, str] | None = None) -> Config:
    env = os.environ if environ is None else environ
    return Config(
        repo_path=_clean(env.get(ENV_REPO_PATH)) or "",
        remote=_clean(env.get(ENV_REMOTE)) or "origin",
        protected_branches=parse_branch_list(env.get(ENV_PROTECTED)),
        allow_push_protected=_parse_bool(env.get(ENV_ALLOW_PROTECTED)),
        git_executable=_clean(env.get(ENV_GIT_EXECUTABLE)),
    )
