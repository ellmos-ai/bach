# SPDX-License-Identifier: MIT
"""Die Weiterleitung behält die Namenserkennung, auch wenn system/hub vorn auf sys.path liegt."""
import subprocess
import sys
from pathlib import Path

import pytest

SYSTEM = Path(__file__).resolve().parent.parent


def test_name_detection_survives_hub_first_on_the_path():
    pytest.importorskip("spacy")
    code = (f"import sys, urllib.request, email.parser; sys.path[:0] = [{str(SYSTEM)!r}, {str(SYSTEM / 'hub')!r}]; "
            "from hub._services.document import anonymizer_service as a; print(a.SPACY_AVAILABLE)")
    done = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0 and done.stdout.strip().endswith("True"), done.stdout + done.stderr
