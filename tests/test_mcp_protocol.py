"""Test de bout en bout : le serveur lancé comme le ferait Claude Desktop (stdio)."""

import json
import os
import subprocess
import sys
from pathlib import Path

from git_safe.config import parse_branch_list, load_from_env
from git_safe.tools import TOOLS

ROOT = Path(__file__).resolve().parents[1]


def _rpc(proc, msg):
    proc.stdin.write((json.dumps(msg) + "\n").encode("utf-8"))
    proc.stdin.flush()
    if "id" not in msg:
        return None
    return json.loads(proc.stdout.readline().decode("utf-8"))


def test_stdio_session(repo):
    env = dict(os.environ)
    env.update({
        "GIT_SAFE_WORKSPACE": str(repo.parent),
        "GIT_SAFE_ALLOW_LOCAL_REMOTES": "true",
        "GIT_SAFE_FORGES": "github:github.com/exemple",
        "GIT_SAFE_REMOTE": "origin",
        "GIT_SAFE_PROTECTED_BRANCHES": "main,master",
        "GIT_SAFE_ALLOW_PUSH_PROTECTED": "false",
    })
    proc = subprocess.Popen(
        [sys.executable, str(ROOT / "server" / "main.py")],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
    )
    try:
        init = _rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "test", "version": "0"}}})
        assert init["result"]["protocolVersion"] == "2025-06-18"
        assert init["result"]["capabilities"]["tools"] is not None
        _rpc(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})

        tools = _rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        by_name = {t["name"]: t for t in tools}
        assert set(by_name) == {t.name for t in TOOLS}
        for name in ("git_status", "git_log", "git_show", "git_diff", "git_branch_list", "git_remote_status",
                     "repo_tree", "repo_read_file", "repo_list_local", "forge_list_repos"):
            assert by_name[name]["annotations"]["readOnlyHint"] is True
        for name, tool in by_name.items():
            if name not in ("repo_list_local", "forge_list_repos"):
                assert tool["inputSchema"]["required"][0] == "repo"
        for name in ("git_add", "git_reset_paths", "git_commit", "git_checkout_branch", "git_pull", "git_push"):
            assert by_name[name]["annotations"]["destructiveHint"] is True
            assert by_name[name]["annotations"]["readOnlyHint"] is False
        assert not any("command" in t["name"] or t["name"] == "git" for t in tools)

        st = _rpc(proc, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                         "params": {"name": "git_status", "arguments": {"repo": "work"}}})
        assert st["result"]["isError"] is False and "## main" in st["result"]["content"][0]["text"]

        bad = _rpc(proc, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                          "params": {"name": "git_log", "arguments": {"repo": "work", "branch": "--upload-pack=x"}}})
        assert bad["result"]["isError"] is True

        extra = _rpc(proc, {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                            "params": {"name": "git_status", "arguments": {"repo": "work", "args": ["-c", "x"]}}})
        assert extra["result"]["isError"] is True

        unknown = _rpc(proc, {"jsonrpc": "2.0", "id": 6, "method": "tools/call",
                              "params": {"name": "git_exec", "arguments": {}}})
        assert unknown["result"]["isError"] is True

        local = _rpc(proc, {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
                            "params": {"name": "repo_list_local", "arguments": {}}})
        assert "- work" in local["result"]["content"][0]["text"]

        escape = _rpc(proc, {"jsonrpc": "2.0", "id": 10, "method": "tools/call",
                             "params": {"name": "git_status", "arguments": {"repo": "../.."}}})
        assert escape["result"]["isError"] is True

        assert _rpc(proc, {"jsonrpc": "2.0", "id": 7, "method": "nope"})["error"]["code"] == -32601
        assert _rpc(proc, {"jsonrpc": "2.0", "id": 8, "method": "ping"})["result"] == {}
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)
        proc.stdout.close()
        proc.stderr.close()


def test_config_without_workspace_reports_clear_error():
    from git_safe.server import McpServer
    srv = McpServer(config=load_from_env({"GIT_SAFE_WORKSPACE": "${user_config.workspace}"}))
    res = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "git_status", "arguments": {"repo": "x"}}})
    assert res["result"]["isError"] and "workspace" in res["result"]["content"][0]["text"]


def test_invalid_forges_reported_at_use(tmp_path):
    from git_safe.server import McpServer
    srv = McpServer(config=load_from_env({"GIT_SAFE_WORKSPACE": str(tmp_path), "GIT_SAFE_FORGES": "svn:x"}))
    res = srv.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                      "params": {"name": "repo_list_local", "arguments": {}}})
    assert res["result"]["isError"] and "forges" in res["result"]["content"][0]["text"]


def test_parse_branch_list():
    assert parse_branch_list("main,master") == ("main", "master")
    assert parse_branch_list('["main", "develop"]') == ("main", "develop")
    assert parse_branch_list("") == ("main", "master")
