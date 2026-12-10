"""Validation de toutes les valeurs fournies par Claude.

Principe : Claude ne fournit que des VALEURS (chemins, message, nom de branche,
référence). Les options git sont construites exclusivement par le serveur.
"""

from __future__ import annotations

import fnmatch
import os
import posixpath
import re
from urllib.parse import urlsplit

from .errors import GitSafeError, SecurityRefusal

MAX_PATHS = 500
MAX_MESSAGE_CHARS = 20_000

# Nom de branche : strict, puis confirmé par `git check-ref-format --branch`.
_BRANCH_RE = re.compile(
    r"^(?!.*\.\.)(?!.*//)(?!.*@\{)(?!.*\.lock(?:/|$))(?!.*/\.)"
    r"[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}(?<![./])$"
)
# Référence simple : nom de branche/tag, HEAD, hash, avec suffixe ~N ou ^N facultatif.
_REF_RE = re.compile(
    r"^(?!.*\.\.)(?!.*//)(?!.*@\{)[A-Za-z0-9_][A-Za-z0-9._/-]{0,199}(?:~\d{1,4}|\^\d?)*$"
)
_REMOTE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")
HEX_RE = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")

SENSITIVE_PATTERNS = (
    ".env*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    "*.p12",
    "*.pfx",
    "credentials*.json",
)

_TOKEN_RE = re.compile(r"(ghp_|gho_|ghu_|ghs_|ghr_|github_pat_|glpat-|glptt-|xox[abp]-)[A-Za-z0-9_\-]{6,}")
_URL_USERINFO_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*://)([^/@\s:]*):([^/@\s]+)@")


def _reject_controls(value: str, label: str) -> None:
    if "\x00" in value or "\n" in value or "\r" in value:
        raise SecurityRefusal(f"{label} : caractères de contrôle interdits.")


def reject_option(value: str, label: str) -> None:
    if value.startswith("-"):
        raise SecurityRefusal(
            f"{label} refusé : une valeur ne peut pas commencer par « - » "
            "(les options git sont réservées au serveur)."
        )


def _require_str(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GitSafeError(f"{label} : une chaîne non vide est attendue.")
    return value


# --------------------------------------------------------------------- chemins
def _is_within(child: str, root: str) -> bool:
    c = os.path.normcase(child)
    r = os.path.normcase(root)
    return c == r or c.startswith(r.rstrip("\\/") + os.sep)


def resolve_repo_path(value: object, root: str) -> str:
    """Retourne un chemin relatif (séparateur « / ») garanti à l'intérieur du dépôt.

    `root` doit déjà être un realpath. Refuse ../, chemins absolus externes,
    liens symboliques qui sortent du dépôt, le dossier .git et les flux NTFS.
    """
    value = _require_str(value, "Chemin")
    _reject_controls(value, "Chemin")
    reject_option(value, "Chemin")

    candidate = value if os.path.isabs(value) else os.path.join(root, value)
    real = os.path.realpath(candidate)
    if not _is_within(real, root):
        raise SecurityRefusal(f"Chemin refusé : « {value} » sort du dépôt autorisé.")

    # Chemin « logique » (sans résoudre les liens) pour garder la sémantique git,
    # à condition qu'il soit lui aussi dans le dépôt ; sinon on prend le chemin réel.
    logical = os.path.normpath(candidate)
    target = logical if _is_within(logical, root) else real
    rel = os.path.relpath(target, root)
    if rel == "." or rel == "":
        rel = "."
    parts = rel.replace("\\", "/").split("/")
    if parts[0] == ".." or os.path.isabs(rel):
        raise SecurityRefusal(f"Chemin refusé : « {value} » sort du dépôt autorisé.")
    if any(p.lower() == ".git" for p in parts):
        raise SecurityRefusal("Chemin refusé : le dossier .git n'est pas manipulable.")
    if os.name == "nt" and ":" in rel:
        raise SecurityRefusal("Chemin refusé : « : » interdit (flux NTFS).")
    return posixpath.normpath(rel.replace("\\", "/"))


def resolve_path_list(values: object, root: str) -> list[str]:
    if not isinstance(values, list) or not values:
        raise GitSafeError("« paths » doit être une liste non vide de chemins.")
    if len(values) > MAX_PATHS:
        raise GitSafeError(f"Trop de chemins (maximum {MAX_PATHS}).")
    return list(dict.fromkeys(resolve_repo_path(v, root) for v in values))


# ---------------------------------------------------------- refs et branches
def validate_branch_name(value: object) -> str:
    value = _require_str(value, "Nom de branche")
    _reject_controls(value, "Nom de branche")
    reject_option(value, "Nom de branche")
    if value == "HEAD" or not _BRANCH_RE.match(value):
        raise SecurityRefusal(
            f"Nom de branche refusé : « {value} » (autorisé : lettres, chiffres, . _ - /)."
        )
    return value


def validate_ref(value: object, label: str = "Référence") -> str:
    value = _require_str(value, label)
    _reject_controls(value, label)
    reject_option(value, label)
    if not _REF_RE.match(value):
        raise SecurityRefusal(
            f"{label} refusée : « {value} » (attendu : hash, HEAD, nom de branche ou de tag, "
            "avec éventuellement ~N ou ^N)."
        )
    return value


def validate_remote_name(value: object) -> str:
    value = _require_str(value, "Remote")
    if not _REMOTE_RE.match(value):
        raise SecurityRefusal(f"Nom de remote invalide : « {value} ».")
    return value


def validate_message(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise GitSafeError("Le message de commit est obligatoire et ne peut pas être vide.")
    if "\x00" in value:
        raise SecurityRefusal("Message de commit : caractère NUL interdit.")
    if len(value) > MAX_MESSAGE_CHARS:
        raise GitSafeError(f"Message de commit trop long (maximum {MAX_MESSAGE_CHARS} caractères).")
    return value


# --------------------------------------------------------- fichiers sensibles
def is_sensitive(path: str) -> bool:
    name = path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatchcase(name, pat) for pat in SENSITIVE_PATTERNS)


def sensitive_in(paths: list[str]) -> list[str]:
    return sorted({p for p in paths if p and is_sensitive(p)})


# ------------------------------------------------------- URLs et secrets
def url_has_credentials(url: str) -> bool:
    """Vrai si l'URL embarque un mot de passe ou un jeton (user:token@ ou ghp_…@)."""
    if _TOKEN_RE.search(url) or _URL_USERINFO_RE.search(url):
        return True
    try:
        return bool(urlsplit(url).password)
    except ValueError:
        return False


_SECRETS: set[str] = set()


def register_secret(secret: str | None) -> None:
    """Mémorise un secret de la configuration (jeton) : il sera masqué dans toutes les sorties."""
    if secret and len(secret) >= 6:
        _SECRETS.add(secret)


def redact(text: str) -> str:
    """Masque les secrets visibles dans un texte (URL avec mot de passe, jetons connus)."""
    for secret in sorted(_SECRETS, key=len, reverse=True):
        if secret in text:
            text = text.replace(secret, "***")
    text = _URL_USERINFO_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}:***@", text)
    return _TOKEN_RE.sub("***", text)


# ------------------------------------------------------------ dépôts (espace)
MAX_REPO_DEPTH = 20


def validate_repo_id(value: object) -> list[str]:
    """Identifiant de dépôt = chemin relatif à l'espace de travail (« hôte/propriétaire/nom »).

    Retourne la liste des segments ; refuse « .. », chemins absolus, options, « .git »,
    lecteurs et flux NTFS, caractères de contrôle.
    """
    value = _require_str(value, "Dépôt")
    _reject_controls(value, "Dépôt")
    reject_option(value, "Dépôt")
    norm = value.strip().replace("\\", "/").strip("/")
    segments = [s for s in norm.split("/") if s]
    if not segments or len(segments) > MAX_REPO_DEPTH:
        raise SecurityRefusal(f"Dépôt refusé : « {value} ».")
    for seg in segments:
        if (seg in (".", "..") or seg.lower() == ".git" or seg.startswith("-")
                or ":" in seg or not _REPO_SEGMENT_RE.match(seg)):
            raise SecurityRefusal(
                f"Dépôt refusé : « {value} » (attendu : chemin relatif à l'espace de travail, "
                "ex. github.com/compte/projet)."
            )
    return segments


_REPO_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_. -]{0,199}$")
