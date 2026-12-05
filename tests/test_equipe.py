"""Tests de l'équipe avec un faux client : aucun appel à Claude."""

import asyncio

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ThinkingBlock, ToolUseBlock

import orchestrateur.config as config
import orchestrateur.notifier as notifier
from orchestrateur.equipe import Equipe


@pytest.fixture(autouse=True)
def projets_temporaires(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DOSSIER_PROJETS", tmp_path)
    monkeypatch.setattr(notifier, "notifier", lambda *a: NOTIFS.append(a))  # pas de vraie notification
    monkeypatch.setattr(Equipe, "INTERVALLE_ATTENTE", 0.01)
    NOTIFS.clear()


NOTIFS = []


def assistant(blocs, mid="m1", entree=100, sortie=20):
    return AssistantMessage(content=blocs, model="haiku", message_id=mid,
                            usage={"input_tokens": entree, "output_tokens": sortie,
                                   "cache_read_input_tokens": 500})


def resultat(texte="fait", erreur=False):
    return ResultMessage(subtype="error_during_execution" if erreur else "success", duration_ms=1,
                         duration_api_ms=1, is_error=erreur, num_turns=1, session_id="s", result=texte)


def faux_client(scenarios):
    """Chaque lancement consomme le scénario suivant (liste de messages)."""
    file = list(scenarios)
    lances = []

    class Faux:
        def __init__(self, options):
            self.options = options
            self.messages = file.pop(0)
            self.interrompu = False
            lances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def query(self, prompt):
            self.prompt = prompt
            self.prompts = getattr(self, "prompts", []) + [prompt]

        async def receive_response(self):
            # Un scénario fait de tuples = un tuple de messages par question (plusieurs tours).
            msgs = self.messages
            if msgs and isinstance(msgs[0], tuple):
                msgs = self.messages.pop(0)
            for m in msgs:
                yield m

        async def interrupt(self):
            self.interrompu = True

    Faux.lances = lances
    return Faux


def lancer(equipe, *a, **k):
    return asyncio.run(equipe.lancer(*a, **k))


def test_agent_journalise_et_rend_rapport():
    Faux = faux_client([[
        assistant([ThinkingBlock("je réfléchis", "sig"), ToolUseBlock("t1", "Write", {"file_path": "a.py"})]),
        assistant([TextBlock("terminé")], mid="m1"),  # même appel : tokens comptés une fois
        resultat("a.py créé"),
    ]])
    eq = Equipe("p", fabrique_client=Faux)
    res = lancer(eq, "executant", "crée a.py", nom="exec")
    assert res.statut == "termine" and res.rapport == "a.py créé"
    assert (res.tokens_entree, res.tokens_sortie) == (100, 20)
    evts, _ = eq.journal.lire()
    assert [e["statut"] for e in evts] == ["actif", "reflexion", "actif", "reflexion", "termine"]
    assert evts[-1]["cache_lu"] == 500
    assert (eq.rapports / "exec.md").read_text().count("a.py créé") == 1
    opts = Faux.lances[0].options
    assert opts.model == "haiku" and opts.setting_sources == [] and opts.permission_mode == "dontAsk"
    assert opts.strict_mcp_config and opts.env["ENABLE_CLAUDEAI_MCP_SERVERS"] == "false"
    assert "mcp__equipe__deleguer" not in opts.allowed_tools  # un exécutant ne délègue pas


def test_chef_recoit_outil_deleguer():
    Faux = faux_client([[resultat()]])
    eq = Equipe("p", fabrique_client=Faux)
    lancer(eq, "chef_projet", "objectif", nom="chef")
    opts = Faux.lances[0].options
    assert "mcp__equipe__deleguer" in opts.allowed_tools and "equipe" in opts.mcp_servers
    assert opts.model == "opus"


def test_budget_depasse_interrompt():
    Faux = faux_client([[assistant([TextBlock("x")], entree=50000, sortie=0), resultat()]])
    eq = Equipe("p", fabrique_client=Faux)
    res = lancer(eq, "executant", "t")
    assert res.statut == "echec" and res.budget_depasse and Faux.lances[0].interrompu
    assert "budget dépassé" in res.rapport  # le tour de rapport a dépassé aussi : pas de faux rapport


def test_budget_depasse_rapport_rattrape():
    """Un essai réel : 8 agents coupés net sans rien rendre. Après l'interruption, un tour pour le rapport."""
    Faux = faux_client([[
        (assistant([TextBlock("je lis")], entree=50000, sortie=0), assistant([TextBlock("suite")], mid="m2"),
         resultat("pas un rapport")),
        (assistant([TextBlock("rapport")], mid="m3", entree=1000, sortie=200), resultat("a.py modifié ; reste b.py")),
    ]])
    eq = Equipe("p", fabrique_client=Faux)
    res = lancer(eq, "executant", "t", nom="exec")
    f = Faux.lances[0]
    assert f.interrompu and len(f.prompts) == 2 and "budget" in f.prompts[1]
    assert res.statut == "echec" and res.budget_depasse
    assert "travail partiel" in res.rapport and "reste b.py" in res.rapport and "pas un rapport" not in res.rapport
    assert "reste b.py" in (eq.rapports / "exec.md").read_text()


def test_rattrapage_sans_outils_et_stop_respecte():
    eq = Equipe("p", fabrique_client=faux_client([]))
    garde = eq._garde("executant", "exec")
    eq._en_rattrapage.add("exec")
    refus = asyncio.run(garde({"tool_name": "Read", "tool_input": {"file_path": "a.py"}}, "t", None))
    assert refus["hookSpecificOutput"]["permissionDecision"] == "deny"
    # Stop pendant l'interruption pour budget : pas de tour de rapport
    Faux = faux_client([[(assistant([TextBlock("x")], entree=50000, sortie=0), resultat()),
                         (resultat("ne doit pas arriver"),)]])
    eq = Equipe("p", fabrique_client=Faux)
    interrompre = Faux.interrupt

    async def interrupt_et_stop(self):  # l’utilisateur clique Stop pendant l'interruption
        await interrompre(self)
        eq.controle.poser_etat("stop")
    Faux.interrupt = interrupt_et_stop
    res = lancer(eq, "executant", "t", nom="exec")
    assert res.statut == "stoppe" and len(Faux.lances[0].prompts) == 1


def test_prompt_dit_budget_et_capacites():
    eq = Equipe("p", fabrique_client=faux_client([]))
    chef = eq.prompt_systeme("chef", "chef_projet")
    assert "Budget : 120000 tokens" in chef or "Budget :" in chef
    assert "- executant : haiku" in chef and "lancer_commande" in chef and "ni git" in chef
    assert "Ce que peuvent faire" not in eq.prompt_systeme("e", "executant")  # il ne délègue pas


def test_escalade_apres_deux_echecs():
    Faux = faux_client([[resultat(erreur=True)], [resultat(erreur=True)], [resultat("ok")]])
    eq = Equipe("p", fabrique_client=Faux)
    res = asyncio.run(eq.deleguer("chef", "chef_projet", "executant", "t"))
    assert res.statut == "termine" and res.modele == "sonnet"
    assert [f.options.model for f in Faux.lances] == ["haiku", "haiku", "sonnet"]
    statuts = [e["statut"] for e in eq.journal.lire()[0]]
    assert "escalade" in statuts


def test_bloque_apres_opus():
    Faux = faux_client([[resultat(erreur=True)]] * 6)
    eq = Equipe("p", fabrique_client=Faux)
    res = asyncio.run(eq.deleguer("chef", "chef_projet", "executant", "t"))
    assert res.statut == "echec" and res.modele == "opus"
    assert eq.journal.lire()[0][-1]["statut"] == "bloque"


def test_delegation_non_autorisee():
    eq = Equipe("p", fabrique_client=faux_client([]))
    with pytest.raises(ValueError):
        asyncio.run(eq.deleguer("x", "executant", "executant", "t"))


@pytest.mark.parametrize("chemin,refuse", [
    ("a.py", False), ("sous/b.py", False), ("../evil.py", True), ("/etc/passwd", True),
])
def test_garde_ecriture(chemin, refuse):
    eq = Equipe("p", fabrique_client=faux_client([]))
    sortie = asyncio.run(eq._garde_ecriture({"tool_name": "Write", "tool_input": {"file_path": chemin}}, None, None))
    assert bool(sortie) == refuse


def test_max_turns_est_un_echec():
    msg = ResultMessage(subtype="error_max_turns", duration_ms=1, duration_api_ms=1,
                        is_error=False, num_turns=30, session_id="s", result="")
    eq = Equipe("p", fabrique_client=faux_client([[msg]]))
    assert lancer(eq, "executant", "t").statut == "echec"


def test_panne_pas_d_escalade():
    class Casse:
        def __init__(self, options): pass
        async def __aenter__(self): raise ConnectionError("réseau")
        async def __aexit__(self, *a): return False
    eq = Equipe("p", fabrique_client=Casse)
    res = asyncio.run(eq.deleguer("chef", "chef_projet", "executant", "t"))
    assert res.erreur_infra and res.modele == "haiku"
    assert "escalade" not in [e["statut"] for e in eq.journal.lire()[0]]


def test_rapports_par_tentative():
    Faux = faux_client([[resultat(erreur=True)], [resultat("ok")]])
    eq = Equipe("p", fabrique_client=Faux)
    asyncio.run(eq.deleguer("chef", "chef_projet", "executant", "t"))
    assert sorted(f.name for f in eq.rapports.iterdir()) == ["executant_1.md", "executant_1_t2.md"]


def test_delegations_paralleles_respectent_la_limite():
    """Un parent qui délègue 2 tâches en parallèle ne libère qu'une place, puis la reprend."""
    eq = Equipe("p", fabrique_client=faux_client([[resultat()], [resultat()]]))
    eq._serveur_equipe("chef", "chef_projet", ["deleguer"])
    maxi = eq.regles["parallele_max"]

    async def scenario():
        await eq.places.acquire()  # le chef occupe une place
        await asyncio.gather(eq._outil_deleguer.handler({"role": "executant", "consigne": "a", "nom": "partie_a"}),
                             eq._outil_deleguer.handler({"role": "executant", "consigne": "b", "nom": "partie_b"}))
        return eq.places._value

    assert asyncio.run(scenario()) == maxi - 1


# ---------- contrôle par l’utilisateur (pause, stop, messages, validation) ----------

def test_notification_au_rendu_racine_seulement():
    eq = Equipe("p", fabrique_client=faux_client([[resultat("fini")], [resultat()]]))
    lancer(eq, "chef_projet", "objectif", nom="chef")
    lancer(eq, "executant", "t", parent="chef")
    assert len(NOTIFS) == 1 and "termine" in NOTIFS[0][0]


def test_stop_avant_demarrage():
    Faux = faux_client([[resultat()]])
    eq = Equipe("p", fabrique_client=Faux)
    eq.controle.poser_etat("stop")
    res = lancer(eq, "executant", "t")
    assert res.statut == "stoppe" and Faux.lances == []


def test_stop_en_cours_interrompt_sans_escalade():
    eq = Equipe("p", fabrique_client=None)

    class Faux:
        lances = []
        def __init__(self, options): Faux.lances.append(self); self.interrompu = False
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def query(self, prompt): pass
        async def interrupt(self): self.interrompu = True
        async def receive_response(self):
            yield assistant([TextBlock("étape 1")])
            eq.controle.poser_etat("stop")  # l’utilisateur appuie sur Stop pendant le travail
            yield assistant([TextBlock("étape 2")], mid="m2")
            yield resultat()

    eq.fabrique_client = Faux
    res = asyncio.run(eq.deleguer("chef", "chef_projet", "executant", "t"))
    assert res.statut == "stoppe" and len(Faux.lances) == 1 and Faux.lances[0].interrompu
    assert eq.journal.lire()[0][-1]["statut"] == "stoppe"


def test_pause_puis_reprise():
    eq = Equipe("p", fabrique_client=faux_client([[resultat("ok")]]))
    eq.controle.poser_etat("pause")

    async def scenario():
        tache = asyncio.create_task(eq.lancer("executant", "t", nom="e"))
        await asyncio.sleep(0.1)
        assert not tache.done()  # bloqué par la pause
        eq.controle.poser_etat("marche")
        return await tache

    res = asyncio.run(scenario())
    assert res.statut == "termine"
    types = [e.get("type") for e in eq.journal.lire()[0]]
    assert types.count("pause") == 2  # mise en pause + reprise


def test_message_utilisateur_relance_le_chef():
    Faux = faux_client([[resultat("première réponse")]])
    eq = Equipe("p", fabrique_client=Faux)
    eq.controle.ajouter_message("ajoute aussi un README")
    prompts = []

    class Faux2(Faux):
        async def query(self, prompt):
            prompts.append(prompt)
            self.messages = [resultat(f"réponse {len(prompts)}")]

    eq.fabrique_client = Faux2
    res = lancer(eq, "chef_projet", "objectif", nom="chef")
    assert len(prompts) == 2 and "README" in prompts[1] and res.rapport == "réponse 2"
    assert eq.controle.prendre_messages() == []  # marqué lu


def test_message_remis_au_retour_de_delegation():
    eq = Equipe("p", fabrique_client=faux_client([[resultat("fait")]]))
    eq.racine = "chef"
    eq._serveur_equipe("chef", "chef_projet", ["deleguer"])
    eq.controle.ajouter_message("pense aux tests")

    async def scenario():
        await eq.places.acquire()
        return await eq._outil_deleguer.handler({"role": "executant", "consigne": "a", "nom": "partie_a"})

    texte = asyncio.run(scenario())["content"][0]["text"]
    assert "fait" in texte and "pense aux tests" in texte


def test_messages_au_chef_de_projet_qui_pilote():
    """L’utilisateur écrit au chef de projet pendant qu'il travaille, sans relais par le chef général."""
    eq = Equipe("p", fabrique_client=None)
    eq.racine = "chef_general"
    eq.controle.ajouter_message("ajoute un README")
    prompts, pilotes = [], []

    class Faux:
        def __init__(self, options):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def query(self, prompt):
            prompts.append(prompt)
            pilotes.append(eq.pilote)
        async def receive_response(self):
            yield resultat(f"réponse {len(prompts)}")

    eq.fabrique_client = Faux
    res = lancer(eq, "chef_projet", "objectif", parent="chef_general", nom="chef_projet_1")
    assert pilotes == ["chef_projet_1", "chef_projet_1"] and "README" in prompts[1]
    assert res.rapport == "réponse 2"
    assert eq.pilote == "chef_general"  # fini : les messages remontent au chef général
    # un exécutant ne reçoit jamais les messages de l’utilisateur
    eq.controle.ajouter_message("autre")
    lancer(eq, "executant", "tâche", parent="chef_general", nom="executant_1")
    assert eq.controle.prendre_messages() == ["autre"]


def test_pilote_avec_deux_chefs_de_projet_en_parallele():
    """Le premier finit avant le second : les messages vont au second, puis remontent à la racine."""
    eq = Equipe("p", fabrique_client=None)
    eq.racine = "chef_general"
    vus = {}
    fin_premier = None

    class Faux:
        def __init__(self, options):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def query(self, prompt):
            self.consigne = prompt
        async def receive_response(self):
            if self.consigne == "deux":
                await fin_premier.wait()  # le second attend que le premier ait fini
                vus["pendant_second"] = eq.pilote
            yield resultat("ok")

    eq.fabrique_client = Faux

    async def scenario():
        nonlocal fin_premier
        fin_premier = asyncio.Event()
        second = asyncio.create_task(eq.lancer("chef_projet", "deux", parent="chef_general", nom="cp2"))
        await asyncio.sleep(0.05)
        await eq.lancer("chef_projet", "un", parent="chef_general", nom="cp1")
        fin_premier.set()
        await second

    asyncio.run(scenario())
    assert vus["pendant_second"] == "cp2" and eq.pilote == "chef_general"


def test_publication_attend_la_validation():
    eq = Equipe("p", fabrique_client=faux_client([[resultat("publié")]]))

    async def scenario():
        tache = asyncio.create_task(eq.deleguer("chef", "chef_general", "publication", "publier"))
        await asyncio.sleep(0.1)
        assert not tache.done()
        vid = eq.controle.lire()["validations"][0]["id"]
        eq.controle.valider(vid)
        return await tache

    res = asyncio.run(scenario())
    assert res.statut == "termine" and res.rapport == "publié"
    assert any(e.get("type") == "validation" for e in eq.journal.lire()[0])


def test_publication_stoppee_sans_validation():
    Faux = faux_client([[resultat()]])
    eq = Equipe("p", fabrique_client=Faux)

    async def scenario():
        tache = asyncio.create_task(eq.deleguer("chef", "chef_general", "publication", "publier"))
        await asyncio.sleep(0.05)
        eq.controle.poser_etat("stop")
        return await tache

    assert asyncio.run(scenario()).statut == "stoppe" and Faux.lances == []


# ---------- chef général et publication ----------

def bash(cmd):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}}


def test_terminal_reserve_a_la_publication():
    eq = Equipe("p", fabrique_client=faux_client([]))
    assert asyncio.run(eq._garde("executant")(bash("git status"), None, None))  # refusé
    assert asyncio.run(eq._garde("publication")(bash("git status"), None, None)) == {}
    assert asyncio.run(eq._garde("publication")(bash("git push --force origin main"), None, None))


def test_publication_reprise_bloquee_sur_sa_branche():
    eq = Equipe("p", fabrique_client=faux_client([]))
    (eq.dossier / "source.json").write_text('{"branche": "equipe/p"}')
    g = eq._garde("publication")
    assert asyncio.run(g(bash("git push -u origin equipe/p"), None, None)) == {}
    assert asyncio.run(g(bash("git push -u origin main"), None, None))


def test_options_publication():
    Faux = faux_client([[resultat()]])
    eq = Equipe("p", fabrique_client=Faux)
    lancer(eq, "publication", "publier", parent="chef")
    o = Faux.lances[0].options
    assert "Bash" in o.allowed_tools and o.env["GIT_CONFIG_VALUE_0"] == "/dev/null"


def test_ecriture_dans_git_refusee():
    eq = Equipe("p", fabrique_client=faux_client([]))
    entree = {"tool_name": "Write", "tool_input": {"file_path": ".git/hooks/pre-commit"}}
    assert asyncio.run(eq._garde_ecriture(entree, None, None))


