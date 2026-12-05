"""Contrôle d'un projet par l’utilisateur : projets/<nom>/controle.json.

Le serveur (boutons de la PWA) et l'orchestrateur lisent et modifient ce fichier :
- etat : marche | pause | stop ;
- messages : messages de l’utilisateur pour le chef de projet (lu = remis au chef) ;
- validations : demandes de l'équipe qui attendent l'OK de l’utilisateur ;
- questions : questions du chef général ; le prochain message de l’utilisateur est la réponse.

Chaque modification se fait sous verrou (fichier .lock à côté) et remplace le
fichier d'un coup (os.replace) : un lecteur ne voit jamais un fichier à moitié écrit.
"""

import fcntl
import json
import re
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .config import charger_regles, dossier_projet

ETATS = ("marche", "pause", "stop")
LONGUEUR_MAX_MESSAGE = 4000


def maintenant() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def etat_vide() -> dict:
    return {"etat": "marche", "messages": [], "validations": [], "questions": []}


class Controle:
    def __init__(self, chemin: Path):
        self.chemin = Path(chemin)
        self.verrou = self.chemin.with_name(self.chemin.name + ".lock")
        self.chemin.parent.mkdir(parents=True, exist_ok=True)

    @classmethod
    def du_projet(cls, nom: str) -> "Controle":
        fichier = charger_regles()["controle"]["fichier"]
        return cls(dossier_projet(nom) / fichier)

    def lire(self) -> dict:
        try:
            donnees = json.loads(self.chemin.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return etat_vide()
        if not isinstance(donnees, dict):
            return etat_vide()
        base = etat_vide()
        base.update({k: donnees[k] for k in base if k in donnees})
        if base["etat"] not in ETATS:
            base["etat"] = "marche"
        return base

    @contextmanager
    def _modifier(self):
        """Lit, laisse modifier, réécrit, sous verrou exclusif."""
        fd = os.open(self.verrou, os.O_WRONLY | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            donnees = self.lire()
            yield donnees
            tmp = self.chemin.with_name(f".{self.chemin.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(donnees, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, self.chemin)
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    # ---------- état ----------

    def etat(self) -> str:
        return self.lire()["etat"]

    def poser_etat(self, etat: str) -> dict:
        if etat not in ETATS:
            raise ValueError(f"état inconnu : {etat!r}")
        with self._modifier() as d:
            if d["etat"] == "stop" and etat != "stop":
                raise ValueError("projet stoppé : on ne peut plus le relancer")
            d["etat"] = etat
        return d

    def reinitialiser(self) -> None:
        """Nouvel essai sur le projet : on repart en marche, sans messages ni validations."""
        with self._modifier() as d:
            d.clear()
            d.update(etat_vide())

    # ---------- messages de l’utilisateur ----------

    def ajouter_message(self, texte: str, pour: str = "") -> dict:
        """`pour` : nom d'un agent précis (l’utilisateur lui parle directement) ; vide : le chef qui pilote."""
        texte = (texte or "").strip()
        pour = pour if isinstance(pour, str) else ""
        if pour and not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", pour):
            raise ValueError("destinataire invalide")
        if not texte:
            raise ValueError("message vide")
        if len(texte) > LONGUEUR_MAX_MESSAGE:
            raise ValueError(f"message trop long ({LONGUEUR_MAX_MESSAGE} caractères au plus)")
        with self._modifier() as d:
            m = {"id": f"m{len(d['messages']) + 1}", "horodatage": maintenant(), "texte": texte, "lu": False}
            if pour:
                m["pour"] = pour
            d["messages"].append(m)
        return d

    def prendre_messages(self) -> list[str]:
        """Tous les messages non lus, marqués lus en une seule opération."""
        return [m["texte"] for m in self.prendre()]

    def prendre(self, accepte=None) -> list[dict]:
        """Messages non lus acceptés par `accepte(message)` (tous si None), marqués lus."""
        with self._modifier() as d:
            nouveaux = [m for m in d["messages"] if not m.get("lu") and (accepte is None or accepte(m))]
            for m in nouveaux:
                m["lu"] = True
        return [dict(m) for m in nouveaux]

    # ---------- validations ----------

    def demander_validation(self, sujet: str, explication: str = "") -> str:
        """`explication` : ce qui se passera en mots simples (affiché sous le sujet dans la PWA)."""
        with self._modifier() as d:
            vid = f"v{len(d['validations']) + 1}"
            d["validations"].append({"id": vid, "sujet": sujet, "explication": explication,
                                     "demande": maintenant(), "valide": None, "refuse": None})
        return vid

    def valider(self, vid: str) -> dict:
        with self._modifier() as d:
            for v in d["validations"]:
                if v["id"] == vid:
                    if not v.get("refuse"):
                        v["valide"] = v["valide"] or maintenant()
                    return d
        raise KeyError(f"validation inconnue : {vid}")

    def refuser(self, vid: str) -> dict:
        """Refus sans arrêter le projet : l'agent qui attendait reçoit « refusé » et continue sans."""
        with self._modifier() as d:
            for v in d["validations"]:
                if v["id"] == vid:
                    if not v["valide"]:
                        v["refuse"] = v.get("refuse") or maintenant()
                    return d
        raise KeyError(f"validation inconnue : {vid}")

    # ---------- questions du chef général ----------

    def poser_question(self, question: str) -> str:
        with self._modifier() as d:
            qid = f"q{len(d['questions']) + 1}"
            d["questions"].append({"id": qid, "question": question, "demande": maintenant(), "reponse": None})
        return qid

    def repondre_question(self, qid: str) -> str | None:
        """Si l’utilisateur a écrit depuis la question, ses messages non lus deviennent la réponse."""
        with self._modifier() as d:
            nouveaux = [m for m in d["messages"] if not m.get("lu")]
            if not nouveaux:
                return None
            for m in nouveaux:
                m["lu"] = True
            reponse = "\n---\n".join(m["texte"] for m in nouveaux)
            for q in d["questions"]:
                if q["id"] == qid:
                    q["reponse"] = reponse
        return reponse

    def est_valide(self, vid: str) -> bool:
        return any(v["id"] == vid and v["valide"] for v in self.lire()["validations"])

    def est_refuse(self, vid: str) -> bool:
        return any(v["id"] == vid and v.get("refuse") for v in self.lire()["validations"])
