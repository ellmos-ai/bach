"""Weiterleitung auf anonymizer-modul (https://github.com/open201miles/anonymizer).

Hier wird nichts entwickelt: Fehler zuerst im Modul beheben, dann die Version in requirements.txt
nachziehen. Dieser Import-Pfad bleibt für die vorhandenen Aufrufer und liefert das Modul selbst.
"""
import importlib.util
import os
import sys
import sysconfig
from pathlib import Path

try:
    from bach_paths import DATA_DIR, KLIENTEN_DIR
except ImportError:
    from hub.bach_paths import DATA_DIR, KLIENTEN_DIR
# system/hub/profile.py verdeckt das Standardmodul `profile`, das spaCy über cProfile lädt. Liegt system/hub vorn
# auf sys.path (bach.py), fiele sonst die Namenserkennung aus; deshalb vorab das echte Modul laden.
if "profile" not in sys.modules:
    _spec = importlib.util.spec_from_file_location("profile", Path(sysconfig.get_path("stdlib")) / "profile.py")
    sys.modules["profile"] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sys.modules["profile"])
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
# Bestandsschutz: früher angelegte Schlüssel bleiben lesbar, auch unter OneDrive
core.ALLOW_SYNCED_KEY_READ = True

sys.modules[__name__] = core
