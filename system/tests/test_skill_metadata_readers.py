from __future__ import annotations

from pathlib import Path

from tools.maintenance.skill_health_monitor import SkillHealthMonitor
from tools import skill_header_gen


def test_skill_health_monitor_prefers_metadata_over_top_level(tmp_path: Path) -> None:
    monitor = SkillHealthMonitor(tmp_path)
    content = (
        "---\n"
        "name: sample-skill\n"
        "version: 0.9.0\n"
        "author: Old Author\n"
        "description: Sample\n"
        "metadata:\n"
        "  version: 2.1.0\n"
        "  author: Lukas Geiger\n"
        "  last_updated: 2026-11-15\n"
        "  provenance:\n"
        "    origin: custom\n"
        "---\n# Sample\n"
    )
    fm = monitor._extract_frontmatter(content)
    assert fm is not None
    assert fm["name"] == "sample-skill"
    assert fm["version"] == "2.1.0"
    assert fm["author"] == "Lukas Geiger"
    assert fm["last_updated"] == "2026-11-15"


def test_skill_header_gen_normalize_header_reads_metadata_with_top_level_fallback(tmp_path: Path) -> None:
    data = {
        "name": "sample-skill",
        "version": "1.0.0",
        "author": "Legacy Author",
        "created": "2026-01-01",
        "metadata": {
            "version": "3.0.0",
            "author": "New Author",
            "updated": "2026-11-15",
            "status": "stable",
        },
    }
    normalized = skill_header_gen.normalize_header(data, tmp_path / "SKILL.md")
    assert normalized["version"] == "3.0.0"
    assert normalized["author"] == "New Author"
    assert normalized["created"] == "2026-01-01"
    assert normalized["updated"] == "2026-11-15"
    assert normalized["status"] == "stable"
