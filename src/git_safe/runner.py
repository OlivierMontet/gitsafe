"""Exécution durcie de git.

- subprocess avec liste d'arguments, shell=False, cwd=dépôt, timeout ;
- options de durcissement forcées sur chaque appel (hooks neutralisés, etc.) ;
- environnement nettoyé des variables GIT_* héritées ;
- liste blanche des sous-commandes et garde-fous sur leurs arguments.
"""

from __future__ import annotations

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass

from .config import Config
from .errors import GitSafeError, SecurityRefusal
from .validators import redact, validate_remote_name

DEFAULT_TIMEOUT = 30
NETWORK_TIMEOUT = 120

# Sous-commandes que le serveur a le droit de lancer (construites par lui seul).
ALLOWED_SUBCOMMANDS = frozenset({
    "status", "log", "show", "diff", "branch", "rev-parse", "rev-list",
    "ls-files", "ls-remote", "check-ref-format", "symbolic-ref", "remote",
    "add", "restore", "rm", "commit", "switch", "pull", "push",
})
# Interdites dans tous les cas (règle 10), même si un bug tentait de les appeler.
FORBIDDEN_SUBCOMMANDS = frozenset({
    "config", "clean", "rebase", "filter-branch", "filter-repo", "gc", "submodule",
    "reset", "prune", "reflog", "update-ref", "worktree", "am", "apply", "fsck",
    "replace", "notes", "stash", "tag", "fetch", "clone", "init", "daemon",
    "archive", "bundle", "credential", "difftool", "mergetool", "instaweb",
    "fast-import", "upload-pack", "receive-pack",
})
_PUSH_FORBIDDEN_ARGS = frozenset({
    "-f", "--force", "--force-with-lease", "--force-if-includes", "--mirror",
    "--delete", "-d", "--prune", "--all", "--tags", "--exec", "--receive-pack",
})
_ALWAYS_FORBIDDEN_ARGS = ("-c", "--config-env", "--exec-path", "--git-dir", "--work-tree",
                          "--upload-pack", "--receive-pack", "--exec")

# Variables GIT_* conservées (authentification SSH) ; toutes les autres sont retirées.
_KEEP_GIT_VARS = frozenset({"GIT_SSH", "GIT_SSH_COMMAND", "GIT_SSH_VARIANT"})


@dataclass
class GitResult:
    returncode: int
    stdout: str
    stderr: str