def test_chef_general_a_ses_outils():
    Faux = faux_client([[resultat()]])
    eq = Equipe("p", fabrique_client=Faux)
    lancer(eq, "chef_general", "objectif", nom="chef_general")
    o = Faux.lances[0].options
    for outil in ("deleguer", "demander_utilisateur", "copier_projet"):
        assert f"mcp__equipe__{outil}" in o.allowed_tools
    assert "Bash" not in o.allowed_tools and "Write" not in o.allowed_tools


def test_demander_utilisateur_attend_la_reponse_en_liberant_sa_place():
    eq = Equipe("p", fabrique_client=faux_client([]))
    eq._serveur_equipe("chef_general", "chef_general", ["deleguer", "demander_utilisateur", "copier_projet"])
    maxi = eq.regles["parallele_max"]

    async def scenario():
        await eq.places.acquire()  # le chef occupe une place
        tache = asyncio.create_task(eq._outils["demander_utilisateur"].handler({"question": "Nouveau ou reprise ?"}))
        await asyncio.sleep(0.05)
        assert eq.places._value == maxi  # place rendue pendant l'attente
        eq.controle.ajouter_message("reprise")
        r = await tache
        return r, eq.places._value

    r, places = asyncio.run(scenario())
    assert r["content"][0]["text"] == "reprise" and places == maxi - 1
    assert len(NOTIFS) == 1 and "question" in NOTIFS[0][0]
    assert [e.get("type") for e in eq.journal.lire()[0]] == ["question", "question"]


