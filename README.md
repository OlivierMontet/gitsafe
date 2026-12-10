# git-safe : extension Claude Desktop

Serveur MCP local qui permet à Claude de manipuler **un seul dépôt git** sur votre
machine : consulter l'historique, voir les diffs, indexer, committer, récupérer et pousser.
Claude n'exécute **que** des opérations git précises, via des outils typés.
Il n'a **jamais** accès à un shell, et ne peut fournir aucune option git.

Le serveur est écrit en Python et n'utilise **que la bibliothèque standard**. Il n'y a
rien à installer avec pip ni de code compilé dans le bundle : le même `.mcpb` (18 Ko)
fonctionne sous Windows et macOS.

---

## 1. Prérequis

| | Windows | macOS |
|---|---|---|
| Claude Desktop | version récente (extensions .mcpb) | idem |
| Python | 3.10 ou plus, depuis python.org, avec la case **« Add python.exe to PATH »** cochée | 3.10 ou plus (python.org ou `brew install python`) : commande `python3` |
| Git | Git for Windows 2.28 ou plus | Git 2.28 ou plus (Xcode Command Line Tools ou Homebrew) |

git est cherché par chemin absolu : d'abord dans le `PATH`, puis dans les emplacements
habituels (`C:\Program Files\Git\cmd`, `/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin`).

## 2. Installation

1. Récupérez `git-safe-1.0.0.mcpb` (ou construisez-le, voir §7).
2. Double-cliquez sur le fichier. Vous pouvez aussi passer par Claude Desktop :
   **Paramètres → Extensions → Paramètres avancés → Installer une extension…**
3. Renseignez la configuration (§3), puis activez l'extension.

## 3. Configuration

| Paramètre | Obligatoire | Défaut | Rôle |
|---|---|---|---|
| `repo_path` | oui | (aucun) | Chemin absolu de la **racine** du dépôt autorisé. Tout le reste du disque est hors de portée. |
| `remote` | non | `origin` | Remote utilisé par `git_pull` et `git_push`. |
| `protected_branches` | non | `main,master` | Branches sur lesquelles le push direct est interdit (séparées par des virgules). |
| `allow_push_protected` | non | décoché | Lève l'interdiction précédente. Déconseillé. |

La configuration ne contient **aucun identifiant ni jeton**, et le code non plus.

## 4. Authentification : quelle méthode choisir ?

git-safe ne gère aucun secret. Il s'appuie sur **votre configuration git existante**.
Si `git push` fonctionne dans un terminal, il fonctionnera ici (à condition qu'aucune
saisie interactive ne soit nécessaire, voir plus bas).

### Recommandé : clé SSH de déploiement (deploy key), limitée au dépôt
1. Générez une clé dédiée :
   `ssh-keygen -t ed25519 -f ~/.ssh/git-safe_depot -C "git-safe"`
2. Sur GitHub, ouvrez *Settings → Deploy keys → Add deploy key* et cochez **Allow write access**.
   Sur GitLab, ouvrez *Settings → Repository → Deploy keys* et cochez **Grant write permissions**.
3. Associez la clé à l'hôte dans `~/.ssh/config` (un alias par dépôt) :
   ```
   Host github-depot
       HostName github.com
       User git
       IdentityFile ~/.ssh/git-safe_depot
       IdentitiesOnly yes
   ```
   Réglez ensuite le remote : `git remote set-url origin git@github-depot:organisation/depot.git`
   (dans un terminal, git-safe refuse de modifier les remotes).
4. Si la clé a une phrase de passe, chargez-la dans un agent : le service **OpenSSH
   Authentication Agent** sous Windows, ou `ssh-add --apple-use-keychain` sous macOS.
   git-safe ne peut pas afficher de demande de phrase de passe.

Une deploy key ne donne accès **qu'à ce dépôt**. Si elle fuit, les dégâts restent limités.

### Alternative : jeton « fine-grained » limité au dépôt (HTTPS)
- Côté GitHub : *Settings → Developer settings → Fine-grained tokens*. Choisissez
  **Only select repositories** avec ce seul dépôt, la permission *Contents : Read and write*
  et une date d'expiration courte.
