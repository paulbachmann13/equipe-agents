"""Fin de publication faite par l'orchestrateur (pas par un agent) : tests GitHub verts → fusion → étiquette.

Seulement si l’utilisateur l'a validé (décision du 5 déc. 2026 : « que mes agents publient aussi, si je confirme »).
Aucun agent ne peut lancer ces étapes : elles suivent la délégation validée à l'agent Publication.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path

VERSION = re.compile(r"v\d+\.\d+\.\d+")


class ErreurFusion(Exception):
    pass


def version_projet(code: Path) -> str | None:
    """Version déclarée par le projet (package.json, Cargo.toml, pyproject.toml ou VERSION), sinon None."""
    try:
        if (code / "package.json").is_file():
            v = json.loads((code / "package.json").read_text(encoding="utf-8")).get("version")
            if isinstance(v, str):
                return v.strip()
        for nom, cles in (("pyproject.toml", ("project", "version")), ("Cargo.toml", ("package", "version"))):
            f = code / nom
            if f.is_file():
                d = tomllib.loads(f.read_text(encoding="utf-8"))
                v = d.get(cles[0], {}).get(cles[1])
                if isinstance(v, str):
                    return v.strip()
        if (code / "VERSION").is_file():
            return (code / "VERSION").read_text(encoding="utf-8").strip() or None
    except (OSError, ValueError, tomllib.TOMLDecodeError):
        return None
    return None


class Fusion:
    """Étapes git/gh lancées sans shell, avec l'environnement neutralisé de l'équipe."""

    def __init__(self, code: Path, depot: str, branche: str, env: dict, *, admin: bool,
                 ci_minutes_max: float = 40, attente_ci: float = 30, journal=None, arret=None):
        self.code, self.depot, self.branche = Path(code), depot, branche
        self.env = {**os.environ, **env}
        self.admin, self.ci_max, self.attente = admin, ci_minutes_max * 60, attente_ci
        self.stabilisation = 60 if attente_ci else 0
        self.journal = journal or (lambda message: None)
        self.arret = arret or (lambda: False)

    def _run(self, *args: str, cwd: Path | None = None, timeout: float = 120) -> subprocess.CompletedProcess:
        return subprocess.run(list(args), cwd=cwd or self.code, env=self.env, capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)

    def _gh(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
        # hors de tout dépôt local : gh ne touche ni aux branches ni aux fichiers du Mac
        with tempfile.TemporaryDirectory() as vide:
            return self._run("gh", *args, "--repo", self.depot, cwd=Path(vide), timeout=timeout)

    def _git(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
        return self._run("git", *args, timeout=timeout)

    # ---------- vérifications avant toute fusion ----------

    def verifier_version(self, version: str | None) -> None:
        if version is None:
            return
        if not VERSION.fullmatch(version):
            raise ErreurFusion(f"étiquette « {version} » invalide (attendu vX.Y.Z)")
        projet = version_projet(self.code)
        if projet and f"v{projet}" != version:
            raise ErreurFusion(f"étiquette {version} différente de la version du projet ({projet}) : "
                               "monte d'abord la version du projet, ou donne la bonne étiquette")
        r = self._git("ls-remote", "--tags", "origin", f"refs/tags/{version}")
        if r.returncode != 0:
            raise ErreurFusion(f"dépôt distant injoignable : {r.stderr.strip()[:300]}")
        if r.stdout.strip():
            raise ErreurFusion(f"l'étiquette {version} existe déjà sur GitHub")

    # ---------- étapes ----------

    def pull_request(self) -> dict:
        r = self._gh("pr", "view", self.branche, "--json", "number,state,url,headRefOid,baseRefName")
        if r.returncode != 0:
            raise ErreurFusion(f"aucune pull request trouvée pour la branche {self.branche}")
        pr = json.loads(r.stdout)
        if pr.get("state") != "OPEN":
            raise ErreurFusion(f"la pull request {pr.get('url')} n'est pas ouverte ({pr.get('state')})")
        if pr.get("baseRefName") not in ("main", "master"):
            raise ErreurFusion(f"la pull request vise la branche {pr.get('baseRefName')} (seulement main ou master)")
        t = self._git("rev-parse", "HEAD")
        tete = t.stdout.strip() if t.returncode == 0 else ""
        if not tete or pr.get("headRefOid") != tete:
            raise ErreurFusion("la pull request ne contient pas exactement le dernier commit de l'équipe : "
                               "rien n'est fusionné (pousse d'abord la branche)")
        return pr

    async def attendre_ci(self, numero: int) -> str:
        """« vert », ou ErreurFusion (échec, annulé, aucune vérification, délai)."""
        debut, vert_avant = time.monotonic(), False
        while True:
            if self.arret():
                raise ErreurFusion("projet stoppé pendant l'attente des tests GitHub")
            r = await asyncio.to_thread(self._gh, "pr", "checks", str(numero), "--json", "name,bucket,link")
            try:
                checks = json.loads(r.stdout) if r.stdout.strip() else []
            except ValueError:
                checks = []
            ecoule = time.monotonic() - debut
            rates = [c for c in checks if c.get("bucket") in ("fail", "cancel")]
            if rates:
                c = rates[0]
                raise ErreurFusion(f"un test GitHub a échoué ({c.get('name')} : {c.get('link')}) : rien n'est fusionné")
            vert = (bool(checks) and all(c.get("bucket") in ("pass", "skipping") for c in checks)
                    and any(c.get("bucket") == "pass" for c in checks))
            # vert deux fois de suite, et pas dans la première minute : un workflow lent n'est peut-être pas encore créé
            if vert and vert_avant and ecoule >= self.stabilisation:
                return "vert"
            vert_avant = vert
            if not any(c.get("bucket") in ("pass", "pending") for c in checks) and ecoule > 180:
                raise ErreurFusion("aucun test GitHub sur cette pull request : rien n'est fusionné "
                                   "(fusion automatique seulement après des tests verts)")
            if ecoule > self.ci_max:
                raise ErreurFusion(f"tests GitHub toujours en cours après {int(self.ci_max // 60)} min : rien n'est fusionné")
            await asyncio.sleep(self.attente)

    def fusionner(self, pr: dict) -> str:
        args = ["pr", "merge", str(pr["number"]), "--squash", "--delete-branch", "--match-head-commit", pr["headRefOid"]]
        if self.admin:
            args.append("--admin")  # la validation de l’utilisateur tient lieu d'approbation
        r = self._gh(*args)
        if r.returncode != 0:
            raise ErreurFusion(f"fusion refusée par GitHub : {(r.stderr or r.stdout).strip()[:400]}")
        v = json.loads(self._gh("pr", "view", str(pr["number"]), "--json", "state,mergeCommit").stdout or "{}")
        oid = (v.get("mergeCommit") or {}).get("oid")
        if v.get("state") != "MERGED" or not oid:
            raise ErreurFusion("GitHub n'indique pas la pull request comme fusionnée")
        return oid

    def etiqueter(self, version: str, oid: str, base: str = "main") -> None:
        etapes = [("fetch", "origin", base), ("tag", version, oid), ("push", "origin", f"refs/tags/{version}")]
        for e in etapes:
            r = self._git(*e)
            if r.returncode != 0:
                raise ErreurFusion(f"étiquette {version} non posée ({' '.join(e[:1])}) : {r.stderr.strip()[:300]}")
        if not self._git("ls-remote", "--tags", "origin", f"refs/tags/{version}").stdout.strip():
            raise ErreurFusion(f"l'étiquette {version} n'apparaît pas sur GitHub")

    def recaler(self, oid: str, base: str = "main") -> bool:
        """Après une fusion « squash », la branche de travail repart du nouveau main si le contenu est le même."""
        if self._git("fetch", "origin", base).returncode != 0:
            return False
        etat = self._git("status", "--porcelain")
        if etat.returncode != 0 or etat.stdout.strip() or self._git("diff", "--quiet", "HEAD", oid).returncode != 0:
            return False
        return self._git("reset", "--hard", oid).returncode == 0

    async def publier(self, version: str | None) -> str:
        """Tout le parcours ; renvoie le compte rendu (succès ou ce qui a bloqué, et où on en est)."""
        fait = []
        try:
            await asyncio.to_thread(self.verifier_version, version)
            pr = await asyncio.to_thread(self.pull_request)
            fait.append(f"pull request : {pr['url']}")
            self.journal(f"attente des tests GitHub de {pr['url']}")
            await self.attendre_ci(pr["number"])
            if self.arret():
                raise ErreurFusion("projet stoppé avant la fusion")
            oid = await asyncio.to_thread(self.fusionner, pr)
            fait.append(f"fusionnée dans main ({oid[:7]})")
            self.journal(f"pull request fusionnée dans main ({oid[:7]})")
            base = pr.get("baseRefName") or "main"
            if version:
                if self.arret():
                    raise ErreurFusion("projet stoppé avant l'étiquette")
                await asyncio.to_thread(self.etiqueter, version, oid, base)
                fait.append(f"étiquette {version} posée et envoyée (publication de la version si le projet est réglé ainsi)")
                self.journal(f"étiquette {version} posée")
            if not await asyncio.to_thread(self.recaler, oid, base):
                fait.append("branche locale non recalée sur main (à faire avant la prochaine publication)")
            return "Fin de publication par l'orchestrateur : " + " ; ".join(fait) + "."
        except (ErreurFusion, subprocess.SubprocessError, OSError, ValueError, KeyError) as e:
            deja = (" Déjà fait : " + " ; ".join(fait) + ".") if fait else ""
            return f"Fin de publication NON faite : {e}.{deja}"
