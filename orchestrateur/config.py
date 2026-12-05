"""Lecture de config/regles.yaml : la seule source des valeurs chiffrées."""

from functools import lru_cache
from pathlib import Path

import yaml

RACINE = Path(__file__).resolve().parent.parent
FICHIER_REGLES = RACINE / "config" / "regles.yaml"
DOSSIER_PROJETS = RACINE / "projets"


@lru_cache(maxsize=None)
def charger_regles(chemin: Path = FICHIER_REGLES) -> dict:
    with open(chemin, encoding="utf-8") as f:
        return yaml.safe_load(f)


def dossier_projet(nom: str) -> Path:
    """Dossier d'un projet ; refuse les noms qui sortiraient de projets/."""
    if not nom or "/" in nom or "\\" in nom or nom.startswith("."):
        raise ValueError(f"nom de projet invalide : {nom!r}")
    return DOSSIER_PROJETS / nom
