"""Journal d'événements d'un projet : projets/<nom>/events.jsonl.

Une ligne JSON par action (agent, tâche, modèle, tokens, statut).
Plusieurs agents (processus) écrivent en même temps : chaque ligne est écrite
d'un seul bloc, sous verrou exclusif. Le serveur lit le fichier au fil de l'eau
avec `lire(depuis=offset)`.
"""

import fcntl
import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .config import charger_regles, dossier_projet


class ErreurJournal(ValueError):
    pass


class Journal:
    def __init__(self, chemin: Path, projet: str):
        self.chemin = Path(chemin)
        self.projet = projet
        regles = charger_regles()["journal"]
        self.champs = regles["champs"]
        self.statuts = set(regles["statuts"])
        self.chemin.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def du_projet(cls, nom: str) -> "Journal":
        fichier = charger_regles()["journal"]["fichier"]
        return cls(dossier_projet(nom) / fichier, nom)

    def ecrire(self, agent: str, statut: str, *, tache: str = "", modele: str = "",
               parent: str = "", tokens_entree: int = 0, tokens_sortie: int = 0,
               message: str = "", **extra) -> dict:
        """Ajoute un événement et le renvoie (avec horodatage)."""
        if not agent:
            raise ErreurJournal("agent obligatoire")
        if statut not in self.statuts:
            raise ErreurJournal(f"statut inconnu : {statut!r} (attendu : {sorted(self.statuts)})")
        for nom, valeur in (("tokens_entree", tokens_entree), ("tokens_sortie", tokens_sortie)):
            if not isinstance(valeur, int) or isinstance(valeur, bool) or valeur < 0:
                raise ErreurJournal(f"{nom} doit être un entier positif")
        inconnus = set(extra) & set(self.champs)
        if inconnus:
            raise ErreurJournal(f"champs en double : {inconnus}")

        evt = {
            "horodatage": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "projet": self.projet,
            "agent": agent,
            "parent": parent,
            "tache": tache,
            "modele": modele,
            "tokens_entree": tokens_entree,
            "tokens_sortie": tokens_sortie,
            "statut": statut,
            "message": message,
            **extra,  # ex. type="reflexion", rapport="rapports/x.md"
        }
        ligne = (json.dumps(evt, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(self.chemin, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            vue = memoryview(ligne)
            while vue:  # os.write peut écrire partiellement
                vue = vue[os.write(fd, vue):]
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        return evt

    def lire(self, depuis: int = 0) -> tuple[list[dict], int]:
        """Événements écrits après l'octet `depuis`, et le nouvel offset.

        Une dernière ligne incomplète (écriture en cours) est laissée pour la
        lecture suivante. Une ligne corrompue est ignorée, sans bloquer la suite.
        """
        positions, offset = self.lire_positions(depuis)
        return [e for e, _ in positions], offset

    def lire_positions(self, depuis: int = 0) -> tuple[list[tuple[dict, int]], int]:
        """Comme `lire`, avec pour chaque événement l'offset juste après sa ligne
        (le flux SSE s'en sert pour reprendre exactement là où il s'est coupé)."""
        if not self.chemin.exists():
            return [], 0
        if depuis > self.chemin.stat().st_size:
            depuis = 0  # fichier recréé ou tronqué : on relit depuis le début
        with open(self.chemin, "rb") as f:
            f.seek(depuis)
            donnees = f.read()
        fin = donnees.rfind(b"\n") + 1
        evenements, pos = [], depuis
        for brute in donnees[:fin].splitlines(keepends=True):
            pos += len(brute)
            if not brute.strip():
                continue
            try:
                evenements.append((json.loads(brute), pos))
            except json.JSONDecodeError:
                continue
        return evenements, depuis + fin

    def conso_tokens(self) -> dict:
        """Totaux de tokens par agent et par modèle, pour suivre la consommation."""
        par_agent = defaultdict(lambda: {"entree": 0, "sortie": 0})
        par_modele = defaultdict(lambda: {"entree": 0, "sortie": 0})
        for e in self.lire()[0]:
            for cle, table in ((e.get("agent", "?"), par_agent), (e.get("modele") or "?", par_modele)):
                table[cle]["entree"] += e.get("tokens_entree", 0)
                table[cle]["sortie"] += e.get("tokens_sortie", 0)
        return {"par_agent": dict(par_agent), "par_modele": dict(par_modele)}
