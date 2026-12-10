"""Scénarios nominaux : lecture, add/commit/push/pull avec un remote bare local."""

import pytest

from conftest import configure_identity, git, make
from git_safe.errors import GitSafeError


def test_status_log_show_diff(gs, repo):
    assert "## main" in gs.git_status()
    (repo / "README.md").write_text("bonjour\nmonde\n", encoding="utf-8")
    assert "+monde" in gs.git_diff()
    assert "(aucune différence)" == gs.git_diff(staged=True)
    log = gs.git_log()
    assert "initial" in log
    assert "initial" in gs.git_show("HEAD")
    assert "remotes/origin/main" in gs.git_branch_list()


def test_add_commit_push_on_feature_branch(gs, repo, remote):
    gs.git_checkout_branch("feature/x", create=True)
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("print(1)\n", encoding="utf-8")
    gs.git_add(["src/a.py"])
    assert "src/a.py" in gs.git_diff(staged=True)
    out = gs.git_commit("Ajoute a.py")
    assert "Ajoute a.py" in out
    gs.git_push()
    assert "Ajoute a.py" in git(remote, "log", "-1", "--format=%s", "feature/x").stdout
    assert "0 en avance, 0 en retard" in gs.git_remote_status()


def test_reset_paths_keeps_file(gs, repo):
    f = repo / "b.txt"
    f.write_text("x\n", encoding="utf-8")
    gs.git_add(["b.txt"])
    gs.git_reset_paths(["b.txt"])
    assert f.read_text(encoding="utf-8") == "x\n"
    assert gs.git_diff(staged=True) == "(aucune différence)"


def test_pull_fast_forward(gs, repo, remote, tmp_path):
    other = tmp_path / "other"
    git(tmp_path, "clone", str(remote), str(other))
    configure_identity(other)
    (other / "c.txt").write_text("c\n", encoding="utf-8")
    git(other, "add", "c.txt")
    git(other, "commit", "-m", "depuis ailleurs")
    git(other, "push", "origin", "main")
    gs.git_pull()
    assert (repo / "c.txt").exists()


def test_pull_refuses_non_fast_forward(gs, repo, remote, tmp_path):
    other = tmp_path / "other"
    git(tmp_path, "clone", str(remote), str(other))
    configure_identity(other)
    (other / "c.txt").write_text("c\n", encoding="utf-8")
    git(other, "add", "c.txt")
    git(other, "commit", "-m", "distant")
    git(other, "push", "origin", "main")
    (repo / "d.txt").write_text("d\n", encoding="utf-8")
    git(repo, "add", "d.txt")
    git(repo, "commit", "-m", "local")
    with pytest.raises(GitSafeError):
        gs.git_pull()
    assert "local" in git(repo, "log", "-1", "--format=%s").stdout  # rien n'a été réécrit


def test_empty_message_refused(gs, repo):
    (repo / "e.txt").write_text("e\n", encoding="utf-8")
    gs.git_add(["e.txt"])
    for msg in ("", "   \n "):
        with pytest.raises(GitSafeError):
            gs.git_commit(msg)


def test_nothing_to_commit(gs):
    with pytest.raises(GitSafeError, match="Rien à committer"):
        gs.git_commit("vide")


def test_output_truncated(gs, repo):
    (repo / "big.txt").write_text("ligne\n" * 20000, encoding="utf-8")
    gs.git_add(["big.txt"])
    out = gs.git_diff(staged=True)
    assert "[tronqué" in out
    assert len(out) < 50_200


def test_repo_path_must_be_root(repo):
    (repo / "sub").mkdir()
    with pytest.raises(GitSafeError, match="RACINE"):
        make(repo / "sub").git_status()


def test_repo_without_commit(tmp_path):
    work = tmp_path / "neuf"
    git(tmp_path, "init", "-b", "main", str(work))
    configure_identity(work)
    gs = make(work)
    assert "Aucun commit" in gs.git_log()
    (work / "f.txt").write_text("f\n", encoding="utf-8")
    gs.git_add(["f.txt"])
    gs.git_reset_paths(["f.txt"])
    gs.git_add(["f.txt"])
    assert "premier" in gs.git_commit("premier")
