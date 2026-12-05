"""« Voir la bêta » : lance l'appli d'un projet pour que l’utilisateur l'essaie dans son navigateur.

C'est la commande « lancer » déjà validée par l’utilisateur (projets/<p>/commandes.json), exécutée
dans le même bac à sable que les agents (écriture dans code/ seulement, pas d'Internet,
ports de l'équipe interdits). Elle reste en marche jusqu'à ce que l’utilisateur l'arrête, qu'il
relance la bêta, que le serveur s'arrête, ou au plus `minutes_max` (minuterie).
L'adresse est lue dans ce que l'appli affiche (ex. « Local: http://localhost:5173/ »), et
n'est retenue que si ce port est bien écouté par l'appli lancée (pas un autre service du Mac).
"""

import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import execution as ex

ADRESSE = re.compile(r"http://(?:localhost|127\.0\.0\.1|\[::1\]):(\d{2,5})(?:/[^\s'\"<>()\[\]]*)?")
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
SORTIE_MAX = 200_000  # octets gardés de ce qu'affiche l'appli ; le reste est jeté (pas de disque saturé)


class _Lancee:
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self.adresse = ""
        self.minuterie: threading.Timer | None = None
        self._sortie = bytearray()
        self._lecteur = threading.Thread(target=self._lire, daemon=True)
        self._lecteur.start()

    def _lire(self):
        for morceau in iter(lambda: self.proc.stdout.read1(65536), b""):
            if len(self._sortie) < SORTIE_MAX:
                self._sortie += morceau[: SORTIE_MAX - len(self._sortie)]

    def texte(self) -> str:
        return ANSI.sub("", bytes(self._sortie).decode("utf-8", errors="replace"))


class Beta:
    """Les bêtas en marche, une par projet (dans le processus du serveur)."""

    def __init__(self, minutes_max: float = 120, attente_adresse: float = 30):
        self.minutes_max = minutes_max
        self.attente_adresse = attente_adresse
        self._en_marche: dict[str, _Lancee] = {}
        self._verrou = threading.Lock()      # protège _en_marche (opérations courtes)
        self._lancement = threading.Lock()   # un lancement ou un arrêt à la fois (deux clics rapides)
        self._ferme = False                  # serveur en cours d'arrêt : plus aucun lancement

    def adresse(self, projet: str) -> str:
        """Adresse de la bêta du projet si elle tourne encore, sinon "" (sans attente)."""
        with self._verrou:
            b = self._en_marche.get(projet)
            if b is None:
                return ""
            if b.proc.poll() is None:
                return b.adresse
            del self._en_marche[projet]  # l'appli s'est arrêtée seule
        self._tuer(b)  # ses éventuels processus fils
        return ""

    def demarrer(self, projet: str, dossier: Path) -> dict:
        """Lance (ou relance) la bêta ; renvoie {"adresse": …, "sortie": …}. Bloquant (≤ attente_adresse)."""
        cmds = ex.lire_commandes(dossier) or {}
        commande = cmds.get("lancer") if cmds.get("valide") else ""
        if not commande:
            raise ex.ErreurExecution("aucune commande de lancement validée pour ce projet : "
                                     "l'équipe doit d'abord la déclarer (et toi la valider)")
        args = ex.decouper(commande)
        with self._lancement:
            if self._ferme:
                raise ex.ErreurExecution("le serveur s'arrête")
            self._arreter(projet)
            code = dossier / "code"
            maison, tmp = dossier / ".maison", dossier / ".tmp"
            for d in (maison, tmp):
                d.mkdir(exist_ok=True)
            try:
                b = _Lancee(subprocess.Popen(
                    ["/usr/bin/sandbox-exec", "-p", ex.profil(code, maison, tmp, False), *args],
                    cwd=code, env=ex.environnement(code, maison, tmp), stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True))
            except OSError as e:
                raise ex.ErreurExecution(f"lancement impossible : {e}")
            interdits = set(ex.ports_proteges())
            fin = time.monotonic() + self.attente_adresse
            while time.monotonic() < fin and b.proc.poll() is None and not b.adresse:
                for m in ADRESSE.finditer(b.texte()):
                    port = int(m.group(1))
                    if port <= 65535 and port not in interdits and self._ecoute(b.proc, port):
                        b.adresse = (m.group(0).rstrip(".,;:").replace("127.0.0.1", "localhost")
                                     .replace("[::1]", "localhost"))
                        break
                else:
                    time.sleep(0.3)
            if b.proc.poll() is not None:
                b._lecteur.join(timeout=1)  # toute la sortie d'erreur avant de la montrer
            sortie = ex.tronquer(b.texte(), 30)
            if b.proc.poll() is not None:
                self._tuer(b)
                raise ex.ErreurExecution(f"l'appli s'est arrêtée tout de suite (code {b.proc.returncode}) :\n{sortie}")
            if not b.adresse:
                self._tuer(b)
                raise ex.ErreurExecution("l'appli tourne mais n'affiche aucune adresse web locale qu'elle écoute "
                                         f"(ce n'est peut-être pas une appli web) :\n{sortie}")
            b.minuterie = threading.Timer(self.minutes_max * 60, self._expirer, args=(projet, b))
            b.minuterie.daemon = True
            b.minuterie.start()
            with self._verrou:
                self._en_marche[projet] = b
        return {"adresse": b.adresse, "sortie": sortie}

    def arreter(self, projet: str) -> bool:
        with self._lancement:
            return self._arreter(projet)

    def tout_arreter(self) -> None:
        """Arrêt du serveur : attend un lancement en cours, puis arrête tout et n'accepte plus rien."""
        with self._lancement:
            self._ferme = True
            with self._verrou:
                projets = list(self._en_marche)
            for projet in projets:
                self._arreter(projet)

    def _arreter(self, projet: str) -> bool:
        with self._verrou:
            b = self._en_marche.pop(projet, None)
        if b:
            self._tuer(b)
        return b is not None

    def _expirer(self, projet: str, b: _Lancee) -> None:
        with self._verrou:
            if self._en_marche.get(projet) is not b:  # déjà arrêtée ou relancée
                return
            del self._en_marche[projet]
        self._tuer(b)

    @staticmethod
    def _ecoute(proc: subprocess.Popen, port: int) -> bool:
        """Vrai si un processus du groupe de l'appli écoute ce port (pas un autre service du Mac)."""
        try:
            r = subprocess.run(["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
                               capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return False
        for pid in r.stdout.split():
            try:
                if os.getpgid(int(pid)) == proc.pid:  # start_new_session : groupe = pid du lanceur
                    return True
            except (ValueError, ProcessLookupError, PermissionError):
                continue
        return False

    @staticmethod
    def _tuer(b: _Lancee) -> None:
        if b.minuterie:
            b.minuterie.cancel()
        try:
            os.killpg(b.proc.pid, signal.SIGKILL)  # tout le groupe : serveur de dev et ses fils
        except (ProcessLookupError, PermissionError):
            pass
        try:
            b.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
