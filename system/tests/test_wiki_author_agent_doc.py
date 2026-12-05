# SPDX-License-Identifier: MIT
"""The wiki-author agent definition must point at things that exist (PR #759 review)."""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL = REPO_ROOT / "system" / "agents" / "wiki-author" / "SKILL.md"
WORKFLOW = REPO_ROOT / "system" / "skills" / "workflows" / "wiki-author.md"


def test_every_system_path_named_in_the_agent_doc_exists():
    text = SKILL.read_text(encoding="utf-8")
    paths = {
        match.rstrip("/.,")
        for match in re.findall(r"`(system/[A-Za-z0-9_./-]+)`", text)
        if "<" not in match
    }
    assert paths, "no system/ paths found"
    missing = sorted(path for path in paths if not (REPO_ROOT / path).exists())
    assert not missing, f"wiki-author SKILL.md names missing paths: {missing}"


def test_agent_doc_points_at_one_canonical_workflow_and_does_not_copy_it():
    text = SKILL.read_text(encoding="utf-8")
    assert WORKFLOW.is_file()
    assert "system/skills/workflows/wiki-author.md" in text
    assert "(maßgeblich)" in text
    # the step list lives in the workflow only
    assert "MODUS A" not in text and "### Schritt 1" not in text
    # no second wiki tree at the repository root, no invented commands or experts
    assert not (REPO_ROOT / "wiki").exists()
    assert "bach agent wiki-author" not in text.replace("`bach agent wiki-author status` gibt es nicht", "")
    assert "agents/_experts/research/" not in text


def test_agent_doc_uses_real_umlauts():
    text = SKILL.read_text(encoding="utf-8")
    for transliteration in ("fuer ", "Schluessel", "Portabilitaet", "Qualitaet"):
        assert transliteration not in text
