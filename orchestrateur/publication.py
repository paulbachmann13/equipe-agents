"""Garde des commandes de l'agent Publication (seul rôle qui a un terminal).

Principe : liste blanche stricte. Une commande est refusée sauf si elle est un
appel simple à `git` ou `gh` dont chaque argument est vérifié. Le texte de la
commande est d'abord filtré pour qu'aucun mécanisme du shell (enchaînement,
redirection, substitution, jokers) ne puisse ajouter une autre action.

Le contexte (compte GitHub, visibilité, Pages, branche imposée pour une reprise)
vient de config/regles.yaml et de projets/<p>/source.json, jamais de l'agent.
"""

import re
import shlex
from dataclasses import dataclass

# Tout caractère qui ferait faire au shell autre chose qu'un appel simple.
INTERDITS = set(";&|`$<>(){}*?[]~!\\\n\r#")
NOM_BRANCHE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
NOM_DEPOT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")

GIT_LECTURE = {"status", "diff", "log", "show", "rev-parse"}
GIT_SOUS_COMMANDES = GIT_LECTURE | {"add", "commit", "init", "branch", "switch", "remote", "push"}


@dataclass
class Contexte:
    compte: str                  # propriétaire GitHub autorisé
    visibilite: str = "private"  # private | public
    pages: bool = False          # activation de GitHub Pages permise
    branche: str | None = None   # reprise : seule branche où pousser (jamais main)
    depot: str | None = None     # reprise : « compte/nom » d'origin, seule cible d'une pull request


def verifier(commande: str, ctx: Contexte) -> str | None:
    """None si la commande est permise, sinon la raison du refus."""
    if ctx.pages and commande_pages(commande, ctx):
        return None
    if not commande.strip():
        return "commande vide"
    if INTERDITS & set(commande):
        return ("caractère spécial interdit (" + "".join(sorted(INTERDITS & set(commande))).strip()
                + ") : une seule commande git ou gh, message de commit sans caractères spéciaux")
    try:
        mots = shlex.split(commande)
    except ValueError as e:
        return f"commande illisible : {e}"
    if not mots:
        return "commande vide"
    if mots[0] == "git":
        return verifier_git(mots[1:], ctx)
    if mots[0] == "gh":
        return verifier_gh(mots[1:], ctx)
    return "seules les commandes git et gh sont permises"


def commande_pages(commande: str, ctx: Contexte) -> bool:
    """Seule forme acceptée pour activer GitHub Pages (branche main, racine ou docs/)."""
    motif = (rf'gh api -X POST repos/{re.escape(ctx.compte)}/[A-Za-z0-9._-]+/pages '
             r'-f "source\[branch\]=main"( -f "source\[path\]=/(docs)?")?')
    return re.fullmatch(motif, commande.strip()) is not None


def option_courte(a: str, lettre: str) -> bool:
    """-f, mais aussi -Af ou -vf (options courtes groupées)."""
    return a.startswith("-") and not a.startswith("--") and lettre in a[1:]


# Options longues interdites ; git accepte leurs abréviations (--for pour --force) : on les refuse aussi.
OPTIONS_INTERDITES = ("--output", "--ext-diff", "--exec", "--upload-pack", "--receive-pack",
                      "--no-index", "--pathspec-from-file", "--textconv", "--help", "--force")
ADD_PERMIS = {"-A", "--all", "-u", "--update", "-v", "--verbose", "-n", "--dry-run", "--"}


def option_interdite(a: str) -> bool:
    if not a.startswith("--") or a == "--":
        return False
    nom = a.split("=", 1)[0]
    return any(nom.startswith(o) or (len(nom) >= 4 and o.startswith(nom)) for o in OPTIONS_INTERDITES)


def chemin_exterieur(a: str) -> bool:
    return a.startswith("/") or a.startswith("../") or "/../" in a or a == ".."


