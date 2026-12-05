"""« Voir la bêta » : l'appli tourne dans le bac à sable et son adresse est retrouvée."""

import json
import re
import socket
import sys
import time
import urllib.request

import pytest

from orchestrateur import execution as ex
from orchestrateur.beta import Beta

SERVEUR = f"{sys.executable} -u -m http.server 0 --bind 127.0.0.1"  # port libre choisi par le système


def projet(tmp_path, lancer, valide=True):
    d = tmp_path / "p"
    (d / "code").mkdir(parents=True)
    (d / "code" / "index.html").write_text("<h1>beta</h1>")
    (d / "commandes.json").write_text(json.dumps({"installer": [], "tests": "", "lancer": lancer, "valide": valide}))
    return d


def test_beta_lancee_puis_arretee(tmp_path):
    b = Beta(attente_adresse=15)
    try:
        r = b.demarrer("p", projet(tmp_path, SERVEUR))
        assert re.fullmatch(r"http://localhost:\d+/", r["adresse"])  # sans la parenthèse de « (http://…/) »
        port = int(r["adresse"].split(":")[2].strip("/"))
        assert "beta" in urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5).read().decode()
        assert b.adresse("p") == r["adresse"]
        r2 = b.demarrer("p", projet(tmp_path / "bis", SERVEUR))  # relancer remplace l'ancienne
        assert r2["adresse"] != r["adresse"]
        with pytest.raises(OSError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
    finally:
        assert b.arreter("p")
    assert b.adresse("p") == ""


def test_beta_arretee_au_bout_du_delai(tmp_path):
    b = Beta(minutes_max=1 / 60, attente_adresse=15)  # 1 seconde
    b.demarrer("p", projet(tmp_path, SERVEUR))
    time.sleep(2)
    assert b.adresse("p") == ""


def test_beta_refusee_ou_en_erreur(tmp_path):
    b = Beta(attente_adresse=3)
    with pytest.raises(ex.ErreurExecution, match="aucune commande"):
        b.demarrer("p", projet(tmp_path / "a", ""))
    with pytest.raises(ex.ErreurExecution, match="aucune commande"):  # pas encore validée par l’utilisateur
        b.demarrer("p", projet(tmp_path / "b", "python3 app.py", valide=False))
    with pytest.raises(ex.ErreurExecution, match="arrêtée tout de suite"):
        b.demarrer("p", projet(tmp_path / "c", f"{sys.executable} -c 'raise SystemExit(3)'"))
    # une adresse vers un service que l'appli n'écoute pas (ici un autre serveur du Mac) est ignorée
    autre = socket.socket()
    autre.bind(("127.0.0.1", 0))
    autre.listen()
    port = autre.getsockname()[1]
    try:
        cmd = (f"{sys.executable} -u -c \"print('\\x1b[32mhttp://localhost:{port}/\\x1b[0m'); "
               "import time; time.sleep(30)\"")
        with pytest.raises(ex.ErreurExecution, match="aucune adresse"):
            b.demarrer("p", projet(tmp_path / "d", cmd))
    finally:
        autre.close()
    assert b.adresse("p") == ""