- Stockez le jeton dans le **gestionnaire d'identifiants du système** : Git Credential
  Manager sous Windows (installé avec Git for Windows), `osxkeychain` sous macOS.
  Faites un premier `git push` dans un terminal pour l'enregistrer.
- **Ne mettez jamais le jeton dans l'URL** (`https://user:jeton@…`). git-safe le détecte,
  refuse push et pull, et ne l'affiche jamais (il est masqué en `***`).

### Indispensable dans les deux cas : protection de branche côté serveur
La protection locale de git-safe est une ceinture. Les bretelles se trouvent sur le serveur :
- **GitHub** : *Settings → Branches → Add rule* (ou *Rulesets*) sur `main`. Activez
  « Require a pull request before merging » et interdisez les force-push et la suppression.
- **GitLab** : *Settings → Repository → Protected branches*. Réglez « Allowed to push » sur
  *No one* et laissez « Allowed to force push » désactivé.

Ainsi, même un client mal configuré ne peut pas écraser `main`.

## 5. Outils exposés

Les outils de lecture sont annotés `readOnlyHint: true`. Les outils d'écriture sont
annotés `destructiveHint: true`, ce qui pousse Claude Desktop à demander votre confirmation.

| Outil | Type | Ce qu'il fait |
|---|---|---|
| `git_status()` | lecture | branche courante et fichiers modifiés |
| `git_log(max_count=20, path, branch)` | lecture | derniers commits (200 au maximum) |
| `git_show(commit)` | lecture | détail d'un commit (hash ou référence simple) |
| `git_diff(staged=False, path, target)` | lecture | diff de l'arbre, de l'index ou par rapport à une cible |
| `git_branch_list()` | lecture | branches locales et distantes |
| `git_remote_status()` | lecture (réseau) | avance/retard par rapport au remote (`ls-remote` en lecture seule) |
| `git_add(paths)` | écriture | indexe des fichiers, refuse les fichiers sensibles |
| `git_reset_paths(paths)` | écriture | désindexe sans toucher aux fichiers (jamais `--hard`) |
| `git_commit(message)` | écriture | commit des fichiers indexés, message obligatoire |
| `git_checkout_branch(name, create=False)` | écriture | change de branche ou en crée une |
| `git_pull()` | écriture (réseau) | `--ff-only` uniquement |
| `git_push()` | écriture (réseau) | branche courante vers le remote, jamais `--force` |

Il n'existe **pas** d'outil git générique.

## 6. Protections (toutes couvertes par des tests)

1. **Exécution** : `subprocess` reçoit une liste d'arguments, avec `shell=False`,
   `cwd=repo_path` et un délai maximal (30 s, 120 s pour le réseau). L'entrée standard
   de git est fermée, car c'est le canal MCP. Sous Windows, aucune console ne s'ouvre.
2. **Arguments** : Claude ne fournit que des valeurs. Toute valeur commençant par `-`
   est rejetée, et `--` précède systématiquement les chemins. `--literal-pathspecs`
   désactive la « magie » des pathspecs (`:(top)`, jokers). `--end-of-options` précède les références.
3. **Chemins** : chaque chemin est résolu (`realpath`). Le serveur refuse `../`, les
   chemins absolus externes, les liens symboliques qui sortent du dépôt, le dossier
   `.git` et les flux NTFS (`:`).
4. **Branches et références** : validées par une regex stricte, puis par
   `git check-ref-format --branch`. Les références sont résolues en hash avec
   `rev-parse --verify` avant usage.
5. **Options forcées sur chaque appel** :
   - `-c core.hooksPath=<dossier vide créé par le serveur>` : les hooks du dépôt **et**
     un `core.hooksPath` malveillant sont neutralisés ;
   - `-c core.fsmonitor=false`, `-c protocol.ext.allow=never` ;
   - pas de sous-modules, pas de pager ;
   - `--no-verify` sur commit et push ;
   - `--no-ext-diff --no-textconv` sur diff, show et log.
6. **Environnement** : toutes les variables `GIT_*` héritées sont retirées (`GIT_DIR`,
   `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`, …), sauf `GIT_SSH` et `GIT_SSH_COMMAND`.
   `SSH_AUTH_SOCK`, `HOME` et `USERPROFILE` sont conservées. `GIT_TERMINAL_PROMPT=0` est imposé.
