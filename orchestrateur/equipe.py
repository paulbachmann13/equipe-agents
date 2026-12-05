"""Lancement des agents d'un projet et délégation entre eux (Claude Agent SDK).

Un agent = un rôle (roles/<role>.md), un modèle, un dossier (projets/<p>/agents/<nom>/).
Le code produit va dans projets/<p>/code/ ; aucun agent ne peut écrire ailleurs.
Un agent qui a le droit de déléguer reçoit l'outil `deleguer`, qui lance un
autre agent et lui renvoie son rapport court : la hiérarchie n'a pas de limite
de profondeur.
"""

import asyncio
import json
import os
import re
import signal
import subprocess
import unicodedata
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookMatcher,
    ResultMessage,
    TextBlock,
    ThinkingBlock,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)

from . import notifier as _notifier
from .config import RACINE, charger_regles, dossier_projet
from .controle import Controle
from .journal import Journal
from .publication import Contexte, verifier
from .reprise import ErreurReprise, copier
from . import execution as ex
from . import gemini as gm
from .fusion import ErreurFusion, Fusion
from .explications import expliquer_commandes, expliquer_publication

OUTILS_ECRITURE = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
# Fichiers de consignes d'un projet repris (CLAUDE.md…) : les agents ne les chargent pas d'eux-mêmes
# (setting_sources=[]), on leur dit qu'ils existent. Un essai réel : version et CHANGELOG oubliés.
FICHIERS_CONSIGNES = ("CLAUDE.md", "AGENTS.md", "CONTRIBUTING.md")
ROLES_CHEFS = ("chef_general", "chef_projet")
LONGUEUR_MESSAGE = 2000  # caractères gardés par événement de réflexion


MENTION_FUSION = re.compile(r"fusionner\s*[=:]\s*(true|vrai|oui)|version\s*[=:]\s*[\"']?v\d", re.I)


@dataclass
class Resultat:
    agent: str
    role: str
    modele: str
    statut: str  # termine | echec | stoppe
    rapport: str
    tokens_entree: int = 0
    tokens_sortie: int = 0
    budget_depasse: bool = False
    erreur_infra: bool = False  # CLI, réseau, quota : réessayer avec un autre modèle n'aide pas


def tronquer_mots(texte: str, n: int) -> str:
    mots = texte.split()
    return texte if len(mots) <= n else " ".join(mots[:n]) + " […]"



def nom_de_fonction(texte) -> str:
    """« Export PDF » → « export_pdf » : minuscules sans accents, 2 à 30 caractères, sinon ""."""
    if not isinstance(texte, str):
        return ""
    t = unicodedata.normalize("NFKD", texte).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z0-9]+", "_", t).strip("_")[:30].strip("_")
    return t if len(t) >= 2 and t[0].isalpha() else ""

# Un seul agent de ces rôles par projet, au nom du rôle (l’utilisateur : équipe stable). Le plafond `agents_max`
# ne compte que les autres (exécutants) : un relecteur reste possible quand l'équipe est pleine.
ROLES_UNIQUES = ("chef_projet", "lead_front", "lead_back", "reviewer", "publication")


