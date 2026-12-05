"""Publication jusqu'au bout si l’utilisateur valide : explications, refus, vérifications avant fusion, attente des tests."""

import asyncio
import copy
import json
import subprocess

import pytest

import orchestrateur.config as config
import orchestrateur.notifier as notifier
from orchestrateur.controle import Controle
from orchestrateur.equipe import Equipe
from orchestrateur.explications import expliquer_commande, expliquer_commandes, expliquer_publication
from orchestrateur.fusion import ErreurFusion, Fusion, version_projet


@pytest.fixture(autouse=True)
def projets_temporaires(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DOSSIER_PROJETS", tmp_path / "projets")
    monkeypatch.setattr(notifier, "notifier", lambda *a: None)
    monkeypatch.setattr(Equipe, "INTERVALLE_ATTENTE", 0.01)


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


# ---------- explications (sans IA) ----------

def test_expliquer_commandes():
    assert "télécharge" in expliquer_commande("npm install")
    assert "tests de bout en bout" in expliquer_commande("npm run test:e2e")
    assert "Python" in expliquer_commande(".venv/bin/python -m pytest -q")
    deux = expliquer_commande("npm run typecheck && npm test")
    assert "types" in deux and "puis" in deux and "tests" in deux
    assert "programme du projet" in expliquer_commande("./outil-maison --x")
    bloc = expliquer_commandes({"installer": ["npm ci"], "tests": "npm test", "lancer": "", "autres": {"build": "npm run build"}})
    assert bloc.startswith("Ce que font ces commandes") and "build (npm run build)" in bloc
    assert expliquer_commandes({}) == ""


def test_expliquer_publication():
    t = expliquer_publication(nouveau=False, compte="c", visibilite="private", branche="equipe/p", depot="c/p",
                              fusionner=True, version="v1.2.3", fichiers=[f"f{i}" for i in range(15)])
    assert "pull request" in t and "fusionnée" in t and "v1.2.3" in t and "et 3 autres" in t
    sans = expliquer_publication(nouveau=False, compte="c", visibilite="private", branche="equipe/p", depot="c/p",
                                 fusionner=False, version=None, fichiers=[])
    assert "cliques toi-même sur Merge" in sans and "v1" not in sans
    neuf = expliquer_publication(nouveau=True, compte="c", visibilite="public", branche=None, depot=None,
                                 fusionner=False, version=None, fichiers=["a"])
    assert "nouveau dépôt" in neuf and "public" in neuf


# ---------- refus ----------

def test_controle_refuser():
    c = Controle.du_projet("p")
    vid = c.demander_validation("publier", "explication simple")
    assert c.lire()["validations"][0]["explication"] == "explication simple"
    c.refuser(vid)
    assert c.est_refuse(vid) and not c.est_valide(vid)
    c.valider(vid)  # un refus est définitif
    assert not c.est_valide(vid)
    with pytest.raises(KeyError):
        c.refuser("v9")


def test_attendre_validation_refus_et_valide():
    eq = Equipe("p", fabrique_client=lambda o: None)

    async def scenario(action):
        tache = asyncio.create_task(eq.attendre_validation("chef", "sujet", "expl"))
        await asyncio.sleep(0.05)
        vid = eq.controle.lire()["validations"][-1]["id"]
        getattr(eq.controle, action)(vid)
        return await tache

    assert asyncio.run(scenario("refuser")) == "refuse"
    assert asyncio.run(scenario("valider")) == "valide"


# ---------- vérifications avant la validation ----------

@pytest.fixture
def reprise(tmp_path):
    """Projet repris : code/ avec un dépôt git dont origin est un dépôt nu local."""
    eq = Equipe("p", fabrique_client=lambda o: None)
    nu = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(nu)], check=True)
    eq.code.mkdir(parents=True, exist_ok=True)
    git("init", "-q", "-b", "equipe/p", cwd=eq.code)
    (eq.code / "package.json").write_text(json.dumps({"name": "x", "version": "1.2.3"}))
    git("add", "-A", cwd=eq.code)
    git("commit", "-qm", "init", cwd=eq.code)
    git("remote", "add", "origin", str(nu), cwd=eq.code)
    git("push", "-q", "origin", "HEAD:main", cwd=eq.code)
    compte = eq.regles["publication"]["compte_github"]
    (eq.dossier / "source.json").write_text(json.dumps({"branche": "equipe/p", "depot": f"{compte}/p"}))
    return eq


def test_preparer_fusion(reprise):
    assert reprise.preparer_fusion(False, None) is None
    with pytest.raises(ValueError, match="fusionner"):
        reprise.preparer_fusion(False, "v1.2.3")
    with pytest.raises(ValueError, match="version du projet"):
        reprise.preparer_fusion(True, "v1.2.4")
    with pytest.raises(ValueError, match="invalide"):
        reprise.preparer_fusion(True, "1.2.3")
    assert reprise.preparer_fusion(True, "v1.2.3") is not None
    git("tag", "v1.2.3", cwd=reprise.code)
    git("push", "-q", "origin", "v1.2.3", cwd=reprise.code)
    with pytest.raises(ValueError, match="existe déjà"):
        reprise.preparer_fusion(True, "v1.2.3")