def find_git(explicit: str | None = None, environ: dict[str, str] | None = None) -> str:
    """Trouve git par chemin ABSOLU (sans jamais chercher dans le dossier courant)."""
    if explicit:
        if os.path.isabs(explicit) and os.path.isfile(explicit):
            return explicit
        raise GitSafeError(f"Exécutable git configuré introuvable : {explicit}")
    env = os.environ if environ is None else environ
    names = ("git.exe",) if os.name == "nt" else ("git",)
    for directory in env.get("PATH", "").split(os.pathsep):
        if not directory or not os.path.isabs(directory):
            continue
        for name in names:
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    fallbacks = (
        [r"C:\Program Files\Git\cmd\git.exe", r"C:\Program Files (x86)\Git\cmd\git.exe",
         os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\cmd\git.exe")]
        if os.name == "nt"
        else ["/opt/homebrew/bin/git", "/usr/local/bin/git", "/usr/bin/git"]
    )
    for candidate in fallbacks:
        if os.path.isfile(candidate):
            return candidate
    raise GitSafeError("git est introuvable sur cette machine. Installez Git puis redémarrez Claude.")


def build_env(base: dict[str, str] | None = None) -> dict[str, str]:
    """Environnement propre : variables GIT_* retirées sauf auth SSH ; jamais de prompt."""
    src = os.environ if base is None else base
    env = {}
    for key, value in src.items():
        upper = key.upper()
        if upper.startswith("GIT_") and upper not in _KEEP_GIT_VARS:
            continue
        env[key] = value
    env.update({
        "GIT_TERMINAL_PROMPT": "0",   # jamais de blocage sur une demande de mot de passe
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_PAGER": "cat",
        "PAGER": "cat",
        "GIT_MERGE_AUTOEDIT": "no",
        "GCM_INTERACTIVE": env.get("GCM_INTERACTIVE", "auto"),
    })
    return env


class GitRunner:
    def __init__(self, config: Config):
        self.config = config
        self.remote = validate_remote_name(config.remote)
        self.git = find_git(config.git_executable)
        self.root = self._check_repo(config.repo_path)
        self.hooks_dir = tempfile.mkdtemp(prefix="git-safe-nohooks-")
        atexit.register(shutil.rmtree, self.hooks_dir, True)

    # ------------------------------------------------------------ vérification
    def _check_repo(self, repo_path: str) -> str:
        if not repo_path:
            raise GitSafeError("Configuration incomplète : « repo_path » n'est pas renseigné.")
        if not os.path.isabs(repo_path):
            raise GitSafeError("« repo_path » doit être un chemin absolu.")
        if not os.path.isdir(repo_path):
            raise GitSafeError(f"Le dossier du dépôt n'existe pas : {repo_path}")
        root = os.path.realpath(repo_path)
        # Appel minimal, avant que hooks_dir n'existe : rev-parse n'exécute aucun hook.
        res = self._raw(
            [self.git, "--no-pager", "-c", "core.fsmonitor=false", "rev-parse", "--show-toplevel"],
            root, DEFAULT_TIMEOUT,
        )
        if res.returncode != 0:
            raise GitSafeError(f"« {repo_path} » n'est pas un dépôt git : {res.stderr.strip()}")
        top = os.path.realpath(res.stdout.strip())
        if os.path.normcase(top) != os.path.normcase(root):
            raise GitSafeError(
                f"« repo_path » doit être la RACINE du dépôt (racine détectée : {top})."
            )
        return root

    # ---------------------------------------------------------------- exécution
    def _base_cmd(self) -> list[str]:
        hooks = self.hooks_dir.replace("\\", "/")
        return [
            self.git, "--no-pager", "--literal-pathspecs",
            "-c", f"core.hooksPath={hooks}",     # hooks neutralisés (dossier vide)
            "-c", "core.fsmonitor=false",
            "-c", "protocol.ext.allow=never",
            "-c", "core.quotePath=false",
            "-c", "color.ui=false",
            "-c", "submodule.recurse=false",
            "-c", "push.recurseSubmodules=no",
            "-c", "fetch.recurseSubmodules=false",
            "-c", "core.pager=cat",
        ]

    @staticmethod
    def _check_args(sub: str, args: list[str]) -> None:
        if sub in FORBIDDEN_SUBCOMMANDS or sub not in ALLOWED_SUBCOMMANDS:
            raise SecurityRefusal(f"Sous-commande git interdite : {sub}")
        for a in args:
            if not isinstance(a, str) or "\x00" in a:
                raise SecurityRefusal("Argument git invalide.")
            if a in _ALWAYS_FORBIDDEN_ARGS or any(a.startswith(f + "=") for f in _ALWAYS_FORBIDDEN_ARGS):
                raise SecurityRefusal(f"Option git interdite : {a}")
        if sub == "remote" and args[:1] != ["get-url"]:
            raise SecurityRefusal("Seul « git remote get-url » est autorisé.")
        if sub == "rm" and "--cached" not in args:
            raise SecurityRefusal("« git rm » n'est autorisé qu'avec --cached.")
        if sub == "restore" and "--staged" not in args or sub == "restore" and "--worktree" in args:
            raise SecurityRefusal("« git restore » n'est autorisé qu'avec --staged.")
        if sub == "push":
            for a in args:
                if a in _PUSH_FORBIDDEN_ARGS or a.split("=", 1)[0] in _PUSH_FORBIDDEN_ARGS:
                    raise SecurityRefusal(f"Option de push interdite : {a}")
                if a.startswith("+") or (":" in a and a.startswith(":")):
                    raise SecurityRefusal("Refspec de push forcé ou de suppression interdit.")
        if sub == "pull" and "--ff-only" not in args:
            raise SecurityRefusal("« git pull » n'est autorisé qu'en --ff-only.")

    @staticmethod
    def _raw(cmd: list[str], cwd: str, timeout: int, input_text: str | None = None) -> GitResult:
        kwargs: dict = {}
        if input_text is not None:
            kwargs["input"] = input_text.encode("utf-8")
        else:
            # stdin du serveur = canal MCP : git ne doit JAMAIS le lire.
            kwargs["stdin"] = subprocess.DEVNULL
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.run(
                cmd,
                cwd=cwd,
                env=build_env(),
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                **kwargs,
            )
        except subprocess.TimeoutExpired:
            sub = next((c for c in cmd[1:] if not c.startswith("-") and "=" not in c), "git")
            raise GitSafeError(f"git {sub} a dépassé le délai de {timeout} s et a été interrompu.")
        except FileNotFoundError:
            raise GitSafeError("git est introuvable sur cette machine.")
        except OSError as exc:
            raise GitSafeError(f"Impossible de lancer git : {exc.strerror or exc}")
        return GitResult(
            proc.returncode,
            proc.stdout.decode("utf-8", errors="replace"),
            proc.stderr.decode("utf-8", errors="replace"),
        )

    def run(
        self,
        sub: str,
        args: list[str] | None = None,
        *,
        timeout: int = DEFAULT_TIMEOUT,
        input_text: str | None = None,
        check: bool = True,
    ) -> GitResult:
        args = list(args or [])
        self._check_args(sub, args)
        res = self._raw(self._base_cmd() + [sub] + args, self.root, timeout, input_text)
        res.stdout = redact(res.stdout)
        res.stderr = redact(res.stderr)
        if check and res.returncode != 0:
            detail = (res.stderr.strip() or res.stdout.strip() or f"code {res.returncode}")
            raise GitSafeError(f"git {sub} a échoué :\n{detail}")
        return res


def log_stderr(message: str) -> None:
    """Journal côté Claude Desktop (stderr), jamais renvoyé à Claude."""
    try:
        sys.stderr.write(f"[git-safe] {message}\n")
        sys.stderr.flush()
    except Exception:
        pass
