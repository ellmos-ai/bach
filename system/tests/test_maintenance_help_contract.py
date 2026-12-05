# SPDX-License-Identifier: MIT
"""Contract tests for task #4505: maintenance help docs match runtime/CLI code."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

SYSTEM_ROOT = Path(__file__).resolve().parents[1]
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from hub._services.docs import (
    maintenance_dispatch,
    maintenance_failure,
    maintenance_recurring,
    maintenance_runtime,
)

HELP_TOOLS_DIR = SYSTEM_ROOT / "docs" / "help" / "tools"
MAINTENANCE_DIR = SYSTEM_ROOT / "tools" / "maintenance"
LANG_SUFFIXES = ("", "_en", "_es", "_ja", "_ru", "_zh")

REQUIRED_CLI_ACTIONS = (
    "status",
    "plan",
    "launch-plan",
    "configure",
    "tick",
    "serve",
    "provider-neutral",
)
REQUIRED_CLI_FLAGS = (
    "--json",
    "--config",
    "--runtime-dir",
    "--lock-tools-root",
    "--protected-root",
    "--interval-seconds",
    "--poll-seconds",
    "--assigned-slot",
    "--required-model",
    "--wait-seconds",
    "--enable",
)


@pytest.mark.parametrize("suffix", LANG_SUFFIXES)
def test_maintenance_help_files_document_real_cli_and_runtime_contract(suffix: str) -> None:
    path = HELP_TOOLS_DIR / f"maintenance{suffix}.txt"
    assert path.is_file(), f"Missing help file: {path}"
    text = path.read_text(encoding="utf-8")

    # Reject previously documented stale commands and broken translations.
    assert "bach --tools maintenance" not in text
    assert "bach maintain services" not in text
    assert "bach maintain tasks" not in text
    assert "5 Scripts" not in text
    assert "5 scripts" not in text
    assert "header_merge" not in text
    assert "генерировать_skills_report" not in text

    # Production entrypoints & schemas must be language-invariant.
    for token in (
        "bach scheduler maintenance",
        "scheduler_maintenance.py",
        "resource_host.py",
        "bach-docs-maintenance",
        "ellmos-scheduler",
        maintenance_runtime.STATUS_SCHEMA,
        maintenance_runtime.CONFIG_SCHEMA,
        maintenance_runtime.BINDING_REQUEST_SCHEMA,
        maintenance_runtime.BINDING_ACK_SCHEMA,
        maintenance_failure.FAILURE_SCHEMA,
        maintenance_runtime.JOB_ID,
        "semantic_review_completed=false",
        "65536",
    ):
        assert token in text, f"{path.name}: missing {token}"

    for action in REQUIRED_CLI_ACTIONS:
        assert action in text, f"{path.name}: missing CLI action {action}"
    for flag in REQUIRED_CLI_FLAGS:
        assert flag in text, f"{path.name}: missing CLI flag {flag}"

    for state in maintenance_runtime.STATES:
        assert state in text, f"{path.name}: missing state {state}"
    for task_state in maintenance_runtime.TASK_STATES:
        assert task_state in text, f"{path.name}: missing task state {task_state}"
    for pkg in maintenance_dispatch.PACKAGES:
        assert pkg in text, f"{path.name}: missing package {pkg}"
    for routine in maintenance_recurring.ROUTINES:
        assert routine in text, f"{path.name}: missing routine {routine}"


# Localized section headings: the body must be translated, not copied from the German file.
LOCALE_HEADINGS = {
    "": ("CLI-AKTIONEN (bach scheduler maintenance)", "STATUS- & FEHLERVERTRAG", "WERKZEUGE IN system/tools/maintenance/",
         "LEGACY-HINWEIS (MaintainHandler)"),
    "_en": ("CLI ACTIONS (bach scheduler maintenance)", "STATUS AND FAILURE CONTRACT", "TOOLS IN system/tools/maintenance/",
            "LEGACY NOTE (MaintainHandler)"),
    "_es": ("ACCIONES CLI (bach scheduler maintenance)", "CONTRATO DE ESTADO Y FALLOS", "HERRAMIENTAS EN system/tools/maintenance/",
            "NOTA SOBRE LEGACY (MaintainHandler)"),
    "_ja": ("CLI アクション (bach scheduler maintenance)", "ステータス・障害契約", "system/tools/maintenance/ のツール",
            "レガシーに関する注意 (MaintainHandler)"),
    "_ru": ("ДЕЙСТВИЯ CLI (bach scheduler maintenance)", "КОНТРАКТ СОСТОЯНИЯ И СБОЕВ", "ИНСТРУМЕНТЫ В system/tools/maintenance/",
            "ЗАМЕЧАНИЕ О LEGACY (MaintainHandler)"),
    "_zh": ("CLI 操作 (bach scheduler maintenance)", "状态与故障契约", "system/tools/maintenance/ 中的工具",
            "遗留说明 (MaintainHandler)"),
}
GERMAN_BODY_MARKERS = ("CLI-AKTIONEN", "FEHLERVERTRAG", "WERKZEUGE IN", "LEGACY-HINWEIS", "Hinweis:", "Optionen (",
                       "ueberschreibt", "Gueltige", "Ungueltig", "Zuletzt validiert")


@pytest.mark.parametrize("suffix", LANG_SUFFIXES)
def test_maintenance_help_body_is_localized_per_language(suffix: str) -> None:
    text = (HELP_TOOLS_DIR / f"maintenance{suffix}.txt").read_text(encoding="utf-8")
    for heading in LOCALE_HEADINGS[suffix]:
        assert heading in text, f"maintenance{suffix}.txt: missing localized heading {heading!r}"
    if suffix:
        for marker in GERMAN_BODY_MARKERS:
            assert marker not in text, f"maintenance{suffix}.txt still contains German text {marker!r}"


def test_tools_index_and_maintenance_readme_and_gap_analysis_exist_and_align() -> None:
    index_text = (HELP_TOOLS_DIR / "_index.txt").read_text(encoding="utf-8")
    assert "maintenance" in index_text

    readme_text = (MAINTENANCE_DIR / "README.md").read_text(encoding="utf-8")
    for script_name in (
        "scheduler_maintenance.py",
        "resource_host.py",
        "memory_pressure_unload_guard.py",
        "watchdog_unload_patch.py",
    ):
        assert script_name in readme_text
    assert "bach scheduler maintenance" in readme_text

    gap_text = (MAINTENANCE_DIR / "MAINTENANCE_DOC_GAP_ANALYSIS.md").read_text(encoding="utf-8")
    assert "#4505" in gap_text
    assert maintenance_runtime.STATUS_SCHEMA in gap_text