7. **Push** : jamais `--force`. Le refspec est explicite (`refs/heads/X:refs/heads/X`).
   Les branches protégées sont refusées (sans tenir compte de la casse). Le push est aussi
   refusé si l'URL du remote, ou son `pushurl`, contient un mot de passe ou un jeton
   (`user:token@`, `ghp_…@`, `glpat-…`). Les secrets sont masqués dans toutes les sorties.
8. **Fichiers sensibles** (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*`, `*.p12`,
   `*.pfx`, `credentials*.json`, …). Ils sont vérifiés à plusieurs endroits :
   - `git_add` les refuse, y compris lorsqu'ils se trouvent **dans un dossier** ajouté ;
   - `git_commit` les refuse s'ils ont été indexés par un autre moyen ;
   - `git_push` les refuse s'ils apparaissent dans **un des commits à pousser**, même
     s'ils ont été supprimés ensuite.
9. **Sorties** : `log`, `diff` et `show` sont tronqués à 50 000 caractères, avec la
   mention `[tronqué]`. Les erreurs sont en français et ne contiennent jamais de pile Python.
10. **Interdits dans tous les cas** : une liste blanche des sous-commandes est vérifiée
    dans le runner lui-même. Sont exclus : `config`, `remote add/set-url`, `reset`
    (donc `--hard`), `clean`, `rebase`, `filter-branch`, `gc`, `submodule`, `stash`, `tag`,
    les alias, `-c`, `--exec-path`, `--git-dir`, `--upload-pack`…

### Limites connues (à lire)
- **La config du dépôt (`.git/config`) reste celle de l'utilisateur**, et git-safe ne
  peut pas la modifier. Si **un autre** outil donne à Claude le droit d'écrire dans
  `.git/`, par exemple un serveur MCP « filesystem » pointé sur le même dossier,
  certaines garanties s'affaiblissent (filtres `clean/smudge`, `core.sshCommand`…).
  N'autorisez pas ce dossier ailleurs.
- git-safe contrôle **comment** git est appelé, pas **ce que** contient le code committé.
  Relisez les diffs avant de valider.
- La détection de fichiers sensibles repose sur leur **nom**. Un secret collé dans un
  fichier `config.py` ne sera pas détecté. Un scanner de secrets côté serveur (GitHub
  secret scanning / push protection) est complémentaire.
- Pour pousser sur une branche existante en retard, le serveur n'utilise jamais la force.
  Faites `git_pull` (fast-forward) ou réglez la divergence vous-même.

## 7. Développement

```bash
python -m pip install pytest
python -m pytest -v                       # fonctionnels, attaques et protocole MCP
python scripts/build_mcpb.py              # → dist/git-safe-1.0.0.mcpb (Python seul)
python scripts/build_mcpb.py --official   # validation et empaquetage via npx @anthropic-ai/mcpb
```

Les tests créent un dépôt temporaire et un remote **bare** local, sans aucun accès
réseau. La CI GitHub Actions (`.github/workflows/ci.yml`) lance la suite sous Windows,
macOS et Linux, avec Python 3.10 et 3.13. Elle construit ensuite le `.mcpb` avec l'outil
officiel et le publie en artefact.

Pour tester le serveur hors de Claude Desktop :
```bash
GIT_SAFE_REPO_PATH=/chemin/du/depot python server/main.py   # parle MCP sur stdin/stdout
```

### Structure
```
manifest.json            manifest MCPB (v0.3), user_config → variables GIT_SAFE_*
server/main.py           point d'entrée de l'extension
src/git_safe/
  config.py              lecture de la configuration
  validators.py          chemins, branches, refs, messages, fichiers sensibles, secrets
  runner.py              exécution durcie de git (liste blanche, options, environnement)
  tools.py               les 12 outils et leurs annotations
  server.py              protocole MCP stdio (JSON-RPC 2.0), sans dépendance
tests/                   test_functional, test_attacks, test_mcp_protocol
scripts/build_mcpb.py    construction du .mcpb
```

Le serveur s'inspire de `mcp-server-git` (modelcontextprotocol/servers). Il ajoute
`push`, `pull --ff-only` et `remote_status`, et n'appelle plus git via GitPython mais
via un runner durci.
