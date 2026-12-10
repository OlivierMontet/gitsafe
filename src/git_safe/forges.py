"""Forges autorisées (GitHub, GitLab, Gitea) : configuration, URLs et API de listage.

Une forge autorisée s'écrit « type:hôte[/propriétaire] », par exemple :
    github:github.com/OlivierMontet   (raccourci : github:OlivierMontet)
    gitlab:gitlab.com/mon-groupe
    gitea:git.example.fr               (tous les dépôts visibles sur cette instance)

Seules ces forges peuvent être listées, clonées, récupérées (pull/fetch) et poussées.
L'API est appelée uniquement en HTTPS, sans suivre de redirection (le jeton ne
part jamais vers un autre hôte).
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from urllib.parse import quote, urlencode, urlsplit

from .errors import GitSafeError

KINDS = ("github", "gitlab", "gitea")
API_TIMEOUT = 30
MAX_REPOS_PER_FORGE = 500
USER_AGENT = "git-safe/2.0"

_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*(?::\d{1,5})?$")
SEGMENT_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")
_LINK_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')

# Utilisateur HTTP associé au jeton pour git en HTTPS (le jeton sert de mot de passe).
_GIT_HTTP_USER = {"github": "x-access-token", "gitlab": "oauth2", "gitea": "oauth2"}


def valid_segment(seg: str) -> bool:
    return bool(SEGMENT_RE.match(seg)) and seg not in (".", "..") and not seg.lower().endswith(".lock")


@dataclass(frozen=True)
class Forge:
    kind: str
    host: str              # en minuscules, port éventuel compris (HTTPS)
    owner: str | None = None   # préfixe de chemin : « org » ou « groupe/sous-groupe »

    @property
    def label(self) -> str:
        return f"{self.kind}:{self.host}" + (f"/{self.owner}" if self.owner else "")

    @property
    def hostname(self) -> str:
        return self.host.split(":", 1)[0]

    def covers(self, host: str, path: str, *, ssh: bool = False) -> bool:
        """Vrai si le dépôt hôte/chemin appartient à cette forge autorisée."""
        mine = self.hostname if ssh else self.host
        theirs = host.lower().split(":", 1)[0] if ssh else host.lower()
        if mine != theirs:
            return False
        if not self.owner:
            return True
        return path.lower().startswith(self.owner.lower() + "/")

    def api_base(self) -> str:
        if self.kind == "github":
            return "https://api.github.com" if self.host == "github.com" else f"https://{self.host}/api/v3"
        if self.kind == "gitlab":
            return f"https://{self.host}/api/v4"
        return f"https://{self.host}/api/v1"

    def clone_url(self, path: str, protocol: str = "https") -> str:
        if protocol == "ssh":
            return f"git@{self.hostname}:{path}.git"
        return f"https://{self.host}/{path}.git"

    def git_auth_header(self, token: str) -> str:
        raw = f"{_GIT_HTTP_USER[self.kind]}:{token}".encode("utf-8")
        return "Authorization: Basic " + base64.b64encode(raw).decode("ascii")

    def api_headers(self, token: str | None) -> dict[str, str]:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if self.kind == "github":
            headers["Accept"] = "application/vnd.github+json"
        if token:
            if self.kind == "github":
                headers["Authorization"] = f"Bearer {token}"
            elif self.kind == "gitlab":
                headers["PRIVATE-TOKEN"] = token
            else:
                headers["Authorization"] = f"token {token}"
        return headers


# ------------------------------------------------------------- configuration
def parse_forge(entry: str) -> Forge:
    entry = entry.strip()
    if ":" not in entry:
        raise GitSafeError(
            f"Forge « {entry} » invalide : format attendu type:hôte[/propriétaire] "
            "(ex. github:github.com/MonCompte, gitea:git.example.fr)."
        )
    kind, rest = entry.split(":", 1)
    kind = kind.strip().lower()
    if kind not in KINDS:
        raise GitSafeError(f"Forge « {entry} » : type inconnu « {kind} » (github, gitlab ou gitea).")
    rest = rest.strip()
    if "://" in rest:
        rest = rest.split("://", 1)[1]
    parts = [p for p in rest.strip("/").split("/") if p]
    if not parts:
        raise GitSafeError(f"Forge « {entry} » : hôte manquant.")
    # Raccourci « github:Proprietaire » (pas de point dans le premier segment).
    if kind == "github" and "." not in parts[0] and ":" not in parts[0]:
        parts = ["github.com"] + parts
    host = parts[0].lower()
    if not _HOST_RE.match(host):
        raise GitSafeError(f"Forge « {entry} » : hôte invalide « {parts[0]} ».")
    owner_parts = parts[1:]
    if any(not valid_segment(p) for p in owner_parts):
        raise GitSafeError(f"Forge « {entry} » : propriétaire invalide.")
    return Forge(kind, host, "/".join(owner_parts) or None)


def parse_forges(value: str | None) -> tuple[Forge, ...]:
    if not value:
        return ()
    entries = [e for e in re.split(r"[\s,;]+", value) if e]
    return tuple(dict.fromkeys(parse_forge(e) for e in entries))


# ------------------------------------------------------------- URLs de remote
@dataclass(frozen=True)
class RemoteUrl:
    scheme: str   # https, http, ssh, git, file, local
    host: str
    path: str     # sans « / » initial ni « .git » final


_SCP_RE = re.compile(r"^(?:[^@/\s]+@)?([^:/\s]+):(?!//)(.+)$")


def parse_remote_url(url: str) -> RemoteUrl:
    url = url.strip()
    if "://" in url:
        try:
            parts = urlsplit(url)
            host = (parts.hostname or "").lower()
            port = parts.port
        except ValueError:
            return RemoteUrl("invalid", "", "")
        scheme = parts.scheme.lower()
        if scheme in ("https", "http") and port:
            host = f"{host}:{port}"
        path = parts.path
    else:
        m = _SCP_RE.match(url)
        # « C:\… » ou « C:/… » : chemin Windows, pas une URL scp.
        if not m or len(m.group(1)) == 1:
            return RemoteUrl("local", "", url)
        scheme, host, path = "ssh", m.group(1).lower(), m.group(2)
    path = path.strip("/")
    if path.lower().endswith(".git"):
        path = path[:-4]
    return RemoteUrl(scheme, host, path)


def forge_for_url(forges: tuple[Forge, ...], url: str) -> Forge | None:
    """Forge autorisée qui couvre cette URL (HTTPS ou SSH uniquement), sinon None."""
    r = parse_remote_url(url)
    if r.scheme not in ("https", "ssh") or not r.host or not r.path:
        return None
    matches = [f for f in forges if f.covers(r.host, r.path, ssh=r.scheme == "ssh")]
    # La plus spécifique d'abord (propriétaire le plus long).
    matches.sort(key=lambda f: len(f.owner or ""), reverse=True)
    return matches[0] if matches else None


# --------------------------------------------------------------------- API
@dataclass(frozen=True)
class RepoInfo:
    path: str
    description: str
    private: bool
    updated: str
    default_branch: str
    archived: bool


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise GitSafeError(f"L'API de la forge a demandé une redirection ({code}) : refusée par sécurité.")


_OPENER = urllib.request.build_opener(_NoRedirect)


def http_get_json(url: str, headers: dict[str, str]) -> tuple[object, str | None]:
    """GET HTTPS → (JSON, URL de la page suivante ou None)."""
    if not url.startswith("https://"):
        raise GitSafeError("Seules les API en HTTPS sont autorisées.")
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _OPENER.open(req, timeout=API_TIMEOUT) as resp:
            body = resp.read(20_000_000)
            link = resp.headers.get("Link") or ""
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise GitSafeError(
                f"Accès refusé par l'API ({exc.code}) : jeton absent, expiré ou sans les droits de lecture."
            ) from None
        if exc.code == 404:
            raise _NotFound() from None
        raise GitSafeError(f"L'API de la forge a répondu {exc.code}.") from None
    except urllib.error.URLError as exc:
        raise GitSafeError(f"Forge injoignable : {exc.reason}") from None
    except TimeoutError:
        raise GitSafeError("La forge n'a pas répondu à temps.") from None
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        raise GitSafeError("Réponse illisible de l'API de la forge.") from None
    m = _LINK_NEXT_RE.search(link)
    nxt = m.group(1) if m else None
    # La page suivante doit rester sur le même hôte (le jeton y serait renvoyé).
    if nxt and urlsplit(nxt).netloc.lower() != urlsplit(url).netloc.lower():
        nxt = None
    return data, nxt


class _NotFound(GitSafeError):
    pass


def _paged(url: str, headers: dict[str, str], *, items_key: str | None = None,
           page_param: bool = False, limit: int = MAX_REPOS_PER_FORGE) -> list[dict]:
    out: list[dict] = []
    page = 1
    seen = set()
    while url and len(out) < limit and url not in seen:
        seen.add(url)
        data, nxt = http_get_json(url, headers)
        items = data.get(items_key, []) if items_key and isinstance(data, dict) else data
        if not isinstance(items, list):
            raise GitSafeError("Réponse inattendue de l'API de la forge.")
        out += [i for i in items if isinstance(i, dict)]
        if nxt:
            url = nxt
        elif page_param and items:
            page += 1
            url = re.sub(r"([?&]page=)\d+", rf"\g<1>{page}", url)
        else:
            break
    return out[:limit]


def _q(params: dict) -> str:
    return urlencode(params)


def list_repos(forge: Forge, token: str | None) -> list[RepoInfo]:
    """Dépôts visibles sur une forge autorisée (filtrés par propriétaire si configuré)."""
    base, h = forge.api_base(), forge.api_headers(token)
    raw: list[dict] = []
    if forge.kind == "github":
        if not token and not forge.owner:
            raise GitSafeError(f"{forge.label} : sans jeton, précisez un propriétaire (github:github.com/Compte).")
        if token:
            raw += _paged(f"{base}/user/repos?" + _q({
                "per_page": 100, "sort": "updated",
                "affiliation": "owner,collaborator,organization_member"}), h)
        if forge.owner:
            raw += _paged(f"{base}/users/{quote(forge.owner, safe='')}/repos?"
                          + _q({"per_page": 100, "sort": "updated", "type": "all"}), h)
        infos = [RepoInfo(r.get("full_name", ""), r.get("description") or "", bool(r.get("private")),
                          (r.get("pushed_at") or r.get("updated_at") or "")[:10],
                          r.get("default_branch") or "", bool(r.get("archived"))) for r in raw]
    elif forge.kind == "gitlab":
        params = {"per_page": 100, "order_by": "last_activity_at", "archived": "false"}
        if forge.owner:
            try:
                raw = _paged(f"{base}/groups/{quote(forge.owner, safe='')}/projects?"
                             + _q({**params, "include_subgroups": "true"}), h)
            except _NotFound:
                raw = _paged(f"{base}/users/{quote(forge.owner, safe='')}/projects?" + _q(params), h)
        else:
            if token:
                params["membership"] = "true"
            raw = _paged(f"{base}/projects?" + _q(params), h)
        infos = [RepoInfo(r.get("path_with_namespace", ""), r.get("description") or "",
                          r.get("visibility", "private") != "public",
                          (r.get("last_activity_at") or "")[:10], r.get("default_branch") or "",
                          bool(r.get("archived"))) for r in raw]
    else:  # gitea
        raw = _paged(f"{base}/repos/search?" + _q({"limit": 50, "page": 1, "sort": "updated", "order": "desc"}),
                     h, items_key="data", page_param=True)
        infos = [RepoInfo(r.get("full_name", ""), r.get("description") or "", bool(r.get("private")),
                          (r.get("updated_at") or "")[:10], r.get("default_branch") or "",
                          bool(r.get("archived"))) for r in raw]
    seen: dict[str, RepoInfo] = {}
    for info in infos:
        parts = info.path.split("/")
        if len(parts) < 2 or not all(valid_segment(p) for p in parts):
            continue
        if not forge.covers(forge.host, info.path):
            continue
        seen.setdefault(info.path.lower(), info)
    return sorted(seen.values(), key=lambda i: i.updated, reverse=True)
