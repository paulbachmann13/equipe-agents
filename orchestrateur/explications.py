"""Explications en mots simples des commandes et des publications, pour les validations de l'utilisateur.

Sans IA (aucun token) : une table des commandes courantes. Une commande inconnue reçoit une phrase générique.
"""

from __future__ import annotations

import shlex

# (début de la commande, explication) : le préfixe le plus long qui correspond gagne.
COMMANDES = [
    ("npm install", "télécharge les bibliothèques dont l'appli a besoin (seule étape avec Internet)"),
    ("npm ci", "télécharge exactement les bibliothèques notées dans package-lock.json (seule étape avec Internet)"),
    ("npm test", "lance les tests automatiques de l'appli"),
    ("npm run test:e2e", "lance les tests de bout en bout : un navigateur invisible utilise l'appli comme toi"),
    ("npm run test", "lance les tests automatiques de l'appli"),
    ("npm run typecheck", "vérifie que le code TypeScript ne contient pas d'erreur de types"),
    ("npm run lint", "vérifie la forme du code (règles d'écriture)"),
    ("npm run build", "fabrique la version finale de l'appli, prête à être publiée"),
    ("npm run dev", "démarre l'appli en mode développement, sur ce Mac seulement"),
    ("npm run preview", "démarre la version finale de l'appli, sur ce Mac seulement"),
    ("npm run check:licenses", "vérifie que les bibliothèques utilisées ont des licences autorisées"),
    ("npm run", "lance un script défini dans package.json du projet"),
    ("npx vitest", "lance les tests automatiques (Vitest)"),
    ("npx playwright install", "télécharge les navigateurs utilisés par les tests (seule étape avec Internet)"),
    ("npx playwright test", "lance les tests de bout en bout dans un navigateur invisible"),
    ("npx tsc", "vérifie que le code TypeScript ne contient pas d'erreur de types"),
    ("pip install", "télécharge les bibliothèques Python dont le projet a besoin (seule étape avec Internet)"),
    ("python -m pytest", "lance les tests automatiques Python"),
    ("python3 -m pytest", "lance les tests automatiques Python"),
    ("pytest", "lance les tests automatiques Python"),
    ("python -m venv", "crée un environnement Python propre au projet"),
    ("python3 -m venv", "crée un environnement Python propre au projet"),
    ("cargo build", "compile la partie Rust du projet"),
    ("cargo test", "lance les tests de la partie Rust"),
    ("make", "lance une étape définie dans le Makefile du projet"),
    ("git status", "affiche les fichiers modifiés (ne change rien)"),
    ("git diff", "affiche les changements (ne change rien)"),
    ("git log", "affiche l'historique (ne change rien)"),
]


def expliquer_commande(commande: str) -> str:
    """Une phrase simple pour une commande (chaque étape d'un « && » est expliquée)."""
    etapes = [e.strip() for e in str(commande).split("&&") if e.strip()]
    return " ; puis ".join(_expliquer_etape(e) for e in etapes) or "rien"


def _expliquer_etape(etape: str) -> str:
    if any(c in etape for c in (";", "|", "&", "`", "$(", ">", "<", "\n")):  # rien de rassurant sur une commande composée
        return f"lance « {etape} », une commande composée (dans le bac à sable)"
    try:
        mots = shlex.split(etape)
    except ValueError:
        mots = etape.split()
    normal = " ".join(mots)
    if mots and mots[0].endswith(("/python", "/python3")):  # .venv/bin/python -m pytest
        normal = "python " + " ".join(mots[1:])
    meilleur = max((p for p, _ in COMMANDES if normal == p or normal.startswith(p + " ")), key=len, default=None)
    if meilleur:
        return dict(COMMANDES)[meilleur]
    return f"lance « {etape} », un programme du projet (dans le bac à sable)"


def expliquer_commandes(cmds: dict) -> str:
    """Bloc « Ce que font ces commandes », une ligne par commande déclarée."""
    lignes = []
    for cle, titre in (("installer", "installer"), ("tests", "tests"), ("lancer", "lancer"), ("tests_fichier", "un fichier de test")):
        valeur = cmds.get(cle)
        for c in (valeur if isinstance(valeur, list) else [valeur]):
            if c:
                lignes.append(f"- {titre} ({c}) : {expliquer_commande(c)}")
    for nom, c in (cmds.get("autres") or {}).items():
        if c:
            lignes.append(f"- {nom} ({c}) : {expliquer_commande(c)}")
    return "Ce que font ces commandes :\n" + "\n".join(lignes) if lignes else ""


def expliquer_publication(*, nouveau: bool, compte: str, visibilite: str, branche: str | None, depot: str | None,
                          fusionner: bool, version: str | None, fichiers: list[str]) -> str:
    """Ce qui va se passer si l'utilisateur valide une publication, en mots simples."""
    l = []
    if fichiers:
        apercu = ", ".join(fichiers[:12]) + (f" (et {len(fichiers) - 12} autres)" if len(fichiers) > 12 else "")
        l.append(f"Les fichiers modifiés par l'équipe sont enregistrés dans un « commit » (une étape de l'historique) : {apercu}.")
    else:
        l.append("Les changements de l'équipe sont enregistrés dans un « commit » (une étape de l'historique).")
    if nouveau:
        l.append(f"Un nouveau dépôt GitHub est créé sur ton compte {compte}, en {'public' if visibilite == 'public' else 'privé'}, "
                 "et le code y est envoyé.")
    else:
        l.append(f"Le commit est envoyé sur GitHub, sur la branche de travail {branche or '(branche de travail)'} : "
                 "la version principale (main) ne change pas à cette étape.")
        if depot:
            l.append(f"Une pull request est ouverte sur {depot} : c'est la demande d'ajouter ces changements à main, "
                     "avec la liste de ce qui change.")
    if fusionner and depot:
        l.append("Ensuite, quand les tests automatiques de GitHub sont verts (on attend), la pull request est fusionnée "
                 "dans main. Ta validation ici tient lieu d'approbation, même si GitHub en exige une. "
                 "Si un test GitHub échoue, rien n'est fusionné.")
        if version:
            l.append(f"Puis l'étiquette {version} est posée sur main : si le projet est réglé ainsi, "
                     "cela publie la nouvelle version (site, application à télécharger, mise à jour proposée).")
    elif depot and not nouveau:
        l.append("Rien n'est fusionné : tu relis la pull request et cliques toi-même sur Merge.")
    l.append("Rien d'autre n'est touché ; ton dossier d'origine sur le Mac n'est pas modifié.")
    return "Ce qui va se passer si tu valides :\n" + "\n".join(f"{i}. {t}" for i, t in enumerate(l, 1))
