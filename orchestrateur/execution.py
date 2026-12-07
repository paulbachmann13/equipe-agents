"""Exécution des commandes d'un projet (installer, tests, lancer) dans le bac à sable macOS.

Les agents n'ont pas de terminal. Ils appellent des outils internes qui n'exécutent
que les commandes déclarées pour le projet et validées par l’utilisateur
(projets/<p>/commandes.json). Comme ces commandes exécutent du code écrit par les
agents, toute la sécurité repose sur le bac à sable (sandbox-exec, Seatbelt) :
- écriture seulement dans le dossier de code, son HOME et son TMPDIR propres ;
- lecture interdite des dossiers personnels sensibles (clés, jetons, documents) ;
- réseau coupé, sauf localhost (serveurs de dev) ; l'installation des
  dépendances est la seule commande qui a Internet ;
- pas de shell : la commande est découpée en arguments (shlex), jamais interprétée ;
- délai maximal, puis tout le groupe de processus est tué ; sortie tronquée.
"""

import hashlib
import json
import os
import re
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .config import RACINE

LECTURE_INTERDITE = [
    ".ssh", ".config", ".aws", ".gnupg", ".netrc", ".docker", ".kube", ".npmrc", ".pypirc",
    ".zsh_history", ".bash_history", "Documents", "Desktop", "Downloads", "Pictures", "Movies",
    "Library/Keychains", "Library/Mobile Documents", "Library/Messages", "Library/Mail",
    "Library/Cookies", "Library/Application Support/Google", "Library/Application Support/Firefox",
    "Library/Safari",
]


class ErreurExecution(ValueError):
    pass


@dataclass
class Sortie:
    code: int | None       # None : arrêté au bout du délai
    duree: float
    texte: str             # sortie tronquée (fin conservée : c'est là que sont les erreurs)
    toujours_en_marche: bool = False


def _chaine_sb(chemin: Path) -> str:
    return json.dumps(str(chemin))  # guillemets et échappements valides en SBPL


# Programmes qui feraient sortir du bac à sable (lancer une appli hors bac à sable, piloter
# d'autres applis, presse-papiers, tâches planifiées, trousseau).
EXEC_INTERDITS = ["/usr/bin/open", "/usr/bin/osascript", "/usr/bin/osacompile", "/bin/launchctl",
                  "/usr/bin/pbpaste", "/usr/bin/pbcopy", "/usr/bin/security", "/usr/bin/crontab",
                  "/usr/bin/at", "/usr/bin/batch", "/usr/bin/shortcuts", "/usr/bin/automator",
                  "/usr/bin/sudo", "/usr/bin/su", "/usr/bin/login", "/usr/bin/ssh", "/usr/bin/scp"]
# Services macOS équivalents (appelables sans ces programmes, par ex. depuis Python).
SERVICES_INTERDITS = ["com.apple.SecurityServer", "com.apple.securityd", "com.apple.security.agent",
                      "com.apple.secd", "com.apple.securityd.xpc",
                      "com.apple.coreservices.launchservicesd", "com.apple.lsd.mapdb",
                      "com.apple.lsd.modifydb", "com.apple.lsd.open", "com.apple.pasteboard.1",
                      "com.apple.coreservices.appleevents", "com.apple.backgroundtaskmanagementagent"]


def ports_proteges() -> list[int]:
    """Serveurs locaux que le code testé ne doit pas joindre : celui de l'équipe (il pourrait
    valider à la place de l’utilisateur) et le port 8765 (autre outil local)."""
    from .config import charger_regles
    return sorted({int(charger_regles()["serveur"]["port"]), 8765})


# Dossiers temporaires « système » du Mac (confstr _CS_DARWIN_USER_TEMP_DIR / _CACHE_DIR).
# Chromium y écrit pendant un téléchargement, sans tenir compte de TMPDIR : sans eux, Playwright
# voyait « download.path: canceled » (un essai réel, 15 tests e2e). La variable DIRHELPER_USER_DIR_SUFFIX
# donne à la commande un sous-dossier à elle : on n'ouvre que celui-là, pas le dossier entier
# (d'autres applis de l’utilisateur y mettent leurs fichiers).
CONFSTR_TEMP, CONFSTR_CACHE = 65537, 65538


def suffixe_temp(code: Path) -> str:
    """Propre au projet : nom lisible + empreinte du chemin (deux noms proches ne partagent rien)."""
    projet = Path(os.path.abspath(code)).parent
    lisible = re.sub(r"[^A-Za-z0-9_.-]", "_", projet.name)[:40]
    return f"equipe-agents.{lisible}.{hashlib.sha256(str(projet).encode()).hexdigest()[:8]}"


