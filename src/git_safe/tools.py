"""Les outils MCP typés. Aucun outil git générique n'est exposé.

Chaque outil git reçoit `repo` : le chemin du dépôt RELATIF à l'espace de travail
(ex. « github.com/compte/projet »). Tout ce qui sort de l'espace de travail est refusé.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable

from .config import Config
from .errors import GitSafeError, SecurityRefusal
from .forges import Forge, RepoInfo, forge_for_url, list_repos, parse_remote_url, valid_segment
from .runner import CLONE_TIMEOUT, NETWORK_TIMEOUT, GitRunner
from .validators import (
    HEX_RE,
    is_sensitive,
    redact,
    register_secret,
    resolve_path_list,
    resolve_repo_path,
    sensitive_in,
    url_has_credentials,
    validate_branch_name,
    validate_message,
    validate_ref,
    validate_repo_id,
)

MAX_OUTPUT_CHARS = 50_000
MAX_LOG_COUNT = 200
MAX_FILE_BYTES = 1_000_000
MAX_TREE_ENTRIES = 3_000
MAX_LOCAL_REPOS = 1_000
MAX_SCAN_DEPTH = 6
_SCAN_SKIP = {"node_modules", "__pycache__", "venv", ".venv", "dist", "build", "target", "vendor"}


def truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n[tronqué : {len(text) - limit} caractères supplémentaires omis]"


def _is_within(child: str, root: str) -> bool:
    c, r = os.path.normcase(child), os.path.normcase(root)
    return c == r or c.startswith(r.rstrip("\\/") + os.sep)


def host_dir(host: str) -> str:
    """Nom du dossier d'un hôte dans l'espace de travail (« : » interdit sous Windows)."""
    return host.replace(":", "_")


class GitSafe:
    """Implémentation des outils. Les runners sont créés à la demande pour que le
    serveur démarre même si la configuration est incorrecte (l'erreur est alors
    renvoyée clairement à Claude)."""

    def __init__(self, config: Config):
        self.config = config
        self._runners: dict[str, GitRunner] = {}
        for token in config.tokens.values():
            register_secret(token)

    # ------------------------------------------------------- espace de travail
    def _workspace(self) -> str:
        if self.config.config_error:
            raise GitSafeError(self.config.config_error)
        ws = self.config.workspace
        if not ws:
            raise GitSafeError("Configuration incomplète : l'espace de travail (« workspace ») n'est pas renseigné.")
        if not os.path.isabs(ws):
            raise GitSafeError("L'espace de travail doit être un chemin absolu.")
        if not os.path.isdir(ws):
            raise GitSafeError(f"L'espace de travail n'existe pas : {ws}")
        return os.path.realpath(ws)

    def _repo(self, repo: object) -> GitRunner:
        ws = self._workspace()
        segments = validate_repo_id(repo)
        real = os.path.realpath(os.path.join(ws, *segments))
        if not _is_within(real, ws) or os.path.normcase(real) == os.path.normcase(ws):
            raise SecurityRefusal(f"Dépôt refusé : « {repo} » sort de l'espace de travail.")
        if not os.path.isdir(real):
            raise GitSafeError(
                f"Dépôt « {repo} » introuvable dans l'espace de travail. "
                "Utilisez repo_list_local, ou repo_clone pour le récupérer depuis une forge."
            )
        key = os.path.normcase(real)
        runner = self._runners.get(key)
        if runner is None:
            runner = GitRunner(self.config, real)
            self._runners[key] = runner
        return runner

    def _repo_id(self, r: GitRunner) -> str:
        return os.path.relpath(r.root, self._workspace()).replace("\\", "/")

    # ------------------------------------------------------------- utilitaires
    @staticmethod
    def _has_head(r: GitRunner) -> bool:
        return r.run("rev-parse", ["--verify", "--quiet", "HEAD"], check=False).returncode == 0

    @staticmethod
    def _current_branch(r: GitRunner) -> str | None:
        res = r.run("symbolic-ref", ["--short", "-q", "HEAD"], check=False)
        name = res.stdout.strip()
        return name if res.returncode == 0 and name else None

    @staticmethod
    def _resolve_commit(r: GitRunner, ref: str, label: str) -> str:
        ref = validate_ref(ref, label)
        res = r.run("rev-parse", ["--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"], check=False)
        sha = res.stdout.strip()
        if res.returncode != 0 or not HEX_RE.match(sha):
            raise GitSafeError(f"{label} introuvable dans le dépôt : « {ref} ».")
        return sha

    @staticmethod
    def _raw_remote_urls(r: GitRunner) -> list[str]:
        """URLs (fetch et push) du remote, NON masquées : usage interne uniquement."""
        urls: list[str] = []
        for extra in ([], ["--push"]):
            res = r._raw(r._base_cmd() + ["remote", "get-url", "--all", *extra, r.remote], r.root, 30)
            if res.returncode != 0:
                raise GitSafeError(f"Le remote « {r.remote} » n'existe pas dans ce dépôt.")
            urls += [u.strip() for u in res.stdout.splitlines() if u.strip()]
        return list(dict.fromkeys(urls))

    def _forge_of_url(self, url: str) -> Forge | None:
        return forge_for_url(self.config.forges, url)

    def _is_local_url(self, url: str) -> bool:
        return parse_remote_url(url).scheme in ("local", "file")

    def _prepare_network(self, r: GitRunner) -> None:
        """Avant tout accès réseau : identifiants dans l'URL refusés, remote limité aux
        forges autorisées, et en-tête d'authentification de la forge si un jeton existe."""
        urls = self._raw_remote_urls(r)
        if any(url_has_credentials(u) for u in urls):
            raise SecurityRefusal(
                f"Refusé : l'URL du remote « {r.remote} » contient des identifiants "
                "(mot de passe ou jeton). Retirez-les de l'URL et utilisez une clé SSH, "
                "le gestionnaire d'identifiants du système ou le jeton de la configuration (voir README)."
            )
        extra: list[tuple[str, str]] = []
        for url in urls:
            if self.config.allow_local_remotes and self._is_local_url(url):
                continue
            forge = self._forge_of_url(url)
            if forge is None:
                raise SecurityRefusal(
                    f"Refusé : le remote « {r.remote} » ({redact(url)}) ne pointe vers aucune forge "
                    "autorisée. Ajoutez-la au paramètre « forges » de l'extension."
                )
            token = self.config.token_for(forge)
            if token and parse_remote_url(url).scheme == "https":
                extra.append((f"http.https://{forge.host}/.extraHeader", forge.git_auth_header(token)))
        r.extra_config = list(dict.fromkeys(extra))

    @staticmethod
    def _staged_files(r: GitRunner) -> list[str]:
        out = r.run("diff", ["--cached", "--name-only", "--no-renames", "-z", "--diff-filter=d"]).stdout
        return [p for p in out.split("\0") if p]

    def _is_protected(self, branch: str) -> bool:
        return branch.lower() in {b.lower() for b in self.config.protected_branches}

    # ================================================================ FORGES
    def forge_list_repos(self, forge: str | None = None, query: str | None = None) -> str:
        ws = self._workspace()
        forges = list(self.config.forges)
        if not forges:
            raise GitSafeError("Aucune forge autorisée : renseignez le paramètre « forges » de l'extension.")
        if forge:
            needle = forge.strip().lower()
            forges = [f for f in forges if needle in f.label.lower()]
            if not forges:
                raise GitSafeError(f"Aucune forge autorisée ne correspond à « {forge} ».")
        q = (query or "").strip().lower()
        blocks: list[str] = []
        index: dict[tuple[str, str], str] | None = None
        for f in forges:
            try:
                repos = list_repos(f, self.config.token_for(f))
            except GitSafeError as exc:
                blocks.append(f"## {f.label}\nErreur : {redact(str(exc))}")
                continue
            if q:
                repos = [i for i in repos if q in i.path.lower() or q in i.description.lower()]
            lines = [f"## {f.label} ({len(repos)} dépôt(s))"]
            if index is None:
                index = self._local_remote_index(ws)
            for info in repos:
                lines.append(self._format_repo(f, info, index))
            if len(lines) == 1:
                lines.append("(aucun dépôt)")
            blocks.append("\n".join(lines))
        return truncate("\n\n".join(blocks))

    @staticmethod
    def _format_repo(f: Forge, info: RepoInfo, index: dict[tuple[str, str], str]) -> str:
        rid = f"{host_dir(f.host)}/{info.path}"
        local = index.get((f.hostname, info.path.lower()))
        tags = ["privé" if info.private else "public"]
        if info.archived:
            tags.append("archivé")
        if local is None:
            tags.append("non cloné : repo_clone " + rid)
        else:
            tags.append(f"local : repo={local}")
        desc = f" — {info.description.strip()[:120]}" if info.description.strip() else ""
        when = f" (maj {info.updated})" if info.updated else ""
        return f"- {rid}  [{', '.join(tags)}]{when}{desc}"

    @staticmethod
    def _scan_local(ws: str) -> list[str]:
        """Racines des dépôts git présents dans l'espace de travail (sans suivre les liens)."""
        found: list[str] = []
        for current, dirs, files in os.walk(ws):
            depth = 0 if current == ws else os.path.relpath(current, ws).count(os.sep) + 1
            if ".git" in dirs or ".git" in files:
                if current != ws:
                    found.append(current)
                dirs[:] = []
                if len(found) >= MAX_LOCAL_REPOS:
                    break
                continue
            if depth >= MAX_SCAN_DEPTH:
                dirs[:] = []
                continue
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in _SCAN_SKIP
                             and not os.path.islink(os.path.join(current, d)))
        return found

    def _local_remote_index(self, ws: str) -> dict[tuple[str, str], str]:
        """(hôte, chemin) des remotes des dépôts locaux → identifiant local, lu dans .git/config."""
        index: dict[tuple[str, str], str] = {}
        for path in self._scan_local(ws):
            cfg = os.path.join(path, ".git", "config")
            try:
                with open(cfg, encoding="utf-8", errors="replace") as fh:
                    lines = fh.read(200_000).splitlines()
            except OSError:
                continue
            rid = os.path.relpath(path, ws).replace("\\", "/")
            for line in lines:
                key, _, value = line.strip().partition("=")
                if key.strip().lower() != "url" or not value.strip():
                    continue
                u = parse_remote_url(value.strip())
                if u.host and u.path:
                    index.setdefault((u.host.split(":", 1)[0], u.path.lower()), rid)
        return index

    def repo_list_local(self) -> str:
        ws = self._workspace()
        found = [self._describe_local(ws, p) for p in self._scan_local(ws)]
        if not found:
            return f"Aucun dépôt git dans l'espace de travail ({ws}). Utilisez forge_list_repos puis repo_clone."
        return truncate(f"Espace de travail : {ws}\n" + "\n".join(sorted(found)))

    @staticmethod
    def _describe_local(ws: str, path: str) -> str:
        rid = os.path.relpath(path, ws).replace("\\", "/")
        branch = ""
        head = os.path.join(path, ".git", "HEAD")
        try:
            with open(head, encoding="utf-8", errors="replace") as fh:
                content = fh.read(200).strip()
            if content.startswith("ref: refs/heads/"):
                branch = f"  [{content[len('ref: refs/heads/'):]}]"
            elif content:
                branch = "  [HEAD détachée]"
        except OSError:
            pass
        return f"- {rid}{branch}"

    def repo_clone(self, repo: str) -> str:
        ws = self._workspace()
        segments = validate_repo_id(repo)
        if len(segments) < 3:
            raise GitSafeError("Format attendu : hôte/propriétaire/nom (ex. github.com/compte/projet).")
        host_seg, path_parts = segments[0].lower(), segments[1:]
        if not all(valid_segment(p) for p in path_parts):
            raise SecurityRefusal(f"Nom de dépôt refusé : « {repo} ».")
        path = "/".join(path_parts)
        if path.lower().endswith(".git"):
            path = path[:-4]
            path_parts[-1] = path_parts[-1][:-4]
        candidates = [f for f in self.config.forges if host_dir(f.host) == host_seg and f.covers(f.host, path)]
        candidates.sort(key=lambda f: len(f.owner or ""), reverse=True)
        if not candidates:
            raise SecurityRefusal(
                f"Clone refusé : « {repo} » n'appartient à aucune forge autorisée "
                f"({', '.join(f.label for f in self.config.forges) or 'aucune configurée'})."
            )
        forge = candidates[0]
        dest_parent = os.path.join(ws, host_dir(forge.host), *path_parts[:-1])
        dest = os.path.join(dest_parent, path_parts[-1])
        if not _is_within(os.path.realpath(dest_parent), ws):
            raise SecurityRefusal("Destination de clone hors de l'espace de travail.")
        if os.path.exists(dest):
            raise GitSafeError(f"« {host_dir(forge.host)}/{path} » existe déjà dans l'espace de travail : "
                               "utilisez git_pull ou git_fetch pour le mettre à jour.")
        os.makedirs(dest_parent, exist_ok=True)
        if not _is_within(os.path.realpath(dest_parent), ws):
            raise SecurityRefusal("Destination de clone hors de l'espace de travail.")
        url = self._clone_url(forge, path)
        r = GitRunner(self.config, None, cwd=os.path.realpath(dest_parent))
        token = self.config.token_for(forge)
        if token and url.startswith("https://"):
            r.extra_config = [(f"http.https://{forge.host}/.extraHeader", forge.git_auth_header(token))]
        res = r.run("clone", ["--no-recurse-submodules", "--origin", r.remote, "--", url, path_parts[-1]],
                    timeout=CLONE_TIMEOUT, check=False)
        if res.returncode != 0:
            detail = (res.stderr.strip() or res.stdout.strip() or f"code {res.returncode}")
            raise GitSafeError(f"Le clone a échoué :\n{truncate(detail, 4000)}")
        rid = f"{host_dir(forge.host)}/{path}"
        return f"Dépôt cloné : {rid}\n\n" + self.git_status(rid)

    def _clone_url(self, forge: Forge, path: str) -> str:
        return forge.clone_url(path, self.config.clone_protocol)

    # ================================================================ LECTURE
    def git_status(self, repo: str) -> str:
        r = self._repo(repo)
        out = r.run("status", ["--branch", "--short", "--untracked-files=normal"]).stdout
        body = out.rstrip() or "(aucune information)"
        lines = body.splitlines()
        if len(lines) == 1 and lines[0].startswith("##"):
            body += "\n(arbre de travail propre)"
        return f"Dépôt : {self._repo_id(r)}\n{body}"

    def git_log(self, repo: str, max_count: int = 20, path: str | None = None, branch: str | None = None) -> str:
        r = self._repo(repo)
        if isinstance(max_count, bool) or not isinstance(max_count, int):
            raise GitSafeError("max_count doit être un entier.")
        n = max(1, min(int(max_count), MAX_LOG_COUNT))
        args = ["--no-color", "--no-ext-diff", f"--max-count={n}", "--date=iso", "--format=%H  %ad  %an%n    %s%n"]
        if branch:
            args += ["--end-of-options", validate_ref(branch, "Branche")]
        elif not self._has_head(r):
            return "Aucun commit pour l'instant."
        if path:
            args += ["--", resolve_repo_path(path, r.root)]
        out = r.run("log", args).stdout.rstrip()
        return truncate(out or "(aucun commit correspondant)")

    def git_show(self, repo: str, commit: str) -> str:
        r = self._repo(repo)
        sha = self._resolve_commit(r, commit, "Commit")
        out = r.run("show", ["--no-color", "--no-ext-diff", "--no-textconv", "--stat", "--patch",
                             "--format=fuller", sha]).stdout
        return truncate(out.rstrip())

    def git_diff(self, repo: str, staged: bool = False, path: str | None = None, target: str | None = None) -> str:
        r = self._repo(repo)
        args = ["--no-color", "--no-ext-diff", "--no-textconv"]
        if staged:
            args.append("--cached")
        if target:
            args.append(self._resolve_commit(r, target, "Cible"))
        if path:
            args += ["--", resolve_repo_path(path, r.root)]
        out = r.run("diff", args).stdout.rstrip()
        return truncate(out or "(aucune différence)")

    def git_branch_list(self, repo: str) -> str:
        r = self._repo(repo)
        out = r.run("branch", ["--list", "--all", "-vv", "--no-color"]).stdout.rstrip()
        return truncate(out or "(aucune branche : dépôt sans commit)")

    def repo_tree(self, repo: str, path: str | None = None, ref: str | None = None) -> str:
        r = self._repo(repo)
        if not ref and not self._has_head(r):
            return "Aucun commit pour l'instant."
        sha = self._resolve_commit(r, ref or "HEAD", "Référence")
        args = ["-r", "--name-only", "-z", "--full-tree", sha]
        if path:
            args += ["--", resolve_repo_path(path, r.root)]
        out = r.run("ls-tree", args).stdout
        names = [p for p in out.split("\0") if p]
        head = f"Fichiers de {self._repo_id(r)} à {ref or 'HEAD'} ({len(names)})"
        if len(names) > MAX_TREE_ENTRIES:
            names = names[:MAX_TREE_ENTRIES] + [f"[tronqué : {len(names) - MAX_TREE_ENTRIES} fichiers omis ;"
                                                " précisez « path »]"]
        return truncate(head + "\n" + ("\n".join(names) or "(aucun fichier)"))

    def repo_read_file(self, repo: str, path: str, ref: str | None = None) -> str:
        r = self._repo(repo)
        rel = resolve_repo_path(path, r.root)
        if rel == ".":
            raise GitSafeError("Indiquez un fichier, pas la racine du dépôt (voir repo_tree).")
        if is_sensitive(rel):
            raise SecurityRefusal(f"Lecture refusée : « {rel} » est un fichier sensible (secrets, clés).")
        sha = self._resolve_commit(r, ref or "HEAD", "Référence")
        res = r.run("rev-parse", ["--verify", "--quiet", "--end-of-options", f"{sha}:{rel}"], check=False)
        blob = res.stdout.strip()
        if res.returncode != 0 or not HEX_RE.match(blob):
            raise GitSafeError(f"« {rel} » n'existe pas à {ref or 'HEAD'} (seuls les fichiers committés sont lisibles).")
        kind = r.run("cat-file", ["-t", blob]).stdout.strip()
        if kind != "blob":
            raise GitSafeError(f"« {rel} » est un dossier : utilisez repo_tree avec path.")
        size = int(r.run("cat-file", ["-s", blob]).stdout.strip() or 0)
        if size > MAX_FILE_BYTES:
            raise GitSafeError(f"« {rel} » est trop volumineux ({size // 1024} Ko, maximum {MAX_FILE_BYTES // 1024} Ko).")
        content = r.run("cat-file", ["blob", blob]).stdout
        if "\x00" in content[:8000]:
            return f"« {rel} » est un fichier binaire ({size} octets) : contenu non affiché."
        return truncate(f"=== {rel} @ {ref or 'HEAD'} ===\n{content}")

    def git_remote_status(self, repo: str) -> str:
        r = self._repo(repo)
        remote = r.remote
        urls = self._raw_remote_urls(r)
        creds = any(url_has_credentials(u) for u in urls)
        lines = [f"Remote : {remote} → " + ", ".join(redact(u) for u in urls)]
        if creds:
            lines.append("⚠ L'URL du remote contient des identifiants : push/pull refusés tant qu'ils y sont.")
        allowed = all(self._forge_of_url(u) or (self.config.allow_local_remotes and self._is_local_url(u))
                      for u in urls)
        if not allowed:
            lines.append("⚠ Ce remote ne pointe vers aucune forge autorisée : fetch, pull et push refusés.")
        branch = self._current_branch(r)
        if not branch:
            lines.append("HEAD détachée : aucune branche courante.")
            return "\n".join(lines)
        lines.append(f"Branche courante : {branch}" + (" (protégée)" if self._is_protected(branch) else ""))
        tracking = f"refs/remotes/{remote}/{branch}"
        t = r.run("rev-parse", ["--verify", "--quiet", tracking], check=False)
        tracking_sha = t.stdout.strip() if t.returncode == 0 else None
        if tracking_sha and self._has_head(r):
            counts = r.run("rev-list", ["--left-right", "--count", f"HEAD...{tracking}"]).stdout.split()
            ahead, behind = (counts + ["?", "?"])[:2]
            lines.append(f"Par rapport à {remote}/{branch} (copie locale) : {ahead} en avance, {behind} en retard.")
        elif not tracking_sha:
            lines.append(f"Aucune branche de suivi locale {remote}/{branch} (jamais poussée ou jamais récupérée).")
        if not creds and allowed:
            self._prepare_network(r)
            ls = r.run("ls-remote", ["--heads", remote, f"refs/heads/{branch}"], timeout=NETWORK_TIMEOUT, check=False)
            if ls.returncode != 0:
                lines.append("Remote injoignable : " + (ls.stderr.strip().splitlines() or ["erreur inconnue"])[-1])
            else:
                remote_sha = (ls.stdout.split() or [None])[0]
                if remote_sha is None:
                    lines.append(f"La branche {branch} n'existe pas encore sur {remote}.")
                elif remote_sha == tracking_sha:
                    lines.append("Copie locale de suivi à jour avec le serveur.")
                else:
                    lines.append(f"Le serveur a bougé ({remote_sha[:10]}) : faites git_fetch ou git_pull.")
        return "\n".join(lines)

    # ================================================================ ÉCRITURE
    def git_add(self, repo: str, paths: list[str]) -> str:
        r = self._repo(repo)
        rels = resolve_path_list(paths, r.root)
        listed = r.run("ls-files", ["-z", "--others", "--modified", "--exclude-standard", "--", *rels]).stdout
        candidates = [p for p in listed.split("\0") if p] + rels
        bad = sensitive_in(candidates)
        if bad:
            raise SecurityRefusal(
                "Ajout refusé : fichier(s) sensible(s) détecté(s) : " + ", ".join(bad)
                + ". Ajoutez-les plutôt au .gitignore."
            )
        r.run("add", ["--", *rels])
        return "Ajouté à l'index : " + ", ".join(rels) + "\n\n" + self.git_status(repo)

    def git_reset_paths(self, repo: str, paths: list[str]) -> str:
        r = self._repo(repo)
        rels = resolve_path_list(paths, r.root)
        if self._has_head(r):
            r.run("restore", ["--staged", "--", *rels])
        else:  # dépôt sans commit : retirer de l'index sans toucher aux fichiers
            r.run("rm", ["--cached", "-r", "-q", "--", *rels])
        return "Retiré de l'index (fichiers conservés) : " + ", ".join(rels) + "\n\n" + self.git_status(repo)

    def git_commit(self, repo: str, message: str) -> str:
        r = self._repo(repo)
        message = validate_message(message)
        staged = self._staged_files(r)
        if not staged and not r.run("diff", ["--cached", "--quiet"], check=False).returncode:
            raise GitSafeError("Rien à committer : utilisez d'abord git_add.")
        bad = sensitive_in(staged)
        if bad:
            raise SecurityRefusal(
                "Commit refusé : fichier(s) sensible(s) dans l'index : " + ", ".join(bad)
                + ". Retirez-les avec git_reset_paths."
            )
        r.run("commit", ["--no-verify", "--cleanup=strip", "--file=-"], input_text=message)
        return "Commit créé :\n" + r.run("log", ["-1", "--format=%H%n%an <%ae>%n%s"]).stdout.strip()

    def git_checkout_branch(self, repo: str, name: str, create: bool = False) -> str:
        r = self._repo(repo)
        name = validate_branch_name(name)
        chk = r.run("check-ref-format", ["--branch", name], check=False)
        if chk.returncode != 0:
            raise SecurityRefusal(f"Nom de branche refusé par git : « {name} ».")
        if create:
            r.run("switch", ["--no-recurse-submodules", "--create", name])
        else:
            r.run("switch", ["--no-recurse-submodules", name])
        return f"Branche courante : {name}\n\n" + self.git_status(repo)

    def git_fetch(self, repo: str) -> str:
        r = self._repo(repo)
        self._prepare_network(r)
        res = r.run("fetch", ["--no-recurse-submodules", "--no-write-fetch-head", r.remote],
                    timeout=NETWORK_TIMEOUT)
        out = (res.stdout + res.stderr).strip()
        return truncate((out or "Rien de nouveau sur le serveur.") + "\n\n" + self.git_branch_list(repo))

    def git_pull(self, repo: str) -> str:
        r = self._repo(repo)
        branch = self._current_branch(r)
        if not branch:
            raise GitSafeError("HEAD détachée : placez-vous sur une branche avant git_pull.")
        self._prepare_network(r)
        res = r.run("pull", ["--ff-only", "--no-rebase", "--no-edit", "--recurse-submodules=no", r.remote, branch],
                    timeout=NETWORK_TIMEOUT)
        return truncate((res.stdout + res.stderr).strip() or "Déjà à jour.")

    def git_push(self, repo: str) -> str:
        r = self._repo(repo)
        remote = r.remote
        branch = self._current_branch(r)
        if not branch:
            raise GitSafeError("HEAD détachée : placez-vous sur une branche avant git_push.")
        if not self._has_head(r):
            raise GitSafeError("Aucun commit à pousser.")
        if self._is_protected(branch) and not self.config.allow_push_protected:
            raise SecurityRefusal(
                f"Push refusé : « {branch} » est une branche protégée. Créez une branche "
                "(git_checkout_branch avec create=true) et ouvrez une demande de fusion."
            )
        self._prepare_network(r)
        out = r.run("log", ["--no-renames", "--format=", "--name-only", "-z", "--diff-filter=d",
                            "HEAD", "--not", f"--remotes={remote}"]).stdout
        files = [p.strip("\n") for p in out.split("\0") if p.strip("\n")]
        bad = sensitive_in(files)
        if bad:
            raise SecurityRefusal(
                "Push refusé : les commits à pousser contiennent des fichiers sensibles : "
                + ", ".join(bad) + ". Réécrivez ces commits localement avant de pousser."
            )
        res = r.run("push", ["--no-verify", "--porcelain", "--no-follow-tags", "--recurse-submodules=no",
                             "--set-upstream", remote, f"refs/heads/{branch}:refs/heads/{branch}"],
                    timeout=NETWORK_TIMEOUT)
        return truncate(f"Poussé {branch} → {remote}/{branch}\n" + (res.stdout + res.stderr).strip())


