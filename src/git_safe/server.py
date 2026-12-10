"""Serveur MCP sur stdio (JSON-RPC 2.0, un message JSON par ligne).

Implémentation volontairement sans dépendance : rien à installer, rien de
compilé à embarquer, identique sous Windows et macOS, surface d'attaque minimale.
"""

from __future__ import annotations

import json
import sys
from typing import Any, BinaryIO

from . import __version__
from .config import Config, load_from_env
from .errors import GitSafeError
from .runner import log_stderr
from .tools import TOOLS, TOOLS_BY_NAME, GitSafe

SUPPORTED_PROTOCOLS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

INSTRUCTIONS = (
    "git-safe donne accès aux dépôts git d'un espace de travail local et des forges autorisées "
    "(GitHub, GitLab, Gitea), via des outils typés uniquement : aucune commande shell ni option git libre. "
    "Chaque outil git prend « repo », le chemin du dépôt relatif à l'espace de travail "
    "(ex. github.com/compte/projet). Pour trouver un dépôt : repo_list_local (déjà présents) ou "
    "forge_list_repos (sur les forges, y compris les nouveaux), puis repo_clone. Pour découvrir un projet : "
    "repo_tree puis repo_read_file (README d'abord). Avant git_commit ou git_push, montrez à l'utilisateur "
    "ce qui va être committé ou poussé (git_status, git_diff staged=true). Les branches protégées ne se "
    "poussent pas directement : créez une branche."
)

_TYPES = {"string": str, "boolean": bool, "array": list, "object": dict}


def _validate_args(schema: dict[str, Any], args: Any) -> dict[str, Any]:
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise GitSafeError("Les arguments doivent être un objet JSON.")
    props = schema.get("properties", {})
    unknown = set(args) - set(props)
    if unknown:
        raise GitSafeError("Argument(s) inconnu(s) : " + ", ".join(sorted(unknown)))
    for name in schema.get("required", []):
        if name not in args:
            raise GitSafeError(f"Argument obligatoire manquant : {name}")
    clean: dict[str, Any] = {}
    for name, value in args.items():
        if value is None:
            continue
        expected = props[name].get("type")
        if expected == "integer":
            ok = isinstance(value, int) and not isinstance(value, bool)
        else:
            py = _TYPES.get(expected)
            ok = py is None or isinstance(value, py)
        if not ok:
            raise GitSafeError(f"Argument « {name} » : type {expected} attendu.")
        if expected == "array":
            item_type = props[name].get("items", {}).get("type")
            if item_type == "string" and not all(isinstance(v, str) for v in value):
                raise GitSafeError(f"Argument « {name} » : liste de chaînes attendue.")
        clean[name] = value
    return clean


class McpServer:
    def __init__(self, config: Config | None = None, impl: GitSafe | None = None):
        self.impl = impl or GitSafe(config or load_from_env())

    # ------------------------------------------------------------- méthodes
    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        requested = params.get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "git-safe", "title": "Git sécurisé", "version": __version__},
            "instructions": INSTRUCTIONS,
        }

    @staticmethod
    def _tools_list() -> dict[str, Any]:
        return {
            "tools": [
                {
                    "name": t.name,
                    "title": t.title,
                    "description": t.description,
                    "inputSchema": t.schema,
                    "annotations": t.annotations(),
                }
                for t in TOOLS
            ]
        }

    def _tools_call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        spec = TOOLS_BY_NAME.get(name) if isinstance(name, str) else None
        if spec is None:
            return _tool_error(f"Outil inconnu : {name}")
        try:
            args = _validate_args(spec.schema, params.get("arguments"))
            text = spec.handler(self.impl)(**args)
            return {"content": [{"type": "text", "text": text}], "isError": False}
        except GitSafeError as exc:
            return _tool_error(str(exc))
        except Exception as exc:  # jamais de pile Python vers Claude
            log_stderr(f"erreur interne dans {name} : {type(exc).__name__}: {exc}")
            return _tool_error("Erreur interne du serveur git-safe (détails dans le journal de l'extension).")

    # ------------------------------------------------------------- dispatch
    def handle(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _rpc_error(None, -32600, "Invalid Request")
        method = msg.get("method")
        msg_id = msg.get("id")
        is_notification = "id" not in msg
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            return None if is_notification else _rpc_error(msg_id, -32602, "Invalid params")
        if not isinstance(method, str):
            # Réponse du client à une requête serveur (on n'en émet pas) : ignorer.
            return None
        if is_notification:
            return None  # notifications/initialized, notifications/cancelled…
        if method == "initialize":
            result = self._initialize(params)
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = self._tools_list()
        elif method == "tools/call":
            result = self._tools_call(params)
        elif method in ("resources/list", "prompts/list"):
            result = {"resources": []} if method == "resources/list" else {"prompts": []}
        else:
            return _rpc_error(msg_id, -32601, f"Method not found: {method}")
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def serve(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        for raw in stdin:
            line = raw.strip()
            if not line:
                continue
            try:
                msg = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                _write(stdout, _rpc_error(None, -32700, "Parse error"))
                continue
            if isinstance(msg, list):  # lot JSON-RPC
                replies = [r for r in (self.handle(m) for m in msg) if r is not None]
                if replies:
                    _write(stdout, replies)
                continue
            reply = self.handle(msg)
            if reply is not None:
                _write(stdout, reply)


def _tool_error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


def _rpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def _write(stdout: BinaryIO, payload: Any) -> None:
    stdout.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
    stdout.flush()


def main() -> int:
    # stdout est réservé au protocole : toute écriture parasite irait vers stderr.
    proto_out = sys.stdout.buffer
    sys.stdout = sys.stderr
    log_stderr(f"démarrage v{__version__}")
    try:
        McpServer().serve(sys.stdin.buffer, proto_out)
    except KeyboardInterrupt:
        pass
    return 0
