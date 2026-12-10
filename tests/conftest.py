import functools
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from git_safe.config import Config  # noqa: E402
from git_safe.tools import GitSafe  # noqa: E402


def git(cwd, *args, check=True):
    """git « brut » pour préparer les scénarios de test (hors serveur)."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    res = subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True, text=True,
                         encoding="utf-8", errors="replace")
    if check and res.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} : {res.stderr}")
    return res


def configure_identity(repo):
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "user.email", "test@example.com")
    git(repo, "config", "commit.gpgsign", "false")
    git(repo, "config", "core.autocrlf", "false")


@pytest.fixture
def remote(tmp_path):
    bare = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-b", "main", str(bare))
    return bare


@pytest.fixture
def repo(tmp_path, remote):
    work = tmp_path / "work"
    git(tmp_path, "init", "-b", "main", str(work))
    configure_identity(work)
    git(work, "remote", "add", "origin", str(remote))
    (work / "README.md").write_text("bonjour\n", encoding="utf-8")
    git(work, "add", "README.md")
    git(work, "commit", "-m", "initial")
    git(work, "push", "-u", "origin", "main")
    return work


class Bound:
    """GitSafe lié à un dépôt : gs.git_status() ⇔ impl.git_status("work")."""

    _PER_REPO = ("git_", "repo_tree", "repo_read_file", "repo_clone")

    def __init__(self, impl, rid):
        self.impl, self.rid = impl, rid

    def __getattr__(self, name):
        attr = getattr(self.impl, name)
        if name.startswith(self._PER_REPO) and name != "repo_clone":
            return functools.partial(attr, self.rid)
        return attr


def make(repo, workspace=None, **overrides):
    ws = Path(workspace) if workspace else Path(repo).parent
    overrides.setdefault("allow_local_remotes", True)
    cfg = Config(workspace=str(ws), **overrides)
    rid = os.path.relpath(str(repo), str(ws)).replace("\\", "/")
    return Bound(GitSafe(cfg), rid)


@pytest.fixture
def gs(repo):
    return make(repo)
