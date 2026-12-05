"""Notification Mac (Centre de notifications) via osascript. Jamais bloquant ni fatal."""

import subprocess
import sys

# Le texte passe en argument (argv), jamais dans le code AppleScript : pas d'injection possible.
SCRIPT = "on run argv\ndisplay notification (item 2 of argv) with title (item 1 of argv) sound name \"Glass\"\nend run"


def notifier(titre: str, texte: str) -> None:
    if sys.platform != "darwin":
        return
    try:
        subprocess.Popen(["osascript", "-e", SCRIPT, titre[:100], texte[:300]],  # sans attendre
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass
