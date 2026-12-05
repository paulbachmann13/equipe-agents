"""python -m serveur : lance le serveur local (adresse et port dans config/regles.yaml)."""

import uvicorn

from orchestrateur.config import charger_regles

from .app import creer_app

if __name__ == "__main__":
    s = charger_regles()["serveur"]
    print(f"Équipe d'agents : http://{s['hote']}:{s['port']}")
    uvicorn.run(creer_app(), host=s["hote"], port=s["port"], log_level="warning")
