import os

from orchestrateur import cli, config


def test_consigne_suite_reprend_le_dernier_rapport(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DOSSIER_PROJETS", tmp_path)
    rapports = tmp_path / "app" / "rapports"
    rapports.mkdir(parents=True)
    (rapports / "chef_projet_1.md").write_text("ancien")
    (rapports / "chef_projet.md").write_text("module X fait ; reste : export")
    os.utime(rapports / "chef_projet_1.md", (1, 1))  # le plus ancien
    texte = cli.consigne_suite("app", "ajoute l'export PDF")
    assert "module X fait" in texte and "ancien" not in texte
    assert texte.startswith("ajoute l'export PDF")  # la demande en tête (le journal tronque la tâche)


def test_consigne_suite_sans_rapport(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DOSSIER_PROJETS", tmp_path)
    (tmp_path / "app").mkdir()
    assert "Rapport précédent" not in cli.consigne_suite("app", "fais Y")


def test_consigne_suite_saute_un_rapport_en_echec(tmp_path, monkeypatch):
    """Un essai réel : le dernier rapport était « budget dépassé », la mémoire était vide."""
    monkeypatch.setattr(config, "DOSSIER_PROJETS", tmp_path)
    rapports = tmp_path / "app" / "rapports"
    rapports.mkdir(parents=True)
    (rapports / "chef_projet_2.md").write_text("# chef_projet_2 (chef_projet, opus) : termine\n\nbug encre corrigé")
    (rapports / "chef_projet_3.md").write_text("# chef_projet_3 (chef_projet, opus) : echec\n\nbudget dépassé")
    os.utime(rapports / "chef_projet_2.md", (1, 1))
    texte = cli.consigne_suite("app", "suite")
    assert "bug encre corrigé" in texte and "budget dépassé" not in texte


def test_consigne_suite_rappelle_l_objectif_de_depart(tmp_path, monkeypatch):
    """Un essai réel : relancé avec « relance », le chef ne savait plus quelle était la demande."""
    monkeypatch.setattr(config, "DOSSIER_PROJETS", tmp_path)
    (tmp_path / "app" / "archives").mkdir(parents=True)
    (tmp_path / "app" / "archives" / "events-1.jsonl").write_text(
        '{"agent": "chef_general", "parent": "", "tache": "rendre l\'appli plus fluide"}\n')
    (tmp_path / "app" / "events.jsonl").write_text(
        '{"agent": "chef_projet", "parent": "", "tache": "relance\\n---\\nSuite d\'un projet existant"}\n')
    texte = cli.consigne_suite("app", "relance")
    assert "Objectif de départ" in texte and "plus fluide" in texte


def test_relance_reprend_le_chef_de_projet(tmp_path, monkeypatch):
    """Demande de l’utilisateur : les agents restent, et le chef de projet se souvient du projet à la relance."""
    from orchestrateur.journal import Journal
    monkeypatch.setattr(config, "DOSSIER_PROJETS", tmp_path)
    vus = []

    async def faux_lancer(self, role, consigne, **k):
        vus.append((role, consigne, k))
        from orchestrateur.equipe import Resultat
        return Resultat(k.get("nom", role), role, "opus", "termine", "ok")
    monkeypatch.setattr(cli.Equipe, "lancer", faux_lancer)
    monkeypatch.setattr(cli, "verrouiller_essai", lambda p: object())
    (tmp_path / "app" / "code").mkdir(parents=True)
    cli.main(["essai", "app", "première demande", "--suite"])
    assert vus[-1][2].get("reprise") is None and "Suite d'un projet existant" in vus[-1][1]
    Journal.du_projet("app").ecrire("chef_projet", "termine", role="chef_projet", modele="opus", session="sess-chef")
    cli.main(["essai", "app", "améliore la fluidité", "--suite"])
    role, consigne, k = vus[-1]
    assert role == "chef_projet" and k["reprise"] == "sess-chef" and k["nom"] == "chef_projet"
    assert consigne.endswith("améliore la fluidité") and "tu te souviens" in consigne
