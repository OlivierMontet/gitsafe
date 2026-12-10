"""Mode multi-dépôts : espace de travail, forges autorisées, clone, lecture de fichiers."""

import base64
import os

import pytest

from conftest import git, make
from git_safe import forges as forges_mod
from git_safe.errors import GitSafeError, SecurityRefusal
from git_safe.forges import Forge, forge_for_url, parse_forge, parse_forges, parse_remote_url
from git_safe.runner import build_env
from git_safe.tools import GitSafe
from git_safe.validators import redact

TOKEN = "tok_secret_0123456789abcdef"


# ------------------------------------------------------------ configuration
def test_parse_forges():
    fs = parse_forges("github:OlivierMontet, gitea:git.example.fr ; gitlab:gitlab.com/grp/sub\n"
                      "github:ghe.corp.fr:8443/org")
    assert fs[0] == Forge("github", "github.com", "OlivierMontet")
    assert fs[1] == Forge("gitea", "git.example.fr", None)
    assert fs[2] == Forge("gitlab", "gitlab.com", "grp/sub")
    assert fs[3] == Forge("github", "ghe.corp.fr:8443", "org")
    assert fs[3].api_base() == "https://ghe.corp.fr:8443/api/v3"
    assert parse_forge("gitea:https://Git.Example.fr/").host == "git.example.fr"


@pytest.mark.parametrize("bad", ["svn:x.fr", "github", "gitea:", "gitea:bad_host!", "gitlab:h.fr/../x",
                                 "gitlab:h.fr/-opt"])
def test_parse_forge_refuses(bad):
    with pytest.raises(GitSafeError):
        parse_forge(bad)


@pytest.mark.parametrize("url,expected", [
    ("https://github.com/Org/Repo.git", ("https", "github.com", "Org/Repo")),
    ("https://git.fr:8443/a/b/c", ("https", "git.fr:8443", "a/b/c")),
    ("git@github.com:Org/Repo.git", ("ssh", "github.com", "Org/Repo")),
    ("ssh://git@git.fr:2222/a/b.git", ("ssh", "git.fr", "a/b")),
    ("http://git.fr/a/b", ("http", "git.fr", "a/b")),
    (r"C:\depots\remote.git", ("local", "", r"C:\depots\remote.git")),
    ("/srv/git/x.git", ("local", "", "/srv/git/x.git")),
])
def test_parse_remote_url(url, expected):
    r = parse_remote_url(url)
    assert (r.scheme, r.host, r.path) == expected


def test_forge_for_url_owner_and_host_rules():
    fs = parse_forges("github:Moi, gitea:git.fr:8443, gitlab:gitlab.com/grp")
    assert forge_for_url(fs, "https://github.com/moi/x.git").kind == "github"      # casse ignorée
    assert forge_for_url(fs, "git@github.com:Moi/x.git").kind == "github"
    assert forge_for_url(fs, "https://github.com/MoiAussi/x.git") is None          # préfixe exact
    assert forge_for_url(fs, "https://github.com/autre/x.git") is None
    assert forge_for_url(fs, "https://git.fr:8443/qui/x") is not None
    assert forge_for_url(fs, "https://git.fr/qui/x") is None                       # autre port
    assert forge_for_url(fs, "ssh://git@git.fr:22/qui/x") is not None              # SSH : hôte seul
    assert forge_for_url(fs, "https://gitlab.com/grp/sous/x") is not None
    assert forge_for_url(fs, "http://github.com/Moi/x") is None                    # jamais http
    assert forge_for_url(fs, "https://evil.com/github.com/Moi/x") is None


# ------------------------------------------------------- identifiants dépôt
@pytest.mark.parametrize("bad", ["..", "../work", "work/../../x", "C:/Windows", "work/.git", ".git",
                                 "-x", "", "   ", "work\x00", ".", "a/./b"])
def test_repo_id_refused(gs, bad):
    with pytest.raises(GitSafeError):
        gs.impl.git_status(bad)


def test_unknown_repo_reports_hint(gs):
    with pytest.raises(GitSafeError, match="repo_clone"):
        gs.impl.git_status("github.com/x/inconnu")


