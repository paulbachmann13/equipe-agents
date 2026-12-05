"""Tests du serveur (sans lancer de vrai agent)."""

import pytest
from fastapi.testclient import TestClient

import orchestrateur.config as config
import serveur.app as appmod
from orchestrateur.controle import Controle
from orchestrateur.journal import Journal

ENTETE = {"X-Equipe": "1", "Origin": "http://127.0.0.1:8766"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DOSSIER_PROJETS", tmp_path)
    lances = []

    class FauxPopen:
        def __init__(self, cmd, **k):
            lances.append(cmd)
        def poll(self):
            return None  # toujours en cours

    monkeypatch.setattr(appmod.subprocess, "Popen", FauxPopen)
    c = TestClient(appmod.creer_app(tmp_path / "pwa_absente"), base_url="http://127.0.0.1:8766")
    c.lances = lances
    j = Journal.du_projet("demo")
    j.ecrire("chef_projet", "actif", modele="opus", message="démarrage")
    j.ecrire("executant_1", "termine", parent="chef_projet", modele="haiku", tokens_entree=10, tokens_sortie=2)
    j.ecrire("chef_projet", "termine", modele="opus", tokens_entree=100, tokens_sortie=20)
    (tmp_path / "demo" / "rapports").mkdir()
    (tmp_path / "demo" / "rapports" / "chef_projet.md").write_text("# rapport")
    return c


def test_lister_projets(client):
    r = client.get("/api/projets").json()
    assert r[0]["nom"] == "demo" and r[0]["etat"] == "termine"
    assert r[0]["tokens"] == {"entree": 110, "sortie": 22} and r[0]["controle"] == "marche"


def test_rapport(client):
    assert client.get("/api/projets/demo/rapports/chef_projet.md").text == "# rapport"
    assert client.get("/api/projets/demo/rapports/absent.md").status_code == 404
    assert client.get("/api/projets/demo/rapports/..%2F..%2Fsecret.md").status_code in (400, 404)
    assert client.get("/api/projets/inconnu/rapports/x.md").status_code == 404


def test_post_sans_entete_refuse(client):
    assert client.post("/api/projets/demo/controle", json={"action": "pause"}).status_code == 403
    r = client.post("/api/projets/demo/controle", json={"action": "pause"},
                    headers={**ENTETE, "Origin": "https://site-malveillant.example"})
    assert r.status_code == 403
    assert Controle.du_projet("demo").etat() == "marche"


def test_hote_non_local_refuse(client):
    assert client.get("/api/projets", headers={"Host": "evil.example"}).status_code == 400


def test_controle_pause_reprendre_stop(client):
    assert client.post("/api/projets/demo/controle", json={"action": "pause"}, headers=ENTETE).json()["etat"] == "pause"
    assert client.post("/api/projets/demo/controle", json={"action": "reprendre"}, headers=ENTETE).json()["etat"] == "marche"
    assert client.post("/api/projets/demo/controle", json={"action": "stop"}, headers=ENTETE).json()["etat"] == "stop"
    assert client.post("/api/projets/demo/controle", json={"action": "reprendre"}, headers=ENTETE).status_code == 409
    assert client.post("/api/projets/demo/controle", json={"action": "x"}, headers=ENTETE).status_code == 400


def test_message_et_validation(client):
    r = client.post("/api/projets/demo/message", json={"texte": "salut"}, headers=ENTETE).json()
    assert r["messages"][0]["texte"] == "salut"
    assert client.post("/api/projets/demo/message", json={"texte": " "}, headers=ENTETE).status_code == 400
    vid = Controle.du_projet("demo").demander_validation("publier")
    assert client.post("/api/projets/demo/valider", json={"id": vid}, headers=ENTETE).json()["validations"][0]["valide"]
    assert client.post("/api/projets/demo/valider", json={"id": "v9"}, headers=ENTETE).status_code == 404


def test_lancer_projet(client, tmp_path):
    r = client.post("/api/projets", json={"nom": "neuf", "objectif": "faire un truc"}, headers=ENTETE)
    assert r.status_code == 201 and r.json()["en_cours"]
    assert client.lances[0][-4:] == ["essai", "neuf", "faire un truc", "--garder-controle"]
    assert client.post("/api/projets", json={"nom": "neuf", "objectif": "x"}, headers=ENTETE).status_code == 409
    assert client.post("/api/projets", json={"nom": "../x", "objectif": "x"}, headers=ENTETE).status_code == 400
    assert client.post("/api/projets", json={"nom": "autre", "objectif": ""}, headers=ENTETE).status_code == 400


def test_relance_directe_par_le_chef_de_projet(client, tmp_path):
    (tmp_path / "demo" / "code").mkdir()
    (tmp_path / "demo" / "code" / "app.py").write_text("print(1)")
    r = client.post("/api/projets", json={"nom": "demo", "objectif": "ajoute X", "suite": True}, headers=ENTETE)
    assert r.status_code == 201 and client.lances[0][-2:] == ["--garder-controle", "--suite"]
    r = client.post("/api/projets", json={"nom": "inconnu", "objectif": "x", "suite": True}, headers=ENTETE)
    assert r.status_code == 404
    # « suite » doit être exactement true : une chaîne ne suffit pas
    client.post("/api/projets", json={"nom": "autre", "objectif": "x", "suite": "oui"}, headers=ENTETE)
    assert "--suite" not in client.lances[-1]


def test_resume_donne_objectif_et_rapport(client):
    (config.DOSSIER_PROJETS / "demo" / "rapports" / "chef_projet.md").write_text("# chef_projet : termine\n\ntout est fait")
    Journal.du_projet("demo").ecrire("chef_projet", "termine", tache="faire Y", message="rapport rendu")
    p = [x for x in client.get("/api/projets").json() if x["nom"] == "demo"][0]
    assert p["rapport"] == "tout est fait" and p["objectif"] == "faire Y"
    Journal.du_projet("demo").ecrire("../../secret", "termine", message="x")  # journal altéré
    p = [x for x in client.get("/api/projets").json() if x["nom"] == "demo"][0]
    assert p["rapport"] == ""


def test_relancer_garde_le_journal(client, tmp_path):
    """Demande de l’utilisateur : « relancer détruit tous mes agents ». Les anciens agents restent dans le journal."""
    avant = Journal.du_projet("demo").lire()[0]
    Controle.du_projet("demo").poser_etat("stop")
    assert client.post("/api/projets", json={"nom": "demo", "objectif": "encore"}, headers=ENTETE).status_code == 201
    assert not (tmp_path / "demo" / "archives").exists()
    assert avant and Journal.du_projet("demo").lire()[0][:len(avant)] == avant
    assert Controle.du_projet("demo").etat() == "marche"


def test_entrees_invalides(client):
    assert client.post("/api/projets", json={"nom": None, "objectif": "x"}, headers=ENTETE).status_code == 400
    assert client.post("/api/projets", json={"nom": "a", "objectif": "x\x00"}, headers=ENTETE).status_code == 400
    assert client.post("/api/projets/demo/message", json={"texte": None}, headers=ENTETE).status_code == 400


def test_dossier_non_conforme_ignore(client, tmp_path):
    (tmp_path / ".cache").mkdir()
    (tmp_path / "a b").mkdir()
    assert client.get("/api/projets").status_code == 200


def test_essai_lance_en_ligne_de_commande_detecte(client, tmp_path):
    from orchestrateur.cli import verrouiller_essai
    fd = verrouiller_essai("demo")
    try:
        assert client.post("/api/projets", json={"nom": "demo", "objectif": "x"}, headers=ENTETE).status_code == 409
    finally:
        import os
        os.close(fd)
    assert client.post("/api/projets", json={"nom": "demo", "objectif": "x"}, headers=ENTETE).status_code == 201


def test_version(client):
    assert client.get("/api/version").json()["version"].count(".") == 2


def test_supprimer_range_dans_la_corbeille(client, tmp_path):
    assert client.post("/api/projets/demo/supprimer", json={}).status_code == 403  # sans en-tête
    r = client.post("/api/projets/demo/supprimer", json={}, headers=ENTETE)
    assert r.status_code == 200 and r.json()["corbeille"].startswith(".corbeille/demo-")
    assert not (tmp_path / "demo").exists()
    assert (tmp_path / r.json()["corbeille"] / "rapports" / "chef_projet.md").exists()
    assert [p["nom"] for p in client.get("/api/projets").json()] == []  # la corbeille n'est pas un projet


def test_supprimer_refuse_si_essai_en_cours(client):
    client.post("/api/projets", json={"nom": "neuf", "objectif": "x"}, headers=ENTETE)
    assert client.post("/api/projets/neuf/supprimer", json={}, headers=ENTETE).status_code == 409


def test_pas_de_vieux_fichiers_en_cache(client):
    assert client.get("/api/projets").headers["cache-control"] == "no-cache"


def test_relance_sans_code_repasse_par_le_chef_general(client, tmp_path):
    Journal.du_projet("vide").ecrire("chef_general", "actif", tache="reprendre ~/Projets/x", message="démarrage")
    Journal.du_projet("vide").ecrire("chef_general", "stoppe", message="stop")
    r = client.post("/api/projets", json={"nom": "vide", "objectif": "corrige les bugs", "suite": True}, headers=ENTETE)
    assert r.status_code == 201 and "--suite" not in client.lances[-1]
    assert client.lances[-1][-2] == "reprendre ~/Projets/x\n\nPrécision de l’utilisateur : corrige les bugs"


def test_routes_beta(client):
    r = client.post("/api/projets/demo/beta", json={}, headers=ENTETE)
    assert r.status_code == 409 and "aucune commande" in r.json()["detail"]
    assert client.post("/api/projets/demo/beta/arreter", json={}, headers=ENTETE).json() == {"arretee": False}
    assert client.post("/api/projets/demo/beta", json={}).status_code == 403  # sans l'en-tête de la PWA
    assert client.post("/api/projets/inconnu/beta", json={}, headers=ENTETE).status_code == 404
    assert [p for p in client.get("/api/projets").json() if p["nom"] == "demo"][0]["beta"] == ""


def test_message_a_un_agent_ou_retouche(client):
    j = Journal.du_projet("demo")
    j.ecrire("export_pdf", "termine", parent="chef_projet", modele="haiku", role="executant", session="abc")
    r = client.post("/api/projets/demo/message", json={"texte": "marge 2 cm", "pour": "export_pdf"}, headers=ENTETE)
    assert r.status_code == 200 and r.json()["retouche"] == "export_pdf"
    assert client.lances[-1][-4:] == ["retouche", "demo", "export_pdf", "marge 2 cm"]
    # pendant un essai (le faux processus tourne toujours) : simple message adressé à l'agent
    r = client.post("/api/projets/demo/message", json={"texte": "et le titre", "pour": "export_pdf"}, headers=ENTETE)
    assert r.json()["messages"][-1]["pour"] == "export_pdf"


def test_retouche_impossible_sans_conversation(client):
    r = client.post("/api/projets/demo/message", json={"texte": "x", "pour": "executant_1"}, headers=ENTETE)
    assert r.status_code == 404


def test_retouche_entrees_refusees(client):
    Journal.du_projet("demo").ecrire("gemini_1", "termine", role="gemini", session="x")
    for corps, code in [({"texte": "", "pour": "export"}, 400), ({"texte": "x" * 5000, "pour": "export"}, 400),
                        ({"texte": "x", "pour": 0}, 400), ({"texte": "x", "pour": "gemini_1"}, 404)]:
        assert client.post("/api/projets/demo/message", json=corps, headers=ENTETE).status_code == code, corps


def test_refuser(client):
    vid = Controle.du_projet("demo").demander_validation("publier", "ce qui va se passer")
    r = client.post("/api/projets/demo/refuser", json={"id": vid}, headers=ENTETE).json()
    assert r["validations"][0]["refuse"] and not r["validations"][0]["valide"]
    assert client.post("/api/projets/demo/refuser", json={"id": "v9"}, headers=ENTETE).status_code == 404
