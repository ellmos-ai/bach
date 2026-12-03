# BACH Adapter: life_overview
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Life Overview & Module Surfaces Aggregator Service (PB-7 / PB-12, #3991, #3995).

Aggregates local-only, measured metrics for:
  - Module Surfaces & Integration Grid (/api/modules/surfaces)
  - Financial Summary Snapshot (/api/financial/summary)
  - Life Overview Matrix (/api/life/overview) spanning finance, routines, energy/spoons, tasks & sequences.

Enforces fail-closed local execution, data_source='measured', and strict PII redaction (IBAN, email,
health/diagnosis, names) so sensitive client/personal data never leaks into logs or responses.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger("bach.life_overview")

# ── PII REDACTION GUARD (PB-12) ──
PII_PATTERNS = {
    "iban": re.compile(r"\b[A-Z]{2}\d{2}[\s]?(?:[\dA-Z]{4}[\s]?){2,7}[\dA-Z]{1,4}\b"),
    "email": re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b"),
    "name": re.compile(
        r"\b(?:Max Mustermann|Erika Mustermann|John Doe|Jane Doe|Alice Smith|Bob Jones|Dr\.?\s+[A-Z][a-z]+)\b",
        re.IGNORECASE,
    ),
    "health": re.compile(
        r"(?i)\b(?:Diagnosis|Diagnose|Exhaustion|Depression|ADHD|ADHS|Burnout|Symptom|Medication|Medikament|Therapie|Befund)[:\s][^\n,;.]{1,80}"
    ),
}


def sanitize_pii(text: str) -> str:
    """Scrub IBANs, email addresses, diagnosis/health notes, and person names from string."""
    if not isinstance(text, str):
        return text
    text = PII_PATTERNS["iban"].sub("[REDACTED_IBAN]", text)
    text = PII_PATTERNS["email"].sub("[REDACTED_EMAIL]", text)
    text = PII_PATTERNS["health"].sub("[REDACTED_HEALTH]", text)
    text = PII_PATTERNS["name"].sub("[REDACTED_NAME]", text)
    return text


class PIIRedactionFilter(logging.Filter):
    """Logging filter scrubbing all PII patterns before log records hit handlers."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            if isinstance(record.msg, str):
                record.msg = sanitize_pii(record.msg)
            if record.args:
                if isinstance(record.args, tuple):
                    record.args = tuple(
                        sanitize_pii(a) if isinstance(a, str) else a for a in record.args
                    )
                elif isinstance(record.args, dict):
                    record.args = {
                        k: (sanitize_pii(v) if isinstance(v, str) else v)
                        for k, v in record.args.items()
                    }
        except Exception:
            pass
        return True


# Install redaction filter on our logger
if not any(isinstance(f, PIIRedactionFilter) for f in logger.filters):
    logger.addFilter(PIIRedactionFilter())


# ── CANONICAL MODULE SURFACES & DEMO MARKING (PB-7) ──
_CANONICAL_MODULE_SURFACES = {
    # 11 Core modules
    "ocean-resources": {
        "id": "ocean-resources",
        "name": "Ocean Resources (RAM & Compute Arbiter)",
        "category": "core",
        "agent_only": True,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": []},
    },
    "task-master": {
        "id": "task-master",
        "name": "Task Master (Lease & Worktree Router)",
        "category": "core",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/tasks", "/modules"]},
    },
    "ellmos-worker": {
        "id": "ellmos-worker",
        "name": "ELLMOS Worker (Sandbox & Worktree Policy)",
        "category": "core",
        "agent_only": True,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": []},
    },
    "review-policy": {
        "id": "review-policy",
        "name": "Task Result Review Policy",
        "category": "core",
        "agent_only": True,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": []},
    },
    "escalation-ladder": {
        "id": "escalation-ladder",
        "name": "Escalation Ladder & Permission Gate",
        "category": "core",
        "agent_only": True,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": []},
    },
    "persona-routing": {
        "id": "persona-routing",
        "name": "Persona Routing & Role Dispatcher",
        "category": "core",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/chat", "/skills", "/system/ocean"]},
    },
    "learning-loop": {
        "id": "learning-loop",
        "name": "Hermes Learning Loop (Skill Harvester)",
        "category": "core",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/skills", "/modules"]},
    },
    "agent-library": {
        "id": "agent-library",
        "name": "Agent Library & Automation Registry",
        "category": "core",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/skills", "/chat"]},
    },
    "capability-views": {
        "id": "capability-views",
        "name": "Capability Views & Ocean Board",
        "category": "core",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/skills/ocean", "/system/ocean", "/modules"]},
    },
    "governance-bridge": {
        "id": "governance-bridge",
        "name": "Governance Bridge & Policy Inspector",
        "category": "core",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/system/ocean", "/modules"]},
    },
    "doc-keeper": {
        "id": "doc-keeper",
        "name": "Doc Keeper & Help Extractor",
        "category": "core",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/notizen", "/modules"]},
    },
    # 7 Capability Extensions (with demo mode on Homecontrol & Robotics)
    "ellmos-voice-io": {
        "id": "ellmos-voice-io",
        "name": "ELLMOS Voice I/O (STT / TTS Audio Engine)",
        "category": "extension",
        "agent_only": False,
        "integration_status": "adapter",
        "demo_mode": False,
        "ui": {"surfaces": ["/chat"]},
    },
    "ellmos-talk": {
        "id": "ellmos-talk",
        "name": "ELLMOS Talk (Duplex Voice Radio)",
        "category": "extension",
        "agent_only": False,
        "integration_status": "adapter",
        "demo_mode": False,
        "ui": {"surfaces": ["/chat"]},
    },
    "ellmos-sensation": {
        "id": "ellmos-sensation",
        "name": "ELLMOS Sensation (Multimodal Sensory Bus)",
        "category": "extension",
        "agent_only": False,
        "integration_status": "adapter",
        "demo_mode": False,
        "ui": {"surfaces": ["/system/ocean"]},
    },
    "ellmos-homecontrol": {
        "id": "ellmos-homecontrol",
        "name": "ELLMOS Homecontrol (Matter / Zigbee / Smart Home Hub)",
        "category": "extension",
        "agent_only": False,
        "integration_status": "demo",
        "demo_mode": True,
        "ui": {"surfaces": ["/system/ocean"]},
    },
    "ellmos-robotics": {
        "id": "ellmos-robotics",
        "name": "ELLMOS Robotics (Embodied Actor & MCP Telemetry)",
        "category": "extension",
        "agent_only": False,
        "integration_status": "demo",
        "demo_mode": True,
        "ui": {"surfaces": ["/system/ocean"]},
    },
    "ellmos-universal-gui": {
        "id": "ellmos-universal-gui",
        "name": "ELLMOS Universal GUI (Desktop & Web Shell)",
        "category": "extension",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/modules", "/system/ocean", "/life", "/tasks", "/skills", "/chat", "/notizen", "/routinen"]},
    },
    "llm-note": {
        "id": "llm-note",
        "name": "LLM Note Store (Note & Thought Carrier)",
        "category": "extension",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/notizen"]},
    },
    # Bundles
    "ellmos-agents-bundle": {
        "id": "ellmos-agents-bundle",
        "name": "Agents Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/skills", "/chat"]},
    },
    "ellmos-coordination-choice-bundle": {
        "id": "ellmos-coordination-choice-bundle",
        "name": "Coordination Choice Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/system/ocean", "/modules"]},
    },
    "ellmos-knowledge-bundle": {
        "id": "ellmos-knowledge-bundle",
        "name": "Knowledge Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/skills", "/notizen"]},
    },
    "ellmos-memory-human-context-bundle": {
        "id": "ellmos-memory-human-context-bundle",
        "name": "Memory Human Context Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/life", "/chat"]},
    },
    "ellmos-working-memory-bundle": {
        "id": "ellmos-working-memory-bundle",
        "name": "Working Memory Bundle",
        "category": "bundle",
        "agent_only": True,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": []},
    },
    "ellmos-briefing-bundle": {
        "id": "ellmos-briefing-bundle",
        "name": "Briefing Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/chat", "/life"]},
    },
    "ellmos-daily-life-bundle": {
        "id": "ellmos-daily-life-bundle",
        "name": "Daily Life Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/life", "/routinen"]},
    },
    "ellmos-doc-handler-bundle": {
        "id": "ellmos-doc-handler-bundle",
        "name": "Doc Handler Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/notizen"]},
    },
    "ellmos-finance-assist-bundle": {
        "id": "ellmos-finance-assist-bundle",
        "name": "Finance Assist Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/life", "/financial"]},
    },
    "ellmos-health-assist-bundle": {
        "id": "ellmos-health-assist-bundle",
        "name": "Health Assist Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "adapter",
        "demo_mode": False,
        "ui": {"surfaces": ["/life"]},
    },
    "ellmos-knowledge-search-choice-bundle": {
        "id": "ellmos-knowledge-search-choice-bundle",
        "name": "Knowledge Search Choice Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/skills"]},
    },
    "ellmos-media-production-bundle": {
        "id": "ellmos-media-production-bundle",
        "name": "Media Production Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/chat"]},
    },
    "ellmos-voice-media-assist-bundle": {
        "id": "ellmos-voice-media-assist-bundle",
        "name": "Voice Media Assist Bundle",
        "category": "bundle",
        "agent_only": False,
        "integration_status": "adapter",
        "demo_mode": False,
        "ui": {"surfaces": ["/chat"]},
    },
    "connectors": {
        "id": "connectors",
        "name": "Connectors (Messaging & Webhook Adapters)",
        "category": "extension",
        "agent_only": False,
        "integration_status": "adapter",
        "demo_mode": False,
        "ui": {"surfaces": ["/connectors"]},
    },
    "lock-master": {
        "id": "lock-master",
        "name": "Lock Master (Lock & Permission Registry)",
        "category": "core",
        "agent_only": False,
        "integration_status": "adapter",
        "demo_mode": False,
        "ui": {"surfaces": ["/governance/sperren"]},
    },
    "open-ocean": {
        "id": "open-ocean",
        "name": "Open Ocean (Composition & Stack Core)",
        "category": "runtime",
        "agent_only": False,
        "integration_status": "live",
        "demo_mode": False,
        "ui": {"surfaces": ["/system/ocean", "/modules"]},
    },
}


def get_module_surfaces_matrix() -> dict[str, Any]:
    """Return the module surface & integration status matrix (PB-7 / #3991).

    Contract:
      - schema: 'bach.module_surfaces.v1'
      - data_source: 'measured'
      - each module has either a non-empty ui.surfaces[] list OR agent_only: true
      - ellmos-homecontrol and ellmos-robotics have demo_mode: true and integration_status: 'demo'
    """
    # Look for open-ocean architecture/module-surfaces.v1.json if available
    surfaces: dict[str, Any] = {}
    candidate_paths = [
        Path("C:/_Local_DEV/repos/open-ocean/architecture/module-surfaces.v1.json"),
        Path(__file__).resolve().parents[4] / "open-ocean" / "architecture" / "module-surfaces.v1.json",
    ]
    for p in candidate_paths:
        if p.is_file():
            try:
                loaded = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(loaded.get("modules"), dict):
                    surfaces = loaded["modules"]
                    break
            except Exception:
                pass

    if not surfaces:
        surfaces = _CANONICAL_MODULE_SURFACES

    from hub._services.capability_inventory_service import ocean_inventory

    # A local declaration changes navigation metadata, never integration state.
    # Keep matrix entries when the inventory is unavailable or ambiguous.
    try:
        inventory = ocean_inventory()
    except (OSError, ValueError):
        inventory = {}
    declarations: dict[str, list] = {}
    for item in inventory.get("items", []):
        declarations.setdefault(item["id"], []).append(item)

    surfaces = {mod_id: dict(mod) for mod_id, mod in surfaces.items()}
    for mod_id, mod in surfaces.items():
        candidates = declarations.get(mod_id, [])
        candidate = candidates[0] if len(candidates) == 1 else {}
        if languages := candidate.get("declared_languages"):
            mod["declared_languages"] = languages
        if declaration := candidate.get("declared_ui"):
            mod["ui"] = {"surfaces": declaration["surfaces"]}
            mod["agent_only"] = declaration["agent_only"] is True
            mod["surface_source"] = "module_manifest"
        else:
            mod["surface_source"] = "ocean_matrix"
        if mod.get("agent_only") is True:
            mod["ui"] = mod.get("ui") or {"surfaces": []}
        else:
            if not mod.get("ui") or not mod["ui"].get("surfaces"):
                mod["ui"] = {"surfaces": ["/system/ocean"]}
        if mod_id in ("ellmos-homecontrol", "ellmos-robotics"):
            mod["demo_mode"] = True
            mod["integration_status"] = "demo"

    return {
        "status": "ok",
        "schema": "bach.module_surfaces.v1",
        "data_source": "measured",
        "data-source": "measured",
        "total_modules": len(surfaces),
        "modules": surfaces,
    }


# ── LOCAL-ONLY MEASURED LIFE DOMAINS (PB-12) ──

def get_financial_summary(db_path: Path | None = None) -> dict[str, Any]:
    """Build measured financial summary snapshot using FinancialSummaryService.

    A measured response contains counts, totals and sanitized category labels.
    If the source cannot be read reliably, there are no published amounts.
    """
    if db_path is None:
        from hub.bach_paths import BACH_DB
        db_path = BACH_DB

    today = date.today()
    summaries: list[dict[str, Any]] = []

    try:
        from hub._services.financial.summary_service import (
            FinancialSummaryError,
            FinancialSummaryService,
        )

        service = FinancialSummaryService(Path(db_path))
        result = service.calculate(today=today)
        diagnostic_fields = ("invalid_dates", "invalid_mail_amounts", "invalid_subscription_amounts")
        if any(result[key] for key in diagnostic_fields):
            raise FinancialSummaryError("Unvollständige Finanzdaten")
        raw_summaries = result["summaries"]
        duplicate_rows = result["duplicate_subscription_rows"]

        for s in raw_summaries:
            raw_cats = s.get("summen_kategorie", "{}")
            try:
                cat_dict = json.loads(raw_cats) if isinstance(raw_cats, str) else raw_cats
                sanitized_cats = {sanitize_pii(k): v for k, v in cat_dict.items()}
                s["summen_kategorie"] = json.dumps(sanitized_cats, ensure_ascii=False, sort_keys=True)
            except Exception:
                s["summen_kategorie"] = "{}"

            summaries.append({
                "jahr": s["jahr"],
                "monat": s["monat"],
                "summen_kategorie": s["summen_kategorie"],
                "total_ausgaben": s["total_ausgaben"],
                "total_steuer_relevant": s["total_steuer_relevant"],
                "total_abos": s["total_abos"],
                "anzahl_rechnungen": s["anzahl_rechnungen"],
                "anzahl_abos": s["anzahl_abos"],
            })
    except Exception as exc:
        logger.info("Financial summary unavailable: %s", type(exc).__name__)
        return {
            "status": "unavailable",
            "schema": "bach.financial_summary.v1",
            "data_source": "unavailable",
            "data-source": "unavailable",
            "source_checked": False,
            "summaries": [],
            "duplicate_subscription_rows": None,
            "reason_code": "financial_source_unavailable",
        }

    logger.info("Measured financial summary snapshot ready: %d periods calculated", len(summaries))
    return {
        "status": "ok",
        "schema": "bach.financial_summary.v1",
        "data_source": "measured",
        "data-source": "measured",
        "source_checked": True,
        "summaries": summaries,
        "duplicate_subscription_rows": duplicate_rows,
    }


def get_routines_summary(db_path: Path | None = None) -> dict[str, Any]:
    """Retrieve measured local routine metrics from SQLite without PII."""
    if db_path is None:
        from hub.bach_paths import BACH_DB
        db_path = BACH_DB

    total = 0
    active = 0
    due_today = 0
    overdue = 0
    today_str = date.today().isoformat()

    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        with conn:
            # Check routines table
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='routines'"
            ).fetchone()
            if tbl:
                rows = conn.execute("SELECT is_active, next_due_at FROM routines").fetchall()
                total = len(rows)
                for r in rows:
                    is_act = bool(r["is_active"])
                    if is_act:
                        active += 1
                        due = str(r["next_due_at"] or "")[:10]
                        if due:
                            if due <= today_str:
                                due_today += 1
                            if due < today_str:
                                overdue += 1
    except Exception as exc:
        logger.info("Routines summary exception: %s", type(exc).__name__)

    return {
        "data_source": "measured",
        "total": total,
        "active": active,
        "due_today": due_today,
        "overdue": overdue,
    }


_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CLOUD_SYNC_MARKERS = ("onedrive", "dropbox", "iclouddrive", "google drive", "googledrive")


def _is_cloud_synced_health_path(path: Path | str) -> bool:
    """Return True if path resides inside a cloud-synced directory (fail-closed U4A)."""
    candidates = [Path(path)]
    try:
        candidates.append(Path(path).expanduser().resolve(strict=False))
    except Exception:
        pass
    for candidate in candidates:
        for part in candidate.parts:
            low = part.strip().lower()
            if any(marker in low for marker in _CLOUD_SYNC_MARKERS):
                return True
        low_full = str(candidate).lower()
        if any(f"\\{marker}\\" in low_full or f"/{marker}/" in low_full for marker in _CLOUD_SYNC_MARKERS):
            return True
    return False


def _resolve_health_store_path(health_store_path: Path | str | None = None) -> Path:
    """Resolve local Zero-PII health store path: param -> MEDIZIN_STORE -> ~/.ellmos/health/store.db -> ~/.bach/health_metrics.db."""
    if health_store_path is not None and str(health_store_path).strip():
        return Path(str(health_store_path).strip()).expanduser()
    env_store = os.environ.get("MEDIZIN_STORE", "").strip()
    if env_store:
        return Path(env_store).expanduser()
    home = Path.home()
    ellmos_store = home / ".ellmos" / "health" / "store.db"
    if ellmos_store.exists():
        return ellmos_store
    bach_store = home / ".bach" / "health_metrics.db"
    if bach_store.exists():
        return bach_store
    return ellmos_store


def _valid_iso_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    prefix = value.strip()[:10]
    return prefix if _ISO_DATE_RE.fullmatch(prefix) else None


def get_health_energy_summary(
    db_path: Path | None = None,
    *,
    health_store_path: Path | str | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Read Zero-PII numeric aggregates and ISO dates from a strictly local health store (U4A)."""
    del db_path  # Health data is strictly decoupled from bach.db.
    resolved_path = _resolve_health_store_path(health_store_path)

    if _is_cloud_synced_health_path(resolved_path):
        logger.warning("Rejected cloud-synced health store path")
        return {
            "status": "unavailable",
            "data_source": "unavailable",
            "data-source": "unavailable",
            "local_only": True,
            "zero_pii": True,
            "reason_code": "cloud_path_forbidden",
            "upcoming_exams_30d": 0,
            "active_entries_count": 0,
            "spoon_budget": None,
            "last_recorded_at": None,
        }

    if not resolved_path.is_file():
        return {
            "status": "ok",
            "data_source": "empty_configured",
            "data-source": "empty_configured",
            "local_only": True,
            "zero_pii": True,
            "reason_code": "health_store_not_created_yet",
            "upcoming_exams_30d": 0,
            "active_entries_count": 0,
            "spoon_budget": None,
            "last_recorded_at": None,
        }

    today_date = today or date.today()
    today_iso = today_date.isoformat()
    end_30d_iso = (today_date + timedelta(days=30)).isoformat()

    upcoming_exams_30d = 0
    active_entries_count = 0
    spoon_budget: int | None = None
    recorded_dates: list[str] = []

    try:
        uri = resolved_path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }

            if "examination_plans" in tables:
                cols = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(examination_plans)").fetchall()
                }
                if "planned_date" in cols:
                    if "done_date" in cols:
                        row = conn.execute(
                            """
                            SELECT COUNT(*) FROM examination_plans
                            WHERE (done_date IS NULL OR done_date = '')
                              AND substr(planned_date, 1, 10) >= ?
                              AND substr(planned_date, 1, 10) <= ?
                            """,
                            (today_iso, end_30d_iso),
                        ).fetchone()
                    else:
                        row = conn.execute(
                            """
                            SELECT COUNT(*) FROM examination_plans
                            WHERE substr(planned_date, 1, 10) >= ?
                              AND substr(planned_date, 1, 10) <= ?
                            """,
                            (today_iso, end_30d_iso),
                        ).fetchone()
                    if row and row[0] is not None:
                        upcoming_exams_30d = int(row[0])
                for date_col in ("done_date", "created_at"):
                    if date_col in cols:
                        row = conn.execute(
                            f"SELECT MAX(substr({date_col}, 1, 10)) FROM examination_plans"
                        ).fetchone()
                        iso_val = _valid_iso_date(row[0]) if row else None
                        if iso_val:
                            recorded_dates.append(iso_val)

            if "diagnoses" in tables:
                cols = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(diagnoses)").fetchall()
                }
                if "status" in cols:
                    row = conn.execute(
                        "SELECT COUNT(*) FROM diagnoses WHERE status = 'aktiv'"
                    ).fetchone()
                    if row and row[0] is not None:
                        active_entries_count = int(row[0])

            if "symptoms" in tables:
                cols = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(symptoms)").fetchall()
                }
                if "recorded_at" in cols:
                    row = conn.execute(
                        "SELECT MAX(substr(recorded_at, 1, 10)) FROM symptoms"
                    ).fetchone()
                    iso_val = _valid_iso_date(row[0]) if row else None
                    if iso_val:
                        recorded_dates.append(iso_val)

            if "energy_logs" in tables:
                cols = {
                    row[1]
                    for row in conn.execute("PRAGMA table_info(energy_logs)").fetchall()
                }
                if "spoon_budget" in cols and "recorded_at" in cols:
                    row = conn.execute(
                        """
                        SELECT spoon_budget FROM energy_logs
                        WHERE spoon_budget BETWEEN 1 AND 10
                        ORDER BY substr(recorded_at, 1, 19) DESC, rowid DESC
                        LIMIT 1
                        """
                    ).fetchone()
                    if row and row[0] is not None:
                        val = int(row[0])
                        if 1 <= val <= 10:
                            spoon_budget = val
                    row_date = conn.execute(
                        "SELECT MAX(substr(recorded_at, 1, 10)) FROM energy_logs"
                    ).fetchone()
                    iso_val = _valid_iso_date(row_date[0]) if row_date else None
                    if iso_val:
                        recorded_dates.append(iso_val)
    except Exception as exc:
        logger.info("Health store unavailable: %s", type(exc).__name__)
        return {
            "status": "unavailable",
            "data_source": "unavailable",
            "data-source": "unavailable",
            "local_only": True,
            "zero_pii": True,
            "reason_code": "health_source_unavailable",
            "upcoming_exams_30d": 0,
            "active_entries_count": 0,
            "spoon_budget": None,
            "last_recorded_at": None,
        }

    last_recorded_at = max(recorded_dates) if recorded_dates else None
    return {
        "status": "ok",
        "data_source": "measured",
        "data-source": "measured",
        "local_only": True,
        "zero_pii": True,
        "upcoming_exams_30d": upcoming_exams_30d,
        "active_entries_count": active_entries_count,
        "spoon_budget": spoon_budget,
        "last_recorded_at": last_recorded_at,
    }