def test_demander_utilisateur_stop():
    eq = Equipe("p", fabrique_client=faux_client([]))

    async def scenario():
        await eq.places.acquire()  # comme un vrai agent, le chef occupe une place
        tache = asyncio.create_task(eq.demander_utilisateur("chef", "?"))
        await asyncio.sleep(0.03)
        eq.controle.poser_etat("stop")
        return await tache

    assert "stoppé" in asyncio.run(scenario())


def test_copier_projet(tmp_path, monkeypatch):
    import subprocess
    import orchestrateur.reprise as reprise
    maison = tmp_path / "maison"
    src = maison / "Projets" / "site"
    (src / "node_modules" / "x").mkdir(parents=True)
    (src / "index.html").write_text("<h1>salut</h1>")
    (src / ".env").write_text("CLE=secrete")
    (src / "id_rsa").write_text("clé")
    (src / "app" / "target" / "debug").mkdir(parents=True)  # compilation Rust : exclue
    (src / "app" / "Cargo.toml").write_text("[package]")
    (src / "docs" / "target").mkdir(parents=True)  # simple dossier « target » : gardé
    (src / "docs" / "target" / "a.md").write_text("cible")
    (src / "android" / "build" / "tmp").mkdir(parents=True)  # Gradle Kotlin : exclu
    (src / "android" / "build.gradle.kts").write_text("plugins {}")
    (src / "DerivedData" / "x").mkdir(parents=True)  # Xcode : toujours exclu
    subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
    subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                    "--allow-empty", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(src), "remote", "add", "origin", "https://github.com/moncompte/site.git"], check=True)
    monkeypatch.setattr(reprise.Path, "home", classmethod(lambda cls: maison))
    eq = Equipe("p", fabrique_client=faux_client([]))

    texte = eq.copier_projet("chef", str(src))
    assert (eq.code / "index.html").exists() and not (eq.code / ".env").exists()
    assert not (eq.code / "id_rsa").exists() and not (eq.code / "node_modules").exists()
    assert not (eq.code / "app" / "target").exists() and (eq.code / "app" / "Cargo.toml").exists()
    assert (eq.code / "docs" / "target" / "a.md").exists()
    assert not (eq.code / "android" / "build").exists() and not (eq.code / "DerivedData").exists()
    assert "equipe/p" in texte and (src / "index.html").exists()
    branche = subprocess.run(["git", "-C", str(src), "branch", "--show-current"], capture_output=True, text=True).stdout
    assert branche.strip() == "main"  # l'original n'a pas bougé
    assert eq.contexte_publication().branche == "equipe/p"
    assert eq.contexte_publication().depot == "moncompte/site"  # seule cible d'une pull request
    with pytest.raises(reprise.ErreurReprise):  # une seule reprise par projet
        eq.copier_projet("chef", str(src))


@pytest.mark.parametrize("chemin", ["relatif/x", "/etc", "/Users"])
def test_copier_projet_refuse(chemin):
    import orchestrateur.reprise as reprise
    eq = Equipe("p", fabrique_client=faux_client([]))
    with pytest.raises(reprise.ErreurReprise):
        eq.copier_projet("chef", chemin)


