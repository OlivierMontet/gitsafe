"""Les outils MCP typés. Aucun outil git générique n'est exposé."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from .config import Config
from .errors import GitSafeError, SecurityRefusal
from .runner import NETWORK_TIMEOUT, GitRunner
from .validators import (
    HEX_RE,
    redact,
    resolve_path_list,
    resolve_repo_path,
    sensitive_in,
    url_has_credentials,
    validate_branch_name,
    validate_message,
    validate_ref,
)

MAX_OUTPUT_CHARS = 50_000
MAX_LOG_COUNT = 200


def truncate(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n[tronqué : {len(text) - limit} caractères supplémentaires omis]"


class GitSafe:
    """Implémentation des outils. Le runner est créé à la première utilisation
    pour que le serveur démarre même si la configuration est incorrecte
    (l'erreur est alors renvoyée clairement à Claude)."""

    def __init__(self, config: Config, runner: GitRunner | None = None):
        self.config = config
        self._runner = runner

    @property
    def r(self) -> GitRunner:
        if self._runner is None:
            self._runner = GitRunner(self.config)
        return self._runner

    # ------------------------------------------------------------- utilitaires
    def _has_head(self) -> bool:
        return self.r.run("rev-parse", ["--verify", "--quiet", "HEAD"], check=False).returncode == 0

    def _current_branch(self) -> str | None:
        res = self.r.run("symbolic-ref", ["--short", "-q", "HEAD"], check=False)
        name = res.stdout.strip()
        return name if res.returncode == 0 and name else None

    def _resolve_commit(self, ref: str, label: str) -> str:
        ref = validate_ref(ref, label)
        res = self.r.run(
            "rev-parse", ["--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"], check=False
        )
        sha = res.stdout.strip()
        if res.returncode != 0 or not HEX_RE.match(sha):
            raise GitSafeError(f"{label} introuvable dans le dépôt : « {ref} ».")
        return sha

    def _remote_urls(self) -> list[str]:
        urls: list[str] = []
        for extra in ([], ["--push"]):
            res = self.r.run("remote", ["get-url", "--all", *extra, self.r.remote], check=False)
            if res.returncode != 0:
                raise GitSafeError(f"Le remote « {self.r.remote} » n'existe pas dans ce dépôt.")
            urls += [u.strip() for u in res.stdout.splitlines() if u.strip()]
        return list(dict.fromkeys(urls))

    def _remote_urls_raw_have_credentials(self) -> bool:
        # get-url renvoie une sortie déjà masquée par le runner ; on relit sans masquage.
        for extra in ([], ["--push"]):
            res = self.r._raw(
                self.r._base_cmd() + ["remote", "get-url", "--all", *extra, self.r.remote],
                self.r.root, 30,
            )
            if any(url_has_credentials(u) for u in res.stdout.splitlines()):
                return True
        return False

    def _refuse_if_credentials_in_url(self) -> None:
        if self._remote_urls_raw_have_credentials():
            raise SecurityRefusal(
                f"Refusé : l'URL du remote « {self.r.remote} » contient des identifiants "
                "(mot de passe ou jeton). Retirez-les de l'URL et utilisez une clé SSH "
                "ou le gestionnaire d'identifiants de votre système (voir README)."
            )

    def _staged_files(self) -> list[str]:
        out = self.r.run("diff", ["--cached", "--name-only", "--no-renames", "-z", "--diff-filter=d"]).stdout
        return [p for p in out.split("\0") if p]

    def _is_protected(self, branch: str) -> bool:
        return branch.lower() in {b.lower() for b in self.config.protected_branches}

    # ================================================================ LECTURE
    def git_status(self) -> str:
        out = self.r.run("status", ["--branch", "--short", "--untracked-files=normal"]).stdout
        body = out.rstrip() or "(aucune information)"
        lines = body.splitlines()
        if len(lines) == 1 and lines[0].startswith("##"):
            body += "\n(arbre de travail propre)"
        return f"Dépôt : {self.r.root}\n{body}"

    def git_log(self, max_count: int = 20, path: str | None = None, branch: str | None = None) -> str:
        if isinstance(max_count, bool) or not isinstance(max_count, int):
            raise GitSafeError("max_count doit être un entier.")
        n = max(1, min(int(max_count), MAX_LOG_COUNT))
        args = [
            "--no-color", "--no-ext-diff", f"--max-count={n}", "--date=iso",
            "--format=%H  %ad  %an%n    %s%n",
        ]
        if branch:
            args += ["--end-of-options", validate_ref(branch, "Branche")]
        elif not self._has_head():
            return "Aucun commit pour l'instant."
        if path:
            args += ["--", resolve_repo_path(path, self.r.root)]
        out = self.r.run("log", args).stdout.rstrip()
        return truncate(out or "(aucun commit correspondant)")

    def git_show(self, commit: str) -> str:
        sha = self._resolve_commit(commit, "Commit")
        out = self.r.run(
            "show",
            ["--no-color", "--no-ext-diff", "--no-textconv", "--stat", "--patch", "--format=fuller", sha],
        ).stdout
        return truncate(out.rstrip())

    def git_diff(self, staged: bool = False, path: str | None = None, target: str | None = None) -> str:
        args = ["--no-color", "--no-ext-diff", "--no-textconv"]
        if staged:
            args.append("--cached")
        if target:
            args.append(self._resolve_commit(target, "Cible"))
        if path:
            args += ["--", resolve_repo_path(path, self.r.root)]
        out = self.r.run("diff", args).stdout.rstrip()
        return truncate(out or "(aucune différence)")

    def git_branch_list(self) -> str:
        out = self.r.run("branch", ["--list", "--all", "-vv", "--no-color"]).stdout.rstrip()
        return truncate(out or "(aucune branche : dépôt sans commit)")

    def git_remote_status(self) -> str:
        remote = self.r.remote
        urls = self._remote_urls()
        creds = self._remote_urls_raw_have_credentials()
        lines = [f"Remote : {remote} → " + ", ".join(redact(u) for u in urls)]
        if creds:
            lines.append("⚠ L'URL du remote contient des identifiants : push/pull refusés tant qu'ils y sont.")
        branch = self._current_branch()
        if not branch:
            lines.append("HEAD détachée : aucune branche courante.")
            return "\n".join(lines)
        lines.append(f"Branche courante : {branch}"
                     + (" (protégée)" if self._is_protected(branch) else ""))
        tracking = f"refs/remotes/{remote}/{branch}"
        t = self.r.run("rev-parse", ["--verify", "--quiet", tracking], check=False)
        tracking_sha = t.stdout.strip() if t.returncode == 0 else None
        if tracking_sha and self._has_head():
            counts = self.r.run("rev-list", ["--left-right", "--count", f"HEAD...{tracking}"]).stdout.split()
            ahead, behind = (counts + ["?", "?"])[:2]
            lines.append(f"Par rapport à {remote}/{branch} (copie locale) : {ahead} en avance, {behind} en retard.")
        elif not tracking_sha:
            lines.append(f"Aucune branche de suivi locale {remote}/{branch} (jamais poussée ou jamais récupérée).")
        if not creds:
            ls = self.r.run("ls-remote", ["--heads", remote, f"refs/heads/{branch}"],
                            timeout=NETWORK_TIMEOUT, check=False)
            if ls.returncode != 0:
                lines.append("Remote injoignable : " + (ls.stderr.strip().splitlines() or ["erreur inconnue"])[-1])
            else:
                remote_sha = (ls.stdout.split() or [None])[0]
                if remote_sha is None:
                    lines.append(f"La branche {branch} n'existe pas encore sur {remote}.")
                elif remote_sha == tracking_sha:
                    lines.append("Copie locale de suivi à jour avec le serveur.")
                else:
                    lines.append(f"Le serveur a bougé ({remote_sha[:10]}) : faites git_pull pour récupérer.")
        return "\n".join(lines)

    # ================================================================ ÉCRITURE
    def git_add(self, paths: list[str]) -> str:
        rels = resolve_path_list(paths, self.r.root)
        listed = self.r.run(
            "ls-files", ["-z", "--others", "--modified", "--exclude-standard", "--", *rels]
        ).stdout
        candidates = [p for p in listed.split("\0") if p] + rels
        bad = sensitive_in(candidates)
        if bad:
            raise SecurityRefusal(
                "Ajout refusé : fichier(s) sensible(s) détecté(s) : " + ", ".join(bad)
                + ". Ajoutez-les plutôt au .gitignore."
            )
        self.r.run("add", ["--", *rels])
        return "Ajouté à l'index : " + ", ".join(rels) + "\n\n" + self.git_status()

    def git_reset_paths(self, paths: list[str]) -> str:
        rels = resolve_path_list(paths, self.r.root)
        if self._has_head():
            self.r.run("restore", ["--staged", "--", *rels])
        else:  # dépôt sans commit : retirer de l'index sans toucher aux fichiers
            self.r.run("rm", ["--cached", "-r", "-q", "--", *rels])
        return "Retiré de l'index (fichiers conservés) : " + ", ".join(rels) + "\n\n" + self.git_status()

    def git_commit(self, message: str) -> str:
        message = validate_message(message)
        staged = self._staged_files()
        if not staged and not self.r.run("diff", ["--cached", "--quiet"], check=False).returncode:
            raise GitSafeError("Rien à committer : utilisez d'abord git_add.")
        bad = sensitive_in(staged)
        if bad:
            raise SecurityRefusal(
                "Commit refusé : fichier(s) sensible(s) dans l'index : " + ", ".join(bad)
                + ". Retirez-les avec git_reset_paths."
            )
        self.r.run("commit", ["--no-verify", "--cleanup=strip", "--file=-"], input_text=message)
        return "Commit créé :\n" + self.r.run("log", ["-1", "--format=%H%n%an <%ae>%n%s"]).stdout.strip()

    def git_checkout_branch(self, name: str, create: bool = False) -> str:
        name = validate_branch_name(name)
        chk = self.r.run("check-ref-format", ["--branch", name], check=False)
        if chk.returncode != 0:
            raise SecurityRefusal(f"Nom de branche refusé par git : « {name} ».")
        if create:
            self.r.run("switch", ["--no-recurse-submodules", "--create", name])
        else:
            self.r.run("switch", ["--no-recurse-submodules", name])
        return f"Branche courante : {name}\n\n" + self.git_status()

    def git_pull(self) -> str:
        branch = self._current_branch()
        if not branch:
            raise GitSafeError("HEAD détachée : placez-vous sur une branche avant git_pull.")
        self._remote_urls()
        self._refuse_if_credentials_in_url()
        res = self.r.run(
            "pull",
            ["--ff-only", "--no-rebase", "--no-edit", "--recurse-submodules=no", self.r.remote, branch],
            timeout=NETWORK_TIMEOUT,
        )
        return truncate((res.stdout + res.stderr).strip() or "Déjà à jour.")

    def git_push(self) -> str:
        remote = self.r.remote
        branch = self._current_branch()
        if not branch:
            raise GitSafeError("HEAD détachée : placez-vous sur une branche avant git_push.")
        if not self._has_head():
            raise GitSafeError("Aucun commit à pousser.")
        if self._is_protected(branch) and not self.config.allow_push_protected:
            raise SecurityRefusal(
                f"Push refusé : « {branch} » est une branche protégée. Créez une branche "
                "(git_checkout_branch avec create=true) et ouvrez une demande de fusion."
            )
        self._remote_urls()
        self._refuse_if_credentials_in_url()
        out = self.r.run(
            "log",
            ["--no-renames", "--format=", "--name-only", "-z", "--diff-filter=d",
             "HEAD", "--not", f"--remotes={remote}"],
        ).stdout
        files = [p.strip("\n") for p in out.split("\0") if p.strip("\n")]
        bad = sensitive_in(files)
        if bad:
            raise SecurityRefusal(
                "Push refusé : les commits à pousser contiennent des fichiers sensibles : "
                + ", ".join(bad) + ". Réécrivez ces commits localement avant de pousser."
            )
        res = self.r.run(
            "push",
            ["--no-verify", "--porcelain", "--no-follow-tags", "--recurse-submodules=no",
             "--set-upstream", remote, f"refs/heads/{branch}:refs/heads/{branch}"],
            timeout=NETWORK_TIMEOUT,
        )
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

    def annotations(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "readOnlyHint": self.read_only,
            "destructiveHint": not self.read_only,
            "idempotentHint": self.read_only or self.idempotent,
            "openWorldHint": self.open_world,
        }

    def handler(self, impl: GitSafe) -> Callable[..., str]:
        return getattr(impl, self.name)


def _obj(props: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": props or {}, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


_PATH = {"type": "string", "description": "Chemin relatif à la racine du dépôt."}
_PATHS = {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 500,
          "description": "Chemins relatifs à la racine du dépôt."}

TOOLS: tuple[ToolSpec, ...] = (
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
    ToolSpec("git_remote_status", "État vis-à-vis du remote",
             "Avance/retard de la branche courante par rapport au remote configuré.", _obj(), True,
             open_world=True),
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
             "Pousse la branche courante vers le remote configuré. Jamais de --force ; branches "
             "protégées refusées ; fichiers sensibles refusés.", _obj(), False, open_world=True),
)

TOOLS_BY_NAME = {t.name: t for t in TOOLS}
