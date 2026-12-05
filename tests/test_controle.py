import json
import multiprocessing as mp

import pytest

from orchestrateur.controle import Controle


@pytest.fixture
def ctrl(tmp_path):
    return Controle(tmp_path / "controle.json")


def test_etat_par_defaut(ctrl):
    assert ctrl.lire() == {"etat": "marche", "messages": [], "validations": [], "questions": []}


def test_fichier_corrompu_vaut_etat_par_defaut(ctrl):
    ctrl.chemin.write_text("{pas du json")
    assert ctrl.etat() == "marche"
    ctrl.chemin.write_text('{"etat": "nimporte"}')
    assert ctrl.etat() == "marche"


def test_etats(ctrl):
    ctrl.poser_etat("pause")
    assert ctrl.etat() == "pause"
    with pytest.raises(ValueError):
        ctrl.poser_etat("dodo")
    ctrl.poser_etat("stop")
    with pytest.raises(ValueError):  # un stop est définitif pour cet essai
        ctrl.poser_etat("marche")
    ctrl.reinitialiser()
    assert ctrl.etat() == "marche"


def test_messages(ctrl):
    ctrl.ajouter_message("  bonjour  ")
    ctrl.ajouter_message("deuxième")
    assert ctrl.prendre_messages() == ["bonjour", "deuxième"]
    assert ctrl.prendre_messages() == []
    assert all(m["lu"] for m in ctrl.lire()["messages"])
    for mauvais in ("", "   ", "x" * 5000):
        with pytest.raises(ValueError):
            ctrl.ajouter_message(mauvais)


def test_validations(ctrl):
    vid = ctrl.demander_validation("publier")
    assert not ctrl.est_valide(vid)
    ctrl.valider(vid)
    assert ctrl.est_valide(vid)
    with pytest.raises(KeyError):
        ctrl.valider("v99")


def _ajouteur(chemin, i):
    c = Controle(chemin)
    for k in range(30):
        c.ajouter_message(f"{i}-{k}")


def test_ecritures_concurrentes(tmp_path):
    chemin = tmp_path / "controle.json"
    procs = [mp.Process(target=_ajouteur, args=(chemin, i)) for i in range(3)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    assert len(json.loads(chemin.read_text())["messages"]) == 90


def test_question_reponse(ctrl):
    qid = ctrl.poser_question("Nouveau projet ou reprise ?")
    assert ctrl.repondre_question(qid) is None
    ctrl.ajouter_message("reprise du projet")
    assert ctrl.repondre_question(qid) == "reprise du projet"
    assert ctrl.lire()["questions"][0]["reponse"] == "reprise du projet"
    assert ctrl.prendre_messages() == []
