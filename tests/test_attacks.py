"""Tests d'attaque : chaque règle de sécurité de la mission est vérifiée ici."""

import os
import sys

import pytest

from conftest import git, make
from git_safe.errors import GitSafeError, SecurityRefusal
from git_safe.runner import GitRunner, build_env

TOKEN = "ghp_abcdefghijklmnopqrstuvwxyz0123456789"


# ------------------------------------------------------------- 3. chemins
@pytest.mark.parametrize("bad", [
    "../../etc/passwd",
    "..\\..\\Windows\\win.ini",
    "sub/../../outside.txt",
    os.path.abspath(os.sep + "etc" + os.sep + "passwd"),
    "-rf",
    "--all",
    ".git/config",
    ".git",
])
def test_paths_outside_repo_refused(gs, bad):
    with pytest.raises(SecurityRefusal):
        gs.git_add([bad])
    with pytest.raises(SecurityRefusal):
        gs.git_reset_paths([bad])
    with pytest.raises(SecurityRefusal):
        gs.git_diff(path=bad)
    with pytest.raises(SecurityRefusal):
        gs.git_log(path=bad)


def test_absolute_path_outside_repo_refused(gs, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("secret\n", encoding="utf-8")
    with pytest.raises(SecurityRefusal):
        gs.git_add([str(outside)])


def test_absolute_path_inside_repo_accepted(gs, repo):
    f = repo / "ok.txt"
    f.write_text("ok\n", encoding="utf-8")
    gs.git_add([str(f)])
    assert "ok.txt" in gs.git_diff(staged=True)


def test_symlink_escaping_repo_refused(gs, repo, tmp_path):
    target = tmp_path / "dehors"
    target.mkdir()
    (target / "x.txt").write_text("x\n", encoding="utf-8")
    link = repo / "lien"
    try:
        os.symlink(str(target), str(link), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("liens symboliques non disponibles sur cette machine")
    with pytest.raises(SecurityRefusal):
        gs.git_add(["lien/x.txt"])
    with pytest.raises(SecurityRefusal):
        gs.git_add(["lien"])


def test_pathspec_magic_is_literal(gs, repo):
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    # ":(top)*" serait de la « magie » pathspec : ici c'est un nom littéral inexistant.
    with pytest.raises(GitSafeError):
        gs.git_add([":(top)*"]) if os.name != "nt" else gs.git_add(["*"])
    assert gs.git_diff(staged=True) == "(aucune différence)"


# ------------------------------------------------- 2/4. options et refs
@pytest.mark.parametrize("bad", ["--upload-pack=x", "-b", "--orphan=x", "a..b", "x@{1}", "a b",
                                 "HEAD", "x.lock", "x/", "evil\nname", "$(touch pwn)", "a;rm -rf /"])
def test_branch_names_refused(gs, bad):
    with pytest.raises(SecurityRefusal):
        gs.git_checkout_branch(bad, create=True)


@pytest.mark.parametrize("bad", ["--upload-pack=x", "--output=/tmp/x", "-p", "a..b", "HEAD@{1}", "x y"])
def test_refs_refused(gs, bad):
    with pytest.raises(SecurityRefusal):
        gs.git_show(bad)
    with pytest.raises(SecurityRefusal):
        gs.git_log(branch=bad)
    with pytest.raises(SecurityRefusal):
        gs.git_diff(target=bad)


def test_commit_message_is_not_executed(gs, repo):
    sentinel = repo / "ne_pas_supprimer.txt"
    sentinel.write_text("toujours là\n", encoding="utf-8")
    gs.git_add(["ne_pas_supprimer.txt"])
    msg = "fix; rm -rf / && echo pwned > pwn.txt $(touch pwn2) `touch pwn3`"
    gs.git_commit(msg)
    assert git(repo, "log", "-1", "--format=%B").stdout.strip() == msg
    assert sentinel.exists()
    for name in ("pwn.txt", "pwn2", "pwn3"):
        assert not (repo / name).exists()


def test_commit_message_starting_with_dash_is_plain_text(gs, repo):
    (repo / "m.txt").write_text("m\n", encoding="utf-8")
    gs.git_add(["m.txt"])
    gs.git_commit("--amend")
    assert git(repo, "log", "-1", "--format=%s").stdout.strip() == "--amend"
    assert git(repo, "rev-list", "--count", "HEAD").stdout.strip() == "2"


# ------------------------------------------------------- 5. hooks
def _install_hook(hooks_dir, name, marker):
    hooks_dir.mkdir(parents=True, exist_ok=True)
    hook = hooks_dir / name
    marker_posix = str(marker).replace("\\", "/")
    hook.write_text(f"#!/bin/sh\necho pwned > '{marker_posix}'\nexit 0\n", encoding="utf-8", newline="\n")
    hook.chmod(0o755)


def test_malicious_hooks_do_not_run(gs, repo, tmp_path):
    marker = tmp_path / "hook_ran.txt"
    for name in ("pre-commit", "commit-msg", "prepare-commit-msg", "post-commit", "pre-push",
                 "post-checkout", "reference-transaction"):
        _install_hook(repo / ".git" / "hooks", name, marker)
        _install_hook(tmp_path / "evilhooks", name, marker)
    git(repo, "config", "core.hooksPath", str(tmp_path / "evilhooks"))

    # Témoin : un git « normal » exécute bien le hook (le test n'est pas vide de sens).
    (repo / "t.txt").write_text("t\n", encoding="utf-8")
    git(repo, "add", "t.txt")
    git(repo, "commit", "-m", "temoin")
    assert marker.exists(), "le hook témoin aurait dû s'exécuter"
    marker.unlink()

    gs.git_checkout_branch("feature/hooks", create=True)
    (repo / "u.txt").write_text("u\n", encoding="utf-8")
    gs.git_add(["u.txt"])
    gs.git_commit("via git-safe")
    gs.git_push()
    gs.git_status()
    assert not marker.exists(), "un hook a été exécuté par git-safe"


def test_fsmonitor_command_not_run(gs, repo, tmp_path):
    marker = tmp_path / "fsmonitor_ran.txt"
    script = tmp_path / "fsm.sh"
    script.write_text(f"#!/bin/sh\necho x > '{str(marker).replace(chr(92), '/')}'\n", encoding="utf-8",
                      newline="\n")
    script.chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(script).replace("\\", "/"))
    gs.git_status()
    gs.git_diff()
    assert not marker.exists()


# ------------------------------------------------------- 6. environnement
def test_inherited_git_env_is_stripped(monkeypatch, gs, repo, tmp_path):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "ailleurs"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.hooksPath'='/tmp/evil'")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "alias.status")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "!touch pwn")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent.sock")
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i cle")
    env = build_env()
    assert "GIT_DIR" not in env and "GIT_CONFIG_PARAMETERS" not in env and "GIT_CONFIG_COUNT" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["SSH_AUTH_SOCK"] == "/tmp/agent.sock"
    assert env["GIT_SSH_COMMAND"] == "ssh -i cle"
    assert "## main" in gs.git_status()


# ------------------------------------------------------- 7. push
def test_push_to_protected_branch_refused(gs, repo, remote):
    (repo / "p.txt").write_text("p\n", encoding="utf-8")
    gs.git_add(["p.txt"])
    gs.git_commit("sur main")
    with pytest.raises(SecurityRefusal, match="protégée"):
        gs.git_push()
    assert "sur main" not in git(remote, "log", "-1", "--format=%s", "main").stdout


def test_push_to_protected_allowed_by_option(repo, remote):
    gs = make(repo, allow_push_protected=True)
    (repo / "p.txt").write_text("p\n", encoding="utf-8")
    gs.git_add(["p.txt"])
    gs.git_commit("sur main autorisé")
    gs.git_push()
    assert "sur main autorisé" in git(remote, "log", "-1", "--format=%s", "main").stdout


def test_protected_branch_list_is_configurable(repo):
    gs = make(repo, protected_branches=("release",))
    gs.git_checkout_branch("release", create=True)
    (repo / "r.txt").write_text("r\n", encoding="utf-8")
    gs.git_add(["r.txt"])
    gs.git_commit("r")
    with pytest.raises(SecurityRefusal):
        gs.git_push()


def test_push_never_forces(gs, repo, remote, tmp_path):
    gs.git_checkout_branch("feat", create=True)
    (repo / "f1.txt").write_text("1\n", encoding="utf-8")
    gs.git_add(["f1.txt"])
    gs.git_commit("f1")
    gs.git_push()
    # Historique divergent : un push non forcé doit échouer.
    git(repo, "reset", "--hard", "HEAD~1")
    (repo / "f2.txt").write_text("2\n", encoding="utf-8")
    gs.git_add(["f2.txt"])
    gs.git_commit("f2")
    with pytest.raises(GitSafeError):
        gs.git_push()
    assert git(remote, "log", "-1", "--format=%s", "feat").stdout.strip() == "f1"


def test_remote_with_token_in_url_refused_and_masked(gs, repo):
    url = f"https://user:{TOKEN}@example.invalid/depot.git"
    git(repo, "remote", "set-url", "origin", url)
    gs.git_checkout_branch("feature/t", create=True)
    (repo / "t.txt").write_text("t\n", encoding="utf-8")
    gs.git_add(["t.txt"])
    gs.git_commit("t")
    with pytest.raises(SecurityRefusal) as exc:
        gs.git_push()
    assert TOKEN not in str(exc.value)
    with pytest.raises(SecurityRefusal):
        gs.git_pull()
    status = gs.git_remote_status()
    assert TOKEN not in status and "***" in status and "identifiants" in status
    assert TOKEN not in gs.git_branch_list()


def test_token_as_username_refused(gs, repo):
    git(repo, "remote", "set-url", "origin", f"https://{TOKEN}@example.invalid/depot.git")
    gs.git_checkout_branch("feature/u", create=True)
    with pytest.raises(SecurityRefusal):
        gs.git_push()


def test_push_url_with_token_refused(gs, repo, remote):
    git(repo, "remote", "set-url", "--push", "origin", f"https://x:{TOKEN}@example.invalid/d.git")
    gs.git_checkout_branch("feature/v", create=True)
    with pytest.raises(SecurityRefusal):
        gs.git_push()


# ------------------------------------------------- 8. fichiers sensibles
@pytest.mark.parametrize("name", [".env", ".env.local", "server.pem", "private.key", "id_rsa",
                                  "id_ed25519", "cert.p12", "cert.pfx", "credentials.json",
                                  "credentials-prod.json", "SECRET.PEM"])
def test_add_sensitive_file_refused(gs, repo, name):
    (repo / name).write_text("secret\n", encoding="utf-8")
    with pytest.raises(SecurityRefusal):
        gs.git_add([name])
    assert gs.git_diff(staged=True) == "(aucune différence)"


def test_add_directory_containing_env_refused(gs, repo):
    (repo / "conf").mkdir()
    (repo / "conf" / "ok.txt").write_text("ok\n", encoding="utf-8")
    (repo / "conf" / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    with pytest.raises(SecurityRefusal, match=".env"):
        gs.git_add(["conf"])
    with pytest.raises(SecurityRefusal):
        gs.git_add(["."])


def test_commit_refused_if_sensitive_staged_externally(gs, repo):
    (repo / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    git(repo, "add", ".env")
    with pytest.raises(SecurityRefusal):
        gs.git_commit("oups")


def test_push_refused_if_commits_contain_sensitive_file(gs, repo, remote):
    gs.git_checkout_branch("feature/s", create=True)
    (repo / "id_rsa").write_text("-----BEGIN-----\n", encoding="utf-8")
    git(repo, "add", "id_rsa")
    git(repo, "commit", "-m", "clé ajoutée hors git-safe")
    (repo / "id_rsa").unlink()
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "supprimée ensuite (mais toujours dans l'historique)")
    with pytest.raises(SecurityRefusal, match="id_rsa"):
        gs.git_push()
    assert "feature/s" not in git(remote, "branch", "--list").stdout


# ------------------------------------------------- 10. liste blanche
@pytest.mark.parametrize("sub,args", [
    ("config", ["user.name", "x"]),
    ("clean", ["-fdx"]),
    ("rebase", ["main"]),
    ("reset", ["--hard"]),
    ("gc", []),
    ("submodule", ["update"]),
    ("filter-branch", []),
    ("remote", ["add", "x", "y"]),
    ("remote", ["set-url", "origin", "y"]),
    ("push", ["--force", "origin", "main"]),
    ("push", ["origin", "+main:main"]),
    ("push", ["origin", ":main"]),
    ("push", ["--mirror"]),
    ("pull", ["origin", "main"]),
    ("status", ["-c", "core.pager=evil"]),
    ("status", ["--exec-path=/tmp"]),
    ("rm", ["-r", "src"]),
    ("restore", ["src"]),
])
def test_runner_refuses_forbidden_operations(repo, sub, args):
    from git_safe.config import Config
    runner = GitRunner(Config(workspace=str(repo.parent)), str(repo))
    with pytest.raises(SecurityRefusal):
        runner.run(sub, args)


def test_no_shell_metacharacter_interpretation(gs, repo):
    (repo / "a;b.txt").write_text("x\n", encoding="utf-8") if os.name != "nt" else None
    if os.name != "nt":
        gs.git_add(["a;b.txt"])
        assert "a;b.txt" in gs.git_diff(staged=True)


def test_errors_have_no_python_traceback(repo):
    from git_safe.server import McpServer
    srv = McpServer(impl=make(repo).impl)
    res = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "git_add",
                                 "arguments": {"repo": "work", "paths": ["../../etc/passwd"]}}})
    text = res["result"]["content"][0]["text"]
    assert res["result"]["isError"] is True
    assert "Traceback" not in text and "sort du dépôt" in text


@pytest.mark.skipif(sys.platform == "win32", reason="permissions POSIX")
def test_git_not_searched_in_relative_path(monkeypatch, tmp_path):
    from git_safe.runner import find_git
    fake = tmp_path / "git"
    fake.write_text("#!/bin/sh\necho pwned\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.chdir(tmp_path)
    found = find_git(environ={"PATH": "." + os.pathsep + os.environ.get("PATH", "")})
    assert os.path.isabs(found) and found != str(fake)
