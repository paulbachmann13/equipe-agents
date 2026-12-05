"""Reprise d'un projet existant : copie dans projets/<p>/code/, jamais l'original.

La copie est faite par l'orchestrateur (pas par un agent). Elle laisse de côté
les secrets probables et les dossiers lourds ou régénérables. Si le projet est
sous git, l'historique est gardé et une branche dédiée `equipe/<projet>` est
créée : la publication ne poussera que sur elle, jamais sur main.
"""

import fnmatch
import re
import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

from .config import RACINE

EXCLUS = [
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "id_ecdsa*",
    "*secret*", "*credential*", ".netrc", ".npmrc", ".pypirc", "settings.local.json",
    ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".DS_Store",
    # caches et sorties de compilation : se régénèrent, et gonflent la copie
    ".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".gradle", ".mypy_cache", ".ruff_cache",
]
# Dossiers de compilation exclus seulement à côté du fichier qui les produit (un dossier « target » ou
# « build » quelconque peut contenir du vrai code).
SORTIES_COMPILATION = {"target": ("Cargo.toml", "pom.xml"), "build": ("build.gradle", "build.gradle.kts"),
                       "DerivedData": None}
FICHIERS_MAX = 20_000
OCTETS_MAX = 500 * 1024 * 1024


class ErreurReprise(ValueError):
    pass


def exclu(nom: str) -> bool:
    nom = nom.lower()
    return any(fnmatch.fnmatch(nom, m.lower()) for m in EXCLUS)


def copier(source: str, code: Path, projet: str) -> dict:
    """Copie `source` dans `code` (qui doit être vide) ; renvoie un résumé."""
    if not isinstance(source, str) or not source.startswith("/"):
        raise ErreurReprise("chemin absolu attendu (ex. /Users/…/Projets/mon-projet)")
    src = Path(source).expanduser().resolve()
    if not src.is_dir():
        raise ErreurReprise(f"dossier introuvable : {src}")
    if not src.is_relative_to(Path.home()) or src == Path.home():
        raise ErreurReprise("seuls les sous-dossiers de ton dossier personnel peuvent être repris")
    if src.is_relative_to(RACINE) or RACINE.is_relative_to(src):
        raise ErreurReprise("on ne reprend pas le dossier de l'équipe elle-même")
    parties = src.relative_to(Path.home()).parts
    if any(p.startswith(".") for p in parties) or parties[0] == "Library":
        raise ErreurReprise("dossier caché ou système (.ssh, .config, Library…) : refusé")
    if any(p.name != ".DS_Store" for p in code.iterdir()):
        raise ErreurReprise("le dossier de code du projet n'est pas vide : une seule reprise par projet")

    def a_ignorer(dossier: str, n: str) -> bool:
        """Nom sensible, ou lien symbolique qui sort du projet (il exposerait sa cible)."""
        if exclu(n):
            return True
        chemin = Path(dossier, n)
        if n in SORTIES_COMPILATION and chemin.is_dir() and not chemin.is_symlink():
            temoins = SORTIES_COMPILATION[n]
            if temoins is None or any(Path(dossier, t).is_file() for t in temoins):
                return True
        return chemin.is_symlink() and not chemin.resolve().is_relative_to(src)

    fichiers, octets, ignores = 0, 0, []
    for dossier, sous, noms in os.walk(src):
        for n in [s for s in sous if a_ignorer(dossier, s)]:
            ignores.append(str(Path(dossier, n).relative_to(src)) + "/")
            sous.remove(n)
        for n in noms:
            if a_ignorer(dossier, n):
                ignores.append(str(Path(dossier, n).relative_to(src)))
                continue
            fichiers += 1
            try:
                octets += Path(dossier, n).lstat().st_size
            except OSError:
                pass
        if fichiers > FICHIERS_MAX or octets > OCTETS_MAX:
            raise ErreurReprise(f"projet trop gros (plus de {FICHIERS_MAX} fichiers ou {OCTETS_MAX // 2**20} Mo)")

    shutil.copytree(src, code, symlinks=True, dirs_exist_ok=True,
                    ignore=lambda d, noms: [n for n in noms if a_ignorer(d, n)])

    branche = None
    if (code / ".git").exists():
        branche = f"equipe/{projet}"
        git = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-C", str(code)]
        r = subprocess.run(git + ["switch", "-c", branche],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            branche = f"equipe/{projet}-{datetime.now():%Y%m%d-%H%M%S}"
            subprocess.run(git + ["switch", "-c", branche],
                           capture_output=True, text=True, timeout=30, check=True)
    depot = None  # « compte/nom » du dépôt GitHub d'origine : seule cible permise d'une pull request
    if branche:
        r = subprocess.run(git + ["remote", "get-url", "origin"], capture_output=True, text=True, timeout=10)
        m = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([A-Za-z0-9-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?",
                         r.stdout.strip())
        depot = m.group(1) if m else None
    info = {"source": str(src), "branche": branche, "depot": depot, "fichiers": fichiers,
            "ignores": ignores[:50], "copie_le": datetime.now().isoformat(timespec="seconds")}
    (code.parent / "source.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    return info
