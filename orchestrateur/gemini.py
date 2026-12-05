"""Agent Gemini de l'équipe : relecture et avis indépendants, en lecture seule.

Il passe par le script externe facultatif `agy-delegate` (Antigravity) : Gemini travaille dans un
dossier vide, ne voit que la consigne et les fichiers joints, les secrets probables
sont exclus et le quota est vérifié avant l'appel (code de sortie 3 : quota épuisé).
Ses tokens sont ceux du quota Gemini, pas du quota Claude.

Garde-fous en plus : uniquement des fichiers de code du projet (extensions de
regles.yaml), pas de lien symbolique, taille et nombre limités.
"""

import re
from pathlib import Path

LIGNE_BILAN = re.compile(r"\[Gemini : ([^,\]]+), (\d+) tokens ; journal : ([^\]]+)\]")


class ErreurGemini(ValueError):
    pass


def fichiers_autorises(code: Path, fichiers: list, regles: dict) -> list[Path]:
    """Chemins absolus des fichiers à joindre, après vérification."""
    g = regles["gemini"]
    if not isinstance(fichiers, list):
        raise ErreurGemini("'fichiers' doit être une liste de chemins relatifs au code")
    if len(fichiers) > g["fichiers_max"]:
        raise ErreurGemini(f"au plus {g['fichiers_max']} fichiers")
    racine, chemins = code.resolve(), []
    for f in fichiers:
        f = str(f).strip()
        if not f or "\x00" in f or f.startswith("/"):
            raise ErreurGemini(f"chemin invalide : {f!r} (relatif au dossier de code)")
        brut = code / f
        try:
            chemin = brut.resolve()
            parties = Path(f).parts
            lien = any((code / Path(*parties[:i + 1])).is_symlink() for i in range(len(parties)))
            if lien or not chemin.is_relative_to(racine) or not chemin.is_file():
                raise ErreurGemini(f"fichier introuvable dans le dossier de code (ou lien) : {f}")
            taille = chemin.stat().st_size
        except OSError as e:
            raise ErreurGemini(f"{f} : illisible ({e.strerror})")
        if any(p.startswith(".") for p in chemin.relative_to(racine).parts):
            raise ErreurGemini(f"fichier caché ou de configuration : {f}")
        if chemin.suffix.lower() not in g["extensions"]:
            raise ErreurGemini(f"{f} : seulement des fichiers de code (jamais de données personnelles)")
        if taille > g["octets_max_par_fichier"]:
            raise ErreurGemini(f"{f} : trop gros pour une relecture")
        chemins.append(chemin)
    return chemins


def lire_bilan(sortie: str) -> tuple[str, int, str, str]:
    """(texte sans la ligne de bilan, tokens, modèle, journal agy)."""
    m = LIGNE_BILAN.search(sortie)
    if not m:
        return sortie.strip(), 0, "", ""
    return (sortie[:m.start()] + sortie[m.end():]).strip(), int(m.group(2)), m.group(1).strip(), m.group(3).strip()
