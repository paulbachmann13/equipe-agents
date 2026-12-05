import json
import multiprocessing as mp

import pytest

from orchestrateur.config import dossier_projet
from orchestrateur.journal import ErreurJournal, Journal


@pytest.fixture
def journal(tmp_path):
    return Journal(tmp_path / "events.jsonl", "essai")


def test_ecrire_puis_lire(journal):
    journal.ecrire("chef_projet", "actif", tache="découper", modele="opus",
                   tokens_entree=120, tokens_sortie=30, message="démarrage")
    journal.ecrire("executant_1", "termine", parent="chef_projet", modele="haiku")
    evts, offset = journal.lire()
    assert [e["agent"] for e in evts] == ["chef_projet", "executant_1"]
    assert evts[0]["tache"] == "découper" and evts[0]["projet"] == "essai"
    assert offset == journal.chemin.stat().st_size


def test_lecture_incrementale(journal):
    journal.ecrire("a", "actif")
    _, offset = journal.lire()
    journal.ecrire("b", "termine")
    evts, _ = journal.lire(depuis=offset)
    assert [e["agent"] for e in evts] == ["b"]


def test_ligne_incomplete_attend(journal):
    journal.ecrire("a", "actif")
    with open(journal.chemin, "ab") as f:
        f.write(b'{"agent": "b", "sta')  # écriture en cours
    evts, offset = journal.lire()
    assert len(evts) == 1
    with open(journal.chemin, "ab") as f:
        f.write(b'tut": "actif"}\n')
    evts, _ = journal.lire(depuis=offset)
    assert evts == [{"agent": "b", "statut": "actif"}]


def test_fichier_recree(journal):
    journal.ecrire("a", "actif")
    journal.ecrire("b", "actif")
    _, offset = journal.lire()
    journal.chemin.unlink()
    journal.ecrire("c", "actif")
    evts, _ = journal.lire(depuis=offset)
    assert [e["agent"] for e in evts] == ["c"]


def test_ligne_corrompue_ignoree(journal):
    with open(journal.chemin, "ab") as f:
        f.write(b"pas du json\n")
    journal.ecrire("a", "actif")
    evts, _ = journal.lire()
    assert [e["agent"] for e in evts] == ["a"]


@pytest.mark.parametrize("kwargs", [
    {"agent": "", "statut": "actif"},
    {"agent": "a", "statut": "inconnu"},
    {"agent": "a", "statut": "actif", "tokens_entree": -1},
    {"agent": "a", "statut": "actif", "tokens_sortie": "12"},
])
def test_validation(journal, kwargs):
    with pytest.raises(ErreurJournal):
        journal.ecrire(**kwargs)


def test_conso_tokens(journal):
    journal.ecrire("chef", "actif", modele="opus", tokens_entree=100, tokens_sortie=10)
    journal.ecrire("chef", "termine", modele="opus", tokens_entree=50, tokens_sortie=5)
    journal.ecrire("exec", "termine", modele="haiku", tokens_entree=20, tokens_sortie=2)
    c = journal.conso_tokens()
    assert c["par_agent"]["chef"] == {"entree": 150, "sortie": 15}
    assert c["par_modele"]["haiku"] == {"entree": 20, "sortie": 2}


def _ecrivain(chemin, n, i):
    j = Journal(chemin, "essai")
    for k in range(n):
        j.ecrire(f"agent_{i}", "actif", message="x" * 5000 + str(k))


def test_ecritures_concurrentes(tmp_path):
    chemin = tmp_path / "events.jsonl"
    procs = [mp.Process(target=_ecrivain, args=(chemin, 200, i)) for i in range(3)]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    lignes = chemin.read_bytes().splitlines()
    assert len(lignes) == 600
    assert all(json.loads(l)["statut"] == "actif" for l in lignes)


@pytest.mark.parametrize("nom", ["", "../x", "a/b", ".cache"])
def test_nom_projet_invalide(nom):
    with pytest.raises(ValueError):
        dossier_projet(nom)

