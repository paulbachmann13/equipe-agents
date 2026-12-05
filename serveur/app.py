"""Serveur local : sert la PWA et diffuse en direct le journal des projets (SSE).

Contrat avec la PWA : serveur/API.md. Lancement : `python -m serveur`.
Écoute seulement sur 127.0.0.1. Les actions (POST) exigent l'en-tête `X-Equipe: 1`
et un hôte local, pour qu'une page web ouverte ailleurs ne puisse pas piloter les agents.
"""

import asyncio
import json
import mimetypes
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from orchestrateur import config
from orchestrateur.cli import essai_en_cours
from orchestrateur.config import RACINE, charger_regles, dossier_projet
from orchestrateur.beta import Beta
from orchestrateur.controle import Controle
from orchestrateur.execution import ErreurExecution
from orchestrateur.journal import Journal

mimetypes.add_type("application/manifest+json", ".webmanifest")

INTERVALLE_FLUX = 0.3      # secondes entre deux lectures du journal
BATTEMENT = 15.0           # commentaire SSE pour garder la connexion ouverte
LONGUEUR_MAX_OBJECTIF = 4000


def creer_app(dossier_pwa: Path = RACINE / "pwa") -> FastAPI:
    regles = charger_regles()
    port = regles["serveur"]["port"]
    origines = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}
    app = FastAPI(title="Équipe d'agents", docs_url=None, redoc_url=None, openapi_url=None)
    # Protège contre le « DNS rebinding » : seul un hôte local est accepté.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])
    processus: dict[str, subprocess.Popen] = {}
    betas = Beta(minutes_max=regles["execution"].get("beta_minutes_max", 120))
    app.router.on_shutdown.append(betas.tout_arreter)  # aucune bêta orpheline après le serveur

    @app.middleware("http")
    async def garde_actions(request: Request, call_next):
        if request.method not in ("GET", "HEAD"):
            origine = request.headers.get("origin")
            if request.headers.get("x-equipe") != "1" or origine not in origines:  # Origin obligatoire (navigateur)
                return JSONResponse({"detail": "action refusée (en-tête X-Equipe ou origine)"}, status_code=403)
        reponse = await call_next(request)
        if "cache-control" not in reponse.headers:  # PWA : toujours revérifier (sinon Safari garde un vieil app.js)
            reponse.headers["Cache-Control"] = "no-cache"
        return reponse

    # ---------- utilitaires ----------

    def projet_existant(nom: str) -> Path:
        try:
            dossier = dossier_projet(nom)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if not dossier.is_dir():
            raise HTTPException(404, f"projet inconnu : {nom}")
        return dossier

    def en_cours(nom: str) -> bool:
        p = processus.get(nom)
        return (p is not None and p.poll() is None) or essai_en_cours(nom)  # aussi un essai lancé en ligne de commande

    def resume(nom: str) -> dict:
        evts, _ = Journal.du_projet(nom).lire()
        racine = [e for e in evts if not e.get("parent")]
        tokens = {"entree": sum(e.get("tokens_entree", 0) for e in evts),
                  "sortie": sum(e.get("tokens_sortie", 0) for e in evts)}
        fins = [e for e in racine if e.get("statut") == "termine"]
        rapport = ""
        agent = str(fins[-1].get("agent", "")) if fins else ""
        if agent and "/" not in agent and "\\" not in agent and not agent.startswith("."):
            # le journal ne dit que « rapport rendu » : le texte est dans rapports/<agent>.md
            f = config.DOSSIER_PROJETS / nom / "rapports" / f"{agent}.md"
            try:
                if f.is_file() and not f.is_symlink():
                    with open(f, encoding="utf-8", errors="replace") as fd:
                        rapport = fd.read(2000).split("\n", 1)[-1].strip()  # sans la ligne de titre
            except OSError:
                rapport = ""
        return {"nom": nom, "etat": racine[-1]["statut"] if racine else "",
                "objectif": next((e["tache"] for e in racine if e.get("tache")), "")[:300],
                "rapport": rapport.replace("**", "").replace("`", "")[:400],  # aperçu en texte brut
                "controle": Controle.du_projet(nom).etat(), "tokens": tokens,
                "dernier": evts[-1]["horodatage"] if evts else "", "en_cours": en_cours(nom),
                "beta": betas.adresse(nom)}

    async def corps(request: Request) -> dict:
        try:
            d = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise HTTPException(400, "corps JSON attendu")
        if not isinstance(d, dict):
            raise HTTPException(400, "objet JSON attendu")
        return d

    # ---------- lecture ----------

    @app.get("/api/version")
    def version():
        return {"version": (RACINE / "VERSION").read_text(encoding="utf-8").strip()}

    @app.get("/api/projets")
    def lister_projets():
        racine = config.DOSSIER_PROJETS
        if not racine.is_dir():
            return []
        resumes = []
        for d in sorted(racine.iterdir()):
            if d.is_dir():
                try:
                    resumes.append(resume(d.name))
                except ValueError:
                    continue  # dossier au nom non conforme : ignoré
        return sorted(resumes, key=lambda r: r["dernier"], reverse=True)

    @app.get("/api/projets/{nom}/controle")
    def lire_controle(nom: str):
        projet_existant(nom)
        return Controle.du_projet(nom).lire()

    @app.get("/api/projets/{nom}/rapports/{fichier}")
    def lire_rapport(nom: str, fichier: str):
        dossier = projet_existant(nom) / regles["rapports"]["dossier"]
        chemin = (dossier / fichier).resolve()
        if "/" in fichier or not fichier.endswith(".md") or not chemin.is_relative_to(dossier.resolve()):
            raise HTTPException(400, "nom de rapport invalide")
        if not chemin.is_file():
            raise HTTPException(404, "rapport introuvable")
        return PlainTextResponse(chemin.read_text(encoding="utf-8"))

    @app.get("/api/projets/{nom}/flux")
    async def flux(nom: str, request: Request):
        projet_existant(nom)
        journal, controle = Journal.du_projet(nom), Controle.du_projet(nom)
        def inode() -> int:
            try:
                return journal.chemin.stat().st_ino
            except FileNotFoundError:
                return 0

        # id SSE = "<inode>:<offset>" : si le journal a été archivé puis recréé, on repart de 0.
        try:
            ino, off = request.headers.get("last-event-id", "").split(":")
            offset = max(0, int(off)) if int(ino) == inode() else 0
        except ValueError:
            offset = 0

        async def generer():
            nonlocal offset
            dernier_controle, attente = None, 0.0
            yield "retry: 2000\n\n"
            while not await request.is_disconnected():
                etat = controle.lire()
                if etat != dernier_controle:
                    dernier_controle = etat
                    yield f"event: controle\ndata: {json.dumps(etat, ensure_ascii=False)}\n\n"
                ino = inode()
                evts, offset = journal.lire_positions(offset)
                for evt, pos in evts:
                    yield f"id: {ino}:{pos}\nevent: evenement\ndata: {json.dumps(evt, ensure_ascii=False)}\n\n"
                attente = 0.0 if evts else attente + INTERVALLE_FLUX
                if attente >= BATTEMENT:
                    attente = 0.0
                    yield ": battement\n\n"
                await asyncio.sleep(INTERVALLE_FLUX)

        return StreamingResponse(generer(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ---------- actions ----------

    @app.post("/api/projets", status_code=201)
    async def lancer_projet(request: Request):
        d = await corps(request)
        nom, objectif = d.get("nom"), d.get("objectif")
        if not isinstance(nom, str) or not isinstance(objectif, str) or "\x00" in nom + objectif:
            raise HTTPException(400, "nom et objectif : texte attendu")
        nom, objectif = nom.strip(), objectif.strip()
        suite = d.get("suite") is True  # relance d'un projet existant : le chef de projet démarre seul
        try:
            dossier = dossier_projet(nom)
        except ValueError as e:
            raise HTTPException(400, str(e))
        if not objectif or len(objectif) > LONGUEUR_MAX_OBJECTIF:
            raise HTTPException(400, f"objectif vide ou trop long ({LONGUEUR_MAX_OBJECTIF} caractères au plus)")
        if en_cours(nom):
            raise HTTPException(409, f"un essai tourne déjà sur {nom}")
        if suite and not dossier.is_dir():
            raise HTTPException(404, f"projet inconnu : {nom}")
        code = dossier / "code"
        if suite and not (code.is_dir() and any(p.name != ".DS_Store" for p in code.iterdir())):
            # Rien n'a encore été fait (ex. arrêté avant la copie) : le chef général reprend,
            # avec l'objectif de départ et la précision de l’utilisateur.
            suite = False
            ancien = resume(nom)["objectif"]
            if ancien:
                objectif = f"{ancien}\n\nPrécision de l’utilisateur : {objectif}"
        dossier.mkdir(parents=True, exist_ok=True)
        # Le journal est gardé (4 déc. 2026) : les agents des essais précédents restent dans
        # l'arbre (on peut encore les retoucher), et les nouveaux ont des noms neufs, donc leurs
        # rapports n'écrasent jamais les anciens.
        Controle.du_projet(nom).reinitialiser()
        with open(dossier / "essai.log", "ab") as log:
            processus[nom] = subprocess.Popen(
                [sys.executable, "-m", "orchestrateur.cli", "essai", nom, objectif, "--garder-controle"]
                + (["--suite"] if suite else []),
                cwd=RACINE, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                start_new_session=True)
        return resume(nom)

    @app.post("/api/projets/{nom}/beta")
    async def lancer_beta(nom: str):
        """Lance l'appli du projet (commande « lancer » validée, bac à sable) et renvoie son adresse."""
        dossier = projet_existant(nom)
        try:
            return await asyncio.to_thread(betas.demarrer, nom, dossier)
        except ErreurExecution as e:
            raise HTTPException(409, str(e))

    @app.post("/api/projets/{nom}/beta/arreter")
    async def arreter_beta(nom: str):
        projet_existant(nom)
        return {"arretee": await asyncio.to_thread(betas.arreter, nom)}

    @app.post("/api/projets/{nom}/supprimer")
    async def supprimer_projet(nom: str):
        """Range le projet dans projets/.corbeille/ (récupérable). Ne touche jamais à GitHub."""
        dossier = projet_existant(nom)
        if en_cours(nom):
            raise HTTPException(409, f"un essai tourne encore sur {nom} : stoppe-le d'abord")
        await asyncio.to_thread(betas.arreter, nom)
        corbeille = config.DOSSIER_PROJETS / ".corbeille"
        corbeille.mkdir(exist_ok=True)
        cible = corbeille / f"{nom}-{datetime.now():%Y%m%d-%H%M%S-%f}"
        dossier.rename(cible)
        processus.pop(nom, None)
        return {"ok": True, "corbeille": str(cible.relative_to(config.DOSSIER_PROJETS))}

    @app.post("/api/projets/{nom}/controle")
    async def changer_controle(nom: str, request: Request):
        projet_existant(nom)
        action = (await corps(request)).get("action")
        etats = {"pause": "pause", "reprendre": "marche", "stop": "stop"}
        if action not in etats:
            raise HTTPException(400, "action attendue : pause, reprendre ou stop")
        try:
            return Controle.du_projet(nom).poser_etat(etats[action])
        except ValueError as e:
            raise HTTPException(409, str(e))

    @app.post("/api/projets/{nom}/message")
    async def envoyer_message(nom: str, request: Request):
        dossier = projet_existant(nom)
        d = await corps(request)
        texte, pour = d.get("texte"), d.get("pour")
        if not isinstance(texte, str) or not isinstance(pour, (str, type(None))):
            raise HTTPException(400, "texte attendu (et pour : nom d'agent)")
        pour = pour or ""
        if pour and not en_cours(nom):
            # Essai fini : l'agent reprend sa conversation pour corriger (retouche, décision du 4 déc. 2026).
            texte = texte.strip()
            if not texte or len(texte) > LONGUEUR_MAX_OBJECTIF or "\x00" in texte:
                raise HTTPException(400, "message vide ou trop long")
            evts, _ = Journal.du_projet(nom).lire()
            if not any(e.get("agent") == pour and e.get("session") and e.get("role") in regles["roles"]
                       and e.get("role") != "gemini" for e in evts):
                raise HTTPException(404, f"{pour} n'a pas de conversation à reprendre (agent Gemini, ou ancien essai)")
            with open(dossier / "essai.log", "ab") as log:
                processus[nom] = subprocess.Popen(
                    [sys.executable, "-m", "orchestrateur.cli", "retouche", nom, pour, texte],
                    cwd=RACINE, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    start_new_session=True)
            return {**Controle.du_projet(nom).lire(), "retouche": pour}
        try:
            return Controle.du_projet(nom).ajouter_message(texte, pour)
        except ValueError as e:
            raise HTTPException(400, str(e))

    @app.post("/api/projets/{nom}/valider")
    async def valider(nom: str, request: Request):
        projet_existant(nom)
        try:
            return Controle.du_projet(nom).valider(str((await corps(request)).get("id", "")))
        except KeyError as e:
            raise HTTPException(404, str(e))

    @app.post("/api/projets/{nom}/refuser")
    async def refuser(nom: str, request: Request):
        projet_existant(nom)
        try:
            return Controle.du_projet(nom).refuser(str((await corps(request)).get("id", "")))
        except KeyError as e:
            raise HTTPException(404, str(e))

    if dossier_pwa.is_dir():
        @app.get("/", include_in_schema=False)
        @app.get("/index.html", include_in_schema=False)
        def page():
            """index.html avec la version dans les liens : un navigateur ne garde jamais un vieil app.js."""
            v = (RACINE / "VERSION").read_text(encoding="utf-8").strip()
            html = (dossier_pwa / "index.html").read_text(encoding="utf-8").replace("__VERSION__", v)
            return HTMLResponse(html)

        app.mount("/", StaticFiles(directory=dossier_pwa, html=True), name="pwa")
    return app