def bases_temp_mac() -> list[Path]:
    """Dossiers temporaires et caches du Mac (T/ et C/ sous /private/var/folders), ou rien."""
    bases = []
    for nom in (CONFSTR_TEMP, CONFSTR_CACHE):
        try:
            val = os.confstr(nom)
        except (ValueError, OSError, TypeError):
            continue  # autre système que macOS
        if not val:
            continue  # realpath("") serait le dossier courant (relecture Gemini)
        base = Path(os.path.realpath(val))
        if base.parent.parent.parent == Path("/private/var/folders"):
            bases.append(base)
    return bases


def dossiers_temp_mac(code: Path) -> list[Path]:
    """Sous-dossiers temporaires du Mac propres au projet, créés si besoin (hors bac à sable)."""
    dossiers = []
    for base in bases_temp_mac():
        d = base / suffixe_temp(code)
        try:
            d.mkdir(mode=0o700, exist_ok=True)
        except OSError:
            continue
        if d.is_symlink() or not d.is_dir():
            continue  # jamais un lien : il pourrait viser n'importe où
        dossiers.append(d)
    return dossiers


def profil(code: Path, maison: Path, tmp: Path, reseau: bool) -> str:
    accueil = Path.home()
    lus = [code, maison, tmp, RACINE / ".venv", Path(sys.prefix), Path(sys.base_prefix)]
    ecrits = [code, maison, tmp, *dossiers_temp_mac(code)]
    lignes = ["(version 1)", "(allow default)",
              # pas d'arrêt des programmes du Mac (essai réel : « pkill -f vite » passait) ; ses propres processus oui
              "(deny signal)", "(allow signal (target same-sandbox))",
              "(deny file-write*)",
              "(allow file-write* " + " ".join(f"(subpath {_chaine_sb(p)})" for p in ecrits)
              + ' (literal "/dev/null") (literal "/dev/tty") (regex #"^/dev/fd/"))',
              # Lecture : rien du dossier personnel, sauf le projet et les outils nécessaires.
              f"(deny file-read* (subpath {_chaine_sb(accueil)}))",
              # Dossiers temporaires du Mac : ceux des autres applis de l’utilisateur ne sont pas lisibles
              # (la dernière règle qui s'applique l'emporte : les autorisations viennent après).
              *[f"(deny file-read* (subpath {_chaine_sb(b)}))" for b in bases_temp_mac()],
              "(allow file-read* " + " ".join(f"(subpath {_chaine_sb(p)})" for p in lus + ecrits[3:]) + ")",
              "(allow file-read-metadata)",  # existence des dossiers parents (résolution des chemins)
              "(deny file-read* " + " ".join(f"(subpath {_chaine_sb(accueil / d)})" for d in LECTURE_INTERDITE) + ")",
              "(deny process-exec " + " ".join(f"(literal {_chaine_sb(Path(x))})" for x in EXEC_INTERDITS) + ")",
              "(deny mach-lookup " + " ".join(f'(global-name "{n}")' for n in SERVICES_INTERDITS) + ")",
              "(deny appleevent-send)"]
    if not reseau:
        lignes += ["(deny network*)",
                   '(allow network-bind (local ip "localhost:*"))',
                   '(allow network-inbound (local ip "localhost:*"))',
                   '(allow network-outbound (remote ip "localhost:*"))']
    # « ip4 »/« ip6 » : une règle « ip » ne l'emporte pas sur l'autorisation localhost:* (testé)
    lignes += [f'(deny network-outbound (remote ip4 "localhost:{port}") (remote ip6 "localhost:{port}"))'
               for port in ports_proteges()]
    return "\n".join(lignes) + "\n"


OPERATEURS = set("();<>|&")


