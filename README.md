# git-safe : extension Claude Desktop

Serveur MCP local qui donne à Claude un accès git **sécurisé** à tous les dépôts de vos
forges (**GitHub, GitLab, Gitea**), y compris ceux créés après l'installation :

- lister les dépôts disponibles sur les forges autorisées ;
- les cloner dans un **espace de travail** local, puis explorer leurs fichiers ;
- consulter l'historique et les diffs, indexer, committer, récupérer et pousser.

Une seule extension suffit pour tous vos dépôts. Claude n'exécute **que** des opérations
git précises, via des outils typés. Il n'a **jamais** accès à un shell et ne peut fournir
aucune option git.

Le serveur est écrit en Python et n'utilise **que la bibliothèque standard**. Il n'y a
rien à installer avec pip ni de code compilé dans le bundle : le même `.mcpb` fonctionne
sous Windows et macOS.

---

## 1. Prérequis

| | Windows | macOS |
|---|---|---|
| Claude Desktop | version récente (extensions .mcpb) | idem |
| Python | 3.10 ou plus, depuis python.org, avec la case **« Add python.exe to PATH »** cochée | 3.10 ou plus (python.org ou `brew install python`) : commande `python3` |
| Git | Git for Windows **2.31** ou plus | Git **2.31** ou plus (Xcode Command Line Tools ou Homebrew) |

git est cherché par chemin absolu : d'abord dans le `PATH`, puis dans les emplacements
habituels (`C:\Program Files\Git\cmd`, `/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin`).

## 2. Installation

1. Récupérez `git-safe-2.0.0.mcpb` (artefact de la CI GitHub Actions, ou construisez-le, voir §7).
2. Double-cliquez sur le fichier. Vous pouvez aussi passer par Claude Desktop :
   **Paramètres → Extensions → Paramètres avancés → Installer une extension…**
3. Renseignez la configuration (§3), puis activez l'extension.

## 3. Configuration

| Paramètre | Obligatoire | Défaut | Rôle |
|---|---|---|---|
| `workspace` | oui | (aucun) | Dossier racine des dépôts (ex. `C:\dev`). Claude peut manipuler **tout dépôt git qui s'y trouve** et y clone les dépôts des forges. Tout le reste du disque est hors de portée. |
| `forges` | non | (aucune) | Forges autorisées, séparées par des virgules : `type:hôte[/propriétaire]`. |
| `github_token` | non | (vide) | Jeton GitHub (voir §4). Stocké dans le trousseau du système. |
| `gitlab_token` | non | (vide) | Jeton GitLab. |
| `gitea_token` | non | (vide) | Jeton Gitea. |
| `clone_protocol` | non | `https` | `https` ou `ssh` pour les nouveaux clones. |
| `remote` | non | `origin` | Remote utilisé par `git_fetch`, `git_pull` et `git_push`. |
| `protected_branches` | non | `main,master` | Branches sur lesquelles le push direct est interdit, dans tous les dépôts. |
| `allow_push_protected` | non | décoché | Lève l'interdiction précédente. Déconseillé. |

### Forges autorisées : exemples

```
github:github.com/MonCompte, github:github.com/MonOrganisation, gitlab:gitlab.com/mon-groupe, gitea:git.mondomaine.fr
```

- `github:MonCompte` est un raccourci pour `github:github.com/MonCompte`.
- Sans propriétaire (`gitea:git.mondomaine.fr`), **tous** les dépôts visibles sur l'instance
  sont autorisés. Avec un propriétaire, seuls ceux de ce compte, de cette organisation ou
  de ce groupe (sous-groupes GitLab compris) le sont.
- Instances auto-hébergées : GitHub Enterprise (`github:ghe.entreprise.fr/org`), GitLab et
  Gitea sur n'importe quel hôte, port HTTPS compris (`gitea:git.fr:8443`).

Une forge autorisée sert à trois choses : **lister** ses dépôts, les **cloner**, et
**échanger** avec elle (`git_fetch`, `git_pull`, `git_push`, `git_remote_status`). Un dépôt
de l'espace de travail dont le remote pointe ailleurs reste lisible localement, mais tout
accès réseau lui est refusé.

### Organisation de l'espace de travail

Les dépôts clonés par Claude sont rangés en `hôte/propriétaire/nom` :

```
C:\dev\
  github.com\MonCompte\projet-a\
  git.mondomaine.fr\equipe\outil\
  ancien-projet\              ← un dépôt déjà présent : utilisable tel quel (repo = "ancien-projet")
```