def test_symlink_repo_escaping_workspace_refused(gs, repo, tmp_path_factory):
    outside = tmp_path_factory.mktemp("dehors")
    git(outside, "init", "-q", "-b", "main", str(outside))
    link = repo.parent / "lien"
    try:
        os.symlink(str(outside), str(link), target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("liens symboliques non disponibles sur cette machine")
    with pytest.raises(SecurityRefusal):
        gs.impl.git_status("lien")


def test_repo_list_local(gs, repo):
    out = gs.impl.repo_list_local()
    assert "- work  [main]" in out
    assert "remote.git" not in out   # dépôt bare : pas une copie de travail


# ------------------------------------------------- remotes hors forges
def test_network_refused_when_remote_not_in_forges(repo):
    gs = make(repo, allow_local_remotes=False, forges=parse_forges("github:moi"))
    gs.git_checkout_branch("feature/z", create=True)
    (repo / "z.txt").write_text("z\n", encoding="utf-8")
    gs.git_add(["z.txt"])
    gs.git_commit("z")
    for op in (gs.git_push, gs.git_pull, gs.git_fetch):
        with pytest.raises(SecurityRefusal, match="forge autorisée"):
            op()
    assert "aucune forge autorisée" in gs.git_remote_status()


def test_token_sent_only_through_env_header(repo):
    gs = make(repo, forges=parse_forges("gitea:git.example.invalid"), tokens={"gitea": TOKEN})
    git(repo, "remote", "set-url", "origin", "https://git.example.invalid/grp/depot.git")
    r = gs.impl._repo("work")
    gs.impl._prepare_network(r)
    key, value = r.extra_config[0]
    assert key == "http.https://git.example.invalid/.extraHeader"
    assert value == "Authorization: Basic " + base64.b64encode(f"oauth2:{TOKEN}".encode()).decode()
    assert not any(TOKEN in a or "Basic" in a for a in r._base_cmd())        # jamais en argument
    env = build_env({"PATH": os.environ.get("PATH", "")}, r.extra_config)
    assert env["GIT_CONFIG_COUNT"] == "1" and env["GIT_CONFIG_KEY_0"] == key
    out = gs.git_remote_status()       # hôte .invalid : injoignable, mais aucune fuite
    assert TOKEN not in out


def test_token_header_not_added_for_ssh_or_other_forge(repo):
    gs = make(repo, forges=parse_forges("gitea:git.example.invalid, github:moi"), tokens={"github": TOKEN})
    git(repo, "remote", "set-url", "origin", "git@git.example.invalid:grp/depot.git")
    r = gs.impl._repo("work")
    gs.impl._prepare_network(r)
    assert r.extra_config == []


def test_inherited_git_config_env_is_stripped():
    env = build_env({"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.sshCommand",
                     "GIT_CONFIG_VALUE_0": "evil", "PATH": ""})
    assert "GIT_CONFIG_COUNT" not in env and "GIT_CONFIG_KEY_0" not in env


def test_configured_token_is_redacted():
    from git_safe.config import Config
    GitSafe(Config(workspace="", tokens={"gitlab": TOKEN}))
    assert TOKEN not in redact(f"erreur avec {TOKEN} dedans")


# ------------------------------------------------------------------ clone
@pytest.fixture
def cloner(repo, remote, monkeypatch):
    gs = make(repo, forges=parse_forges("gitea:git.example.invalid/grp"))
    monkeypatch.setattr(GitSafe, "_clone_url", lambda self, forge, path: str(remote))
    return gs.impl


def test_clone_into_workspace(cloner, repo):
    out = cloner.repo_clone("git.example.invalid/grp/depot")
    dest = repo.parent / "git.example.invalid" / "grp" / "depot"
    assert (dest / "README.md").read_text(encoding="utf-8") == "bonjour\n"
    assert "Dépôt cloné : git.example.invalid/grp/depot" in out
    assert "## main" in cloner.git_status("git.example.invalid/grp/depot")
    assert "initial" in cloner.git_log("git.example.invalid/grp/depot")
    with pytest.raises(GitSafeError, match="existe déjà"):
        cloner.repo_clone("git.example.invalid/grp/depot")


@pytest.mark.parametrize("bad", ["git.example.invalid/autre/depot", "github.com/grp/depot",
                                 "git.example.invalid/depot", "git.example.invalid/grp/../x",
                                 "git.example.invalid/grp/-x", "../git.example.invalid/grp/x"])
def test_clone_refused_outside_allowed_forges(cloner, bad):
    with pytest.raises(GitSafeError):
        cloner.repo_clone(bad)


def test_clone_url_built_by_server():
    f = Forge("gitlab", "gitlab.com", "grp")
    assert f.clone_url("grp/x") == "https://gitlab.com/grp/x.git"
    assert f.clone_url("grp/x", "ssh") == "git@gitlab.com:grp/x.git"


# ------------------------------------------------------ lecture de fichiers
def test_repo_tree_and_read_file(gs, repo):
    (repo / "docs").mkdir()
    (repo / "docs" / "guide.md").write_text("# Guide\n", encoding="utf-8")
    (repo / "logo.bin").write_bytes(b"\x00\x01\x02" * 10)
    git(repo, "add", "docs", "logo.bin")
    git(repo, "commit", "-m", "docs")
    tree = gs.repo_tree()
    assert "README.md" in tree and "docs/guide.md" in tree
    assert gs.repo_tree(path="docs").splitlines()[1:] == ["docs/guide.md"]
    assert "bonjour" in gs.repo_read_file("README.md")
    assert "# Guide" in gs.repo_read_file("docs/guide.md")
    assert "binaire" in gs.repo_read_file("logo.bin")
    assert "bonjour" in gs.repo_read_file("README.md", ref="HEAD~1")
    with pytest.raises(GitSafeError, match="dossier"):
        gs.repo_read_file("docs")
    with pytest.raises(GitSafeError, match="n'existe pas"):
        gs.repo_read_file("absent.txt")
    with pytest.raises(GitSafeError, match="n'existe pas"):
        gs.repo_read_file("docs/guide.md", ref="HEAD~1")


@pytest.mark.parametrize("bad", ["../x", ".git/config", "-p", "README.md:x"])
def test_read_file_bad_paths_refused(gs, bad):
    with pytest.raises(GitSafeError):
        gs.repo_read_file(bad)


def test_read_sensitive_file_refused(gs, repo):
    (repo / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    git(repo, "add", ".env")
    git(repo, "commit", "-m", "secret committé hors git-safe")
    with pytest.raises(SecurityRefusal):
        gs.repo_read_file(".env")


@pytest.mark.parametrize("bad", ["--upload-pack=x", "HEAD:README.md", "a..b"])
def test_read_file_bad_refs_refused(gs, bad):
    with pytest.raises(GitSafeError):
        gs.repo_read_file("README.md", ref=bad)


# ------------------------------------------------------------ API des forges
def _fake_api(pages):
    calls = []

    def fake(url, headers):
        calls.append((url, headers))
        for prefix, (data, nxt) in pages.items():
            if url.startswith(prefix):
                return data, nxt
        raise AssertionError(f"URL inattendue : {url}")
    return fake, calls


def test_list_github_with_token(monkeypatch, gs, repo):
    git(repo, "remote", "set-url", "origin", "https://github.com/Moi/work.git")
    fake, calls = _fake_api({
        "https://api.github.com/user/repos": ([
            {"full_name": "Moi/work", "private": True, "pushed_at": "2026-12-01T00:00:00Z",
             "default_branch": "main", "description": "le projet"},
            {"full_name": "Autre/x", "private": False},
        ], None),
        "https://api.github.com/users/Moi/repos": ([{"full_name": "Moi/nouveau", "private": False,
                                                       "pushed_at": "2026-12-09T00:00:00Z"}], None),
    })
    monkeypatch.setattr(forges_mod, "http_get_json", fake)
    impl = make(repo, forges=parse_forges("github:Moi"), tokens={"github": TOKEN}).impl
    out = impl.forge_list_repos()
    assert "github.com/Moi/nouveau  [public, non cloné : repo_clone github.com/Moi/nouveau]" in out
    assert "github.com/Moi/work  [privé, local : repo=work]" in out
    assert "Autre/x" not in out
    assert calls[0][1]["Authorization"] == f"Bearer {TOKEN}"
    assert "nouveau" in impl.forge_list_repos(query="NOUV") and "work" not in impl.forge_list_repos(query="nouv")


def test_list_gitea_paginates_and_gitlab_group(monkeypatch, gs, repo):
    page1 = {"data": [{"full_name": f"org/r{i}"} for i in range(50)]}
    page2 = {"data": [{"full_name": "org/dernier"}]}
    fake, calls = _fake_api({
        "https://git.fr/api/v1/repos/search?limit=50&page=1": (page1, None),
        "https://git.fr/api/v1/repos/search?limit=50&page=2": (page2, None),
        "https://git.fr/api/v1/repos/search?limit=50&page=3": ({"data": []}, None),
        "https://gitlab.com/api/v4/groups/grp%2Fsub/projects": (
            [{"path_with_namespace": "grp/sub/p", "visibility": "internal"}], None),
    })
    monkeypatch.setattr(forges_mod, "http_get_json", fake)
    impl = make(repo, forges=parse_forges("gitea:git.fr, gitlab:gitlab.com/grp/sub"),
                tokens={"gitea": TOKEN}).impl
    out = impl.forge_list_repos()
    assert "(51 dépôt(s))" in out and "git.fr/org/dernier" in out
    assert "gitlab.com/grp/sub/p  [privé" in out
    assert calls[0][1]["Authorization"] == f"token {TOKEN}"
    assert "Authorization" not in calls[-1][1] and "PRIVATE-TOKEN" not in calls[-1][1]


def test_api_error_is_reported_without_token(monkeypatch, gs, repo):
    def boom(url, headers):
        raise GitSafeError(f"Accès refusé ({headers.get('Authorization')})")
    monkeypatch.setattr(forges_mod, "http_get_json", boom)
    out = make(repo, forges=parse_forges("github:Moi"), tokens={"github": TOKEN}).impl.forge_list_repos()
    assert "Erreur" in out and TOKEN not in out


def test_api_requires_https():
    with pytest.raises(GitSafeError, match="HTTPS"):
        forges_mod.http_get_json("http://git.fr/api/v1/x", {})


def test_github_without_token_needs_owner(gs, repo):
    out = make(repo, forges=parse_forges("github:github.com")).impl.forge_list_repos()
    assert "propriétaire" in out