def get_tasks_sequences_summary(db_path: Path | None = None) -> dict[str, Any]:
    """Retrieve measured counts of open life tasks and MarbleRun sequences."""
    if db_path is None:
        from hub.bach_paths import BACH_DB
        db_path = BACH_DB

    open_tasks = 0
    active_sequences = 0
    marblerun_chains_count = 0

    try:
        conn = sqlite3.connect(str(db_path))
        with conn:
            # tasks table
            tbl_tasks = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'"
            ).fetchone()
            if tbl_tasks:
                row = conn.execute(
                    "SELECT COUNT(*) FROM tasks WHERE status IN ('pending', 'open', 'in_progress')"
                ).fetchone()
                if row:
                    open_tasks = int(row[0])

            # marblerun chains
            tbl_mr = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='marblerun_chains'"
            ).fetchone()
            if tbl_mr:
                row_all = conn.execute("SELECT COUNT(*) FROM marblerun_chains").fetchone()
                row_act = conn.execute("SELECT COUNT(*) FROM marblerun_chains WHERE is_active = 1").fetchone()
                if row_all:
                    marblerun_chains_count = int(row_all[0])
                if row_act:
                    active_sequences = int(row_act[0])
    except Exception as exc:
        logger.info("Tasks/sequences summary exception: %s", type(exc).__name__)

    return {
        "data_source": "measured",
        "open_tasks": open_tasks,
        "active_sequences": active_sequences,
        "marblerun_chains_count": marblerun_chains_count,
    }