class Equipe:
    """Les agents d'un projet. `fabrique_client` est remplaçable pour les tests."""

    INTERVALLE_ATTENTE = 0.5  # secondes entre deux lectures de controle.json (pause, validation)

    def __init__(self, projet: str, fabrique_client=ClaudeSDKClient, notifier=None):
        self.projet = projet
        self.regles = charger_regles()
        self.dossier = dossier_projet(projet)
        self.code = self.dossier / "code"
        self.rapports = self.dossier / self.regles["rapports"]["dossier"]
        for d in (self.code, self.rapports, self.dossier / "agents"):
            d.mkdir(parents=True, exist_ok=True)
        self.journal = Journal.du_projet(projet)
        self.controle = Controle.du_projet(projet)
        self.notifier = notifier or _notifier.notifier
        self.racine = ""  # nom de l'agent racine (celui qui a lancé l'essai)
        # Destinataire des messages de l’utilisateur : le dernier chef de projet actif, sinon la racine
        # (4 déc. 2026 : pas de relais par le chef général, qui résumerait et coûterait des tokens).
        self._pilotes: list[str] = []
        self.places = asyncio.BoundedSemaphore(self.regles["parallele_max"])
        self.fabrique_client = fabrique_client
        self._compteurs: dict[str, int] = {}
        self._delegations: dict[str, int] = {}  # délégations en cours par parent
        self._parents: dict[str, str] = {}      # parent de chaque agent (pour journaliser ses attentes)
        self._validations_en_cours: dict[str, asyncio.Event] = {}  # declarer_commandes en attente, par agent
        self._en_rattrapage: set[str] = set()   # budget atteint : l'agent ne fait plus que son rapport
        self._declarations: dict[str, int] = {}  # declarer_commandes par agent (pas un terminal)
        # noms d'agents déjà pris (journal compris : une suite ou une retouche n'écrase pas un ancien rapport)
        self._noms: set[str] = {e["agent"] for e in self.journal.lire()[0] if e.get("agent")}
        self._reservations: dict[str, str] = {}  # fichier → agent qui le modifie (travail en parallèle)
        self._agents_actifs: set[str] = set()
        self._reserves: set[str] = set()  # noms choisis par une délégation qui n'a pas encore démarré

    # ---------- noms et options ----------

    def nom_libre(self, role: str, fonction: str | None = None) -> str:
        """Nom d'un nouvel agent : sa fonction si le chef en donne une (« export_pdf », décision du 4 déc. 2026 :
        il sait à qui parler), sinon rôle + numéro. Toujours unique et sûr comme nom de fichier."""
        base = nom_de_fonction(fonction) if fonction else ""
        if base and base not in self._noms:
            nom = base
        elif base:
            i = 2
            while f"{base}_{i}" in self._noms:
                i += 1
            nom = f"{base}_{i}"
        else:
            while True:
                self._compteurs[role] = self._compteurs.get(role, 0) + 1
                nom = f"{role}_{self._compteurs[role]}"
                if nom not in self._noms:
                    break
        self._noms.add(nom)
        return nom

    def prompt_systeme(self, nom: str, role: str) -> str:
        consignes = (RACINE / "roles" / f"{role}.md").read_text(encoding="utf-8")
        if "publication" in self.regles["roles"][role].get("delegue_a", []):
            consignes += f"\n\nRègles de publication actuelles (ne les contredis pas) :\n{self.faits_publication()}"
        r = self.regles["roles"][role]
        delegues = [d for d in r.get("delegue_a", []) if d != "gemini"]
        if delegues:
            consignes += ("\n\nCe que peuvent faire les agents à qui tu délègues (rien d'autre : n'en demande "
                          "pas plus, ils rendraient « impossible ») :\n"
                          + "\n".join(f"- {d} : {self.capacites(d)}" for d in delegues)
                          + "\nPersonne dans l'équipe n'a de terminal : ni git, ni commit, ni npm/pip à la main. "
                          "Le commit, le push et la pull request sont faits à la fin par l'agent publication. "
                          "Un build, une vérification de types ou un « git status » : une commande nommée "
                          "(declarer_commandes, champ 'autres'), lancée avec lancer_commande.")
        if delegues:
            consignes += ("\n\nAgents déjà dans l'équipe du projet (réutilise celui dont c'est la partie : même nom "
                          f"= il reprend avec sa mémoire) :\n{self.description_equipe(sauf=nom, roles=r.get('delegue_a', []))}")
        mots = self.longueur_rapport(role)
        budget = r.get("budget_tokens") or 0
        tours = self.tours_max(role)
        consignes_projet = [f for f in FICHIERS_CONSIGNES
                            if (self.code / f).is_file() and not (self.code / f).is_symlink()]
        economie = (f"Budget : {budget} tokens pour toute ta tâche (lectures comprises). S'il est atteint, tu es "
                    f"arrêté et tu ne fais plus que ton rapport. Économise : Grep avant de lire ; sur un gros "
                    f"fichier, Read avec offset/limit sur la partie utile seulement ; ne relis pas un fichier "
                    f"déjà lu.\n" if budget else "")
        return (
            f"{consignes}\n\n---\nTu es l'agent « {nom} » du projet « {self.projet} ».\n"
            f"Dossier de travail (code) : {self.code}\n"
            f"Tu ne peux écrire que dans ce dossier.\n"
            f"{economie}"
            f"Tours : {tours} au plus (un appel d'outil = un tour). Garde-en quelques-uns pour ton rapport.\n"
            + (f"Consignes du projet (conventions, fin d'étape, version, changelog…) : {', '.join(consignes_projet)} "
               f"à la racine du code. Elles s'appliquent à ton travail : lis la partie utile (Grep), pas tout.\n"
               if consignes_projet else "")
            + f"Ta réponse finale est ton rapport : {mots} mots au plus, jamais le code en entier.\n"
            f"Langue : réfléchis et écris en français, y compris dans tes réflexions internes "
            f"(l’utilisateur les lit en direct)."
        )

    def longueur_rapport(self, role: str) -> int:
        """Rapport des chefs plus long (5 déc. 2026) : celui d’un essai réel, coupé à 300 mots,
        perdait la fin (sécurité, fonctions ajoutées)."""
        r = self.regles["rapports"]
        return (r.get("longueur_max_mots_chefs") or r["longueur_max_mots"]) if role in ROLES_CHEFS else r["longueur_max_mots"]

    def tours_max(self, role: str) -> int:
        return int(self.regles["roles"][role].get("tours_max") or self.regles["tours_max"])

    OUTILS_LISIBLES = {"Read": "lire", "Glob": "chercher des fichiers", "Grep": "chercher dans le code",
                       "Write": "écrire", "Edit": "modifier", "Bash": "git/gh limités",
                       "lancer_tests": "lancer_tests", "lancer_appli": "lancer_appli",
                       "lancer_commande": "lancer_commande", "installer_dependances": "installer_dependances",
                       "declarer_commandes": "declarer_commandes", "deleguer": "déléguer"}

    def capacites(self, role: str) -> str:
        """Ce qu'un rôle peut faire, tiré de regles.yaml (toujours à jour)."""
        r = self.regles["roles"][role]
        noms = [self.OUTILS_LISIBLES.get(o, o) for o in r.get("outils", []) + r.get("outils_equipe", [])]
        if r.get("delegue_a"):
            noms.append("déléguer à " + ", ".join(r["delegue_a"]))
        return f"{r['modele']}, budget {r.get('budget_tokens', 0)} tokens ; " + ", ".join(noms)

    @staticmethod
    def _refus(raison: str) -> dict:
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                       "permissionDecision": "deny", "permissionDecisionReason": raison}}

    async def _garde_ecriture(self, entree, _tool_use_id, _contexte, nom: str = ""):
        """Hook PreToolUse : refuse toute écriture hors de projets/<p>/code/, et dans .git
        (un « hook » git écrit par un agent serait exécuté au commit de la publication)."""
        if entree.get("tool_name") not in OUTILS_ECRITURE:
            return {}
        try:
            params = entree.get("tool_input") or {}
            chemin = params.get("file_path") or params.get("notebook_path")
            if isinstance(chemin, str) and chemin:
                cible, code = (self.code / chemin).resolve(), self.code.resolve()
                # en minuscules : sur Mac, .GIT et .git sont le même dossier
                if cible.is_relative_to(code) and ".git" not in [x.lower() for x in cible.relative_to(code).parts]:
                    return self._reserver(cible, nom)
        except Exception:
            pass  # entrée inattendue : on refuse
        return self._refus(f"écriture interdite hors de {self.code} (et dans .git)")

    # ---------- agents qui écrivent en parallèle ----------

    def _lignee(self, nom: str) -> set[str]:
        """L'agent et ses ancêtres (son chef, le chef de son chef…)."""
        vus = set()
        while nom and nom not in vus:
            vus.add(nom)
            nom = self._parents.get(nom, "")
        return vus

    def _reserver(self, fichier: Path, nom: str) -> dict:
        """Un fichier modifié par un agent lui est réservé jusqu'à la fin de son travail.
        Seul un sous-agent de son titulaire peut y écrire (son chef l'attend) ; les agents
        parallèles, et le chef lui-même tant que son sous-agent travaille, sont refusés."""
        if not nom:
            return {}
        cle = str(fichier).casefold()  # Mac : App.py et app.py sont le même fichier
        titulaire = self._reservations.get(cle)
        if titulaire and titulaire != nom and titulaire not in self._lignee(nom):
            relatif = fichier.relative_to(self.code.resolve())
            return self._refus(f"{relatif} est en cours de modification par {titulaire}, qui travaille en parallèle. "
                               f"Ne touche pas à ce fichier : attends son rapport, ou signale-le dans ton rapport "
                               f"pour que ton chef répartisse le travail.")
        if not titulaire or titulaire in self._lignee(nom):
            self._reservations[cle] = nom  # le sous-agent prend la main ; rendue à la fin de son travail
        return {}

    def _liberer_fichiers(self, nom: str) -> None:
        parent = self._parents.get(nom, "")
        for f, titulaire in list(self._reservations.items()):
            if titulaire == nom:
                if parent and parent in self._agents_actifs:
                    self._reservations[f] = parent  # le chef reste responsable du fichier
                else:
                    del self._reservations[f]

    def contexte_publication(self) -> Contexte:
        """Règles de publication : config + branche imposée si le projet est une reprise."""
        pub = self.regles["publication"]
        branche = depot = None
        source = self.dossier / "source.json"
        if source.exists():
            info = json.loads(source.read_text(encoding="utf-8"))
            branche, depot = info.get("branche"), info.get("depot")
        return Contexte(compte=pub["compte_github"], visibilite=pub["visibilite"],
                        pages=bool(pub["pages"]), branche=branche, depot=depot)

    def env_git(self) -> dict:
        """git sans hooks (aucun script du dépôt n'est exécuté) et sans invite interactive ;
        GIT_CEILING_DIRECTORIES : git ne remonte jamais au-dessus du dossier du projet ;
        gh : pas de pager, d'éditeur ni de navigateur (ils lanceraient un programme),
        et pas de dépôt ou d'hôte imposé par l'environnement de l’utilisateur."""
        return dict(GIT_CEILING_DIRECTORIES=str(self.dossier), GIT_CONFIG_COUNT="2", GIT_CONFIG_KEY_0="core.hooksPath",
                    GIT_CONFIG_VALUE_0="/dev/null", GIT_CONFIG_KEY_1="core.fsmonitor", GIT_CONFIG_VALUE_1="false",
                    GIT_TERMINAL_PROMPT="0", GH_PROMPT_DISABLED="1",
                    GH_PAGER="cat", PAGER="cat", GH_EDITOR="", EDITOR="", VISUAL="", GH_BROWSER="",
                    BROWSER="", GH_REPO="", GH_HOST="")

    def faits_publication(self) -> str:
        """Faits établis par l'orchestrateur (pas par un agent), ajoutés à la consigne
        de publication : c'est ce que l’utilisateur valide, et ce que la garde imposera."""
        ctx = self.contexte_publication()
        git = "oui" if (self.code / ".git").exists() else "non (git init à faire)"
        lignes = [f"Compte GitHub : {ctx.compte}", f"Visibilité imposée : {ctx.visibilite}",
                  f"GitHub Pages : {'permis' if ctx.pages else 'non'}", f"Dépôt git dans le dossier de code : {git}"]
        if (self.code / ".git").exists():
            r = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                                "-C", str(self.code), "remote", "get-url", "origin"],
                               capture_output=True, text=True, timeout=10)
            lignes.append(f"Dépôt distant origin : {r.stdout.strip() or 'aucun'}")
        if ctx.branche:
            lignes.append(f"Reprise : on pousse seulement sur la branche {ctx.branche}")
            if ctx.depot and ctx.depot.split("/")[0] == ctx.compte:
                if self.regles["publication"].get("fusion_auto"):
                    lignes.append(f"Pull request : ouverte sur {ctx.depot} vers main ou master ; l'agent ne la fusionne "
                                  "jamais lui-même. Fusion (et étiquette vX.Y.Z) faite ensuite par l'orchestrateur, "
                                  "seulement si deleguer l'a demandé (fusionner, version) et que les tests GitHub sont verts")
                else:
                    lignes.append(f"Pull request : peut être ouverte sur {ctx.depot} vers main ou master, "
                                  "jamais fusionnée (l’utilisateur clique sur Merge)")
            else:
                lignes.append("Pull request : impossible (dépôt d'origine hors du compte ou inconnu)")
        return "[Règles imposées par l'orchestrateur]\n" + "\n".join(f"- {l}" for l in lignes)

    def _garde(self, role: str, nom: str = ""):
        """Hook PreToolUse d'un agent : écriture dans code/ seulement ; terminal réservé
        à la publication, limité aux commandes git/gh vérifiées une par une."""
        async def garde(entree, tool_use_id, contexte):
            if nom in self._en_rattrapage:
                return self._refus("budget épuisé : plus aucun outil, rends seulement ton rapport final")
            if entree.get("tool_name") == "Bash":
                if role != self.regles["publication"]["role_autorise"]:
                    return self._refus("terminal réservé à l'agent Publication")
                try:
                    raison = verifier(str((entree.get("tool_input") or {}).get("command", "")),
                                      self.contexte_publication())
                except Exception as e:
                    raison = f"vérification impossible : {e}"
                return self._refus(f"commande refusée : {raison}") if raison else {}
            return await self._garde_ecriture(entree, tool_use_id, contexte, nom)
        return garde

    def messages_pour(self, nom: str) -> list[str]:
        """Messages de l’utilisateur pour cet agent : ceux qui lui sont adressés ; et, s'il pilote, ceux sans
        destinataire ou pour un agent qui a déjà fini (le chef fera corriger)."""
        pilote = nom == self.pilote

        def accepte(m):
            pour = m.get("pour") or ""
            return pour == nom or (pilote and (not pour or pour not in self._agents_actifs))

        return [m["texte"] if (m.get("pour") or nom) == nom else
                f"(Pour {m['pour']}, qui a fini sa tâche : redélègue-lui avec le même nom, il s'en souvient) {m['texte']}"
                for m in self.controle.prendre(accepte)]

    def options(self, nom: str, role: str, modele: str, reprise: str | None = None) -> ClaudeAgentOptions:
        r = self.regles["roles"][role]
        outils = list(r.get("outils", []))
        serveurs = {}
        outils_equipe = (["deleguer"] if r.get("delegue_a") else []) + list(r.get("outils_equipe", []))
        if outils_equipe:
            serveurs["equipe"] = self._serveur_equipe(nom, role, outils_equipe)
            outils += [f"mcp__equipe__{o}" for o in outils_equipe]
        env = {"ENABLE_CLAUDEAI_MCP_SERVERS": "false",
               "MCP_TOOL_TIMEOUT": "86400000"}  # deleguer / demander_utilisateur peuvent attendre longtemps
        if "Bash" in outils:
            env.update(self.env_git())
        (self.dossier / "agents" / nom).mkdir(parents=True, exist_ok=True)
        return ClaudeAgentOptions(
            model=self.regles["modeles"][modele],
            system_prompt=self.prompt_systeme(nom, role),
            tools=outils,               # seuls ces outils existent pour l'agent
            allowed_tools=outils,       # et sont autorisés sans demande
            permission_mode="dontAsk",  # tout le reste est refusé
            mcp_servers=serveurs,
            # Sans ces deux lignes, les connecteurs claude.ai du compte (Gmail, Drive…)
            # se chargent au 2e appel : ~90 000 tokens de définitions d'outils en plus.
            strict_mcp_config=True,
            env=env,
            cwd=str(self.code),
            setting_sources=[],         # n'hérite pas des réglages ni CLAUDE.md de l’utilisateur
            max_turns=self.tours_max(role),
            effort=r.get("effort"),
            thinking={"type": "adaptive", "display": "summarized"},
            hooks={"PreToolUse": [HookMatcher(hooks=[self._garde(role, nom)])]},
            resume=reprise,             # retouche : la conversation de l'agent reprend où elle s'était arrêtée
        )

    # ---------- un agent ----------

    async def _attendre_si_pause(self, nom: str, base: dict) -> bool:
        """Bloque tant que le projet est en pause. Renvoie True si le projet est stoppé."""
        etat = self.controle.etat()
        if etat == "pause":
            self.journal.ecrire(nom, "en_attente", type="pause", message="pause demandée par l’utilisateur", **base)
            while etat == "pause":
                await asyncio.sleep(self.INTERVALLE_ATTENTE)
                etat = self.controle.etat()
            if etat != "stop":
                self.journal.ecrire(nom, "actif", type="pause", message="reprise", **base)
        return etat == "stop"

    @property
    def pilote(self) -> str:
        """Chef qui reçoit les messages de l’utilisateur : le dernier chef de projet actif, sinon la racine."""
        return self._pilotes[-1] if self._pilotes else self.racine

    async def lancer(self, role: str, consigne: str, *, parent: str = "",
                     modele: str | None = None, nom: str | None = None, tentative: int = 1,
                     reprise: str | None = None, suffixe: str = "") -> Resultat:
        """Lance un agent jusqu'à sa réponse finale, en journalisant tout.

        Le chef qui pilote (le chef de projet pendant son travail, sinon l'agent racine) reçoit
        les messages de l’utilisateur : après sa réponse, s'il en reste de non lus, la conversation continue.
        """
        r = self.regles["roles"][role]
        modele = modele or r["modele"]
        nom = nom or self.nom_libre(role)
        if not parent:
            self.racine = nom
        self._parents[nom] = parent
        self._noms.add(nom)
        budget = r["budget_tokens"]
        j = self.journal
        base = dict(tache=consigne[:200], modele=modele, parent=parent, role=role)

        if await self._attendre_si_pause(nom, base):
            j.ecrire(nom, "stoppe", message="projet stoppé avant le démarrage", **base)
            return Resultat(nom, role, modele, "stoppe", "projet stoppé par l’utilisateur")

        self._agents_actifs.add(nom)
        try:
            if role == "chef_projet":
                self._pilotes.append(nom)
            return await self._lancer_actif(nom, role, modele, consigne, parent, base, budget, tentative,
                                            reprise, suffixe)
        finally:  # même en cas d'annulation ou d'erreur imprévue : places et fichiers rendus
            self._agents_actifs.discard(nom)
            self._en_rattrapage.discard(nom)
            self._liberer_fichiers(nom)
            if nom in self._pilotes:  # le chef de projet a fini : les messages vont au chef précédent
                self._pilotes.remove(nom)

    async def _lancer_actif(self, nom, role, modele, consigne, parent, base, budget, tentative,
                            reprise: str | None = None, suffixe: str = "") -> Resultat:
        j = self.journal
        async with self.places:
            j.ecrire(nom, "actif", message="démarrage", **base)
            entree = sortie = cache_lu = 0      # totaux des tours terminés
            t_entree = t_sortie = t_cache = 0   # tour en cours
            texte_final, erreur = "", ""
            budget_depasse = infra = stoppe = False
            interrompu = rattrapage = False     # budget atteint : interruption, puis un tour pour le rapport
            plafond = budget
            hors_budget = 0                     # agent repris : son historique rechargé (cache) ne compte pas
            premier = bool(reprise)
            session = reprise or ""
            try:
                async with self.fabrique_client(self.options(nom, role, modele, reprise)) as client:
                    prompt = consigne
                    while prompt:
                        await client.query(prompt)
                        prompt, texte_final = "", ""
                        t_entree = t_sortie = t_cache = 0
                        vus: set[str] = set()
                        async for msg in client.receive_response():
                            if isinstance(msg, AssistantMessage):
                                u = msg.usage or {}
                                if u and (msg.message_id is None or msg.message_id not in vus):  # un même appel peut arriver en plusieurs messages
                                    if msg.message_id:
                                        vus.add(msg.message_id)
                                    t_entree += u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                                    if premier:
                                        hors_budget, premier = u.get("cache_creation_input_tokens", 0), False
                                    t_sortie += u.get("output_tokens", 0)
                                    t_cache += u.get("cache_read_input_tokens", 0)
                                for b in msg.content:
                                    if isinstance(b, ThinkingBlock) and b.thinking:
                                        j.ecrire(nom, "reflexion", type="reflexion", message=b.thinking[:LONGUEUR_MESSAGE], **base)
                                    elif isinstance(b, TextBlock) and b.text.strip():
                                        j.ecrire(nom, "reflexion", type="texte", message=b.text[:LONGUEUR_MESSAGE], **base)
                                    elif isinstance(b, ToolUseBlock):
                                        j.ecrire(nom, "actif", type="outil", outil=b.name,
                                                 message=str(b.input)[:300], **base)
                                if interrompu:
                                    continue  # on vide le tour interrompu jusqu'à son ResultMessage
                                if budget and entree + t_entree + sortie + t_sortie - hors_budget > plafond:
                                    budget_depasse = interrompu = True
                                    await client.interrupt()
                                    continue
                                if await self._attendre_si_pause(nom, base):
                                    stoppe = True
                                    await client.interrupt()
                                    break
                            elif isinstance(msg, ResultMessage):
                                texte_final = msg.result or ""
                                session = msg.session_id or session
                                u = msg.usage or {}
                                if u:  # total exact du tour ; l'usage par message n'est qu'une estimation en cours de route
                                    t_entree = u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                                    t_sortie = u.get("output_tokens", 0)
                                    t_cache = u.get("cache_read_input_tokens", 0)
                                if interrompu:
                                    texte_final = ""  # tour coupé : ce n'est pas un rapport
                                elif msg.is_error or msg.subtype != "success":  # ex. error_max_turns
                                    erreur = "; ".join(msg.errors or []) or msg.subtype
                        entree, sortie, cache_lu = entree + t_entree, sortie + t_sortie, cache_lu + t_cache
                        t_entree = t_sortie = t_cache = 0
                        if budget_depasse and not (rattrapage or stoppe or erreur):
                            if await self._attendre_si_pause(nom, base):  # stop pendant l'interruption
                                stoppe = True
                                break
                            # Un essai réel : 8 agents coupés net, tout leur travail perdu. Un dernier tour,
                            # sans outil, pour dire ce qui est fait et ce qui reste.
                            rattrapage, interrompu = True, False
                            self._en_rattrapage.add(nom)
                            plafond = entree + sortie - hors_budget + int(budget * self.regles.get("budget_rapport", 0.2))
                            prompt = ("Ton budget de tokens est épuisé : arrête le travail ici. N'utilise plus "
                                      "aucun outil. Rends tout de suite ton rapport final, court : ce que tu as "
                                      "fait (fichiers modifiés), ce qui est vérifié ou non, ce qui reste à faire.")
                            continue
                        if not (erreur or budget_depasse or stoppe):
                            if await self._attendre_si_pause(nom, base):
                                stoppe = True
                                break
                            messages = self.messages_pour(nom)
                            if messages:
                                j.ecrire(nom, "actif", type="texte", message="message de l’utilisateur reçu", **base)
                                prompt = "Message de l’utilisateur :\n" + "\n---\n".join(messages)
            except Exception as e:  # CLI absente, réseau, quota…
                erreur, infra = f"{type(e).__name__}: {e}", True
            entree, sortie, cache_lu = entree + t_entree, sortie + t_sortie, cache_lu + t_cache

            if budget_depasse:
                erreur = f"budget dépassé ({entree + sortie - hors_budget} > {budget} tokens)"
            if stoppe:
                statut, erreur = "stoppe", "projet stoppé par l’utilisateur"
            else:
                statut = "echec" if erreur else "termine"
            if budget_depasse and texte_final and not stoppe:
                texte_final = f"(Budget atteint : travail partiel.)\n\n{texte_final}"
            rapport = tronquer_mots(texte_final or erreur, self.longueur_rapport(role))
            fichier = self.rapports / (f"{nom}{suffixe}.md" if tentative == 1 else f"{nom}{suffixe}_t{tentative}.md")
            fichier.write_text(f"# {nom} ({role}, {modele}) : {statut}\n\n{rapport}\n", encoding="utf-8")
            j.ecrire(nom, statut, tokens_entree=entree, tokens_sortie=sortie, cache_lu=cache_lu,
                     rapport=str(fichier.relative_to(self.dossier)), message=erreur or "rapport rendu",
                     session=session, **base)
        if not parent:
            self.notifier(f"Équipe « {self.projet} » : {statut}", rapport[:200])
        return Resultat(nom, role, modele, statut, rapport, entree, sortie, budget_depasse, infra)

    async def attendre_validation(self, agent: str, sujet: str, explication: str = "") -> str:
        """Point de validation : attend le choix de l’utilisateur (Valider ou Refuser).
        Renvoie « valide », « refuse » ou « stop » (projet stoppé)."""
        vid = self.controle.demander_validation(sujet, explication)
        self.journal.ecrire(agent, "en_attente", type="validation", id=vid, sujet=sujet,
                            parent=self._parents.get(agent, ""), message=f"validation demandée : {sujet}")
        self.notifier(f"Équipe « {self.projet} » : validation demandée", sujet)
        while not self.controle.est_valide(vid):
            if self.controle.etat() == "stop":
                return "stop"
            if self.controle.est_refuse(vid):
                self.journal.ecrire(agent, "actif", type="validation", id=vid, parent=self._parents.get(agent, ""),
                                    message="refusé par l’utilisateur")
                return "refuse"
            await asyncio.sleep(self.INTERVALLE_ATTENTE)
        self.journal.ecrire(agent, "actif", type="validation", id=vid, parent=self._parents.get(agent, ""),
                            message="validé par l’utilisateur")
        return "valide"

    # ---------- délégation et escalade ----------

    def infos_agent(self, agent: str) -> dict | None:
        """Rôle, modèle, parent et session de la dernière fin de travail de l'agent (journal)."""
        fins = [e for e in self.journal.lire()[0] if e.get("agent") == agent and e.get("session")]
        return fins[-1] if fins else None

    async def retoucher(self, agent: str, texte: str) -> Resultat:
        """L’utilisateur parle à un agent qui a fini : sa conversation reprend (il se souvient de son travail),
        il corrige, puis rend un nouveau rapport. Décision du 4 déc. 2026."""
        info = self.infos_agent(agent)
        if not info or info.get("role") not in self.regles["roles"] or info.get("role") == "gemini":
            raise ValueError(f"impossible de reprendre {agent} (agent inconnu, ou sans conversation à reprendre)")
        consigne = (f"Message de l’utilisateur, qui a relu ton travail :\n{texte}\n\nFais ce qu'il demande, vérifie-le "
                    "(tests si possible), puis rends un rapport court : ce que tu as changé.")
        self.racine = agent  # pendant la retouche, c'est lui qui reçoit les messages de l’utilisateur
        n = len(list(self.rapports.glob(f"{agent}_retouche*.md"))) + 1
        res = await self.lancer(info["role"], consigne, parent=info.get("parent", ""), modele=info.get("modele"),
                                nom=agent, reprise=info["session"], suffixe=f"_retouche{n}")
        if info.get("parent"):  # un agent racine est déjà notifié par lancer()
            self.notifier(f"Équipe « {self.projet} » : {agent} a fini la retouche", res.rapport[:200])
        return res

    def equipe_actuelle(self) -> dict[str, dict]:
        """Agents du projet (journal) : rôle, modèle, parent, mission, nombre de tâches, dernier statut, session."""
        agents: dict[str, dict] = {}
        for e in self.journal.lire()[0]:
            nom = e.get("agent")
            if not nom or e.get("role") in (None, "gemini") or e.get("modele") == "gemini":
                continue
            a = agents.setdefault(nom, {"role": e.get("role"), "parent": e.get("parent", ""), "modele": e.get("modele"),
                                        "mission": e.get("tache", ""), "taches": 0, "statut": "", "session": ""})
            if e.get("message") == "démarrage":
                a["taches"] += 1
                a["statut"] = ""
            if e.get("statut") in ("termine", "echec", "stoppe", "bloque"):
                a["statut"] = e["statut"]
            if e.get("session"):
                a["session"], a["modele"] = e["session"], e.get("modele") or a.get("modele")
        return agents

    def description_equipe(self, parent: str | None = None, sauf: str = "", roles=None) -> str:
        """Les agents existants, pour qu'un chef réutilise le bon au lieu d'en créer un autre.
        `roles` : seulement ceux qu'il peut appeler (un ancien lead_front d’un essai réel ne lui est plus proposé)."""
        lignes = [f"- {n} ({a['role']}, {a.get('modele') or '?'}, {a['taches']} tâche(s), {a['statut'] or 'en cours'}) : "
                  f"{' '.join(a['mission'].split())[:120]}"
                  for n, a in self.equipe_actuelle().items()
                  if a["role"] != "chef_general" and n != sauf and (parent is None or a["parent"] == parent)
                  and (roles is None or a["role"] in roles)]
        return "\n".join(lignes) or "(aucun agent pour l'instant)"

    def agent_pour(self, role: str, fonction: str | None) -> tuple[str, dict | None]:
        """Nom de l'agent qui fera la tâche : l'agent existant de ce nom (même rôle) s'il y en a un,
        sinon un nouvel agent, dans la limite de `agents_max` par projet."""
        base = nom_de_fonction(fonction) if fonction else ""
        if role in ROLES_UNIQUES:
            base = role  # un seul par projet, toujours le même : il garde la mémoire de tout le projet
        elif base in ROLES_UNIQUES + ("chef_general", "gemini"):
            raise ValueError(f"« {base} » est réservé : choisis le nom de la partie de l'appli")
        equipe = self.equipe_actuelle()
        if base and base in equipe:
            a = equipe[base]
            if a["role"] != role:
                raise ValueError(f"« {base} » est déjà un agent {a['role']} : réutilise-le avec role={a['role']}, "
                                 "ou choisis un autre nom")
            if base in self._agents_actifs or base in self._reserves:
                raise ValueError(f"{base} travaille déjà : attends son rapport avant de lui confier autre chose")
            if a.get("session"):
                return base, a
        nb = sum(1 for a in equipe.values() if a["role"] not in ROLES_UNIQUES + ("chef_general",))
        nb += sum(1 for n in self._reserves if n not in equipe)  # délégations parallèles pas encore démarrées
        maxi = self.regles.get("agents_max", 8)
        if role not in ROLES_UNIQUES and nb >= maxi and base not in equipe:
            raise ValueError(f"l'équipe a déjà {nb} agents (maximum {maxi}) : confie la tâche à l'un d'eux "
                             f"(même nom = il reprend avec sa mémoire).\nÉquipe :\n{self.description_equipe()}")
        if base and (base in equipe or base in self._reserves):
            if base in self._reserves:
                raise ValueError(f"{base} travaille déjà : attends son rapport avant de lui confier autre chose")
            return base, None  # connu mais sans conversation à reprendre (ex. panne au démarrage)
        return self.nom_libre(role, base or None), None

    def suffixe_tache(self, nom: str) -> str:
        """Rapport de la 2e tâche d'un agent : <nom>-tache2.md (le tiret n'existe pas dans les noms)."""
        n = sum(1 for e in self.journal.lire()[0] if e.get("agent") == nom and e.get("message") == "démarrage")
        return f"-tache{n + 1}" if n else ""

    async def deleguer(self, parent: str, role_parent: str, role: str, consigne: str,
                       fichiers: list | None = None, fonction: str | None = None,
                       fusionner: bool = False, version: str | None = None) -> Resultat:
        """Lance un sous-agent ; 2 échecs → même tâche avec le modèle suivant.
        Publication : `fusionner` (et `version`) = après le travail de l'agent, l'orchestrateur attend les tests
        GitHub, fusionne la pull request et pose l'étiquette, seulement si la validation l'annonçait."""
        autorises = self.regles["roles"][role_parent].get("delegue_a", [])
        if role not in autorises:
            raise ValueError(f"{role_parent} ne peut pas déléguer à {role} (autorisés : {autorises})")
        if role == "gemini":
            return await self.lancer_gemini(consigne, parent, fichiers or [])

        fusion = None
        if self.regles["roles"][role].get("exige_validation_utilisateur"):
            # ValueError si impossible : le chef corrige. En fil à part : git ls-remote passe par le réseau.
            fusion = await asyncio.to_thread(self.preparer_fusion, fusionner, version)
            consigne = f"{consigne[:1500]}\n\n{self.faits_publication()}"
            explication = await asyncio.to_thread(self.explication_publication, fusion is not None, version)
            choix = await self.attendre_validation(parent, f"{role} : {consigne}", explication)
            if choix == "stop":
                return Resultat(parent, role, "", "stoppe", "projet stoppé : pas de validation")
            if choix == "refuse":
                return Resultat(parent, role, "", "termine", "Publication refusée par l’utilisateur : rien n'a été "
                                "publié. Ne la redemande pas, sauf s'il le demande lui-même.")

        # Décision du 4 déc. 2026 : un agent par partie du travail, gardé. Même nom = même agent, qui reprend
        # sa conversation (il se souvient de ce qu'il a fait et de ce qui n'allait pas).
        nom, ancien = self.agent_pour(role, fonction)
        self._reserves.add(nom)  # tout de suite : une délégation parallèle au même nom est refusée
        try:
            res = await self._deleguer_a(nom, ancien, parent, role, consigne)
            if fusion is not None and res.statut == "termine":
                suite = await fusion.publier(version)
                self.journal.ecrire(nom, "actif", type="texte", parent=parent, message=suite)
                res.rapport = f"{res.rapport}\n\n{suite}"
            return res
        finally:
            self._reserves.discard(nom)

    def preparer_fusion(self, fusionner: bool, version: str | None) -> Fusion | None:
        """Fusion et étiquette après la publication : vérifiées AVANT la validation (sinon ValueError)."""
        if version and not fusionner:
            raise ValueError("une étiquette de version n'est posée qu'après une fusion : ajoute fusionner=true")
        if not fusionner:
            return None
        pub, ctx = self.regles["publication"], self.contexte_publication()
        if not pub.get("fusion_auto"):
            raise ValueError("la fusion automatique est désactivée (regles.yaml : publication.fusion_auto)")
        if not (ctx.branche and ctx.depot and ctx.depot.split("/")[0] == ctx.compte):
            raise ValueError("fusion impossible : seulement pour un projet repris, avec une pull request sur le compte")
        fusion = Fusion(self.code, ctx.depot, ctx.branche, self.env_git(), admin=bool(pub.get("fusion_admin")),
                        ci_minutes_max=float(pub.get("ci_minutes_max", 40)),
                        journal=lambda m: self.journal.ecrire("publication", "actif", type="texte", message=m),
                        arret=lambda: self.controle.etat() == "stop")
        try:
            fusion.verifier_version(version)
        except (ErreurFusion, subprocess.SubprocessError, OSError) as e:
            raise ValueError(str(e)) from None
        return fusion

    def explication_publication(self, fusionner: bool, version: str | None) -> str:
        ctx = self.contexte_publication()
        fichiers = []
        if (self.code / ".git").exists():
            r = subprocess.run(["git", "status", "--porcelain"], cwd=self.code, capture_output=True, text=True,
                               timeout=30, env={**os.environ, **self.env_git()})
            fichiers = [l[3:].strip() for l in r.stdout.splitlines() if l.strip()]
        return expliquer_publication(nouveau=not (self.code / ".git").exists() or not ctx.branche, compte=ctx.compte,
                                     visibilite=ctx.visibilite, branche=ctx.branche, depot=ctx.depot,
                                     fusionner=fusionner, version=version, fichiers=fichiers)

    async def _deleguer_a(self, nom: str, ancien: dict | None, parent: str, role: str, consigne: str) -> Resultat:
        esc = self.regles["escalade"]
        ordre = esc["ordre"]
        modele = self.regles["roles"][role]["modele"]
        consigne_neuve = consigne
        if ancien:
            # Le modèle du rôle à chaque nouvelle tâche (l'escalade vaut pour une tâche) : un exécutant passé
            # une fois à Opus ne reste pas sur Opus pour toutes ses tâches suivantes.
            consigne = (f"Nouvelle tâche de {parent}. Tu reprends ta conversation : tu te souviens de ton travail "
                        f"précédent, sers-t'en (et corrige-le si besoin).\n\n{consigne}")
        suffixe = self.suffixe_tache(nom)
        dernier, tentative = None, 0
        while True:
            for _ in range(esc["echecs_avant_escalade"]):
                tentative += 1
                reprise = (self.infos_agent(nom) or {}).get("session") if (ancien or tentative > 1) else None
                dernier = await self.lancer(role, consigne, parent=parent, modele=modele, nom=nom, tentative=tentative,
                                            reprise=reprise, suffixe=suffixe)
                if reprise and dernier.erreur_infra and dernier.tokens_entree == 0:
                    # Conversation introuvable côté Claude Code : l'agent repart à neuf (même nom, même partie).
                    self.journal.ecrire(nom, "actif", parent=parent, modele=modele, role=role,
                                        message="conversation précédente introuvable : nouveau départ")
                    dernier = await self.lancer(role, consigne_neuve, parent=parent, modele=modele, nom=nom,
                                                tentative=tentative, suffixe=suffixe)
                if dernier.statut in ("termine", "stoppe") or dernier.budget_depasse or dernier.erreur_infra:
                    return dernier  # budget, panne ou stop : réessayer ne règle rien
            i = ordre.index(modele) if modele in ordre else len(ordre)
            if i + 1 >= len(ordre):
                self.journal.ecrire(nom, "bloque", parent=parent, modele=modele,
                                    message="échec avec le modèle le plus fort")
                return dernier
            modele = ordre[i + 1]
            self.journal.ecrire(nom, "escalade", parent=parent, modele=modele,
                                message=f"2 échecs : passage à {modele}")

    async def lancer_gemini(self, consigne: str, parent: str, fichiers: list) -> Resultat:
        """Agent Gemini (lecture seule) : un appel à agy-delegate, journalisé comme un agent."""
        g, j = self.regles["gemini"], self.journal
        nom = self.nom_libre("gemini")
        self._parents[nom] = parent
        base = dict(tache=consigne[:200], modele="gemini", parent=parent, role="gemini")
        if await self._attendre_si_pause(nom, base):
            j.ecrire(nom, "stoppe", message="projet stoppé avant le démarrage", **base)
            return Resultat(nom, "gemini", "gemini", "stoppe", "projet stoppé par l’utilisateur")
        try:
            chemins = gm.fichiers_autorises(self.code, fichiers, self.regles)
        except gm.ErreurGemini as e:
            j.ecrire(nom, "echec", message=f"refusé : {e}", **base)
            return Resultat(nom, "gemini", "gemini", "echec", f"Demande à Gemini refusée : {e}")

        j.ecrire(nom, "actif", message="démarrage" + (f" ({len(chemins)} fichiers joints)" if chemins else ""), **base)
        consignes_role = (RACINE / "roles" / "gemini.md").read_text(encoding="utf-8")
        noms = ", ".join(str(c.relative_to(self.code.resolve())) for c in chemins) or "aucun"
        texte_consigne = (f"{consignes_role}\n\n---\nProjet « {self.projet} ». Fichiers joints : {noms}.\n\n"
                          f"Demande de {parent} :\n{consigne[:6000]}")
        cmd = [str(Path(g["commande"]).expanduser()), "task", texte_consigne,
               *[x for c in chemins for x in ("--file", str(c))], "--model", g["modele"]]
        for essai in (1, 2):  # un incident passager côté Gemini (code 1) : une seule nouvelle tentative
            sortie, code_retour, stoppe = await self._appel_gemini(cmd, g["delai"])
            if code_retour != 1 or stoppe or essai == 2:
                break
            j.ecrire(nom, "actif", message=f"échec passager de Gemini (code {code_retour}) : nouvel essai", **base)

        texte_gemini, tokens, modele_reel, journal_agy = gm.lire_bilan(sortie)
        if stoppe:
            statut, message = "stoppe", "projet stoppé par l’utilisateur"
        elif code_retour == 0:
            statut, message = "termine", "rapport rendu"
        elif code_retour == 3:
            statut, message = "echec", "quota Gemini insuffisant : continue sans Gemini"
        else:
            statut, message = "echec", f"échec de Gemini (code {code_retour})"
        rapport = tronquer_mots(texte_gemini if statut == "termine" else f"{message}\n{texte_gemini[-1500:]}",
                                self.regles["rapports"]["longueur_max_mots"])
        fichier = self.rapports / f"{nom}.md"
        fichier.write_text(f"# {nom} (gemini, {modele_reel or g['modele']}) : {statut}\n\n{rapport}\n", encoding="utf-8")
        j.ecrire(nom, statut, tokens_entree=tokens, tokens_sortie=0, rapport=str(fichier.relative_to(self.dossier)),
                 modele_gemini=modele_reel, journal_gemini=journal_agy, message=message, **base)
        return Resultat(nom, "gemini", "gemini", statut, rapport, tokens, 0)

    async def _appel_gemini(self, cmd: list[str], delai: float) -> tuple[str, int | None, bool]:
        """Lance agy-delegate ; arrêt sur stop ou délai. Renvoie (sortie, code, stoppé)."""
        g = {"delai": delai}
        stoppe = False
        proc = None
        try:
            proc = await asyncio.create_subprocess_exec(*cmd, stdin=asyncio.subprocess.DEVNULL,
                                                        stdout=asyncio.subprocess.PIPE,
                                                        stderr=asyncio.subprocess.STDOUT, start_new_session=True)
            lecture = asyncio.ensure_future(proc.communicate())
            debut = asyncio.get_running_loop().time()
            while not lecture.done():
                await asyncio.wait({lecture}, timeout=self.INTERVALLE_ATTENTE)
                trop_long = asyncio.get_running_loop().time() - debut > g["delai"]
                stoppe = self.controle.etat() == "stop"
                if not lecture.done() and (stoppe or trop_long):
                    self._tuer(proc)
                    await asyncio.wait({lecture}, timeout=5)  # un petit-fils peut garder la sortie ouverte
                    lecture.cancel()
                    raise TimeoutError("projet stoppé" if stoppe else f"délai de {g['delai']} s dépassé")
            sortie = lecture.result()[0].decode("utf-8", errors="replace")
            code_retour = proc.returncode
        except (OSError, TimeoutError) as e:
            sortie, code_retour = str(e), None
        finally:
            if proc is not None and proc.returncode is None:  # annulation, erreur : jamais d'orphelin
                self._tuer(proc)
        return sortie, code_retour, stoppe

    @staticmethod
    def _tuer(proc) -> None:
        for arret in (lambda: os.killpg(proc.pid, signal.SIGKILL), proc.kill):
            try:
                arret()
            except (ProcessLookupError, PermissionError, OSError):
                pass

    @asynccontextmanager
    async def _place_liberee(self, nom: str):
        """Un agent qui attend (ses enfants, ou l’utilisateur) libère sa place le temps de l'attente,
        une seule fois même s'il attend plusieurs choses en parallèle, puis la reprend."""
        self._delegations[nom] = self._delegations.get(nom, 0) + 1
        if self._delegations[nom] == 1:
            self.places.release()
        try:
            yield
        finally:
            self._delegations[nom] -= 1
            if self._delegations[nom] == 0:
                await self.places.acquire()

    async def demander_utilisateur(self, agent: str, question: str) -> str:
        """Pose une question à l’utilisateur (PWA) et attend sa réponse : son prochain message."""
        qid = self.controle.poser_question(question)
        self.journal.ecrire(agent, "en_attente", type="question", id=qid, parent=self._parents.get(agent, ""),
                            message=question[:LONGUEUR_MESSAGE])
        self.notifier(f"Équipe « {self.projet} » : question", question)
        async with self._place_liberee(agent):
            while True:
                if self.controle.etat() == "stop":
                    return "Projet stoppé par l’utilisateur : arrête-toi et rends ton rapport."
                reponse = self.controle.repondre_question(qid)
                if reponse:
                    self.journal.ecrire(agent, "actif", type="question", id=qid, parent=self._parents.get(agent, ""),
                                        message="réponse de l’utilisateur reçue")
                    return reponse
                await asyncio.sleep(self.INTERVALLE_ATTENTE)

    def copier_projet(self, agent: str, source: str) -> str:
        info = copier(source, self.code, self.projet)
        branche = f" ; branche de travail {info['branche']}" if info["branche"] else " ; pas de git"
        self.journal.ecrire(agent, "actif", type="outil", outil="copier_projet", parent=self._parents.get(agent, ""),
                            message=f"copie de {info['source']} ({info['fichiers']} fichiers){branche}")
        ignores = ", ".join(info["ignores"][:15]) or "rien"
        return (f"Copie faite dans {self.code} : {info['fichiers']} fichiers{branche}. "
                f"L'original n'est pas touché. Laissés de côté (secrets, dépendances) : {ignores}.")

    def _serveur_equipe(self, nom: str, role: str, outils_equipe: list[str]):
        """Outils internes d'un agent (serveur MCP dans le processus) selon son rôle."""
        roles = self.regles["roles"][role].get("delegue_a", [])
        outils = []

        def texte(t: str, erreur: bool = False) -> dict:
            return {"content": [{"type": "text", "text": t}], **({"is_error": True} if erreur else {})}

        @tool("deleguer",
              f"Confie une tâche à un agent de l'équipe et renvoie son rapport court. Même nom qu'un agent existant "
              f"= c'est lui qui la fait, avec la mémoire de son travail (à préférer : un agent par partie du code, "
              f"gardé tout le projet). Nouveau nom = nouvel agent, seulement pour une partie nouvelle. "
              f"Rôles possibles : {', '.join(roles)}.",
              {"type": "object",
               "properties": {"role": {"type": "string", "enum": roles},
                              "consigne": {"type": "string", "description": "tâche autonome : fichiers, objectif, critère de fin"},
                              "nom": {"type": "string",
                                      "description": "nom court de sa fonction dans l'appli, 2 ou 3 mots "
                                                     "(ex. export_pdf, barre_outils, tests_signature) : l’utilisateur "
                                                     "s'adresse à l'agent par ce nom"},
                              "fusionner": {"type": "boolean",
                                            "description": "publication seulement : après la pull request, attendre les "
                                                           "tests GitHub puis la fusionner dans main (annoncé à "
                                                           "l’utilisateur dans sa validation)"},
                              "version": {"type": "string",
                                          "description": "publication avec fusionner seulement : étiquette vX.Y.Z à poser "
                                                         "après la fusion (= version du projet ; publie la version si le "
                                                         "projet est réglé ainsi)"},
                              "fichiers": {"type": "array", "items": {"type": "string"},
                                           "description": "pour gemini seulement : fichiers de code à lui montrer "
                                                          "(chemins relatifs au dossier de code, 10 au plus)"}},
               "required": ["role", "consigne"]})  # 'nom' : obligatoire sauf pour gemini (vérifié ci-dessous)
        async def deleguer(args):
            if (args.get("role") == "publication" and not args.get("fusionner")
                    and MENTION_FUSION.search(str(args.get("consigne", "")))):
                # essai réel du 5 déc. 2026 : « fusionner=true » écrit dans la consigne, donc aucune fusion annoncée
                return texte("La consigne parle de fusion ou d'étiquette, mais le paramètre de l'outil est absent : "
                             "passe fusionner=true (et version=\"vX.Y.Z\") comme paramètres de deleguer, "
                             "ou retire cette mention de la consigne.", erreur=True)
            if args.get("role") != "gemini" and not nom_de_fonction(args.get("nom")):
                return texte("Donne 'nom' : la partie de l'appli dont l'agent s'occupe (ex. export_pdf). "
                             f"Équipe actuelle :\n{self.description_equipe()}", erreur=True)
            en_cours = self._validations_en_cours.get(nom)
            if en_cours is not None:  # les commandes d'abord : sinon l'enfant ne pourrait pas tester
                async with self._place_liberee(nom):
                    await en_cours.wait()
            try:
                async with self._place_liberee(nom):
                    res = await self.deleguer(nom, role, args["role"], args["consigne"], args.get("fichiers"),
                                              args.get("nom"), bool(args.get("fusionner")),
                                              (str(args["version"]).strip() or None) if args.get("version") else None)
            except Exception as e:
                return texte(f"Délégation refusée : {e}", erreur=True)
            t = f"[{res.agent} – {res.statut}]\n{res.rapport}\n\n(Équipe : {', '.join(self.equipe_actuelle())})"
            if res.statut != "stoppe" and self.controle.etat() != "stop":  # messages de l’utilisateur au retour de chaque délégation
                messages = self.messages_pour(nom)
                if messages:
                    t += "\n\n---\nMessage de l’utilisateur :\n" + "\n---\n".join(messages)
            return texte(t)

        @tool("demander_utilisateur",
              "Pose une question à l’utilisateur et attend sa réponse (il peut mettre du temps). "
              "Une question courte et précise ; propose les choix possibles.",
              {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]})
        async def demander_utilisateur(args):
            question = str(args.get("question", "")).strip()
            if not question:
                return texte("Question vide.", erreur=True)
            return texte(await self.demander_utilisateur(nom, question[:2000]))

        @tool("copier_projet",
              "Reprend un projet existant de l’utilisateur : le copie dans ton dossier de code (l'original "
              "n'est jamais modifié). Secrets et dépendances sont laissés de côté. Une seule fois par projet.",
              {"type": "object", "properties": {"chemin": {"type": "string", "description": "chemin absolu du dossier à reprendre"}},
               "required": ["chemin"]})
        async def copier_projet(args):
            chemin = str(args.get("chemin", ""))
            async with self._place_liberee(nom):  # l’utilisateur valide la copie (point de validation)
                choix = await self.attendre_validation(
                    nom, f"Copier le projet {chemin} dans le dossier de travail du projet « {self.projet} »",
                    "Ce qui va se passer si tu valides :\n1. Une copie du dossier est faite pour l'équipe ; l'original "
                    "n'est jamais modifié.\n2. Les fichiers secrets probables (.env, clés) et les dépendances "
                    "téléchargées ne sont pas copiés.\n3. Si le dossier est un dépôt git, l'équipe travaille sur une "
                    "branche à part.")
            if choix != "valide":
                return texte("Copie non faite : " + ("refusée par l’utilisateur." if choix == "refuse"
                                                     else "projet stoppé par l’utilisateur."), erreur=True)
            try:
                return texte(await asyncio.to_thread(self.copier_projet, nom, chemin))
            except (ErreurReprise, OSError, subprocess.SubprocessError) as e:
                return texte(f"Copie impossible : {e}", erreur=True)

        @tool("declarer_commandes",
              "Déclare les commandes du projet, lancées sans shell dans un bac à sable (étapes enchaînables "
              "par && ; pas de |, ;, > ni ||) : 'installer' (liste, seule à avoir Internet, ex. "
              "[\"python3 -m venv .venv\", \".venv/bin/pip install -r requirements.txt\"] ou [\"npm ci\"]), "
              "'tests' (toute la vérification, ex. \"python -m pytest -q\" ou \"npm run typecheck && npm test\"), "
              "'tests_fichier' (commande à laquelle on ajoute UN fichier de test, ex. \"npx vitest run\" ou "
              "\"python -m pytest -q\" : sans elle, lancer_tests ne peut pas cibler un fichier si 'tests' "
              "enchaîne plusieurs étapes), 'lancer' (une commande, ex. \"npm run dev\"), 'autres' (commandes "
              "nommées sans Internet pour lancer_commande, ex. {\"build\": \"npm run build\", "
              "\"typecheck\": \"npx tsc --noEmit\", \"git\": \"git status --short\"}). "
              "Ce n'est PAS un terminal : déclare tout d'un coup, une fois. Si des commandes sont déjà "
              "enregistrées, ne les redéclare pas, sauf pour en changer (un champ absent garde la commande enregistrée).",
              {"type": "object", "properties": {
                  "installer": {"type": "array", "items": {"type": "string"}},
                  "tests": {"type": "string"}, "tests_fichier": {"type": "string"}, "lancer": {"type": "string"},
                  "autres": {"type": "object", "additionalProperties": {"type": "string"}}}})
        async def declarer_commandes(args):
            deja = ex.lire_commandes(self.dossier)
            try:
                # Un champ laissé vide garde la commande déjà validée (essai9 : le chef de projet
                # redéclarait sans « installer », d'où une 2e validation et l'installation effacée).
                autres = dict((deja or {}).get("autres") or {})
                if isinstance(args.get("autres"), dict):
                    autres.update({str(k).strip().lower(): v for k, v in args["autres"].items()})  # vide = retirée
                elif args.get("autres") is not None:
                    raise ex.ErreurExecution("'autres' : un dictionnaire nom → commande")
                cmds = ex.normaliser(args.get("installer") or (deja or {}).get("installer"),
                                     args.get("tests") or (deja or {}).get("tests"),
                                     args.get("lancer") or (deja or {}).get("lancer"),
                                     args.get("tests_fichier") or (deja or {}).get("tests_fichier"),
                                     autres)
            except ex.ErreurExecution as e:
                return texte(f"Commandes refusées : {e}", erreur=True)
            if deja and deja.get("valide") and all((deja.get(k) or type(v)()) == v for k, v in cmds.items()):
                return texte("Ces commandes sont déjà enregistrées (et les dépendances installées) : "
                             "utilise directement lancer_tests et lancer_appli.")
            n = self._declarations[nom] = self._declarations.get(nom, 0) + 1
            if n > self.regles["execution"].get("declarations_max", 3):  # un essai réel : 7 redéclarations
                return texte("Trop de changements de commandes : declarer_commandes n'est pas un terminal. "
                             "Garde les commandes enregistrées.", erreur=True)
            resume = "\n".join([f"- installer : {' puis '.join(cmds['installer']) or '—'}",
                                f"- tests : {cmds['tests'] or '—'}", f"- lancer : {cmds['lancer'] or '—'}"]
                               + ([f"- un fichier de test : {cmds['tests_fichier']} <fichier>"] if cmds["tests_fichier"] else [])
                               + [f"- {k} : {v}" for k, v in cmds["autres"].items()])
            sujet = (f"Commandes du projet « {self.projet} » :\n{resume}\n\n[Exécutées dans le bac à sable : écriture "
                     f"dans le dossier de code seulement, pas d'Internet sauf pour installer, fichiers personnels illisibles]")
            if self.regles["execution"].get("valider_commandes", False):
                fin = self._validations_en_cours[nom] = asyncio.Event()
                try:
                    async with self._place_liberee(nom):
                        ok = await self.attendre_validation(nom, sujet, expliquer_commandes(cmds)) == "valide"
                    if ok:
                        ex.enregistrer_commandes(self.dossier, cmds)
                finally:
                    fin.set()
                    self._validations_en_cours.pop(nom, None)
                if not ok:
                    return texte("Commandes non validées (refusées par l’utilisateur ou projet stoppé).", erreur=True)
            else:
                # Décision du 4 déc. 2026 : plus de validation (le bac à sable protège) ; affiché dans la chronologie.
                ex.enregistrer_commandes(self.dossier, cmds)
                self.journal.ecrire(nom, "actif", type="commandes", role=role,
                                    message=f"Commandes enregistrées (sans validation, bac à sable) :\n{resume}\n\n"
                                            f"{expliquer_commandes(cmds)}")
            message = "Commandes enregistrées. Les agents peuvent utiliser lancer_tests, lancer_appli et lancer_commande."
            if not cmds["installer"]:
                return texte(message)
            # Installation tout de suite : sinon le premier exécutant teste dans un projet sans dépendances.
            r = await installer_dependances.handler({})
            return texte(f"{message}\nInstallation des dépendances faite automatiquement :\n{r['content'][0]['text']}",
                         erreur=bool(r.get("is_error")))

        async def _executer(outil: str, cmds: list[list[str]], reseau: bool, delai: float, garder=False):
            e = self.regles["execution"]
            morceaux, code_final = [], 0
            for args in cmds:
                s = await asyncio.to_thread(ex.executer, args, self.code, reseau=reseau, delai=delai,
                                            lignes_max=e["lignes_sortie"], garder_en_marche=garder)
                if s.toujours_en_marche:
                    bilan = f"toujours en marche après {s.duree:.0f} s (arrêtée par l'orchestrateur)"
                elif s.code is None:
                    bilan, code_final = f"arrêtée : délai de {delai:.0f} s dépassé", 1
                else:
                    bilan = f"code de sortie {s.code} en {s.duree:.1f} s"
                    code_final = code_final or s.code
                self.journal.ecrire(nom, "actif", type="commande", outil=outil, commande=" ".join(args)[:300],
                                    parent=self._parents.get(nom, ""),
                                    code_sortie=s.code, message=f"{' '.join(args)[:120]} → {bilan}")
                morceaux.append(f"$ {' '.join(args)}\n→ {bilan}\n{s.texte}")
                if s.code not in (0, None) or (s.code is None and not s.toujours_en_marche):
                    break  # une étape d'installation ratée : inutile de continuer
            return texte("\n\n".join(morceaux), erreur=bool(code_final))

        def _commandes():
            cmds = ex.lire_commandes(self.dossier)
            if cmds is None:
                raise ex.ErreurExecution("aucune commande validée pour ce projet : le chef de projet doit "
                                         "les déclarer (declarer_commandes) et l’utilisateur les valider")
            return cmds

        @tool("installer_dependances", "Installe les dépendances du projet (commandes validées ; seule étape avec Internet).",
              {"type": "object", "properties": {}})
        async def installer_dependances(args):
            try:
                cmds = _commandes()["installer"]
                if not cmds:
                    return texte("Aucune commande d'installation déclarée : rien à faire.")
                return await _executer("installer_dependances", [a for c in cmds for a in ex.etapes(c)], True,
                                       self.regles["execution"]["delai_installer"])
            except ex.ErreurExecution as e:
                return texte(str(e), erreur=True)

        @tool("lancer_tests",
              "Lance les tests du projet (commande enregistrée, bac à sable, sans Internet). 'cible' facultative : "
              "un fichier ou dossier de test relatif au code (ex. tests/test_api.py) pour ne lancer que lui.",
              {"type": "object", "properties": {"cible": {"type": "string"}}})
        async def lancer_tests(args):
            try:
                cmds = _commandes()
                cible = ex.cible_valide(self.code, str(args.get("cible") or ""))
                etapes = ex.commande_tests(cmds, cible)
                for argv in etapes:
                    ex.preparer_pytest(self.code, argv)
                return await _executer("lancer_tests", etapes, False, self.regles["execution"]["delai_tests"])
            except ex.ErreurExecution as e:
                return texte(str(e), erreur=True)

        @tool("lancer_commande",
              "Lance une commande nommée du projet (bac à sable, sans Internet), parmi celles déclarées dans "
              "'autres' (ex. build, typecheck, git). Ce n'est pas un terminal : seulement ces commandes-là.",
              {"type": "object", "properties": {"nom": {"type": "string"}}, "required": ["nom"]})
        async def lancer_commande(args):
            try:
                autres = _commandes().get("autres") or {}
                nom_cmd = str(args.get("nom") or "").strip().lower()
                if nom_cmd not in autres:
                    dispo = ", ".join(autres) or "aucune"
                    return texte(f"Commande inconnue : {nom_cmd!r}. Disponibles : {dispo}. "
                                 "Le chef de projet peut en déclarer (declarer_commandes, champ 'autres').", erreur=True)
                return await _executer("lancer_commande", ex.etapes(autres[nom_cmd]), False,
                                       self.regles["execution"]["delai_tests"])
            except ex.ErreurExecution as e:
                return texte(str(e), erreur=True)

        @tool("lancer_appli",
              "Lance l'appli (commande validée, bac à sable, localhost seulement) pendant quelques secondes "
              "pour vérifier qu'elle démarre sans erreur, puis l'arrête. Renvoie ses messages.",
              {"type": "object", "properties": {"secondes": {"type": "integer", "minimum": 2, "maximum": 60}}})
        async def lancer_appli(args):
            try:
                commande = _commandes()["lancer"]
                if not commande:
                    return texte("Aucune commande de lancement déclarée.", erreur=True)
                delai = max(2, min(int(args.get("secondes") or 15), self.regles["execution"]["delai_lancer_max"]))
                return await _executer("lancer_appli", [ex.decouper(commande)], False, delai, garder=True)
            except (ex.ErreurExecution, ValueError) as e:
                return texte(str(e), erreur=True)

        disponibles = {"deleguer": deleguer, "demander_utilisateur": demander_utilisateur, "copier_projet": copier_projet,
                       "declarer_commandes": declarer_commandes, "installer_dependances": installer_dependances,
                       "lancer_tests": lancer_tests, "lancer_appli": lancer_appli, "lancer_commande": lancer_commande}
        for o in outils_equipe:
            outils.append(disponibles[o])
        self._outils = {o: disponibles[o] for o in outils_equipe}  # accès direct pour les tests
        self._outil_deleguer = disponibles["deleguer"]
        self._tous_les_outils = disponibles
        return create_sdk_mcp_server("equipe", tools=outils)