# ======================================================== description MCP
@dataclass(frozen=True)
class ToolSpec:
    name: str
    title: str
    description: str
    schema: dict[str, Any]
    read_only: bool
    open_world: bool = False
    idempotent: bool = False
    destructive: bool | None = None

    def annotations(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "readOnlyHint": self.read_only,
            "destructiveHint": (not self.read_only) if self.destructive is None else self.destructive,
            "idempotentHint": self.read_only or self.idempotent,
            "openWorldHint": self.open_world,
        }

    def handler(self, impl: GitSafe) -> Callable[..., str]:
        return getattr(impl, self.name)


def _obj(props: dict[str, Any] | None = None, required: list[str] | None = None, *,
         with_repo: bool = True) -> dict[str, Any]:
    properties = dict(props or {})
    req = list(required or [])
    if with_repo:
        properties = {"repo": _REPO, **properties}
        req = ["repo", *req]
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if req:
        schema["required"] = req
    return schema


_REPO = {"type": "string",
         "description": "Dépôt, relatif à l'espace de travail (ex. github.com/compte/projet ; voir repo_list_local)."}
_PATH = {"type": "string", "description": "Chemin relatif à la racine du dépôt."}
_PATHS = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 500,
          "description": "Chemins relatifs à la racine du dépôt."}
