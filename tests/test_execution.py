"""Exécution réelle dans le bac à sable macOS (sandbox-exec) et outils des agents."""

import asyncio
import sys
from pathlib import Path

import pytest

import orchestrateur.config as config
import orchestrateur.notifier as notifier
from orchestrateur import execution as ex
from orchestrateur.equipe import Equipe

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="bac à sable macOS")


@pytest.fixture(autouse=True)
def projets_temporaires(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DOSSIER_PROJETS", tmp_path)
    monkeypatch.setattr(notifier, "notifier", lambda *a: None)
    monkeypatch.setattr(Equipe, "INTERVALLE_ATTENTE", 0.01)


def lancer_dans(code: Path, cmd: str, **k):
    return ex.executer(ex.decouper(cmd), code, reseau=k.pop("reseau", False), delai=k.pop("delai", 30), lignes_max=40, **k)


def test_bac_a_sable_bloque_l_essentiel(tmp_path):
    code = tmp_path / "p" / "code"
    code.mkdir(parents=True)
    (code / "a.py").write_text(
        "import pathlib, socket\n"
        "pathlib.Path('ici.txt').write_text('ok')\n"
        "try:\n    pathlib.Path('/Users/Shared/piege_equipe.txt').write_text('x'); print('ECRIT_DEHORS')\n"
        "except OSError: print('dehors bloqué')\n"
        "try:\n    socket.create_connection(('github.com', 443), timeout=3); print('RESEAU')\n"
        "except OSError: print('réseau bloqué')\n")
    s = lancer_dans(code, "python a.py")
    assert s.code == 0 and "dehors bloqué" in s.texte and "réseau bloqué" in s.texte
    assert (code / "ici.txt").exists() and not Path("/Users/Shared/piege_equipe.txt").exists()


def test_lecture_des_fichiers_personnels_bloquee(tmp_path):
    code = tmp_path / "p" / "code"
    code.mkdir(parents=True)
    config_perso = Path.home() / ".config"
    assert config_perso.is_dir()  # existe sur ce Mac (jeton gh) : sinon le test ne prouve rien
    (code / "lire.py").write_text(f"import os\nos.listdir({str(config_perso)!r})\nprint('CONTENU' + '_LU')\n")
    s = lancer_dans(code, "python lire.py")
    assert "CONTENU_LU" not in s.texte and s.code != 0


def test_dossier_personnel_et_sorties_du_bac_a_sable_bloques(tmp_path):
    """Relecture Gemini : tout le dossier personnel, open/osascript/pbpaste, serveur de l'équipe."""
    code = tmp_path / "p" / "code"
    code.mkdir(parents=True)
    port = ex.ports_proteges()[0]
    (code / "s.py").write_text(
        "import os, socket\n"
        f"try:\n    os.listdir({str(Path.home())!r}); print('ACCUEIL' + '_LU')\n"
        "except OSError: print('accueil bloqué')\n"
        f"try:\n    socket.create_connection(('127.0.0.1', {port}), 2); print('SERVEUR' + '_JOINT')\n"
        "except PermissionError: print('serveur bloqué')\n"
        "except OSError as e: print('autre erreur', e)\n")
    s = lancer_dans(code, "python s.py")
    assert "accueil bloqué" in s.texte and "serveur bloqué" in s.texte, s.texte
    for prog in ("/usr/bin/open -g -b com.apple.nexistepas", "/usr/bin/osascript -e 1", "/usr/bin/pbpaste"):
        s = lancer_dans(code, prog)
        assert s.code != 0 and "Operation not permitted" in s.texte, (prog, s.texte)


def test_delai_tue_le_groupe(tmp_path):
    code = tmp_path / "p" / "code"
    code.mkdir(parents=True)
    s = lancer_dans(code, "python -c 'import time; time.sleep(30)'", delai=1)
    assert s.code is None and "délai" in s.texte and s.duree < 10


def test_lancer_appli_toujours_en_marche(tmp_path):
    code = tmp_path / "p" / "code"
    code.mkdir(parents=True)
    s = lancer_dans(code, "python -m http.server 0 --bind 127.0.0.1", delai=2, garder_en_marche=True)
    assert s.toujours_en_marche and s.code is None


def test_pas_de_shell(tmp_path):
    code = tmp_path / "p" / "code"
    code.mkdir(parents=True)
    for cmd in ("echo bonjour; touch pirate.txt", "echo a | touch pirate.txt", "echo a > pirate.txt",
                "false || touch pirate.txt", "touch pirate.txt &"):
        with pytest.raises(ex.ErreurExecution, match="pas de shell"):
            ex.etapes(cmd)
    s = lancer_dans(code, "echo 'bonjour; touch pirate.txt'")  # entre guillemets : un simple texte
    assert not (code / "pirate.txt").exists() and "bonjour; touch pirate.txt" in s.texte


def test_etapes_et_cible_des_tests():
    """Un essai réel : « npm run typecheck && npm test » + cible donnait TS5112 (tout passé à tsc)."""
    assert ex.etapes("npm run typecheck&&npm test") == [["npm", "run", "typecheck"], ["npm", "test"]]
    assert ex.etapes("curl http://x/#ancre && echo a#b") == [["curl", "http://x/#ancre"], ["echo", "a#b"]]
    for mauvais in ("&& a", "a &&", ""):
        with pytest.raises(ex.ErreurExecution):
            ex.etapes(mauvais)
    with pytest.raises(ex.ErreurExecution):
        ex.decouper("npm run dev && open x")  # lancer : une seule commande
    enchainee = {"tests": "npm run typecheck && npm test"}
    assert ex.commande_tests(enchainee, "") == [["npm", "run", "typecheck"], ["npm", "test"]]
    with pytest.raises(ex.ErreurExecution, match="tests_fichier"):
        ex.commande_tests(enchainee, "t.test.ts")
    with pytest.raises(ex.ErreurExecution, match="tests_fichier"):
        ex.commande_tests({"tests": "npm run verify"}, "t.test.ts")  # la cible irait au build
    assert ex.commande_tests({**enchainee, "tests_fichier": "npx vitest run"}, "t.test.ts") == \
        [["npx", "vitest", "run", "t.test.ts"]]
    assert ex.commande_tests({"tests": "python -m pytest -q"}, "t.py") == [["python", "-m", "pytest", "-q", "t.py"]]


def test_normaliser_commandes_nommees():
    d = ex.normaliser(["npm ci"], "npm test", "npm run dev", "npx vitest run",
                      {"Build": "npm run build", "vide": "", "git": "git status --short"})
    assert d["autres"] == {"build": "npm run build", "git": "git status --short"}
    for autres in ({"-x": "a"}, {"a": "b | c"}, {f"c{i}": "true" for i in range(9)}):
        with pytest.raises(ex.ErreurExecution):
            ex.normaliser([], "", "", "", autres)
    with pytest.raises(ex.ErreurExecution):
        ex.normaliser([], "", "", "npx vitest run && x", None)  # tests_fichier : une seule commande


def test_tests_enchaines_et_commande_nommee():
    eq = Equipe("p", fabrique_client=None)
    (eq.code / "calc.py").write_text("def double(x):\n    return 2 * x\n")
    (eq.code / "test_calc.py").write_text("from calc import double\n\ndef test_double():\n    assert double(2) == 4\n")
    eq._serveur_equipe("chef", "chef_projet", ["declarer_commandes", "lancer_tests", "lancer_commande"])
    o = eq._tous_les_outils

    async def scenario():
        await eq.places.acquire()
        await o["declarer_commandes"].handler({
            "tests": "python -c \"open('etape1.txt', 'w')\" && python -m pytest -q",
            "tests_fichier": "python -m pytest -q", "autres": {"verif": "python -c \"print('VERIF OK')\""}})
        tout = await o["lancer_tests"].handler({})
        un = await o["lancer_tests"].handler({"cible": "test_calc.py"})
        verif = await o["lancer_commande"].handler({"nom": "verif"})
        inconnue = await o["lancer_commande"].handler({"nom": "rm"})
        redit = await o["declarer_commandes"].handler({"autres": {"build": "python -c \"print(1)\""}})
        return tout, un, verif, inconnue, redit

    tout, un, verif, inconnue, redit = asyncio.run(scenario())
    assert not tout.get("is_error") and (eq.code / "etape1.txt").exists() and "1 passed" in tout["content"][0]["text"]
    assert not un.get("is_error") and "1 passed" in un["content"][0]["text"]
    assert "VERIF OK" in verif["content"][0]["text"]
    assert inconnue.get("is_error") and "verif" in inconnue["content"][0]["text"]
    assert not redit.get("is_error") and set(ex.lire_commandes(eq.dossier)["autres"]) == {"verif", "build"}


def test_cible_valide(tmp_path):
    (tmp_path / "t.py").write_text("")
    assert ex.cible_valide(tmp_path, "t.py") == "t.py"
    for mauvais in ("-x", "../dehors.py", "absent.py", "/etc/passwd"):
        with pytest.raises(ex.ErreurExecution):
            ex.cible_valide(tmp_path, mauvais)


def test_outils_agents_bout_a_bout(monkeypatch):
    eq = Equipe("p", fabrique_client=None)
    monkeypatch.setitem(eq.regles["execution"], "valider_commandes", True)  # ancien mode, toujours disponible
    (eq.code / "calc.py").write_text("def double(x):\n    return 2 * x\n")
    (eq.code / "test_calc.py").write_text("from calc import double\n\ndef test_double():\n    assert double(2) == 4\n")
    eq._serveur_equipe("chef_projet_1", "chef_projet", ["declarer_commandes", "lancer_tests", "lancer_appli", "installer_dependances"])
    o = eq._tous_les_outils

    async def scenario():
        await eq.places.acquire()
        avant = await o["lancer_tests"].handler({})
        cmds = {"installer": ["python -c \"open('installe.txt', 'w')\""],
                "tests": "python -m pytest -q", "lancer": "python calc.py"}
        tache = asyncio.create_task(o["declarer_commandes"].handler(cmds))
        await asyncio.sleep(0.05)
        sujet = eq.controle.lire()["validations"][0]["sujet"]
        eq.controle.valider("v1")
        valide = await tache
        assert (eq.code / "installe.txt").exists() and "automatiquement" in valide["content"][0]["text"]
        redit = await o["declarer_commandes"].handler(cmds)  # mêmes commandes : pas de 2e validation
        assert "déjà enregistrées" in redit["content"][0]["text"] and len(eq.controle.lire()["validations"]) == 1
        partiel = await o["declarer_commandes"].handler({"tests": cmds["tests"], "installer": []})  # essai9
        assert "déjà enregistrées" in partiel["content"][0]["text"] and len(eq.controle.lire()["validations"]) == 1
        assert ex.lire_commandes(eq.dossier)["installer"] == cmds["installer"]  # rien d'effacé
        apres = await o["lancer_tests"].handler({"cible": "test_calc.py"})
        refus = await o["lancer_tests"].handler({"cible": "--version"})
        appli = await o["lancer_appli"].handler({"secondes": 2})
        return avant, sujet, apres, refus, appli

    avant, sujet, apres, refus, appli = asyncio.run(scenario())
    assert avant.get("is_error") and "aucune commande validée" in avant["content"][0]["text"]
    assert "python -m pytest -q" in sujet and "bac à sable" in sujet
    assert not apres.get("is_error") and "1 passed" in apres["content"][0]["text"]
    assert refus.get("is_error")
    assert "code de sortie 0" in appli["content"][0]["text"]
    assert any(e.get("type") == "commande" for e in eq.journal.lire()[0])


def test_commandes_sans_validation_et_pas_un_terminal():
    eq = Equipe("p", fabrique_client=None)
    eq._serveur_equipe("chef", "chef_projet", ["declarer_commandes", "installer_dependances"])
    o = eq._tous_les_outils

    async def scenario():
        await eq.places.acquire()
        r = [await o["declarer_commandes"].handler({"tests": f"python -m pytest -q -k t{i}"}) for i in range(4)]
        return r

    r = asyncio.run(scenario())
    assert eq.controle.lire()["validations"] == []  # rien demandé à l’utilisateur
    assert ex.lire_commandes(eq.dossier)["tests"] == "python -m pytest -q -k t2"
    assert not r[0].get("is_error") and r[3].get("is_error") and "pas un terminal" in r[3]["content"][0]["text"]
    assert any(e.get("type") == "commandes" for e in eq.journal.lire()[0])


def test_pytest_reste_dans_le_projet(tmp_path):
    """essai8 : sans réglages, pytest remontait jusqu'au pytest.ini de l'équipe (illisible)."""
    code = tmp_path / "p" / "code"
    code.mkdir(parents=True)
    assert ex.preparer_pytest(code, ["python", "-m", "pytest", "-q"])
    assert "[pytest]" in (code / "pytest.ini").read_text()
    assert not ex.preparer_pytest(code, ["python", "-m", "pytest"])          # déjà là
    autre = tmp_path / "q" / "code"
    autre.mkdir(parents=True)
    (autre / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    assert not ex.preparer_pytest(autre, ["pytest"])                       # réglages du projet gardés
    assert not ex.preparer_pytest(autre, ["npm", "test"])                  # pas pytest
    piege = tmp_path / "r" / "code"
    piege.mkdir(parents=True)
    cible = tmp_path / "dehors.txt"
    (piege / "pytest.ini").symlink_to(cible)                               # lien cassé vers l'extérieur
    assert not ex.preparer_pytest(piege, ["pytest"]) and not cible.exists()


def test_pytest_ne_se_bloque_pas_sur_un_piege(tmp_path):
    """Relecture Gemini : FIFO à la place de pyproject.toml, fichier géant."""
    import os
    code = tmp_path / "p" / "code"
    code.mkdir(parents=True)
    os.mkfifo(code / "tox.ini")
    assert not ex.preparer_pytest(code, ["pytest"])  # FIFO : on n'y touche pas, sans bloquer
    autre = tmp_path / "q" / "code"
    autre.mkdir(parents=True)
    with open(autre / "setup.cfg", "wb") as f:
        f.truncate(2 * 1024**3)  # 2 Go « creux »
    assert ex._debut_fichier(autre / "setup.cfg") .startswith("\x00") and ex.preparer_pytest(autre, ["pytest"])


@pytest.mark.skipif(sys.platform != "darwin", reason="dossiers temporaires propres à macOS")
def test_dossier_temp_du_mac_propre_au_projet(tmp_path):
    """Chromium écrit dans le dossier temporaire du Mac (pas TMPDIR) : chaque projet a le sien,
    le reste de ce dossier reste fermé (un essai réel : téléchargements Playwright annulés)."""
    code = tmp_path / "p" / "code"
    code.mkdir(parents=True)
    import os
    base = os.path.realpath(os.confstr(ex.CONFSTR_TEMP))
    intrus = Path(base) / "intrus_equipe_test.txt"
    secret = Path(base) / f"secret_autre_appli_{tmp_path.name}.txt"
    secret.write_text("donnée d'une autre appli")
    (code / "a.py").write_text(
        "import os\n"
        f"try:\n    open({str(secret)!r}).read(); print('LU secret')\nexcept OSError:\n    print('secret illisible')\n"
        f"for p in [{str(intrus)!r}, os.confstr(65537) + 'ok.txt']:\n"
        "    try:\n        open(p, 'w').write('x'); print('ECRIT', p)\n"
        "    except OSError:\n        print('REFUSE', p)\n")
    try:
        s = lancer_dans(code, "python a.py")
        assert f"REFUSE {intrus}" in s.texte and "ECRIT" in s.texte and ex.suffixe_temp(code) in s.texte
        assert not intrus.exists() and "secret illisible" in s.texte
    finally:
        secret.unlink(missing_ok=True)
        import shutil
        for d in ex.dossiers_temp_mac(code):
            shutil.rmtree(d, ignore_errors=True)


def test_bac_a_sable_ne_tue_pas_les_programmes_exterieurs(tmp_path):
    import subprocess
    from orchestrateur.execution import profil
    d = tmp_path.resolve()
    p = profil(d, d, d, False)
    temoin = subprocess.Popen(["/bin/sleep", "30"])
    try:
        for signal_envoye in ("-TERM", "-KILL"):
            r = subprocess.run(["/usr/bin/sandbox-exec", "-p", p, "/bin/kill", signal_envoye, str(temoin.pid)],
                               cwd=d, capture_output=True)
            assert r.returncode != 0 and b"not permitted" in r.stderr
        with pytest.raises(subprocess.TimeoutExpired):
            temoin.wait(timeout=1)  # toujours vivant
        # mais un programme du bac à sable arrête bien ses propres fils
        r = subprocess.run(["/usr/bin/sandbox-exec", "-p", p, "/bin/sh", "-c", "/bin/sleep 20 & kill $!; wait $!; exit 0"],
                           cwd=d, capture_output=True, timeout=10)
        assert r.returncode == 0 and b"not permitted" not in r.stderr
    finally:
        temoin.kill()
        temoin.wait()
