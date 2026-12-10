"""Lecture de la configuration (variables d'environnement remplies par le manifest MCPB)."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

from .errors import GitSafeError
from .forges import Forge, parse_forges

ENV_WORKSPACE = "GIT_SAFE_WORKSPACE"
ENV_FORGES = "GIT_SAFE_FORGES"
ENV_GITHUB_TOKEN = "GIT_SAFE_GITHUB_TOKEN"
ENV_GITLAB_TOKEN = "GIT_SAFE_GITLAB_TOKEN"
ENV_GITEA_TOKEN = "GIT_SAFE_GITEA_TOKEN"
ENV_CLONE_PROTOCOL = "GIT_SAFE_CLONE_PROTOCOL"
ENV_REMOTE = "GIT_SAFE_REMOTE"
ENV_PROTECTED = "GIT_SAFE_PROTECTED_BRANCHES"
ENV_ALLOW_PROTECTED = "GIT_SAFE_ALLOW_PUSH_PROTECTED"
ENV_ALLOW_LOCAL_REMOTES = "GIT_SAFE_ALLOW_LOCAL_REMOTES"
ENV_GIT_EXECUTABLE = "GIT_SAFE_GIT_EXECUTABLE"

DEFAULT_PROTECTED = ("main", "master")


@dataclass(frozen=True)
class Config:
    workspace: str
    forges: tuple[Forge, ...] = ()
    tokens: dict[str, str] = field(default_factory=dict)   # type de forge → jeton
    clone_protocol: str = "https"
    remote: str = "origin"
    protected_branches: tuple[str, ...] = field(default=DEFAULT_PROTECTED)
    allow_push_protected: bool = False
    # Remotes locaux (chemins, file://) : réservé aux tests et au développement.
    allow_local_remotes: bool = False
    git_executable: str | None = None
    # Erreur de configuration détectée au chargement (renvoyée à Claude à l'usage).
    config_error: str | None = None

    def token_for(self, forge: Forge | None) -> str | None:
        return self.tokens.get(forge.kind) if forge else None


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
    tokens = {
        kind: tok
        for kind, var in (("github", ENV_GITHUB_TOKEN), ("gitlab", ENV_GITLAB_TOKEN), ("gitea", ENV_GITEA_TOKEN))
        if (tok := _clean(env.get(var)))
    }
    forges: tuple[Forge, ...] = ()
    error = None
    try:
        forges = parse_forges(_clean(env.get(ENV_FORGES)))
    except GitSafeError as exc:
        error = f"Configuration « forges » invalide : {exc}"
    protocol = (_clean(env.get(ENV_CLONE_PROTOCOL)) or "https").lower()
    return Config(
        workspace=_clean(env.get(ENV_WORKSPACE)) or "",
        forges=forges,
        tokens=tokens,
        clone_protocol=protocol if protocol in ("https", "ssh") else "https",
        remote=_clean(env.get(ENV_REMOTE)) or "origin",
        protected_branches=parse_branch_list(env.get(ENV_PROTECTED)),
        allow_push_protected=_parse_bool(env.get(ENV_ALLOW_PROTECTED)),
        allow_local_remotes=_parse_bool(env.get(ENV_ALLOW_LOCAL_REMOTES)),
        git_executable=_clean(env.get(ENV_GIT_EXECUTABLE)),
        config_error=error,
    )