def test_preparer_fusion_refusee_hors_reprise_ou_desactivee(reprise):
    (reprise.dossier / "source.json").unlink()
    with pytest.raises(ValueError, match="projet repris"):
        reprise.preparer_fusion(True, None)
    reprise.regles = copy.deepcopy(reprise.regles)  # les règles chargées sont partagées entre les tests
    reprise.regles["publication"]["fusion_auto"] = False
    with pytest.raises(ValueError, match="désactivée"):
        reprise.preparer_fusion(True, None)


def test_explication_liste_les_fichiers_modifies(reprise):
    (reprise.code / "nouveau.ts").write_text("x")
    t = reprise.explication_publication(True, "v1.2.3")
    assert "nouveau.ts" in t and "v1.2.3" in t


def test_version_projet(tmp_path):
    assert version_projet(tmp_path) is None
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "a"\nversion = "0.3.0"\n')
    assert version_projet(tmp_path) == "0.3.0"
    (tmp_path / "package.json").write_text('{"version": "2.0.0"}')
    assert version_projet(tmp_path) == "2.0.0"


# ---------- attente des tests GitHub ----------

class FausseFusion(Fusion):
    def __init__(self, reponses, **kw):
        super().__init__(".", "c/p", "equipe/p", {}, admin=True, attente_ci=0, **kw)
        self.reponses = list(reponses)

    def _gh(self, *args, timeout=120):
        r = self.reponses.pop(0) if len(self.reponses) > 1 else self.reponses[0]
        return subprocess.CompletedProcess(args, 0, json.dumps(r), "")


def test_attendre_ci():
    en_cours, vert = [{"name": "Tests", "bucket": "pending"}], [{"name": "Tests", "bucket": "pass"},
                                                                {"name": "Pages", "bucket": "skipping"}]
    assert asyncio.run(FausseFusion([[], en_cours, vert]).attendre_ci(3)) == "vert"
    with pytest.raises(ErreurFusion, match="a échoué"):
        asyncio.run(FausseFusion([en_cours, [{"name": "Tests", "bucket": "fail", "link": "l"}]]).attendre_ci(3))
    sans = FausseFusion([[]])
    sans.ci_max = 0  # délai dépassé tout de suite
    with pytest.raises(ErreurFusion):
        asyncio.run(sans.attendre_ci(3))
    with pytest.raises(ErreurFusion, match="stoppé"):
        asyncio.run(FausseFusion([en_cours], arret=lambda: True).attendre_ci(3))


def test_publier_compte_rendu_en_cas_d_echec():
    class F(FausseFusion):
        def verifier_version(self, v):
            pass

        def pull_request(self):
            return {"number": 3, "url": "https://x/pull/3", "headRefOid": "abc"}

    t = asyncio.run(F([[{"name": "Tests", "bucket": "fail", "link": "l"}]]).publier("v1.0.0"))
    assert t.startswith("Fin de publication NON faite") and "pull/3" in t


def test_commande_composee_jamais_rassurante():
    assert "composée" in expliquer_commande("git status ; rm -rf x")
    assert "ne change rien" not in expliquer_commande("git status | sh")


def test_pull_request_verifie_commit_et_branche(reprise):
    tete = git("rev-parse", "HEAD", cwd=reprise.code)

    class F(Fusion):
        def __init__(self, pr):
            super().__init__(reprise.code, "c/p", "equipe/p", {}, admin=True)
            self.pr = pr

        def _gh(self, *args, timeout=120):
            return subprocess.CompletedProcess(args, 0, json.dumps(self.pr), "")

    bon = {"number": 1, "state": "OPEN", "url": "u", "headRefOid": tete, "baseRefName": "master"}
    assert F(bon).pull_request()["number"] == 1
    with pytest.raises(ErreurFusion, match="dernier commit"):
        F({**bon, "headRefOid": "0" * 40}).pull_request()
    with pytest.raises(ErreurFusion, match="seulement main ou master"):
        F({**bon, "baseRefName": "prod"}).pull_request()
    with pytest.raises(ErreurFusion, match="pas ouverte"):
        F({**bon, "state": "MERGED"}).pull_request()


def test_publication_refusee_rien_n_est_lance(reprise):
    lances = []
    reprise.fabrique_client = lambda o: lances.append(o)

    async def scenario():
        tache = asyncio.create_task(reprise.deleguer("chef_projet", "chef_projet", "publication", "publie",
                                                     fonction="publication", fusionner=True, version="v1.2.3"))
        while not reprise.controle.lire()["validations"]:
            assert not tache.done(), tache.exception()
            await asyncio.sleep(0.01)
        v = reprise.controle.lire()["validations"][0]
        assert "fusionnée" in v["explication"] and "v1.2.3" in v["explication"]
        reprise.controle.refuser(v["id"])
        return await tache

    res = asyncio.run(scenario())
    assert "refusée" in res.rapport and res.statut == "termine" and not lances


def test_mention_de_fusion_dans_la_consigne():
    from orchestrateur.equipe import MENTION_FUSION
    assert MENTION_FUSION.search("Publier l’appli v1.9.2 : fusionner=true, version=v1.9.2.")
    assert MENTION_FUSION.search("version: \"v2.0.0\"")
    assert not MENTION_FUSION.search("Commit, push et pull request ; ne pas fusionner.")