Chaque outil git reçoit `repo`, le chemin du dépôt **relatif à l'espace de travail**.

## 4. Authentification

git-safe n'écrit jamais d'identifiant dans les fichiers ni dans les URL. Deux possibilités,
cumulables :

### A. Jetons dans la configuration de l'extension (recommandé pour découvrir les nouveaux dépôts)
Les champs `*_token` sont marqués **sensibles** : Claude Desktop les range dans le trousseau
du système (Gestionnaire d'identifiants Windows, Trousseau macOS). git-safe s'en sert :
- pour l'**API** de la forge (lister les dépôts, privés compris), en HTTPS uniquement et sans
  suivre de redirection ;
- pour git en **HTTPS** vers cette forge (clone, fetch, pull, push) : un en-tête
  `Authorization` est transmis à git **par l'environnement** (`GIT_CONFIG_COUNT`), limité à
  `https://<hôte-de-la-forge>/`. Il n'apparaît ni sur la ligne de commande, ni dans
  `.git/config`, ni dans les réponses (masqué en `***`).

Droits minimaux :

| Forge | Jeton | Droits |
|---|---|---|
| GitHub | *Settings → Developer settings → Fine-grained tokens* | Dépôts : *All repositories* (ou une sélection) ; **Contents : Read and write**, Metadata : Read. Expiration courte. |
| GitLab | *Preferences → Access tokens* (ou jeton de groupe) | `read_api`, `read_repository`, `write_repository` |
| Gitea | *Paramètres → Applications → Jetons d'accès* | `read:repository`, `write:repository`, `read:organization`, `read:user` |

Un jeton par type de forge : si vous déclarez deux instances Gitea, le même jeton `gitea_token`
est utilisé pour les deux.

### B. Configuration git du système
Sans jeton, git utilise vos identifiants habituels : **Git Credential Manager** (installé avec
Git for Windows), `osxkeychain` sous macOS, ou une **clé SSH** (`clone_protocol = ssh`, clé
chargée dans le service *OpenSSH Authentication Agent* sous Windows ou via
`ssh-add --apple-use-keychain` sous macOS). git-safe ne peut afficher aucune demande de
mot de passe ou de phrase de passe : faites un premier `git push` dans un terminal si besoin.

Sans jeton GitHub, `forge_list_repos` ne voit que les dépôts **publics** du propriétaire indiqué.

**Ne mettez jamais le jeton dans l'URL** (`https://user:jeton@…`). git-safe le détecte,
refuse fetch, pull et push, et ne l'affiche jamais.

### Indispensable : protection de branche côté serveur
La protection locale de git-safe est une ceinture. Les bretelles se trouvent sur le serveur :
- **GitHub** : *Settings → Branches → Add rule* (ou *Rulesets*) sur `main`. Activez
  « Require a pull request before merging » et interdisez les force-push et la suppression.
- **GitLab** : *Settings → Repository → Protected branches*. Réglez « Allowed to push » sur
  *No one* et laissez « Allowed to force push » désactivé.
- **Gitea** : *Paramètres du dépôt → Branches → Protection de branche*. Désactivez le push
  direct et le force-push sur `main`.

## 5. Outils exposés

Les outils de lecture sont annotés `readOnlyHint: true`. Les outils d'écriture sont
annotés `destructiveHint: true`, ce qui pousse Claude Desktop à demander votre confirmation.

| Outil | Type | Ce qu'il fait |
|---|---|---|
| `forge_list_repos(forge, query)` | lecture (réseau) | dépôts des forges autorisées, avec leur état local (cloné ou non) |
| `repo_list_local()` | lecture | dépôts présents dans l'espace de travail et leur branche |
| `repo_clone(repo)` | écriture (réseau) | clone `hôte/propriétaire/nom` dans l'espace de travail, sans sous-modules |
| `git_status(repo)` | lecture | branche courante et fichiers modifiés |
| `git_log(repo, max_count=20, path, branch)` | lecture | derniers commits (200 au maximum) |
| `git_show(repo, commit)` | lecture | détail d'un commit (hash ou référence simple) |
| `git_diff(repo, staged=False, path, target)` | lecture | diff de l'arbre, de l'index ou par rapport à une cible |
| `git_branch_list(repo)` | lecture | branches locales et distantes |
| `repo_tree(repo, path, ref)` | lecture | fichiers suivis (à HEAD ou à une référence) |
| `repo_read_file(repo, path, ref)` | lecture | contenu d'un fichier **committé** (1 Mo max, fichiers sensibles refusés) |
| `git_remote_status(repo)` | lecture (réseau) | avance/retard par rapport au remote (`ls-remote`) |
| `git_fetch(repo)` | écriture (réseau) | met à jour `origin/*` sans toucher aux branches locales |
| `git_add(repo, paths)` | écriture | indexe des fichiers, refuse les fichiers sensibles |
| `git_reset_paths(repo, paths)` | écriture | désindexe sans toucher aux fichiers (jamais `--hard`) |
| `git_commit(repo, message)` | écriture | commit des fichiers indexés, message obligatoire |
| `git_checkout_branch(repo, name, create=False)` | écriture | change de branche ou en crée une |
| `git_pull(repo)` | écriture (réseau) | `--ff-only` uniquement |
| `git_push(repo)` | écriture (réseau) | branche courante vers le remote, jamais `--force` |

Il n'existe **pas** d'outil git générique.

**Modifier des fichiers.** git-safe ne modifie pas le contenu des fichiers : pour que Claude
écrive du code, utilisez Claude Code dans le dossier du dépôt, ou une extension « filesystem »
limitée à un dossier de dépôt (voir les limites ci-dessous).

## 6. Protections (toutes couvertes par des tests)

1. **Exécution** : `subprocess` reçoit une liste d'arguments, avec `shell=False`,
   `cwd` = racine du dépôt et un délai maximal (30 s, 120 s pour le réseau, 15 min pour un
   clone). L'entrée standard de git est fermée, car c'est le canal MCP. Sous Windows, aucune
   console ne s'ouvre.
2. **Confinement** : `repo` est un chemin relatif validé (pas de `..`, de chemin absolu, de
   lecteur, de `.git`, d'option), résolu (`realpath`) et obligatoirement **à l'intérieur**
   de l'espace de travail, à la **racine** d'un dépôt git. Les liens symboliques qui sortent
   de l'espace de travail sont refusés et ne sont pas suivis lors du parcours.
3. **Arguments** : Claude ne fournit que des valeurs. Toute valeur commençant par `-`
   est rejetée, et `--` précède systématiquement les chemins. `--literal-pathspecs`
   désactive la « magie » des pathspecs. `--end-of-options` précède les références.
4. **Chemins dans un dépôt** : chaque chemin est résolu. Le serveur refuse `../`, les
   chemins absolus externes, les liens qui sortent du dépôt, le dossier `.git` et les flux NTFS (`:`).
5. **Branches et références** : validées par une regex stricte, puis par
   `git check-ref-format --branch`. Les références sont résolues en hash avant usage.
6. **Forges et réseau** :
   - clone uniquement depuis une forge autorisée, URL construite par le serveur
     (`https://hôte/chemin.git` ou `git@hôte:chemin.git`), destination imposée ;
   - fetch, pull, push et ls-remote uniquement si **toutes** les URL du remote (fetch et push)
     pointent vers une forge autorisée ;
   - transports limités à **HTTPS et SSH** (`protocol.allow=never`) : ni `http://`, ni `git://`,
     ni `ext::`, ni `file://` ;
   - API des forges en HTTPS uniquement, sans redirection, pagination limitée au même hôte.
7. **Options forcées sur chaque appel** :
   - `-c core.hooksPath=<dossier vide créé par le serveur>` : les hooks du dépôt (y compris
     ceux d'un dépôt fraîchement cloné) **et** un `core.hooksPath` malveillant sont neutralisés ;
   - `-c core.fsmonitor=false`, pas de sous-modules, pas de pager ;
   - `--no-verify` sur commit et push ; `--no-ext-diff --no-textconv` sur diff, show et log.
8. **Environnement** : toutes les variables `GIT_*` héritées sont retirées (`GIT_DIR`,
   `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`, …), sauf `GIT_SSH` et `GIT_SSH_COMMAND`.
   `GIT_TERMINAL_PROMPT=0` est imposé. Seul le serveur ajoute l'en-tête d'authentification.
9. **Push** : jamais `--force`. Le refspec est explicite (`refs/heads/X:refs/heads/X`).
   Les branches protégées sont refusées (sans tenir compte de la casse). Le push est aussi
   refusé si l'URL du remote contient un mot de passe ou un jeton. Les secrets (y compris les
   jetons de la configuration) sont masqués dans toutes les sorties.
10. **Fichiers sensibles** (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `id_ed25519*`, `*.p12`,
    `*.pfx`, `credentials*.json`, …) :
    - `git_add` les refuse, y compris lorsqu'ils se trouvent **dans un dossier** ajouté ;
    - `git_commit` les refuse s'ils ont été indexés par un autre moyen ;
    - `git_push` les refuse s'ils apparaissent dans **un des commits à pousser** ;
    - `repo_read_file` refuse de les lire.
11. **Sorties** : `log`, `diff`, `show` et les lectures sont tronqués à 50 000 caractères,
    avec la mention `[tronqué]`. Les erreurs sont en français et ne contiennent jamais de pile Python.
12. **Interdits dans tous les cas** : une liste blanche des sous-commandes est vérifiée
    dans le runner lui-même. Sont exclus : `config`, `remote add/set-url`, `reset`
    (donc `--hard`), `clean`, `rebase`, `filter-branch`, `gc`, `submodule`, `stash`, `tag`,
    les alias, `-c`, `--exec-path`, `--git-dir`, `--upload-pack`, `clone --template/--config`…

### Limites connues (à lire)
- **Portée** : avec une forge sans propriétaire ou un jeton large, Claude peut lire et pousser
  (hors branches protégées) sur **tous** les dépôts accessibles. Restreignez les forges au
  propriétaire utile et le jeton aux dépôts nécessaires ; gardez la protection de branche côté serveur.
- **La config de chaque dépôt (`.git/config`) reste celle de l'utilisateur**, et git-safe ne
  peut pas la modifier. Si **un autre** outil donne à Claude le droit d'écrire dans `.git/`,
  par exemple un serveur MCP « filesystem » pointé sur tout l'espace de travail, certaines
  garanties s'affaiblissent (filtres `clean/smudge`, `core.sshCommand`…). Limitez un tel outil
  au dossier d'un dépôt, en sachant qu'il atteint alors son `.git`.
- git-safe contrôle **comment** git est appelé, pas **ce que** contient le code committé.
  Relisez les diffs avant de valider.
- La détection de fichiers sensibles repose sur leur **nom**. Un secret collé dans un
  fichier `config.py` ne sera pas détecté. Activez le *secret scanning / push protection* de la forge.
- Un alias d'hôte SSH (`Host github-perso` dans `~/.ssh/config`) n'est pas reconnu comme
  `github.com` : utilisez le vrai nom d'hôte dans les remotes, ou HTTPS avec un jeton.
- Pour pousser sur une branche existante en retard, le serveur n'utilise jamais la force.
  Faites `git_pull` (fast-forward) ou réglez la divergence vous-même.

## 7. Développement

```bash
python -m pip install pytest
python -m pytest -v                       # fonctionnels, attaques, multi-dépôts, protocole MCP
python scripts/build_mcpb.py              # → dist/git-safe-2.0.0.mcpb (Python seul)
python scripts/build_mcpb.py --official   # validation et empaquetage via npx @anthropic-ai/mcpb
```

Les tests créent un espace de travail temporaire et un remote **bare** local
(`GIT_SAFE_ALLOW_LOCAL_REMOTES`, réservé aux tests), sans aucun accès réseau : l'API des
forges est simulée. La CI GitHub Actions (`.github/workflows/ci.yml`) lance la suite sous
Windows, macOS et Linux, avec Python 3.10 et 3.13, puis construit le `.mcpb` avec l'outil
officiel et le publie en artefact.

Pour tester le serveur hors de Claude Desktop :
```bash
GIT_SAFE_WORKSPACE=/chemin/espace GIT_SAFE_FORGES=github:MonCompte python server/main.py   # MCP sur stdin/stdout
```

### Structure
```
manifest.json            manifest MCPB (v0.3), user_config → variables GIT_SAFE_*
server/main.py           point d'entrée de l'extension
src/git_safe/
  config.py              lecture de la configuration
  forges.py              forges autorisées, analyse des URL, API GitHub/GitLab/Gitea
  validators.py          dépôts, chemins, branches, refs, messages, fichiers sensibles, secrets
  runner.py              exécution durcie de git (liste blanche, options, environnement)
  tools.py               les 18 outils et leurs annotations
  server.py              protocole MCP stdio (JSON-RPC 2.0), sans dépendance
tests/                   test_functional, test_attacks, test_multi_repo, test_mcp_protocol
scripts/build_mcpb.py    construction du .mcpb
```

Le serveur s'inspire de `mcp-server-git` (modelcontextprotocol/servers). Il ajoute le
multi-dépôts, les forges, `clone`, `fetch`, `push`, `pull --ff-only` et `remote_status`, et
n'appelle plus git via GitPython mais via un runner durci.