def test_faits_publication_ajoutes_a_la_validation():
    eq = Equipe("p", fabrique_client=faux_client([[resultat("publié")]]))

    async def scenario():
        tache = asyncio.create_task(eq.deleguer("chef", "chef_general", "publication", "publie en public"))
        await asyncio.sleep(0.05)
        eq.controle.valider("v1")
        return await tache

    asyncio.run(scenario())
    sujet = eq.controle.lire()["validations"][0]["sujet"]
    assert "Visibilité imposée : private" in sujet and "git init à faire" in sujet
    assert "Règles de publication" in eq.prompt_systeme("chef_general", "chef_general")
    assert "Règles de publication" not in eq.prompt_systeme("e", "executant")


@pytest.mark.parametrize("chemin", [".GIT/config", "sous/.Git/hooks/x"])
def test_ecriture_git_majuscules_refusee(chemin):
    eq = Equipe("p", fabrique_client=faux_client([]))
    assert asyncio.run(eq._garde_ecriture({"tool_name": "Write", "tool_input": {"file_path": chemin}}, None, None))


def test_copie_securisee(tmp_path, monkeypatch):
    import orchestrateur.reprise as reprise
    maison = tmp_path / "maison"
    src = maison / "Projets" / "site"
    src.mkdir(parents=True)
    (maison / ".config" / "gh").mkdir(parents=True)
    (maison / ".config" / "gh" / "hosts.yml").write_text("token")
    (src / "page.html").write_text("ok")
    (src / "lien_dehors").symlink_to(maison / ".config" / "gh" / "hosts.yml")
    (src / "lien_dedans").symlink_to(src / "page.html")
    monkeypatch.setattr(reprise.Path, "home", classmethod(lambda cls: maison))
    eq = Equipe("p", fabrique_client=faux_client([]))
    with pytest.raises(reprise.ErreurReprise):
        eq.copier_projet("chef", str(maison / ".config" / "gh"))
    eq.copier_projet("chef", str(src))
    assert not (eq.code / "lien_dehors").exists() and (eq.code / "lien_dedans").is_symlink()


def test_copie_attend_la_validation(tmp_path, monkeypatch):
    import orchestrateur.reprise as reprise
    maison = tmp_path / "maison"
    (maison / "Projets" / "site").mkdir(parents=True)
    (maison / "Projets" / "site" / "a.txt").write_text("a")
    monkeypatch.setattr(reprise.Path, "home", classmethod(lambda cls: maison))
    eq = Equipe("p", fabrique_client=faux_client([]))
    eq._serveur_equipe("chef_general", "chef_general", ["deleguer", "demander_utilisateur", "copier_projet"])

    async def scenario():
        await eq.places.acquire()
        tache = asyncio.create_task(eq._outils["copier_projet"].handler({"chemin": str(maison / "Projets" / "site")}))
        await asyncio.sleep(0.05)
        assert not (eq.code / "a.txt").exists()  # rien tant que l’utilisateur n'a pas validé
        eq.controle.valider("v1")
        return await tache

    r = asyncio.run(scenario())
    assert "Copie faite" in r["content"][0]["text"] and (eq.code / "a.txt").exists()


def test_delegation_attend_la_validation_des_commandes(monkeypatch):
    """Le chef déclare ses commandes et délègue en parallèle : l'exécutant ne part qu'après la validation."""
    Faux = faux_client([[resultat("fait")]])
    eq = Equipe("p", fabrique_client=Faux)
    monkeypatch.setitem(eq.regles["execution"], "valider_commandes", True)  # ancien mode
    eq._parents["chef"] = "chef_general"
    eq._serveur_equipe("chef", "chef_projet", ["deleguer", "declarer_commandes"])
    o = eq._tous_les_outils

    async def scenario():
        await eq.places.acquire()
        declaration = asyncio.create_task(o["declarer_commandes"].handler({"tests": "python -m pytest -q"}))
        await asyncio.sleep(0.02)
        delegation = asyncio.create_task(o["deleguer"].handler({"role": "executant", "consigne": "a", "nom": "partie_a"}))
        await asyncio.sleep(0.05)
        assert Faux.lances == []  # l'exécutant attend la validation
        eq.controle.valider("v1")
        await declaration
        return await delegation

    r = asyncio.run(scenario())
    assert "fait" in r["content"][0]["text"] and len(Faux.lances) == 1
    attente = [e for e in eq.journal.lire()[0] if e.get("type") == "validation"][0]
    assert attente["parent"] == "chef_general"  # rangé sous son parent dans l'arbre


# ---------- agent Gemini (faux agy-delegate : aucun quota consommé) ----------

def _faux_agy(tmp_path, sortie: str, code: int = 0, attente: float = 0):
    script = tmp_path / "faux-agy"
    script.write_text("#!/bin/sh\n"
                      f"printf '%s\\n' \"$@\" > {tmp_path / 'args.txt'}\n"
                      f"sleep {attente}\n"
                      f"cat <<'FIN'\n{sortie}\nFIN\nexit {code}\n")
    script.chmod(0o755)
    return script


def _equipe_gemini(tmp_path, script):
    eq = Equipe("pg", fabrique_client=None)
    eq.regles["gemini"]["commande"] = str(script)
    (eq.code / "app.py").write_text("def f():\n    return 1\n")
    (eq.code / "eleves.csv").write_text("nom,note\n")
    return eq


def test_gemini_relit_et_est_journalise(tmp_path):
    script = _faux_agy(tmp_path, "Aucun bug.\n[Gemini : gemini-4-neon-medium, 12345 tokens ; journal : /x/log.log]")
    eq = _equipe_gemini(tmp_path, script)
    res = asyncio.run(eq.deleguer("chef_projet_1", "chef_projet", "gemini", "Relis app.py", ["app.py"]))
    assert res.statut == "termine" and "Aucun bug." in res.rapport and "Gemini :" not in res.rapport
    args = (tmp_path / "args.txt").read_text()
    assert "--file" in args and "app.py" in args and "gemini-4-neon-medium" in args
    fin = [e for e in eq.journal.lire()[0] if e["agent"] == res.agent][-1]
    assert fin["statut"] == "termine" and fin["tokens_entree"] == 12345 and fin["parent"] == "chef_projet_1"