_REF = {"type": "string", "description": "Branche, tag ou commit (défaut : HEAD)."}

TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("forge_list_repos", "Dépôts des forges",
             "Liste les dépôts disponibles sur les forges autorisées (GitHub, GitLab, Gitea), y compris ceux "
             "créés récemment, et indique s'ils sont déjà clonés. Filtre facultatif par forge ou par texte.",
             _obj({"forge": {"type": "string", "description": "Filtre sur la forge (ex. github, gitea.example.fr)."},
                   "query": {"type": "string", "description": "Texte recherché dans le nom ou la description."}},
                  with_repo=False), True, open_world=True),
    ToolSpec("repo_list_local", "Dépôts locaux",
             "Liste les dépôts git présents dans l'espace de travail, avec leur branche courante.",
             _obj(with_repo=False), True),
    ToolSpec("repo_clone", "Cloner un dépôt",
             "Clone un dépôt d'une forge autorisée dans l'espace de travail (hôte/propriétaire/nom).",
             _obj({}, [], with_repo=True), False, open_world=True, destructive=False),
    ToolSpec("git_status", "État du dépôt", "Branche courante et fichiers modifiés, indexés ou non suivis.",
             _obj(), True),
    ToolSpec("git_log", "Historique", "Liste les derniers commits (optionnellement d'une branche ou d'un chemin).",
             _obj({"max_count": {"type": "integer", "minimum": 1, "maximum": MAX_LOG_COUNT, "default": 20},
                   "path": _PATH,
                   "branch": {"type": "string", "description": "Branche, tag ou commit de départ."}}), True),
    ToolSpec("git_show", "Afficher un commit", "Détail et diff d'un commit (hash ou référence simple).",
             _obj({"commit": {"type": "string", "description": "Hash ou référence (ex. HEAD~1, main)."}},
                  ["commit"]), True),
    ToolSpec("git_diff", "Différences",
             "Diff de l'arbre de travail (ou de l'index si staged=true), optionnellement vs une cible.",
             _obj({"staged": {"type": "boolean", "default": False}, "path": _PATH,
                   "target": {"type": "string", "description": "Commit ou branche de comparaison."}}), True),
    ToolSpec("git_branch_list", "Branches", "Liste les branches locales et distantes.", _obj(), True),
    ToolSpec("repo_tree", "Arborescence",
             "Liste les fichiers suivis du dépôt (à HEAD ou à une référence), éventuellement sous un dossier.",
             _obj({"path": _PATH, "ref": _REF}), True),
    ToolSpec("repo_read_file", "Lire un fichier",
             "Lit le contenu d'un fichier committé (à HEAD ou à une référence). Fichiers sensibles refusés.",
             _obj({"path": _PATH, "ref": _REF}, ["path"]), True),
    ToolSpec("git_remote_status", "État vis-à-vis du remote",
             "Avance/retard de la branche courante par rapport au remote configuré.", _obj(), True,
             open_world=True),
    ToolSpec("git_fetch", "Récupérer les références",
             "Met à jour les branches distantes connues (origin/*) sans toucher aux branches locales.",
             _obj(), False, open_world=True, idempotent=True, destructive=False),
    ToolSpec("git_add", "Indexer des fichiers",
             "Ajoute des fichiers à l'index. Refuse les fichiers sensibles (.env, clés…).",
             _obj({"paths": _PATHS}, ["paths"]), False, idempotent=True),
    ToolSpec("git_reset_paths", "Désindexer des fichiers",
             "Retire des fichiers de l'index sans modifier leur contenu (jamais de reset --hard).",
             _obj({"paths": _PATHS}, ["paths"]), False, idempotent=True),
    ToolSpec("git_commit", "Committer", "Crée un commit avec les fichiers indexés. Message obligatoire.",
             _obj({"message": {"type": "string", "minLength": 1, "maxLength": 20000}}, ["message"]), False),
    ToolSpec("git_checkout_branch", "Changer de branche",
             "Bascule sur une branche existante, ou la crée si create=true.",
             _obj({"name": {"type": "string"}, "create": {"type": "boolean", "default": False}}, ["name"]),
             False),
    ToolSpec("git_pull", "Récupérer (fast-forward)",
             "Récupère la branche courante depuis le remote, uniquement en avance rapide (--ff-only).",
             _obj(), False, open_world=True),
    ToolSpec("git_push", "Pousser",
             "Pousse la branche courante vers le remote (forge autorisée uniquement). Jamais de --force ; "
             "branches protégées refusées ; fichiers sensibles refusés.", _obj(), False, open_world=True),
)

TOOLS_BY_NAME = {t.name: t for t in TOOLS}