def etapes(commande: str) -> list[list[str]]:
    """Découpe une commande en étapes enchaînées par « && » (exécutées l'une après l'autre, arrêt
    au premier échec). Il n'y a pas de shell : tout autre opérateur (|, ;, >, ||, &…) est refusé
    avec un message clair, au lieu d'être passé tel quel au programme (un essai réel : « npm run typecheck
    && npm test » donnait « && npm test » comme fichiers à tsc, erreur TS5112)."""
    try:
        lex = shlex.shlex(commande, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        lex.commenters = ""  # comme shlex.split : un # n'est pas un commentaire (relecture Gemini)
        mots = list(lex)
    except ValueError as e:
        raise ErreurExecution(f"commande illisible : {e}")
    resultat, courante = [], []
    for m in mots:
        if m and set(m) <= OPERATEURS:
            if m != "&&":
                raise ErreurExecution(f"« {m} » refusé : pas de shell. Une commande simple, ou plusieurs "
                                      "enchaînées par && (ou un script du projet : npm run …, make …)")
            if not courante:
                raise ErreurExecution("« && » mal placé")
            resultat.append(courante)
            courante = []
        else:
            courante.append(m)
    if not courante:
        raise ErreurExecution("commande vide" if not resultat else "« && » mal placé")
    resultat.append(courante)
    return resultat


def decouper(commande: str) -> list[str]:
    """Une seule commande (sans &&) : lancer une appli, une étape d'installation."""
    e = etapes(commande)
    if len(e) > 1:
        raise ErreurExecution("une seule commande ici (pas de &&) : utilise un script du projet pour enchaîner")
    return e[0]


def environnement(code: Path, maison: Path, tmp: Path) -> dict:
    chemins = [code / ".venv" / "bin", code / "node_modules" / ".bin", RACINE / ".venv" / "bin",
               Path(sys.executable).parent, Path("/opt/homebrew/bin"), Path("/usr/local/bin"),
               Path("/usr/bin"), Path("/bin")]
    return {  # environnement minimal : aucun jeton ni variable de l’utilisateur ne passe
        "PATH": os.pathsep.join(str(p) for p in chemins),
        "HOME": str(maison), "TMPDIR": str(tmp), "LANG": "fr_FR.UTF-8", "LC_ALL": "fr_FR.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1", "CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0",
        "npm_config_cache": str(maison / ".npm"), "PIP_CACHE_DIR": str(maison / ".cache" / "pip"),
        "DIRHELPER_USER_DIR_SUFFIX": suffixe_temp(code),  # voir dossiers_temp_mac
    }


def tronquer(texte: str, lignes_max: int, car_max: int = 8000) -> str:
    lignes = texte.splitlines()
    if len(lignes) > lignes_max:
        texte = f"[… {len(lignes) - lignes_max} lignes coupées …]\n" + "\n".join(lignes[-lignes_max:])
    return texte[-car_max:]


def executer(args: list[str], code: Path, *, reseau: bool, delai: float, lignes_max: int,
             garder_en_marche: bool = False) -> Sortie:
    """Lance `args` dans le bac à sable. Avec garder_en_marche (lancer l'appli), atteindre
    le délai n'est pas une erreur : l'appli tournait encore, on l'arrête et on le dit."""
    dossier = code.parent
    maison, tmp = dossier / ".maison", dossier / ".tmp"
    for d in (maison, tmp):
        d.mkdir(exist_ok=True)
    debut = time.monotonic()
    with tempfile.TemporaryFile() as f:  # anonyme, hors de .tmp : le code testé ne peut pas le remplacer
        p = subprocess.Popen(["/usr/bin/sandbox-exec", "-p", profil(code, maison, tmp, reseau), *args],
                             cwd=code, env=environnement(code, maison, tmp), stdin=subprocess.DEVNULL,
                             stdout=f, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            retour = p.wait(timeout=delai)
            en_marche = False
        except subprocess.TimeoutExpired:
            retour, en_marche = None, True
        finally:
            try:
                os.killpg(p.pid, signal.SIGKILL)  # tout le groupe : serveurs, processus fils
            except (ProcessLookupError, PermissionError):
                pass
            p.wait()
        f.seek(0)
        texte = f.read().decode("utf-8", errors="replace")
    duree = time.monotonic() - debut
    if en_marche and not garder_en_marche:
        texte += f"\n[arrêté : délai de {delai:.0f} s dépassé]"
    return Sortie(retour, duree, tronquer(texte, lignes_max), en_marche and garder_en_marche)


# ---------- commandes déclarées du projet ----------

def fichier_commandes(dossier: Path) -> Path:
    return dossier / "commandes.json"


def lire_commandes(dossier: Path) -> dict | None:
    """Commandes validées par l’utilisateur, ou None si rien n'a été validé."""
    f = fichier_commandes(dossier)
    if not f.exists():
        return None
    d = json.loads(f.read_text(encoding="utf-8"))
    return d if d.get("valide") else None


NOM_COMMANDE = re.compile(r"[a-z][a-z0-9_-]{0,19}")
AUTRES_MAX = 8


def normaliser(installer, tests, lancer, tests_fichier="", autres=None) -> dict:
    """Vérifie la forme des commandes proposées (chaque commande doit se découper).

    tests_fichier : commande qui reçoit un fichier de test en plus (ex. « npx vitest run »), pour
    lancer_tests(cible). autres : commandes nommées sans Internet (build, typecheck…), pour lancer_commande."""
    if isinstance(installer, str):
        installer = [installer]
    installer = [c for c in (installer or []) if str(c).strip()]
    d = {"installer": [str(c).strip() for c in installer][:5],
         "tests": str(tests or "").strip(), "lancer": str(lancer or "").strip(),
         "tests_fichier": str(tests_fichier or "").strip(), "autres": {}}
    if not isinstance(autres or {}, dict):
        raise ErreurExecution("'autres' : un dictionnaire nom → commande")
    for nom, c in (autres or {}).items():
        nom, c = str(nom).strip().lower(), str(c or "").strip()
        if not c:
            continue
        if not NOM_COMMANDE.fullmatch(nom):
            raise ErreurExecution(f"nom de commande invalide : {nom!r} (ex. build, typecheck)")
        d["autres"][nom] = c
    if len(d["autres"]) > AUTRES_MAX:
        raise ErreurExecution(f"{AUTRES_MAX} commandes nommées au plus")
    for c in d["installer"] + [d["tests"], d["tests_fichier"], *d["autres"].values()]:
        if c:
            etapes(c)
    if d["lancer"]:
        decouper(d["lancer"])
    if d["tests_fichier"]:
        decouper(d["tests_fichier"])
    if not (d["installer"] or d["tests"] or d["lancer"] or d["autres"]):
        raise ErreurExecution("aucune commande proposée")
    return d


def commande_tests(cmds: dict, cible: str) -> list[list[str]]:
    """Étapes à lancer pour les tests, avec un fichier ciblé ou non. La cible ne va jamais
    au bout d'une commande enchaînée (elle tomberait sur la dernière étape, ex. le build)."""
    if not cible:
        if not cmds.get("tests"):
            raise ErreurExecution("aucune commande de tests déclarée")
        return etapes(cmds["tests"])
    if cmds.get("tests_fichier"):
        return [decouper(cmds["tests_fichier"]) + [cible]]
    e = etapes(cmds["tests"]) if cmds.get("tests") else []
    if len(e) == 1 and not (e[0][:2] == ["npm", "run"] or e[0][:1] in (["make"], ["just"])):
        return [e[0] + [cible]]
    raise ErreurExecution("impossible de cibler un fichier avec cette commande de tests (étapes enchaînées "
                          "ou script) : lance les tests sans cible, ou le chef déclare 'tests_fichier' "
                          "(ex. \"npx vitest run\", \"python -m pytest -q\")")


def enregistrer_commandes(dossier: Path, commandes: dict) -> None:
    fichier_commandes(dossier).write_text(
        json.dumps({**commandes, "valide": True}, ensure_ascii=False, indent=1), encoding="utf-8")


def cible_valide(code: Path, cible: str) -> str:
    """Un fichier ou dossier de test ciblé (relatif au code), jamais une option."""
    cible = cible.strip()
    if not cible:
        return ""
    if cible.startswith("-") or "\x00" in cible:
        raise ErreurExecution("cible invalide : un chemin de fichier de test, pas une option")
    chemin = (code / cible.split("::")[0]).resolve()
    if not chemin.is_relative_to(code.resolve()) or not chemin.exists():
        raise ErreurExecution("cible introuvable dans le dossier de code")
    return cible


CONFIG_PYTEST = {"pytest.ini": None, ".pytest.ini": None, "pyproject.toml": "[tool.pytest",
                 "tox.ini": "[pytest]", "setup.cfg": "[tool:pytest]"}


def _debut_fichier(f: Path, octets: int = 256 * 1024) -> str:
    """Début d'un fichier ordinaire du code, lu sans suivre de lien, sans bloquer (FIFO posée
    entre-temps par un processus encore actif) et en taille bornée (fichier géant)."""
    try:
        fd = os.open(f, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        return os.read(fd, octets).decode("utf-8", errors="replace")
    finally:
        os.close(fd)


def preparer_pytest(code: Path, argv: list[str]) -> bool:
    """Sans réglages pytest dans le projet, pytest remonte les dossiers parents et tombe sur ceux
    de l'équipe, illisibles dans le bac à sable : les tests plantent. Un pytest.ini minimal
    dans le code l'arrête là. Renvoie True s'il a été créé."""
    if not any("pytest" in a for a in argv):
        return False
    for nom, section in CONFIG_PYTEST.items():
        f = code / nom
        if f.is_symlink() or f.exists() and not f.is_file():
            return False  # lien posé par le code testé : on n'y touche pas (écriture hors bac à sable)
        if f.is_file() and (section is None or section in _debut_fichier(f)):
            return False
    try:  # O_EXCL + O_NOFOLLOW : jamais à travers un lien, jamais par-dessus un fichier
        fd = os.open(code / "pytest.ini", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    except OSError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("# Créé par l'équipe : pytest s'arrête à ce dossier (bac à sable).\n[pytest]\n")
    return True
