"""Weiterleitung auf anonymizer-modul (https://github.com/open201miles/anonymizer).

Hier wird nichts entwickelt: Fehler zuerst im Modul beheben, dann die Version in requirements.txt
nachziehen. Dieser Import-Pfad bleibt für die vorhandenen Aufrufer und liefert das Modul selbst.
"""
import os
import sys
from pathlib import Path

try:
    from bach_paths import DATA_DIR, KLIENTEN_DIR
except ImportError:
    from hub.bach_paths import DATA_DIR, KLIENTEN_DIR
try:
    from anonymizer_modul import core
except ImportError as error:
    raise ImportError("anonymizer-modul fehlt. Nächster Schritt: pip install -r requirements.txt") from error

# Die drei Pfade von BACH: Schlüssel, globale Whitelist, Klientenordner
_local = (Path(os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))) if os.name == "nt"
          else Path.home() / ".local" / "share")
os.environ.setdefault("ANONYMIZER_KEYS_DIR", str(_local / "BACH" / "keys"))
os.environ.setdefault("ANONYMIZER_HOME", str(DATA_DIR))
core.DocumentAnonymizer.clients_dir = KLIENTEN_DIR
# Wie bisher: eine abgelehnte Arbeitskopie bleibt nicht liegen
core.DocumentAnonymizer.remove_rejected = True
# Bestandsschutz: früher angelegte Schlüssel bleiben lesbar, auch unter OneDrive
core.ALLOW_SYNCED_KEY_READ = True

sys.modules[__name__] = core