def test_gemini_refuse_donnees_et_chemins_exterieurs(tmp_path):
    eq = _equipe_gemini(tmp_path, _faux_agy(tmp_path, "ne doit pas tourner"))
    for fichiers in (["eleves.csv"], ["../../etc/passwd"], ["/etc/passwd"], ["absent.py"], "app.py"):
        res = asyncio.run(eq.deleguer("chef_projet_1", "chef_projet", "gemini", "Relis", fichiers))
        assert res.statut == "echec" and "refusée" in res.rapport, fichiers
    assert not (tmp_path / "args.txt").exists()


def test_gemini_quota_epuise(tmp_path):
    eq = _equipe_gemini(tmp_path, _faux_agy(tmp_path, "STOP : quota", code=3))
    res = asyncio.run(eq.deleguer("chef_projet_1", "chef_projet", "gemini", "Relis", ["app.py"]))
    assert res.statut == "echec" and "quota Gemini" in res.rapport


def test_gemini_arrete_par_stop(tmp_path):
    eq = _equipe_gemini(tmp_path, _faux_agy(tmp_path, "trop tard", attente=30))

    async def scenario():
        tache = asyncio.create_task(eq.deleguer("chef_projet_1", "chef_projet", "gemini", "Relis", ["app.py"]))
        await asyncio.sleep(0.3)
        eq.controle.poser_etat("stop")
        return await asyncio.wait_for(tache, 10)

    assert asyncio.run(scenario()).statut == "stoppe"


def test_gemini_reessaie_une_fois_apres_un_incident(tmp_path):
    script = tmp_path / "faux-agy"
    compteur = tmp_path / "n"
    script.write_text("#!/bin/sh\n"
                      f"if [ -f {compteur} ]; then echo 'Relu.'; "
                      "echo '[Gemini : gemini-4-neon-medium, 10 tokens ; journal : /x]'; exit 0; fi\n"
                      f"touch {compteur}; echo 'empty conversation id'; exit 1\n")
    script.chmod(0o755)
    eq = _equipe_gemini(tmp_path, script)
    res = asyncio.run(eq.deleguer("chef_projet_1", "chef_projet", "gemini", "Relis", ["app.py"]))
    assert res.statut == "termine" and "Relu." in res.rapport


def test_deux_agents_en_parallele_ne_se_marchent_pas_dessus():
    eq = Equipe("pr", fabrique_client=None)
    eq._parents.update({"chef": "", "a": "chef", "b": "chef", "a_fils": "a"})
    eq._agents_actifs.update({"chef", "a", "b", "a_fils"})

    def ecrire(nom, fichier):
        entree = {"tool_name": "Write", "tool_input": {"file_path": str(eq.code / fichier)}}
        return asyncio.run(eq._garde_ecriture(entree, None, None, nom))

    assert ecrire("a", "app.py") == {}               # a réserve app.py
    refus = ecrire("b", "app.py")                    # b, en parallèle : refusé
    assert refus and "en cours de modification par a" in str(refus)
    assert ecrire("b", "autre.py") == {}             # un autre fichier : permis
    assert ecrire("a_fils", "app.py") == {}          # le sous-agent de a : permis (a l'attend)
    assert ecrire("chef", "app.py")                  # le chef, pendant que a travaille : refusé
    assert ecrire("b", "APP.py")                     # même fichier sur Mac (casse) : refusé
    eq._agents_actifs.discard("a_fils"); eq._liberer_fichiers("a_fils")  # rendu à a
    assert ecrire("b", "app.py")                     # toujours à a
    eq._agents_actifs.discard("a"); eq._liberer_fichiers("a")            # a a fini : rendu au chef
    assert ecrire("b", "app.py") == {}               # le chef attend b : permis



def test_gemini_delai_depasse_sans_second_essai(tmp_path):
    eq = _equipe_gemini(tmp_path, _faux_agy(tmp_path, "trop lent", attente=30))
    eq.regles["gemini"]["delai"] = 0.3
    res = asyncio.run(asyncio.wait_for(
        eq.deleguer("chef_projet_1", "chef_projet", "gemini", "Relis", ["app.py"]), 10))
    assert res.statut == "echec"
    assert not [e for e in eq.journal.lire()[0] if "nouvel essai" in (e.get("message") or "")]


def test_gemini_garde_fous_des_fichiers(tmp_path):
    from orchestrateur import gemini as gm
    eq = _equipe_gemini(tmp_path, _faux_agy(tmp_path, ""))
    (eq.code / ".env").write_text("SECRET=1")
    (eq.code / "gros.py").write_text("x" * 300_000)
    dehors = tmp_path / "dehors"; dehors.mkdir(); (dehors / "s.py").write_text("")
    (eq.code / "lien").symlink_to(dehors)
    for mauvais in ([".env"], ["gros.py"], ["lien/s.py"], ["app.py"] * 11, ["dump.sql"]):
        with pytest.raises(gm.ErreurGemini):
            gm.fichiers_autorises(eq.code, mauvais, eq.regles)
    assert gm.fichiers_autorises(eq.code, ["app.py"], eq.regles)[0].name == "app.py"



def test_noms_par_fonction():
    from orchestrateur.equipe import nom_de_fonction
    eq = Equipe("p", fabrique_client=None)
    assert nom_de_fonction("Export PDF") == "export_pdf" and nom_de_fonction("Barre d'outils !") == "barre_d_outils"
    assert nom_de_fonction("../../xy") == "xy" and nom_de_fonction("1 er") == "" and nom_de_fonction(None) == ""
    assert eq.nom_libre("executant", "Export PDF") == "export_pdf"
    assert eq.nom_libre("executant", "export pdf") == "export_pdf_2"  # déjà pris
    assert eq.nom_libre("executant") == "executant_1" and eq.nom_libre("executant", "!!") == "executant_2"


