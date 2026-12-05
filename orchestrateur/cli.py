"""Ligne de commande.

  python -m orchestrateur.cli essai <projet> "<objectif>" [--garder-controle] [--suite]
                                                           chef général → chef de projet → exécutants
                                                           --suite : projet existant, le chef de projet
                                                           démarre seul (sans chef général)
  python -m orchestrateur.cli retouche <projet> <agent> "<message>"
                                                           un agent qui a fini reprend sa conversation
  python -m orchestrateur.cli conso <projet>                 tokens par agent et par modèle
"""

import asyncio
import fcntl
import json
import os
import sys

from .config import dossier_projet

from .equipe import Equipe
from .journal import Journal


def verrouiller_essai(projet: str):
    """Verrou tenu pendant tout l'essai (essai.lock) ; None s'il est déjà pris."""
    fd = os.open(dossier_projet(projet) / "essai.lock", os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd  # libéré à la fin du processus


def essai_en_cours(projet: str) -> bool:
    """Vrai si un processus (CLI ou serveur) tient le verrou d'essai du projet."""
    chemin = dossier_projet(projet) / "essai.lock"
    if not chemin.exists():
        return False
    fd = os.open(chemin, os.O_WRONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def consigne_suite(projet: str, objectif: str) -> str:
    """Consigne d'une relance : le dernier rapport du chef de projet sert de mémoire (aucun token en plus
    pour l'écrire, les agents neufs n'ont pas à tout relire pour savoir où en est le projet)."""
    rapports = sorted((f for f in (dossier_projet(projet) / "rapports").glob("chef_projet*.md")
                       if f.is_file() and not f.is_symlink()), key=lambda f: f.stat().st_mtime)
    # Le dernier rapport réussi : un « budget dépassé » ne dit rien du projet (un essai réel, 4 déc. 2026).
    reussis = [f for f in rapports if ": termine" in f.read_text(encoding="utf-8", errors="replace")[:200]]
    choisi = (reussis or rapports)[-1] if rapports else None
    precedent = choisi.read_text(encoding="utf-8", errors="replace").strip() if choisi else ""
    # La demande de l’utilisateur en tête : le journal et la vue d'ensemble n'en gardent que le début.
    texte = (f"{objectif}\n\n---\nSuite d'un projet existant : le dossier de code contient déjà le travail "
             "précédent, et les commandes validées par l’utilisateur restent valables.\n")
    depart = objectif_de_depart(projet)
    if depart and depart.strip() != objectif.strip():
        # Un essai réel : l’utilisateur relance avec « relance » ; sans l'objectif de départ, le chef ignorait la demande.
        texte += f"\nObjectif de départ du projet (donné par l’utilisateur au premier lancement) :\n{depart}\n"
    if precedent:
        texte += f"\nRapport précédent du chef de projet :\n{precedent[:4000]}\n"
    return texte


def objectif_de_depart(projet: str) -> str:
    """Tâche du premier agent racine qui n'était pas déjà une suite (journal, puis anciens journaux archivés)."""
    dossier = dossier_projet(projet)
    for f in sorted((dossier / "archives").glob("events-*.jsonl")) + [dossier / "events.jsonl"]:
        try:
            lignes = f.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for ligne in lignes:
            try:
                e = json.loads(ligne)
            except ValueError:
                continue
            tache = e.get("tache") if isinstance(e, dict) and not e.get("parent") else None
            if isinstance(tache, str) and tache.strip() and "Suite d'un projet existant" not in tache:
                return tache.strip()[:500]
    return ""


def main(argv=None):
    argv = argv or sys.argv[1:]
    if len(argv) >= 3 and argv[0] == "essai":
        equipe = Equipe(argv[1])
        verrou = verrouiller_essai(argv[1])
        if verrou is None:
            print(f"Un essai tourne déjà sur {argv[1]}.")
            return 2
        if "--garder-controle" not in argv[3:]:  # le serveur a déjà remis le contrôle à zéro
            equipe.controle.reinitialiser()  # nouvel essai : on repart en marche
        # Décision du 4 déc. 2026 : les chefs sont permanents. S'ils ont déjà travaillé sur le projet, ils
        # reprennent leur conversation (mémoire complète) au lieu d'un nouveau chef qui relit un rapport.
        role = "chef_projet" if "--suite" in argv[3:] else "chef_general"
        ancien = equipe.equipe_actuelle().get(role) or {}
        neuve = consigne_suite(argv[1], argv[2]) if role == "chef_projet" else argv[2]
        res = None
        if ancien.get("session"):
            consigne = (f"Nouvelle demande de l’utilisateur (tu reprends ta conversation : tu te souviens du projet et de "
                        f"ton équipe, réutilise tes agents) :\n\n{argv[2]}")
            res = asyncio.run(equipe.lancer(role, consigne, nom=role, reprise=ancien["session"],
                                            modele=ancien.get("modele"), suffixe=equipe.suffixe_tache(role)))
            if res.erreur_infra and res.tokens_entree == 0:  # conversation introuvable : nouveau départ
                res = None
        if res is None:
            res = asyncio.run(equipe.lancer(role, neuve, nom=role, suffixe=equipe.suffixe_tache(role)))
        print(f"\n== {res.agent} : {res.statut} ==\n{res.rapport}\n")
        argv = ["conso", argv[1]]
    if len(argv) == 4 and argv[0] == "retouche":
        verrou = verrouiller_essai(argv[1])
        if verrou is None:
            print(f"Un essai tourne déjà sur {argv[1]}.")
            return 2
        equipe = Equipe(argv[1])
        if equipe.controle.etat() != "marche":
            equipe.controle.poser_etat("marche")  # un Stop ou une pause précédents ne bloquent pas la retouche
        try:
            res = asyncio.run(equipe.retoucher(argv[2], argv[3]))
        except ValueError as e:
            print(e)
            return 2
        print(f"\n== {res.agent} : {res.statut} ==\n{res.rapport}\n")
        return 0
    if len(argv) == 2 and argv[0] == "conso":
        print(json.dumps(Journal.du_projet(argv[1]).conso_tokens(), indent=2, ensure_ascii=False))
        return 0
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