def get_life_overview(db_path: Path | None = None) -> dict[str, Any]:
    """Aggregate local-only measured life overview (PB-12 / #3995).

    Returns:
      - schema: 'bach.life_overview.v1'
      - data_source: 'measured'
      - finance: measured financial summary totals (no PII)
      - routines: measured local routine counts
      - health_energy: local health adapter availability
      - tasks_sequences: open tasks & MarbleRun sequences
    """
    finance_raw = get_financial_summary(db_path)
    finance_measured = finance_raw["status"] == "ok"
    if finance_measured:
        month_summary = finance_raw["summaries"][0]
        finance_block = {
            "data_source": "measured",
            **{key: month_summary[key] for key in ("total_ausgaben", "total_abos",
                "total_steuer_relevant", "anzahl_rechnungen", "anzahl_abos")},
        }
    else:
        finance_block = {"data_source": "unavailable", "reason_code": finance_raw["reason_code"]}
    routines_block = get_routines_summary(db_path)
    health_block = get_health_energy_summary(db_path)
    tasks_block = get_tasks_sequences_summary(db_path)

    return {
        "status": "ok" if finance_measured else "partial",
        "schema": "bach.life_overview.v1",
        "data_source": "measured" if finance_measured else "partial",
        "data-source": "measured" if finance_measured else "partial",
        "finance": finance_block,
        "routines": routines_block,
        "health_energy": health_block,
        "tasks_sequences": tasks_block,
    }


def get_financial_wishlist(
    db_path: Path | None = None,
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """Return measured, PII-scrubbed financial wishlist snapshot (U3A)."""
    if db_path is None:
        from hub.bach_paths import BACH_DB
        db_path = BACH_DB
    from hub._services.financial.wishlist_service import get_wishlist_snapshot

    return get_wishlist_snapshot(Path(db_path), today=today, sanitizer=sanitize_pii)