class _Conversation:
    """Faux client qui note les consignes et les options (reprise de session)."""
    vus = []

    def __init__(self, options):
        self.options = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def query(self, prompt):
        _Conversation.vus.append((self.options.resume, prompt))

    async def receive_response(self):
        yield resultat(f"réponse {len(_Conversation.vus)}")


def test_message_a_un_agent_precis():
    eq = Equipe("p", fabrique_client=_Conversation)
    _Conversation.vus = []
    eq.racine = "chef_projet"
    eq._agents_actifs.update({"chef_projet", "export_pdf"})
    eq.controle.ajouter_message("pour le chef")
    eq.controle.ajouter_message("mets la marge à 2 cm", pour="export_pdf")
    eq.controle.ajouter_message("revois le bouton", pour="barre_outils")  # a déjà fini
    assert eq.messages_pour("export_pdf") == ["mets la marge à 2 cm"]
    pour_chef = eq.messages_pour("chef_projet")
    assert pour_chef[0] == "pour le chef" and "barre_outils, qui a fini sa tâche : redélègue-lui" in pour_chef[1]
    # un exécutant en plein travail reçoit son message à la fin de son étape et continue
    eq._agents_actifs.clear()
    eq.controle.ajouter_message("et ajoute un test", pour="tests_export")
    res = lancer(eq, "executant", "écris les tests", parent="chef_projet", nom="tests_export")
    assert [p for _, p in _Conversation.vus][-1].endswith("et ajoute un test") and res.rapport == "réponse 2"
    with pytest.raises(ValueError):
        eq.controle.ajouter_message("x", pour="../chef")


def test_retouche_reprend_la_conversation_de_l_agent():
    eq = Equipe("p", fabrique_client=_Conversation)
    _Conversation.vus = []
    lancer(eq, "executant", "fais l'export", parent="chef_projet", nom="export_pdf")
    fin = eq.infos_agent("export_pdf")
    assert fin["session"] == "s" and fin["parent"] == "chef_projet" and fin["role"] == "executant"
    eq2 = Equipe("p", fabrique_client=_Conversation)  # nouveau processus (essai fini)
    res = asyncio.run(eq2.retoucher("export_pdf", "la marge est trop grande"))
    reprise, consigne = _Conversation.vus[-1]
    assert reprise == "s" and "la marge est trop grande" in consigne and res.statut == "termine"
    with pytest.raises(ValueError):
        asyncio.run(eq2.retoucher("inconnu", "x"))


def test_retouche_garde_le_rapport_initial_et_les_noms():
    eq = Equipe("p", fabrique_client=_Conversation)
    lancer(eq, "executant", "fais", parent="chef_projet", nom="export_pdf")
    eq2 = Equipe("p", fabrique_client=_Conversation)
    assert eq2.nom_libre("executant", "export pdf") == "export_pdf_2"  # nom déjà pris dans le journal
    eq2.controle.ajouter_message("et aussi le titre")  # sans destinataire : pour l'agent retouché
    asyncio.run(eq2.retoucher("export_pdf", "corrige"))
    assert (eq2.rapports / "export_pdf.md").exists() and (eq2.rapports / "export_pdf_retouche1.md").exists()
    assert "et aussi le titre" in _Conversation.vus[-1][1]


# ---------- équipe permanente (4 déc. 2026 : un agent par partie, gardé) ----------

def test_meme_nom_meme_agent_qui_reprend_sa_conversation():
    _Conversation.vus = []
    eq = Equipe("p", fabrique_client=_Conversation)
    r1 = asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "fais l'export", fonction="Export PDF"))
    r2 = asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "corrige la marge", fonction="export pdf"))
    assert r1.agent == r2.agent == "export_pdf"
    assert _Conversation.vus[0][0] is None and _Conversation.vus[1][0] == "s"  # 2e tâche : session reprise
    assert "tu te souviens" in _Conversation.vus[1][1] and "corrige la marge" in _Conversation.vus[1][1]
    assert (eq.rapports / "export_pdf.md").exists() and (eq.rapports / "export_pdf-tache2.md").exists()
    assert list(eq.equipe_actuelle()) == ["export_pdf"] and eq.equipe_actuelle()["export_pdf"]["taches"] == 2
    # Une autre instance (nouvel essai, relance) retrouve le même agent dans le journal
    eq2 = Equipe("p", fabrique_client=_Conversation)
    assert asyncio.run(eq2.deleguer("chef_projet", "chef_projet", "executant", "x", fonction="export_pdf")).agent == "export_pdf"
    assert (eq2.rapports / "export_pdf-tache3.md").exists()


def test_equipe_nom_d_un_autre_role_et_plafond(monkeypatch):
    eq = Equipe("p", fabrique_client=_Conversation)
    asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "a", fonction="encre"))
    eq.journal.ecrire("vieux", "termine", role="reviewer", modele="sonnet", session="s9")  # ancien journal
    with pytest.raises(ValueError, match="déjà un agent reviewer"):
        asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "b", fonction="vieux"))
    monkeypatch.setitem(eq.regles, "agents_max", 2)
    asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "b", fonction="export"))
    with pytest.raises(ValueError, match="maximum 2") as e:
        asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "c", fonction="impression"))
    assert "encre" in str(e.value) and "export" in str(e.value)  # la liste pour choisir
    assert asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "d", fonction="encre")).agent == "encre"
    # Rôles uniques : hors plafond, toujours au nom du rôle (un relecteur reste possible équipe pleine)
    assert asyncio.run(eq.deleguer("chef_projet", "chef_projet", "reviewer", "relis", fonction="relecture")).agent == "reviewer"
    monkeypatch.setitem(eq.regles["roles"]["chef_projet"], "delegue_a", ["lead_front", "reviewer", "executant"])
    assert asyncio.run(eq.deleguer("chef_projet", "chef_projet", "lead_front", "ui", fonction="interface")).agent == "lead_front"