def verifier_git(args: list[str], ctx: Contexte) -> str | None:
    if not args:
        return "sous-commande git manquante"
    sous, reste = args[0], args[1:]
    if sous not in GIT_SOUS_COMMANDES:
        return (f"git {sous} interdit (options globales comme -C ou -c comprises) ; "
                f"permis : {', '.join(sorted(GIT_SOUS_COMMANDES))}")
    if any(option_interdite(a) or a == "-h" for a in reste):
        return "option interdite (ou abréviation d'une option interdite)"

    if sous in GIT_LECTURE:
        if any(a == "--no-index" or chemin_exterieur(a) for a in reste):
            return "lecture limitée au dépôt du projet (pas de --no-index ni de chemin extérieur)"
        return None
    if sous == "switch":
        if (len(reste) == 1 and NOM_BRANCHE.match(reste[0])) or (len(reste) == 2 and reste[0] == "-c" and NOM_BRANCHE.match(reste[1])):
            return None
        return "git switch <branche> ou git switch -c <branche> seulement"
    if sous == "add":
        for a in reste:
            if (a.startswith("-") and a not in ADD_PERMIS) or chemin_exterieur(a):
                return f"git add : option {a} interdite (permis : -A, -u, -v, -n) ou chemin extérieur"
        return None
    if sous == "commit":
        i = 0
        while i < len(reste):
            if reste[i] == "-m" and i + 1 < len(reste):
                i += 2
            elif reste[i] in ("-a", "--allow-empty"):
                i += 1
            else:
                return "git commit : seulement -m \"message\" (et -a) ; pas de -F, --amend ni modèle"
        return None if "-m" in reste else "git commit : message obligatoire (-m)"
    if sous == "init":
        return None if reste in ([], ["-b", "main"]) else "seulement « git init » ou « git init -b main »"
    if sous == "branch":
        if reste in ([], ["-a"], ["--show-current"], ["-v"]) or (reste[:1] == ["-M"] and len(reste) == 2 and NOM_BRANCHE.match(reste[1])):
            return None
        return "git branch : lecture ou renommage (-M) seulement, pas de suppression"
    if sous == "remote":
        return verifier_remote(reste, ctx)
    if sous == "push":
        return verifier_push(reste, ctx)
    return "refusé"


def verifier_remote(reste: list[str], ctx: Contexte) -> str | None:
    if reste in ([], ["-v"], ["get-url", "origin"]):
        return None
    if reste[:2] == ["add", "origin"] and len(reste) == 3:
        if ctx.branche:
            return "reprise d'un projet : le dépôt d'origine est déjà configuré"
        url = reste[2]
        c = re.escape(ctx.compte)
        if re.fullmatch(rf"(https://github\.com/|git@github\.com:){c}/[A-Za-z0-9._-]+?(\.git)?", url):
            return None
        return f"dépôt distant hors du compte {ctx.compte}"
    return "git remote : -v, get-url origin ou add origin <dépôt du compte> seulement"


def verifier_push(reste: list[str], ctx: Contexte) -> str | None:
    options = [a for a in reste if a.startswith("-")]
    positions = [a for a in reste if not a.startswith("-")]
    if any(o not in ("-u", "--set-upstream") for o in options):
        return "git push : seule l'option -u est permise (jamais --force ni --delete)"
    if len(positions) != 2 or positions[0] != "origin":
        return "git push : forme attendue « git push -u origin <branche> »"
    branche = positions[1]
    if not NOM_BRANCHE.match(branche) or ".." in branche:
        return "nom de branche invalide (pas de « : », « + » ni « .. »)"
    if ctx.branche:
        if branche != ctx.branche:
            return f"reprise d'un projet : on ne pousse que sur la branche {ctx.branche}"
    elif branche != "main" and not branche.startswith("equipe/"):
        return "nouveau projet : on pousse sur main ou sur une branche equipe/…"
    return None


