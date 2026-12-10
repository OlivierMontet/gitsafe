#!/usr/bin/env python3
"""Construit dist/git-safe-<version>.mcpb (archive zip au format MCP Bundle).

Usage :
    python scripts/build_mcpb.py            # empaquetage pur Python (aucune dépendance)
    python scripts/build_mcpb.py --official # utilise en plus `npx @anthropic-ai/mcpb`
                                            # pour valider le manifest et empaqueter

Le bundle contient : manifest.json, server/main.py, server/git_safe/*.py, README.md, LICENSE.
Aucune dépendance Python à embarquer : le serveur n'utilise que la bibliothèque standard.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build" / "bundle"
DIST = ROOT / "dist"

REQUIRED_FIELDS = ("manifest_version", "name", "version", "description", "author", "server")


def check_manifest() -> dict:
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    missing = [f for f in REQUIRED_FIELDS if f not in manifest]
    if missing:
        sys.exit(f"manifest.json : champs manquants : {missing}")

    sys.path.insert(0, str(ROOT / "src"))
    from git_safe import __version__
    from git_safe.tools import TOOLS

    if manifest["version"] != __version__:
        sys.exit(f"Version incohérente : manifest {manifest['version']} / code {__version__}")
    declared = {t["name"] for t in manifest.get("tools", [])}
    real = {t.name for t in TOOLS}
    if declared != real:
        sys.exit(f"Outils du manifest différents du code : {sorted(declared ^ real)}")
    if "workspace" not in manifest.get("user_config", {}):
        sys.exit("user_config.workspace manquant")
    return manifest


def assemble() -> None:
    if BUILD.exists():
        shutil.rmtree(BUILD)
    (BUILD / "server").mkdir(parents=True)
    shutil.copy2(ROOT / "manifest.json", BUILD / "manifest.json")
    shutil.copy2(ROOT / "server" / "main.py", BUILD / "server" / "main.py")
    shutil.copytree(
        ROOT / "src" / "git_safe",
        BUILD / "server" / "git_safe",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    for name in ("README.md", "LICENSE"):
        if (ROOT / name).exists():
            shutil.copy2(ROOT / name, BUILD / name)
    if (ROOT / "icon.png").exists():
        shutil.copy2(ROOT / "icon.png", BUILD / "icon.png")


def zip_bundle(out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(BUILD.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(BUILD).as_posix())


def official(out: Path) -> None:
    npx = shutil.which("npx")
    if not npx:
        sys.exit("npx introuvable : installez Node.js ou lancez le script sans --official.")
    subprocess.run([npx, "-y", "@anthropic-ai/mcpb", "validate", str(BUILD / "manifest.json")], check=True)
    if out.exists():
        out.unlink()
    subprocess.run([npx, "-y", "@anthropic-ai/mcpb", "pack", str(BUILD), str(out)], check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--official", action="store_true", help="valider et empaqueter avec @anthropic-ai/mcpb")
    args = parser.parse_args()

    manifest = check_manifest()
    assemble()
    out = DIST / f"{manifest['name']}-{manifest['version']}.mcpb"
    if args.official:
        official(out)
    else:
        zip_bundle(out)
    print(f"Bundle créé : {out}  ({out.stat().st_size // 1024} Ko)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