def test_nouvelle_tache_repart_avec_le_modele_du_role():
    """Un exécutant passé à Sonnet après 2 échecs ne reste pas sur Sonnet pour ses tâches suivantes."""
    Faux = faux_client([[resultat(erreur=True)], [resultat(erreur=True)], [resultat("ok")], [resultat("ok2")]])
    eq = Equipe("p", fabrique_client=Faux)
    assert asyncio.run(eq.deleguer("chef", "chef_projet", "executant", "t", fonction="encre")).modele == "sonnet"
    r = asyncio.run(eq.deleguer("chef", "chef_projet", "executant", "t2", fonction="encre"))
    assert r.modele == "haiku" and Faux.lances[-1].options.resume == "s"  # même conversation, modèle du rôle


def test_un_seul_chef_de_projet_et_agent_occupe():
    eq = Equipe("p", fabrique_client=_Conversation)
    a = asyncio.run(eq.deleguer("chef_general", "chef_general", "chef_projet", "fais", fonction="chef_demo"))
    b = asyncio.run(eq.deleguer("chef_general", "chef_general", "chef_projet", "encore"))
    assert a.agent == b.agent == "chef_projet"
    eq._agents_actifs.add("chef_projet")
    with pytest.raises(ValueError, match="travaille déjà"):
        asyncio.run(eq.deleguer("chef_general", "chef_general", "chef_projet", "x"))


def test_outil_deleguer_exige_un_nom():
    eq = Equipe("p", fabrique_client=_Conversation)
    eq._serveur_equipe("chef", "chef_projet", [])

    async def scenario():
        await eq.places.acquire()
        return await eq._outil_deleguer.handler({"role": "executant", "consigne": "a"})
    r = asyncio.run(scenario())
    assert r.get("is_error") and "Donne 'nom'" in r["content"][0]["text"]


def test_agent_repris_son_historique_ne_compte_pas_dans_le_budget():
    """Repris après la fin du cache, un agent recharge toute sa conversation : ce n'est pas sa tâche."""
    Faux = faux_client([[
        AssistantMessage(content=[TextBlock("je reprends")], model="haiku", message_id="m1",
                         usage={"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 90000}),
        resultat("corrigé")]])
    eq = Equipe("p", fabrique_client=Faux)
    res = lancer(eq, "executant", "corrige", nom="encre", reprise="s0")
    assert res.statut == "termine" and not res.budget_depasse


def test_prompt_chef_liste_l_equipe():
    eq = Equipe("p", fabrique_client=_Conversation)
    asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "écris l'export PDF", fonction="export_pdf"))
    prompt = eq.prompt_systeme("chef_projet", "chef_projet")
    assert "Agents déjà dans l'équipe" in prompt and "- export_pdf (executant" in prompt and "export PDF" in prompt


def test_delegations_paralleles_au_meme_nom_et_noms_reserves():
    class Lent(_Conversation):
        async def query(self, prompt):
            await asyncio.sleep(0.05)  # la 1re délégation est encore en cours quand la 2e arrive
            await super().query(prompt)
    eq = Equipe("p", fabrique_client=Lent)

    async def scenario():
        return await asyncio.gather(
            eq.deleguer("chef_projet", "chef_projet", "executant", "a", fonction="encre"),
            eq.deleguer("chef_projet", "chef_projet", "executant", "b", fonction="encre"), return_exceptions=True)
    r = asyncio.run(scenario())
    assert sum(isinstance(x, ValueError) and "travaille déjà" in str(x) for x in r) == 1
    with pytest.raises(ValueError, match="réservé"):
        asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "c", fonction="chef_projet"))
    assert not eq._reserves  # réservations rendues


def test_conversation_introuvable_l_agent_repart_a_neuf():
    class Panne(_Conversation):
        async def query(self, prompt):
            if self.options.resume:
                raise RuntimeError("session introuvable")
            await super().query(prompt)
    _Conversation.vus = []
    eq = Equipe("p", fabrique_client=_Conversation)
    asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "fais", fonction="encre"))
    eq.fabrique_client = Panne
    r = asyncio.run(eq.deleguer("chef_projet", "chef_projet", "executant", "corrige", fonction="encre"))
    assert r.statut == "termine" and r.agent == "encre"
    assert _Conversation.vus[-1] == (None, "corrige")  # consigne d'origine, sans « tu te souviens »


def test_gemini_sans_nom_reste_permis():
    eq = Equipe("p", fabrique_client=_Conversation)
    eq._serveur_equipe("chef", "chef_projet", [])
    schema = eq._outil_deleguer.input_schema
    assert "nom" not in schema["required"]


def test_tours_et_rapport_des_chefs(tmp_path):
    eq = Equipe("p", fabrique_client=faux_client([]))
    assert eq.tours_max("chef_projet") == 60 and eq.tours_max("executant") == eq.regles["tours_max"]
    assert eq.longueur_rapport("chef_projet") == 600 and eq.longueur_rapport("executant") == 300
    assert "600 mots" in eq.prompt_systeme("chef_projet", "chef_projet")
    assert "Tours : 60" in eq.prompt_systeme("chef_projet", "chef_projet")
    assert "lead_front" not in eq.regles["roles"]["chef_projet"]["delegue_a"]  # plus d'étage de leads


def test_prompt_signale_les_consignes_du_projet():
    eq = Equipe("p", fabrique_client=faux_client([]))
    assert "Consignes du projet" not in eq.prompt_systeme("e", "executant")
    eq.code.mkdir(parents=True, exist_ok=True)
    (eq.code / "CLAUDE.md").write_text("Fin d'étape : CHANGELOG.\n")
    assert "Consignes du projet" in eq.prompt_systeme("e", "executant") and "CLAUDE.md" in eq.prompt_systeme("e", "executant")