def verifier_pr(args: list[str], ctx: Contexte) -> str | None:
    """Pull request de la branche de travail (reprise seulement). Ouvrir, jamais fusionner :
    L’utilisateur relit et clique lui-même sur Merge (décision du 4 déc. 2026)."""
    if args in (["list"], ["view"], ["status"]):  # lecture, sans option (--web ouvrirait un navigateur)
        return None
    if args[:1] != ["create"]:
        return "gh pr : seulement « create », « view », « list » ou « status » (jamais merge, close ni edit)"
    if not ctx.branche:
        return "gh pr create : seulement pour la reprise d'un projet (branche de travail)"
    if not ctx.depot or ctx.depot.split("/")[0] != ctx.compte:
        return f"gh pr create : dépôt d'origine hors du compte {ctx.compte} ou inconnu"
    # Options séparées de leur valeur, formes longues seulement : pas de --body-file (lirait un
    # fichier), --repo, --web, --assignee/--reviewer (notifieraient d'autres personnes), --fill.
    permis = {"--repo", "--head", "--base", "--title", "--body"}
    vues: dict[str, str] = {}
    reste, i = args[1:], 0
    while i < len(reste):
        a = reste[i]
        if a == "--draft":
            vues[a] = ""
            i += 1
        elif a in permis and a not in vues and i + 1 < len(reste) and not reste[i + 1].startswith("-"):
            vues[a] = reste[i + 1]
            i += 2
        else:
            return ("gh pr create : forme attendue « gh pr create --repo <dépôt> --head <branche de travail> "
                    "--base main --title \"titre\" --body \"description\" » (--draft permis, rien d'autre)")
    if vues.get("--repo") != ctx.depot:  # sinon gh choisirait peut-être le dépôt parent d'un fork
        return f"gh pr create : --repo {ctx.depot} obligatoire"
    if vues.get("--head") != ctx.branche:
        return f"gh pr create : --head {ctx.branche} obligatoire"
    base = vues.get("--base", "")
    if base not in ("main", "master"):
        return "gh pr create : --base main (ou master) obligatoire"
    if not vues.get("--title", "").strip() or "--body" not in vues:
        return "gh pr create : --title et --body obligatoires"
    if "@" in vues["--title"] + vues["--body"]:  # une mention notifierait quelqu'un
        return "gh pr create : pas de @ dans le titre ni la description"
    return None


def verifier_gh(args: list[str], ctx: Contexte) -> str | None:
    if args[:1] == ["pr"]:
        return verifier_pr(args[1:], ctx)
    if args[:2] == ["repo", "view"]:
        if len(args) == 2:
            return None
        if len(args) == 3 and re.fullmatch(rf"{re.escape(ctx.compte)}/[A-Za-z0-9._-]+", args[2]):
            return None
        return f"gh repo view : dépôt du compte {ctx.compte} seulement"
    if args[:2] != ["repo", "create"]:
        return "gh : seulement « gh repo create », « gh repo view » et « gh pr create/view/list/status »"
    if ctx.branche:
        return "reprise d'un projet : pas de nouveau dépôt, on pousse sur la branche dédiée"
    reste = args[2:]
    if not reste or reste[0].startswith("-"):
        return "gh repo create : nom du dépôt attendu en premier"
    proprio, _, nom = reste[0].partition("/")
    if proprio != ctx.compte or not nom:
        return f"gh repo create : nom complet attendu, {ctx.compte}/<nom>"
    if not NOM_DEPOT.match(nom):
        return "nom de dépôt invalide"
    visibilite = f"--{ctx.visibilite}"
    vue = False  # la visibilité doit être une option à part entière (pas la valeur de -d)
    permis_seuls = {visibilite, "--disable-wiki", "--disable-issues"}
    permis_avec_valeur = {"--source": {"."}, "--remote": {"origin"}, "--description": None, "-d": None}
    i = 1
    while i < len(reste):
        a = reste[i]
        if a in permis_seuls:
            vue = vue or a == visibilite
            i += 1
        elif a in permis_avec_valeur and i + 1 < len(reste):
            valeurs = permis_avec_valeur[a]
            if valeurs is not None and reste[i + 1] not in valeurs:
                return f"{a} {reste[i + 1]} interdit"
            i += 2
        else:
            return f"option interdite pour gh repo create : {a} (le push se fait ensuite avec git push)"
    if not vue:
        return f"visibilité obligatoire : {visibilite} (réglage de config/regles.yaml)"
    return None
