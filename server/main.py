"""Point d'entrée de l'extension Claude Desktop (MCP Bundle)."""

import os
import sys

if sys.version_info < (3, 10):
    sys.stderr.write("[git-safe] Python 3.10 ou plus récent est requis.\n")
    sys.exit(1)

_HERE = os.path.dirname(os.path.abspath(__file__))
# Dans le bundle : server/git_safe ; dans le dépôt source : src/git_safe.
for _candidate in (_HERE, os.path.join(_HERE, os.pardir, "src")):
    if os.path.isdir(os.path.join(_candidate, "git_safe")):
        sys.path.insert(0, os.path.abspath(_candidate))
        break

from git_safe.server import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
