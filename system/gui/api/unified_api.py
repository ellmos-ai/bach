# SPDX-License-Identifier: MIT
"""
Unified API Router for BACH & OCEAN GUI
=======================================
Provides modular endpoints for:
1. /api/agent-studio: Agenten-Fabrika, Blueprints, Animus Matrix, Living & Running
2. /api/capabilities: Skills, Plugins, MCP-Server, .TOOLS & Capability Binding
3. /api/marblerun: Ketten-Designer, Step Execution & Agents-Map (Lock-Master Graph)
4. /api/governance: Locks, Decisions, Policies (P-001..P-007), System Gaps
5. /api/memory/knowledge-digest & /api/gardener/search: Deep Memory & Knowledge
6. /api/chat/compare-race: Prompt testing across candidate models
7. /api/domains: Fachmodule (.DOMAINS & Software Repos)
8. /api/artifacts: Deliverables viewer, content preview & safe download
"""
from __future__ import annotations

import asyncio
import json
import hashlib
import logging
import os
import re
import sqlite3
from contextlib import closing, contextmanager
from datetime import date, datetime, timedelta, timezone
from math import isfinite
from pathlib import Path
from typing import Annotated, Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Body
from fastapi.responses import FileResponse, PlainTextResponse, Response

logger = logging.getLogger(__name__)

# Ensure system root is in sys.path
_SYSTEM_ROOT = next(
    p for p in Path(__file__).resolve().parents if (p / "hub" / "bach_paths.py").exists()
)
import sys
if str(_SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(_SYSTEM_ROOT))

from hub.bach_paths import BACH_DB, BACH_ROOT
BACH_DIR = BACH_ROOT

from hub._services.blueprint_service import (
    CONTRACTUS_PRESETS,
    VALID_BLUEPRINT_KINDS,
    ensure_blueprint_schema,
    get_available_skills,
    list_blueprints as svc_list_blueprints,
    materialize_blueprint as svc_materialize_blueprint,
    save_blueprint as svc_save_blueprint,
    seed_default_blueprints,
    start_blueprint_worker as svc_start_blueprint_worker,
    synthesize_start_prompt,
)
from hub._services.governance_binding import blueprint_sha256
from hub._services.cognitive_service import (
    CANONICAL_MERMAID_DIAGRAM,
    DIAGRAM_LEGEND,
    PROCESS_MODEL,
    get_cognitive_topology,
    get_process_block,
    read_usmc_lessons_safe,
    archive_denkarium_entry,
    unarchive_denkarium_entry,
    list_denkarium_entries,
)

from .installer_profile_preview import router as installer_profile_preview_router

router = APIRouter(prefix="/api", tags=["unified"])
# Register the installer preview routes directly: a nested include_router would leave
# a non-route entry in router.routes on newer FastAPI, and callers iterate those routes.
for _installer_route in installer_profile_preview_router.routes:
    router.add_api_route(_installer_route.path, _installer_route.endpoint,
                         methods=sorted(_installer_route.methods), name=_installer_route.name,
                         tags=_installer_route.tags)
_COMPARE_RACE_LOCK = asyncio.Lock()

try:
    from hub._services.skill_capabilities_service import (
        get_plugin_sockets as svc_get_plugin_sockets,
        toggle_plugin_socket as svc_toggle_plugin_socket,
        get_mcp_cookbooks as svc_get_mcp_cookbooks,
        get_capabilities_tiers as svc_get_capabilities_tiers,
        save_skill_version as svc_save_skill_version,
        restore_skill_version as svc_restore_skill_version,
        convert_prompt_to_skill as svc_convert_prompt_to_skill,
        validate_blueprint_skills as svc_validate_blueprint_skills,
        detect_external_artifacts as svc_detect_external_artifacts,
        import_external_artifact as svc_import_external_artifact,
    )
except ImportError:
    pass


def _get_conn(timeout: float = 30.0) -> sqlite3.Connection:
    conn = sqlite3.connect(str(BACH_DB), timeout=timeout)
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
    except Exception:
        pass
    return conn


def _find_existing_path(candidates: List[Path]) -> Optional[Path]:
    for p in candidates:
        if sys.platform == "darwin":
            try:
                if "/Library/CloudStorage/" in os.path.realpath(p):
                    continue
            except OSError:
                continue
        if p.exists():
            return p
    return None


def _lock_cache_snapshot() -> Dict[str, Any]:
    """Read the generated lock-scan feed without scanning the filesystem."""
    configured = os.environ.get("BACH_LOCK_CACHE")
    candidates = ([Path(os.path.expanduser(configured))] if configured else
                  [Path(os.path.expanduser("~/OneDrive/_scripts/LOCK-CACHE.md"))])
    cache = _find_existing_path(candidates)
    checked_at = datetime.now(timezone.utc).isoformat()
    unavailable = {
        "availability": "unavailable", "source": "lock_scan_cache",
        "checked_at": checked_at, "scanned_at": None, "count": None,
        "locks": [], "error": "lock_cache_missing",
    }
    if cache is None:
        return unavailable
    try:
        lines = cache.read_text(encoding="utf-8").splitlines()
        if not lines or "AUTO-GENERATED by lock_scan.py" not in lines[0]:
            raise ValueError("invalid_header")
        stamp = next(line.partition(": ")[2] for line in lines if line.startswith("As of: "))
        count = int(next(line.partition(": ")[2] for line in lines if line.startswith("Active locks: ")))
        scanned = datetime.fromisoformat(stamp)
        if scanned.tzinfo is None:
            scanned = scanned.astimezone()
        locks = []
        for line in lines:
            if not line.startswith("| ") or line.startswith("| Path ") or line.startswith("|---") or "_(no active locks)_" in line:
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) != 5:
                raise ValueError("invalid_row")
            # The path and owner may contain private local details. Only expose
            # the lock filename and its scope; the source feed stays authoritative.
            name = Path(cells[0].replace("\\", "/").removesuffix(" (legacy)")).name
            locks.append({"name": name, "scope": cells[1], "type": "lock", "status": "active"})
        if count != len(locks):
            raise ValueError("count_mismatch")
        age = (datetime.now(timezone.utc) - scanned.astimezone(timezone.utc)).total_seconds()
        if age < -60 or age > 1800:
            return {**unavailable, "availability": "stale", "scanned_at": scanned.isoformat(),
                    "error": "lock_cache_stale"}
        return {"availability": "available", "source": "lock_scan_cache",
                "checked_at": checked_at, "scanned_at": scanned.isoformat(),
                "count": count, "locks": locks, "error": None}
    except (OSError, ValueError, StopIteration, UnicodeError):
        return {**unavailable, "error": "lock_cache_invalid"}


def _require_memory_device(request: Request) -> int:
    """Authorize private search with an active device token using a RO query."""
    header = request.headers.get("Authorization", "")
    token = header[7:].strip() if header.startswith("Bearer ") else request.cookies.get("bach_device_token", "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Device token required")
    token_hash = hashlib.sha256(token.strip().encode("utf-8")).hexdigest()
    try:
        with closing(sqlite3.connect(BACH_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.execute("PRAGMA query_only = ON")
            row = conn.execute(
                "SELECT id FROM devices WHERE token_hash = ? AND status = 'active'",
                (token_hash,),
            ).fetchone()
            if row is None:
                try:
                    row = conn.execute(
                        """
                        SELECT d.id
                        FROM browser_sessions bs
                        JOIN devices d ON d.id = bs.device_id
                        WHERE bs.session_hash = ?
                          AND d.status = 'active'
                          AND bs.expires_at > CURRENT_TIMESTAMP
                        """,
                        (token_hash,),
                    ).fetchone()
                except sqlite3.OperationalError:
                    row = None
    except (OSError, sqlite3.Error):
        raise HTTPException(status_code=503, detail="Device authorization unavailable")
    if row is None:
        raise HTTPException(status_code=403, detail="Device token invalid or revoked")
    return int(row[0])


def _require_memory_device_token(request: Request) -> str:
    """Validate device access and return its token only for a trusted loopback hop."""
    _require_memory_device(request)
    header = request.headers.get("Authorization", "")
    token = header[7:].strip() if header.startswith("Bearer ") else request.cookies.get("bach_device_token", "").strip()
    if not token:
        raise HTTPException(status_code=401, detail="Device token required")
    if not header.startswith("Bearer "):
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        try:
            with closing(sqlite3.connect(BACH_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
                conn.execute("PRAGMA query_only = ON")
                is_raw_device = conn.execute(
                    "SELECT 1 FROM devices WHERE token_hash = ? AND status = 'active'",
                    (token_hash,),
                ).fetchone()
                if is_raw_device is None:
                    from hub._services.chat.control_auth import get_control_api_token
                    ctrl_token = get_control_api_token()
                    if ctrl_token:
                        return ctrl_token
        except Exception:
            pass
    return token


@router.get("/nav/config")
async def get_nav_config():
    """Return canonical navigation hierarchy for the 9 modular areas."""
    candidates = [
        Path(__file__).resolve().parent.parent / "web" / "src" / "config" / "nav_config.json",
        Path(__file__).resolve().parent.parent / "web" / "dist" / "nav_config.json",
    ]
    cfg = _find_existing_path(candidates)
    if cfg and cfg.exists():
        try:
            with open(cfg, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            logging.getLogger(__name__).exception("nav config unreadable: %s", cfg)
            return {"error": "nav_config_unreadable", "areas": []}
    return {"areas": []}



DOMAINS_ROOT = _find_existing_path([
    Path(os.path.expanduser("~/OneDrive/.TOPICS/.AI/.MODULES/.DOMAINS")),
])

TOOLS_ROOT = _find_existing_path([
    Path(os.path.expanduser("~/OneDrive/.TOPICS/.AI/.MODULES/.TOOLS")),
])

MCP_ROOT = _find_existing_path([
    Path(os.path.expanduser("~/OneDrive/.TOPICS/.AI/.MCP")),
])

CONTROL_ROOT = _find_existing_path([
    Path(os.path.expanduser("~/OneDrive/.TOPICS/_control-center/_CONTROL")),
])

REPOS_ROOT = _find_existing_path([
    Path("C:/_Local_DEV/repos"),
    Path(os.path.expanduser("~/services")),
    Path(os.path.expanduser("~/_Local_DEV/repos")),
])

SKILLS_ROOT = _find_existing_path([
    Path("C:/Users/User/OneDrive/.TOPICS/.AI/.SKILLS/skills"),
    Path(os.path.expanduser("~/OneDrive/.TOPICS/.AI/.SKILLS/skills")),
    Path(os.path.expanduser("~/.agents/skills")),
])

PLUGINS_ROOT = _find_existing_path([
    Path("C:/Users/User/OneDrive/.TOPICS/.AI/.MODULES/.PLUGINS"),
    Path(os.path.expanduser("~/OneDrive/.TOPICS/.AI/.MODULES/.PLUGINS")),
])

SYNC_ROOT = _find_existing_path([
    Path("C:/Users/User/OneDrive/.SYNC"),
    Path(os.path.expanduser("~/OneDrive/.SYNC")),
])

GARDENER_ROOT = _find_existing_path([
    Path("C:/Users/User/.gardener"),
    Path(os.path.expanduser("~/.gardener")),
])


# ═══════════════════════════════════════════════════════════════
# 1. AGENT STUDIO (FABRIKA, BLUEPRINTS, ANIMUS MATRIX)
# ═══════════════════════════════════════════════════════════════

_agent_studio_tables_ready = False

_AGENT_STUDIO_READ_COLUMNS = {
    "agent_blueprints": {"id", "name", "title", "persona_role", "skills_json",
                         "contractus_json", "governance_json", "is_template",
                         "is_materialized", "animus_type", "modus"},
    "partner_presence": {"partner_name", "status", "current_task", "last_heartbeat"},
    "marblerun_chains": {"name", "steps_json", "is_active"},
}


def _get_agent_studio_ro_conn() -> sqlite3.Connection:
    conn = None
    try:
        conn = sqlite3.connect(BACH_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        conn.execute("PRAGMA query_only = ON")
        conn.row_factory = sqlite3.Row
        return conn
    except (OSError, sqlite3.Error):
        if conn is not None:
            conn.close()
        raise HTTPException(status_code=503, detail="Agenten-Daten nicht verfügbar")


def _read_schema_ready(conn: sqlite3.Connection, tables: tuple[str, ...]) -> None:
    """Inspect known table names and columns without bootstrap or seed writes."""
    try:
        for table in tables:
            required = _AGENT_STUDIO_READ_COLUMNS[table]
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                            (table,)).fetchone() is None:
                raise ValueError("missing_table")
            columns = {row[1] for row in conn.execute(f'PRAGMA table_info("{table}")')}
            if not required.issubset(columns):
                raise ValueError("missing_columns")
    except (sqlite3.Error, KeyError, ValueError):
        raise HTTPException(status_code=503, detail="Agenten-Daten noch nicht initialisiert")

def _ensure_agent_studio_tables(conn: sqlite3.Connection):
    global _agent_studio_tables_ready
    if _agent_studio_tables_ready:
        return
    try:
        ensure_blueprint_schema(conn)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS partner_presence (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                partner_name TEXT NOT NULL UNIQUE,
                status TEXT DEFAULT 'offline',
                clocked_in TEXT,
                last_heartbeat TEXT,
                current_task TEXT,
                session_id TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()
        seed_default_blueprints(conn)
        _agent_studio_tables_ready = True
    except Exception as exc:
        logger.warning(f"Fehler bei Initialisierung der Agent-Studio Tabellen: {exc}")
        return


@router.get("/agent-studio/blueprints")
async def list_agent_blueprints(
    kind: Optional[str] = None,
    search: Optional[str] = None,
    is_template: Optional[int] = None,
):
    """Listet alle Schablonen und individuellen Agenten-Blueprints aus der Fabrika."""
    conn = _get_agent_studio_ro_conn()
    try:
        _read_schema_ready(conn, ("agent_blueprints",))
        rows = conn.execute("""
            SELECT * FROM agent_blueprints
            ORDER BY is_template DESC, name ASC
        """).fetchall()
        from hub._services.skill_source_service import source_catalog, skill_roots
        source_skills = await asyncio.to_thread(lambda: source_catalog(skill_roots()))
        blueprints = []
        templates = []
        for r in rows:
            item = dict(r)
            item.setdefault("color", None)
            try:
                item["derived_from"] = json.loads(item.get("derived_from_json") or "null")
            except (ValueError, TypeError):
                item["derived_from"] = None
            item["kind"] = item.get("kind") or "agent"
            item["version"] = item.get("version") or "1.0.0"
            item["start_prompt"] = item.get("start_prompt") or ""
            try:
                item["skills"] = json.loads(item.get("skills_json") or "[]")
            except Exception:
                item["skills"] = []
            item["skills_validation"] = svc_validate_blueprint_skills(
                item["skills"], source_skills=source_skills
            )
            try:
                item["contractus"] = json.loads(item.get("contractus_json") or "{}")
            except Exception:
                item["contractus"] = {}
            try:
                item["governance"] = json.loads(item.get("governance_json") or "{}")
            except Exception:
                item["governance"] = {}
            try:  # Pin-Wert für governance.inherits_from (P05 3b)
                item["content_sha256"] = blueprint_sha256(dict(r))
            except ValueError:
                item["content_sha256"] = None

            # Filter by kind
            if isinstance(kind, str) and kind.strip() and item["kind"].lower() != kind.strip().lower():
                continue
            # Filter by is_template
            if is_template is not None and not isinstance(is_template, type(Query)):
                try:
                    if int(item.get("is_template", 0)) != int(is_template):
                        continue
                except (ValueError, TypeError):
                    pass
            # Filter by search
            if isinstance(search, str) and search.strip():
                term = search.strip().lower()
                target_str = f"{item.get('name', '')} {item.get('title', '')} {item.get('description', '')} {item.get('persona_role', '')}".lower()
                if term not in target_str:
                    continue

            if item["is_template"]:
                templates.append(item)
            else:
                blueprints.append(item)
        from .core_system_agents import _snapshot as core_snapshot
        try:
            slots = await asyncio.to_thread(core_snapshot)
        except HTTPException:
            slots = {"agents": [], "configuration_version": None}
        by_blueprint = {slot["blueprint_id"]: slot for slot in slots["agents"]
                        if type(slot.get("blueprint_id")) is int}
        for item in templates + blueprints:
            item["instance"] = by_blueprint.get(item["id"])
        return {
            "templates": templates,
            "blueprints": blueprints,
            "color_contract": "bach.agent-colors.v1",
            "total_templates": len(templates),
            "total_blueprints": len(blueprints),
            "total": len(templates) + len(blueprints),
            "configuration_version": slots["configuration_version"],
            "blueprint_revision_contract": "bach.blueprint-revisions.v1",
        }
    finally:
        conn.close()


@router.get("/agent-studio/contractus-presets")
async def get_contractus_presets():
    """Liefert Contractus-, Modus- und Trigger-Presets für Fabrika und Blueprints."""
    return {
        "presets": [{**preset, "execution_supported": preset["modus"] in {"casualis", "usus"}}
                    for preset in CONTRACTUS_PRESETS],
        "count": len(CONTRACTUS_PRESETS),
    }


@router.get("/taskmaster/roles")
async def get_taskmaster_roles():
    """Return the versioned native Taskmaster role contract.

    This is a read-only projection.  Role descriptors do not acquire tasks,
    create a second queue, or start a provider; execution remains bound to the
    existing blueprint, controller and Lead-Lease paths.
    """
    from hub._services.taskmaster_roles import role_catalog
    return role_catalog()


@router.get("/taskmaster/policy")
async def get_taskmaster_policy():
    """Expose the versioned operating policy without enabling execution."""
    from hub._services.taskmaster_policy import read_policy
    try:
        return await asyncio.to_thread(read_policy)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/agent-studio/synthesize-prompt")
async def synthesize_prompt_endpoint(payload: Dict[str, Any]):
    """Synthetisiert und validiert einen authentischen Startprompt ([Boot:Agent], [Boot:System], [Boot:Aufgabe])."""
    task_override = payload.get("task")
    bp_data = payload.get("blueprint") or payload
    try:
        prompt = synthesize_start_prompt(bp_data, task_override=task_override)
        return {
            "success": True,
            "start_prompt": prompt,
            "character_count": len(prompt),
        }
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/agent-studio/blueprints")
async def save_agent_blueprint(payload: Dict[str, Any]):
    """Erstellt oder aktualisiert einen Agenten-Blueprint in der Fabrika."""
    conn = _get_conn()
    try:
        _ensure_agent_studio_tables(conn)
        res = svc_save_blueprint(conn, payload)
        skills = payload.get("skills", [])
        if skills:
            res["skills_validation"] = svc_validate_blueprint_skills(skills)
        return res
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except RuntimeError:
        raise HTTPException(status_code=409, detail="Blueprint wurde inzwischen geändert")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        conn.close()


def _blueprint_revision_error(exc):
    if isinstance(exc, KeyError):
        return HTTPException(404, "Blueprint oder aufgezeichnete Revision nicht gefunden")
    if isinstance(exc, (RuntimeError, PermissionError)):
        return HTTPException(409, "Revision oder Quellbindung wurde geändert; neu laden")
    if isinstance(exc, (ValueError, TypeError)):
        return HTTPException(422, "Ungültige Revisionsanfrage oder nicht mehr gültige Konfiguration")
    return HTTPException(503, "Blueprint-Revisionen sind derzeit nicht verfügbar")


async def _blueprint_revision_read(request, operation):
    await asyncio.to_thread(_require_memory_device, request)
    def read():
        conn = _get_agent_studio_ro_conn()
        try:
            conn.execute("BEGIN")
            return operation(conn)
        finally:
            conn.close()
    try:
        return await asyncio.to_thread(read)
    except (KeyError, RuntimeError, PermissionError, ValueError, TypeError, sqlite3.Error) as exc:
        raise _blueprint_revision_error(exc) from None


@router.get("/agent-studio/blueprints/{blueprint_id}/revisions")
async def blueprint_revision_history(blueprint_id: int, request: Request,
                                     limit: int = Query(50, ge=1, le=100),
                                     before_version: Optional[int] = Query(None, ge=1)):
    from hub._services.blueprint_revisions import history
    return await _blueprint_revision_read(request, lambda conn: history(
        conn, blueprint_id, limit=limit, before_version=before_version))


@router.get("/agent-studio/blueprints/{blueprint_id}/revisions/diff")
async def blueprint_revision_diff(blueprint_id: int, request: Request,
                                 from_version: int = Query(..., ge=1),
                                 to_version: int = Query(..., ge=1)):
    from hub._services.blueprint_revisions import diff_revisions
    return await _blueprint_revision_read(request, lambda conn: diff_revisions(
        conn, blueprint_id, from_version, to_version))


@router.get("/agent-studio/blueprints/{blueprint_id}/revisions/{version}")
async def blueprint_revision_content(blueprint_id: int, version: int, request: Request):
    from hub._services.blueprint_revisions import revision
    return await _blueprint_revision_read(request, lambda conn: revision(conn, blueprint_id, version))


async def _blueprint_revision_write(request, operation):
    await asyncio.to_thread(_require_memory_device, request)
    def write():
        conn = _get_conn()
        try:
            return operation(conn)
        finally:
            conn.close()
    try:
        return await asyncio.to_thread(write)
    except (KeyError, RuntimeError, PermissionError, ValueError, TypeError, sqlite3.Error) as exc:
        raise _blueprint_revision_error(exc) from None


@router.post("/agent-studio/blueprints/{blueprint_id}/revisions/{version}/restore")
async def blueprint_revision_restore(blueprint_id: int, version: int, request: Request,
                                     payload: Dict[str, Any] = Body(...)):
    if set(payload) != {"expected_version"}:
        raise HTTPException(422, "Nur die aktuelle expected_version angeben")
    from hub._services.blueprint_revisions import restore_revision
    return await _blueprint_revision_write(request, lambda conn: restore_revision(
        conn, blueprint_id, version, expected_version=payload["expected_version"]))


@router.post("/agent-studio/blueprints/{blueprint_id}/clone")
async def blueprint_revision_clone(blueprint_id: int, request: Request,
                                   payload: Dict[str, Any] = Body(...)):
    if set(payload) != {"name", "expected_version", "source_sha256"}:
        raise HTTPException(422, "Name und exakte Quellversion mit Inhaltshash angeben")
    from hub._services.blueprint_revisions import clone_blueprint
    return await _blueprint_revision_write(request, lambda conn: clone_blueprint(
        conn, blueprint_id, name=payload["name"], expected_version=payload["expected_version"],
        source_sha256=payload["source_sha256"]))


@router.post("/agent-studio/bootstrap")
async def bootstrap_agent_templates():
    """Explicit additive initialization; GET endpoints never seed data."""
    conn = _get_conn()
    try:
        seed_default_blueprints(conn)
        return {"success": True, "source": "BACH role templates"}
    finally:
        conn.close()



@router.post("/agent-studio/bootstrap/taskmaster-skills")
async def migrate_taskmaster_template_skills(payload: Dict[str, Any] = Body(...)):
    """Explicit, revision-pinned migration of the two legacy system seeds."""
    from hub._services.blueprint_service import migrate_taskmaster_skill_bindings
    conn = _get_conn()
    try:
        return migrate_taskmaster_skill_bindings(conn, payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except RuntimeError:
        raise HTTPException(status_code=409, detail="Taskmaster-Vorlagen wurden inzwischen geändert") from None
    finally:
        conn.close()


def _template_provider_call(func, *args, **kwargs):
    conn = _get_conn()
    try:
        return func(conn, *args, **kwargs)
    finally:
        conn.close()


@router.post("/agent-studio/template-providers/sync")
async def sync_template_providers():
    """Explicit probe of configured template providers; never overwrites another version."""
    from hub._services.template_provider_service import TemplateProviderError, sync_providers
    try:
        return await asyncio.to_thread(_template_provider_call, sync_providers)
    except TemplateProviderError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/agent-studio/template-providers/migrate")
async def migrate_system_template(payload: Dict[str, Any]):
    """Explicitly adopt the version a provider currently offers; the old row stays."""
    from hub._services.template_provider_service import TemplateProviderError, migrate_template
    keys = ("provider", "template_id", "to_version", "expected_sha256")
    if any(not isinstance(payload.get(key), str) for key in keys):
        raise HTTPException(status_code=400, detail="provider, template_id, to_version und expected_sha256 sind erforderlich")
    try:
        return await asyncio.to_thread(_template_provider_call, migrate_template, payload["provider"],
            payload["template_id"], to_version=payload["to_version"], expected_sha256=payload["expected_sha256"])
    except TemplateProviderError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/agent-studio/tools")
async def blueprint_tool_catalog():
    from hub._services.chat.bach_tools import tools_for_mode
    return {"source": "BACH native tool registry", "tools": [
        {"name": tool["function"]["name"], "description": tool["function"]["description"]}
        for tool in tools_for_mode("full", bound_worker=True)]}


@router.get("/agent-studio/governance-presets")
async def get_governance_presets():
    """Profiles reference the tools enforced by the native worker bridge."""
    from hub._services.chat.bach_tools import tools_for_mode
    full = [tool["function"]["name"] for tool in tools_for_mode("full", bound_worker=True)]
    read = ["read_file", "list_directory", "search_text", "web_fetch", "system_status", "ollama_info", "task_manage"]
    return {"presets": [
        {"id": "fail_closed_standard", "name": "Standard · gebundene Aufgaben",
         "tool_whitelist": ["read_file", "list_directory", "search_text", "task_manage"],
         "description": "Lesen und Aufgabenverwaltung innerhalb der aktiven Task-Lease."},
        {"id": "read_only_research", "name": "Recherche · Dateien lesen",
         "tool_whitelist": read, "description": "Lesezugriff und Recherche; keine Dateiänderungen."},
        {"id": "full_dev_guarded", "name": "Entwicklung · Task-Worktree",
         "tool_whitelist": full, "description": "Native Werkzeuge mit Task-Lease und Worktree-Prüfung."},
    ], "source": "BACH native tool registry", "enforcement": {
        "tool_whitelist": True, "worker_task_binding": True, "hooker_verified": False}}


@router.delete("/agent-studio/blueprints/{blueprint_id}")
async def delete_agent_blueprint(blueprint_id: int, expected_version: int = Query(...)):
    """Loescht einen benutzerdefinierten Blueprint (Templates sind geschuetzt)."""
    conn = _get_conn()
    try:
        _ensure_agent_studio_tables(conn)
        from hub._services.chat.slots_config import get_system_slot
        # Share SQLite serialization with materialize_blueprint, including the
        # external slot inspection; no instance may appear between check/delete.
        conn.execute("BEGIN IMMEDIATE")
        if get_system_slot(f"system-blueprint-{blueprint_id}"):
            raise HTTPException(409, "Zuerst den zugehörigen Living-Steckplatz entfernen")
        row = conn.execute("SELECT is_template, version FROM agent_blueprints WHERE id = ?", (blueprint_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Blueprint nicht gefunden")
        if row[0] == 1:
            raise HTTPException(status_code=403, detail="Vordefinierte System-Vorlagen koennen nicht geloescht werden")
        cursor = conn.execute("DELETE FROM agent_blueprints WHERE id = ? AND version = ?",
                               (blueprint_id, expected_version))
        if cursor.rowcount != 1:
            raise HTTPException(409, "Blueprint wurde inzwischen geändert")
        conn.commit()
        return {"success": True, "id": blueprint_id}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _studio_execution_error(exc):
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable
    if isinstance(exc, WorkerActionRejected):
        return HTTPException(exc.status_code, str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(404, "Blueprint nicht gefunden")
    if isinstance(exc, RuntimeError) and not isinstance(exc, WorkerStatusUnavailable):
        return HTTPException(409, str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(400, str(exc))
    return HTTPException(503, "Agenten-Ausführung derzeit nicht bestätigbar")


@router.post("/agent-studio/blueprints/{blueprint_id}/materialize")
async def materialize_blueprint(blueprint_id: int, request: Request,
                                payload: Dict[str, Any] = Body(...)):
    """Create a real Living slot, with no worker or cloud start."""
    _require_memory_device_token(request)

    def configure():
        from .core_system_agents import _snapshot, _version
        snapshot = _snapshot()
        if snapshot["configuration_version"] != _version(payload):
            raise RuntimeError("configuration_version_conflict")
        previous = next((slot for slot in snapshot["agents"]
                         if slot.get("id") == f"system-blueprint-{blueprint_id}"), None)
        terminal = False
        if previous is not None:
            execution = previous.get("execution")
            if (previous.get("runtime_verified") is not True
                    or previous.get("running") is not False):
                raise RuntimeError("worker_terminal_state_required")
            if execution is not None and execution.get("terminal") is not True:
                raise RuntimeError("worker_terminal_state_required")
            terminal = True
        conn = _get_conn()
        try:
            result = svc_materialize_blueprint(conn, blueprint_id,
                expected_version=payload.get("expected_version"),
                execution=payload.get("execution"),
                configuration_version=payload["configuration_version"],
                terminal_verified=terminal)
        finally:
            conn.close()
        observed = _snapshot()
        result["instance"] = next((slot for slot in observed["agents"]
                                   if slot["id"] == result["slot_id"]), None)
        result["is_living"] = (result["instance"] or {}).get("living")
        return result
    try:
        return await asyncio.to_thread(configure)
    except HTTPException:
        raise
    except Exception as exc:
        raise _studio_execution_error(exc)


@router.post("/agent-studio/blueprints/{blueprint_id}/start")
async def start_blueprint_worker_endpoint(blueprint_id: int, request: Request,
                                         payload: Dict[str, Any] = Body(...)):
    """Explicit user start through the same native controller as Running."""
    token = _require_memory_device_token(request)
    from .core_system_agents import _version
    configuration_version = _version(payload)

    def start():
        from .worker_status_adapter import dispatch_blueprint_worker
        conn = _get_agent_studio_ro_conn()
        try:
            return svc_start_blueprint_worker(conn, blueprint_id, task=payload.get("task"),
                expected_version=payload.get("expected_version"),
                configuration_version=configuration_version,
                dispatcher=lambda slot_id, version: dispatch_blueprint_worker(slot_id, version,
                    device_token=token, start_request_id=payload.get("start_request_id")))
        finally:
            conn.close()
    try:
        return await asyncio.to_thread(start)
    except HTTPException:
        raise
    except Exception as exc:
        raise _studio_execution_error(exc)


@router.get("/agent-studio/living")
async def get_living_agents():
    """Blueprint instances use controller evidence; legacy flags stay configured."""
    conn = _get_agent_studio_ro_conn()
    try:
        _read_schema_ready(conn, ("agent_blueprints", "partner_presence"))
        rows = conn.execute("SELECT * FROM agent_blueprints").fetchall()
        blueprints = [dict(row) for row in rows]
    finally:
        conn.close()
    from .core_system_agents import _snapshot
    try:
        snapshot = await asyncio.to_thread(_snapshot)
    except HTTPException:
        snapshot = {"agents": []}
    slots = {slot["blueprint_id"]: slot for slot in snapshot["agents"]
             if type(slot.get("blueprint_id")) is int}
    living = []
    for bp in blueprints:
        slot = slots.get(bp["id"])
        if not slot and not bp["is_materialized"]:
            continue
        living.append({"id": bp["id"], "name": bp["name"], "title": bp["title"],
            "role": bp["persona_role"], "animus": bp["animus_type"], "modus": bp["modus"],
            "slot_id": slot["id"] if slot else None,
            "status": slot["status"] if slot and slot.get("runtime_verified") else "configured",
            "is_living": slot.get("living") if slot else None,
            "is_running": slot.get("running") if slot else False,
            "runtime_verified": bool(slot and slot.get("runtime_verified")),
            "execution": slot.get("execution") if slot else None,
            "current_task": slot.get("task_id") if slot else None,
            "last_heartbeat": None, "is_avatar": False})
    return {"living_agents": living, "count": len(living)}


# ═══════════════════════════════════════════════════════════════
# 2. CAPABILITIES (SKILLS, PLUGINS, MCP & .TOOLS)
# ═══════════════════════════════════════════════════════════════

@router.get("/capabilities")
async def get_capabilities():
    """Zentraler Faehigkeiten-Katalog: Skills, MCP-Server, .TOOLS und Plugins."""
    tools = []
    if TOOLS_ROOT and TOOLS_ROOT.exists():
        for t in sorted(TOOLS_ROOT.iterdir()):
            if t.is_dir() and not t.name.startswith("."):
                tools.append({
                    "name": t.name,
                    "title": t.name.replace("-", " ").title(),
                    "path": str(t),
                    "type": "tool"
                })

    mcps = []
    if MCP_ROOT and MCP_ROOT.exists():
        for m in sorted(MCP_ROOT.iterdir()):
            if m.is_dir() and not m.name.startswith("."):
                mcps.append({
                    "name": m.name,
                    "title": m.name.replace("-", " ").title(),
                    "path": str(m),
                    "type": "mcp_server"
                })

    plugins = []
    if PLUGINS_ROOT and PLUGINS_ROOT.exists():
        for p in sorted(PLUGINS_ROOT.iterdir()):
            if p.is_dir() and not p.name.startswith("."):
                plugins.append({
                    "name": p.name,
                    "title": p.name.replace("-", " ").title(),
                    "path": str(p),
                    "type": "plugin"
                })

    skills_by_category: Dict[str, List[Dict[str, Any]]] = {}
    try:
        conn = _get_conn()
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT id, name, category, version, description
            FROM skills
            WHERE is_active = 1
            ORDER BY category ASC, name ASC
        """).fetchall()
        for r in rows:
            cat = r["category"] or "general"
            if cat not in skills_by_category:
                skills_by_category[cat] = []
            skills_by_category[cat].append({
                "id": r["id"],
                "name": r["name"],
                "version": r["version"],
                "description": r["description"] or ""
            })
        conn.close()
    except Exception:
        pass

    # Skills auch aus .SKILLS Verzeichnis einlesen falls vorhanden
    if SKILLS_ROOT and SKILLS_ROOT.exists():
        for cat_dir in SKILLS_ROOT.iterdir():
            if cat_dir.is_dir() and not cat_dir.name.startswith("."):
                cat_name = cat_dir.name
                if cat_name not in skills_by_category:
                    skills_by_category[cat_name] = []
                existing_names = {s["name"] for s in skills_by_category[cat_name]}
                for skill_folder in cat_dir.iterdir():
                    if skill_folder.is_dir() and skill_folder.name not in existing_names:
                        skill_file = skill_folder / "SKILL.md"
                        desc = ""
                        if skill_file.exists():
                            try:
                                lines = skill_file.read_text(encoding="utf-8", errors="ignore").splitlines()[:6]
                                desc = " ".join(line.strip("# -") for line in lines if line.strip())
                            except Exception:
                                pass
                        skills_by_category[cat_name].append({
                            "id": f"fs_{skill_folder.name}",
                            "name": skill_folder.name,
                            "version": "1.0",
                            "description": desc or f"Skill {skill_folder.name}"
                        })

    return {
        "tools": tools,
        "mcps": mcps,
        "plugins": plugins,
        "skills_by_category": skills_by_category,
        "stats": {
            "total_tools": len(tools),
            "total_mcps": len(mcps),
            "total_plugins": len(plugins),
            "total_skills": sum(len(v) for v in skills_by_category.values()),
            "categories_count": len(skills_by_category)
        }
    }


@router.get("/capabilities/skills")
async def get_capabilities_skills(
    category: Optional[str] = None,
    search: Optional[str] = None,
    locale: Optional[str] = Query(None, max_length=32),
):
    """Dynamische Fähigkeiten/Skills aus dem zentralen Skills-Repository (GUX-022)."""
    cat = category if isinstance(category, str) else None
    query = search if isinstance(search, str) else None
    skills = get_available_skills(
        skills_root=SKILLS_ROOT, category=cat, search=query, requested_locale=locale
    )
    categories = sorted(list({s["category"] for s in skills}))
    return {
        "skills": skills,
        "total": len(skills),
        "categories": categories,
        "source": str(SKILLS_ROOT) if SKILLS_ROOT else "fallback_catalog",
        "requested_locale": skills[0].get("requested_locale") if skills else locale,
    }


@router.get("/capabilities/skills/{skill_id}/source")
async def get_current_skill_source(
    skill_id: str,
    locale: Optional[str] = Query(None, max_length=32),
):
    """Current source bytes and CAS revision; declarations have no fake content."""
    from hub._services.skill_source_service import read_skill
    try:
        return await asyncio.to_thread(read_skill, skill_id, requested_locale=locale)
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.get("/capabilities/skills/library")
async def get_current_skill_library(locale: Optional[str] = Query(None, max_length=32)):
    from hub._services.skill_source_service import skill_library
    try:
        return await asyncio.to_thread(skill_library, requested_locale=locale)
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(503, "Aktuelle Skill-Bibliothek nicht lesbar") from exc


@router.get("/capabilities/skills/{skill_id}/history")
async def get_current_skill_history(
    skill_id: str,
    locale: Optional[str] = Query(None, max_length=32),
):
    from hub._services.skill_source_service import list_skill_history
    try:
        return await asyncio.to_thread(list_skill_history, skill_id, locale)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))


@router.get("/capabilities/skills/{skill_id}/history/{revision}")
async def get_historical_skill_source(
    skill_id: str,
    revision: str,
    locale: Optional[str] = Query(None, max_length=32),
):
    from hub._services.skill_source_service import read_skill_history
    try:
        return await asyncio.to_thread(read_skill_history, skill_id, revision, requested_locale=locale)
    except KeyError as exc:
        raise HTTPException(404, str(exc))
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))


@router.get("/capabilities/plugins/inventory")
async def get_actual_plugin_inventory():
    from hub._services.capability_inventory_service import plugin_inventory
    try:
        return await asyncio.to_thread(plugin_inventory)
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Plugin-Quellen nicht lesbar") from exc


@router.get("/capabilities/mcp/connections")
async def get_actual_mcp_connections():
    from hub._services.capability_inventory_service import mcp_inventory
    try:
        return await asyncio.to_thread(mcp_inventory)
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "MCP-Konfiguration nicht lesbar") from exc


@router.get("/capabilities/ocean")
async def get_actual_ocean_inventory():
    from hub._services.capability_inventory_service import ocean_inventory
    try:
        return await asyncio.to_thread(ocean_inventory)
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Ocean-Quellen nicht lesbar") from exc


@router.get("/capabilities/software")
async def get_actual_software_inventory():
    from hub._services.capability_inventory_service import software_inventory
    try:
        return await asyncio.to_thread(software_inventory)
    except (OSError, ValueError) as exc:
        raise HTTPException(503, "Software-Quellen nicht lesbar") from exc


@router.put("/capabilities/skills/{skill_id}/source")
async def save_current_skill_source(skill_id: str, payload: Dict[str, Any] = Body(...)):
    from hub._services.skill_source_service import save_skill
    if (set(payload) - {"content", "source_version", "requested_locale"}
            or "content" not in payload or "source_version" not in payload):
        raise HTTPException(400, "Inhalt und aktuelle Quellenversion erforderlich")
    try:
        return await asyncio.to_thread(
            save_skill, skill_id, payload["content"], payload["source_version"],
            requested_locale=payload.get("requested_locale")
        )
    except RuntimeError as exc:
        raise HTTPException(409, str(exc))
    except PermissionError as exc:
        raise HTTPException(423, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))


@router.post("/capabilities/bind")
async def bind_agent_capabilities(payload: Dict[str, Any]):
    """Bind skills through the same revision and template checks as the editor."""
    agent_id = payload.get("agent_id")
    if not ((type(agent_id) is int and agent_id > 0) or
            (isinstance(agent_id, str) and re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", agent_id))):
        raise HTTPException(400, "Gültige Blueprint-ID erforderlich")
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        ensure_blueprint_schema(conn)
        row = conn.execute("SELECT * FROM agent_blueprints WHERE id=? OR name=?", (agent_id, str(agent_id))).fetchone()
        if row is None:
            raise HTTPException(404, "Blueprint nicht gefunden")
        updated = dict(row)
        updated["skills"] = payload.get("capabilities", [])
        updated["contractus"] = json.loads(row["contractus_json"] or "{}")
        updated["governance"] = json.loads(row["governance_json"] or "{}")
        updated["expected_version"] = payload.get("expected_version")
        result = svc_save_blueprint(conn, updated)
        return {**result, "agent_id": row["id"], "bound_capabilities": updated["skills"]}
    except PermissionError as exc:
        raise HTTPException(409, str(exc))
    except RuntimeError:
        raise HTTPException(409, "Blueprint wurde inzwischen geändert")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════
# 3. MARBLERUN (AGENTEN-KETTEN) & AGENTS-MAP
# ═══════════════════════════════════════════════════════════════

_marblerun_tables_ready = False

def _ensure_marblerun_tables(conn: sqlite3.Connection):
    global _marblerun_tables_ready
    if _marblerun_tables_ready:
        return
    try:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS marblerun_chains (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                title TEXT,
                description TEXT,
                steps_json TEXT NOT NULL,
                is_active INTEGER DEFAULT 1,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS marblerun_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chain_id INTEGER,
                chain_name TEXT NOT NULL,
                status TEXT DEFAULT 'completed',
                current_step INTEGER DEFAULT 0,
                results_json TEXT DEFAULT '[]',
                started_at TEXT DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.commit()
        _marblerun_tables_ready = True
    except Exception:
        pass


async def _native_sequence_api(request, method, endpoint, *, body=None, params=None):
    if request is None:
        raise HTTPException(status_code=401, detail="Geräteautorisierung erforderlich")
    token = _require_memory_device_token(request)
    from .worker_status_adapter import _request_control_api, WorkerActionRejected, WorkerStatusUnavailable
    try:
        return await asyncio.to_thread(_request_control_api, method, endpoint,
                                       device_token=token, body=body, params=params, timeout=15.0)
    except WorkerActionRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/marblerun/catalog")
async def get_marblerun_catalog(request: Request):
    return await _native_sequence_api(request, "GET", "marblerun/catalog")


@router.get("/marblerun/chains")
async def get_marblerun_chains(request: Request):
    data = await _native_sequence_api(request, "GET", "marblerun/catalog")
    return {**data, "count": len(data["chains"])}


@router.post("/marblerun/chains")
async def create_marblerun_chain(payload: Dict[str, Any], request: Request):
    return await _native_sequence_api(request, "POST", "marblerun/action",
                                     body={"action": "create", "definition": payload})


@router.put("/marblerun/chains/{chain_id}")
async def update_marblerun_chain(chain_id: int, payload: Dict[str, Any], request: Request):
    if set(payload) != {"version", "definition"}:
        raise HTTPException(status_code=400, detail="Kettenversion und Definition erforderlich")
    return await _native_sequence_api(request, "POST", "marblerun/action",
        body={"action": "update", "chain_id": chain_id, **payload})


@router.delete("/marblerun/chains/{chain_id}")
async def delete_marblerun_chain(chain_id: int, request: Request, version: int = Query(...)):
    return await _native_sequence_api(request, "POST", "marblerun/action",
        body={"action": "delete", "chain_id": chain_id, "version": version})


@router.post("/marblerun/chains/{chain_id}/run")
async def execute_marblerun_chain(chain_id: int, payload: Dict[str, Any] = Body(...), request: Request = None):
    return await _native_sequence_api(request, "POST", "marblerun/action",
        body={"action": "start", "chain_id": chain_id, "request": payload})


@router.get("/marblerun/runs/{run_id}")
async def get_marblerun_run(run_id: str, request: Request):
    return await _native_sequence_api(request, "GET", "marblerun/run", params={"run_id": run_id})


@router.post("/marblerun/runs/{run_id}/stop")
async def stop_marblerun_run(run_id: str, request: Request):
    return await _native_sequence_api(request, "POST", "marblerun/action",
                                     body={"action": "stop", "run_id": run_id})


@router.get("/marblerun/agents-map")
async def get_agents_map():
    """Erzeugt die interaktive Agents-Map (Lock-Master visualisierter Graph mit Kettengliedern & Locks)."""
    nodes = []
    links = []

    # 1. Agenten-Knoten
    conn = _get_agent_studio_ro_conn()
    try:
        _read_schema_ready(conn, ("agent_blueprints", "marblerun_chains"))
        blueprints = conn.execute("SELECT * FROM agent_blueprints").fetchall()
        for bp in blueprints:
            nodes.append({
                "id": bp["name"],
                "label": bp["title"] or bp["name"],
                "type": "agent",
                "animus": bp["animus_type"],
                "modus": bp["modus"],
                "status": "active" if bp["is_materialized"] else "idle"
            })

        # 2. Ketten-Kanten
        chains = conn.execute("SELECT * FROM marblerun_chains WHERE is_active = 1").fetchall()
        for ch in chains:
            try:
                steps = json.loads(ch["steps_json"])
                for i in range(len(steps) - 1):
                    src = steps[i].get("agent", "bach")
                    dst = steps[i+1].get("agent", "bach")
                    links.append({
                        "source": src,
                        "target": dst,
                        "chain": ch["name"],
                        "label": f"{steps[i].get('name')} -> {steps[i+1].get('name')}"
                    })
            except Exception:
                pass
    finally:
        conn.close()

    # 3. Lock-Informationen
    active_locks = []
    lock_cache = _find_existing_path([
        Path("C:/Users/User/OneDrive/_scripts/LOCK-CACHE.md"),
        Path(os.path.expanduser("~/OneDrive/_scripts/LOCK-CACHE.md")),
    ])
    if lock_cache and lock_cache.exists():
        try:
            for line in lock_cache.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("- ") or line.startswith("* "):
                    active_locks.append(line.strip("- *"))
        except Exception:
            pass

    return {
        "nodes": nodes,
        "links": links,
        "active_locks": active_locks[:15],
        "stats": {
            "total_nodes": len(nodes),
            "total_links": len(links),
            "total_locks": len(active_locks)
        }
    }


# ═══════════════════════════════════════════════════════════════
# 4. GOVERNANCE (LOCKS, DECISIONS, POLICIES, SYSTEMS)
# ═══════════════════════════════════════════════════════════════

@router.get("/governance/status")
async def get_governance_status():
    """Observe locks and canonical policy pointers; unavailable sources stay unknown."""
    from .governance_registry import read_registry
    try:
        governance = await read_registry()
    except HTTPException as exc:
        governance = {"availability": "unavailable", "reason": exc.detail, "entries": [], "count": None}
    snapshot = _lock_cache_snapshot()
    entries = governance["entries"]
    return {
        "status": "observed" if snapshot["availability"] == "available" else "unknown",
        "timestamp": snapshot["checked_at"], "source": snapshot["source"],
        "availability": snapshot["availability"], "scanned_at": snapshot["scanned_at"], "error": snapshot["error"],
        "recent_decisions": [entry for entry in entries if entry["kind"] == "decision"][:15],
        "active_locks": snapshot["locks"][:25], "lock_count": snapshot["count"],
        "policies": [entry for entry in entries if entry["kind"] in {"policy", "rule"}],
        "policies_availability": governance["availability"], "policies_reason": governance.get("reason"),
        "policy_source": "policy-registry", "enforcement_verified": False,
    }


@router.get("/governance/audit")
async def get_governance_audit(request: Request, limit: int = Query(50, ge=1, le=100)):
    """Read task-history metadata only; values and caller-supplied actor stay private."""
    _require_memory_device(request)
    try:
        with closing(sqlite3.connect(BACH_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.execute("PRAGMA query_only = ON")
            rows = conn.execute(
                "SELECT rowid, task_id, action, field_changed, changed_at "
                "FROM task_history ORDER BY rowid DESC LIMIT ?", (limit,)
            ).fetchall()
    except (OSError, sqlite3.Error):
        return {"availability": "unavailable", "reason": "task_history_unavailable",
                "source": "task_history", "events": [], "count": 0}

    events = []
    for audit_id, task_id, action, field, timestamp in rows:
        try:
            task_number = int(task_id)
            event_time = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00")).isoformat()
            if task_number < 1:
                continue
        except (TypeError, ValueError):
            continue
        events.append({
            "id": int(audit_id),
            "task_id": task_number,
            "action": action if action in {"field_change", "status_change"} else "other",
            "field": field if isinstance(field, str) and re.fullmatch(r"[a-z_]{1,40}", field) else "unknown",
            "changed_at": event_time,
        })
    return {"availability": "available", "source": "task_history",
            "actor_verified": False, "values_included": False,
            "events": events, "count": len(events),
            "observed_at": datetime.now(timezone.utc).isoformat()}


@router.get("/governance/locks")
async def list_governance_locks():
    """Gibt alle detaillierten Sperren und Haltefristen zurueck."""
    snapshot = _lock_cache_snapshot()
    return {"locks": snapshot["locks"], "count": snapshot["count"],
            "availability": snapshot["availability"], "source": snapshot["source"],
            "checked_at": snapshot["checked_at"], "scanned_at": snapshot["scanned_at"],
            "error": snapshot["error"]}


@router.post("/governance/locks/prune")
async def prune_stale_governance_locks(request: Request, payload: Dict[str, Any] = Body(default={})):
    """Prüft oder bereinigt abgelaufene Locks via prune_stale_locks.py (TEILPLAN-GUI-ANBINDUNG §3.1)."""
    _require_memory_device(request)
    apply_changes = bool(payload.get("apply", False))
    scripts_dir = _find_existing_path([
        Path("C:/Users/User/OneDrive/_scripts"),
        Path(os.path.expanduser("~/OneDrive/_scripts")),
    ])
    if not scripts_dir or not (scripts_dir / "prune_stale_locks.py").is_file():
        raise HTTPException(503, "prune_stale_locks.py auf diesem Host nicht gefunden")
    import subprocess
    import sys
    cmd = [sys.executable, str(scripts_dir / "prune_stale_locks.py"), "--json"]
    if not apply_changes:
        cmd.append("--dry-run")
    done = await asyncio.to_thread(
        subprocess.run, cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30
    )
    try:
        report = json.loads(done.stdout) if done.stdout.strip() else {}
    except ValueError:
        report = {"raw_output": done.stdout[:2000]}
    return {
        "ok": done.returncode == 0,
        "dry_run": not apply_changes,
        "exit_code": done.returncode,
        "report": report,
    }


@router.get("/governance/decisions")
async def list_governance_decisions():
    """Canonical decision pointers. DecisionClicker adoption remains a separate action."""
    from .governance_registry import read_registry
    result = await read_registry(kind="decision")
    return {**result, "decisions": result["entries"]}


@router.get("/governance/policies")
async def list_governance_policies():
    """Canonical policies and rules; no hardcoded enforcement claims."""
    from .governance_registry import read_registry
    result = await read_registry()
    policies = [{**entry, "name": entry["title"], "desc": "Quellenmetadaten aus policy-registry",
                 "enforcement": "unverified"} for entry in result["entries"] if entry["kind"] in {"policy", "rule"}]
    return {**result, "policies": policies, "count": len(policies)}


# ═══════════════════════════════════════════════════════════════
# 5. DEEP MEMORY, KNOWLEDGEDIGEST & DOMAINS
# ═══════════════════════════════════════════════════════════════

@router.get("/memory/knowledge-digest")
async def get_knowledge_digest():
    """List configured knowledge roots; indexing requires a separate feed."""
    watched_paths = [
        ("Research", _find_existing_path([Path(os.path.expanduser("~/OneDrive/.TOPICS/.RESEARCH"))])),
        ("Umbruch", _find_existing_path([Path(os.path.expanduser("~/OneDrive/.TOPICS/.UMBRUCH"))])),
        ("Domains", DOMAINS_ROOT),
        ("Tools", TOOLS_ROOT),
        ("Bach Docs", Path(_SYSTEM_ROOT / "docs")),
    ]
    cards = []
    for label, p in watched_paths:
        cards.append({
            "label": label,
            "file_count": None, "latest_update": None,
            "status": "unknown" if p and p.is_dir() else "unavailable",
            "indexing_verified": False,
        })
    return {"knowledge_folders": cards, "count": len(cards),
            "source": "configured_roots", "checked_at": datetime.now(timezone.utc).isoformat()}


@router.get("/gardener/search")
async def search_gardener(request: Request, q: str = Query(..., min_length=2, max_length=200),
                          limit: int = Query(15, ge=1, le=20)):
    """Search both Gardener databases with a read-only connection."""
    _require_memory_device(request)
    from .memory_federation import search_memory
    snapshot = search_memory(q.strip(), limit, BACH_DB)
    sources = [s for s in snapshot["sources"] if s["source"].startswith("gardener:")]
    return {"query": q, "results": [r for s in sources for r in s["results"]],
            "count": sum(s["count"] or 0 for s in sources) if any(s["count"] is not None for s in sources) else None,
            "availability": "available" if all(s["availability"] == "available" for s in sources) else "partial"
                            if any(s["availability"] == "available" for s in sources) else "unavailable",
            "sources": sources, "checked_at": snapshot["checked_at"]}


@router.get("/memory/search")
async def search_federated_memory(request: Request, q: str = Query(..., min_length=2, max_length=200),
                                  limit: int = Query(10, ge=1, le=20)):
    """Search BACH, Gardener, and USMC without writing to source databases."""
    _require_memory_device(request)
    from .memory_federation import search_memory
    return search_memory(q.strip(), limit, BACH_DB)


@router.get("/chat/compare-race/status")
async def compare_race_status(request: Request):
    from .compare_race_adapter import readiness
    _require_memory_device(request)
    return readiness()


@router.get("/chat/compare-race/lanes")
@router.get("/chat/buddha/compare-race/lanes")
async def get_compare_race_lanes(request: Request):
    """List available candidate model lanes and their SpendAuthority/auth readiness."""
    from hub._services.chat.compare_race_service import (
        SpendAuthority,
        get_compare_race_service,
    )

    auth_header = request.headers.get("Authorization", "")
    spend_token = (
        auth_header[7:].strip() if auth_header.startswith("Bearer ") else None
    )
    spend_auth = (
        SpendAuthority(approved=True, max_budget_cents=50.0, auth_token=spend_token)
        if spend_token
        else None
    )
    svc = get_compare_race_service()
    return {
        "lanes": svc.list_lanes(spend_auth),
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/chat/compare-race/history")
@router.get("/chat/buddha/compare-race/history")
async def get_compare_race_history(
    request: Request, limit: int = Query(25, ge=1, le=100)
):
    """Retrieve historical compare-race evaluations and receipts."""
    from hub._services.chat.compare_race_service import get_compare_race_service

    svc = get_compare_race_service()
    runs = svc.get_history(limit=limit)
    return {"runs": runs, "count": len(runs)}


@router.post("/chat/buddha/compare-race")
@router.post("/chat/compare-race/buddha")
async def execute_buddha_compare_race(
    request: Request, payload: Dict[str, Any] = Body(...)
):
    """Execute parallel Buddha-Chat multi-model comparison with SpendAuthority & Inter-Rater metrics."""
    from hub._services.chat.compare_race_service import (
        SpendAuthority,
        get_compare_race_service,
    )

    prompt = str(payload.get("prompt", "")).strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="Prompt fehlt oder ist leer.")

    lane_ids = payload.get("models") or payload.get("lanes")
    spend_dict = payload.get("spend_authority")
    spend_auth = SpendAuthority.from_dict(spend_dict) if spend_dict else None
    synthetic_fixtures = bool(payload.get("synthetic_fixtures", False))
    timeout = float(payload.get("timeout_seconds", 30.0))

    svc = get_compare_race_service()
    try:
        result = await svc.execute_race(
            prompt=prompt,
            lane_ids=lane_ids,
            spend_auth=spend_auth,
            synthetic_fixtures=synthetic_fixtures,
            timeout_seconds=timeout,
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=500, detail=f"Fehler im Compare-Race: {exc}"
        )


@router.post("/chat/compare-race")
async def compare_race(request: Request, payload: Dict[str, Any] = Body(...)):
    """Run configured SDK lanes only after device, cost, and call-budget gates."""
    # If explicitly requested to use the Buddha-Chat runner or synthetic fixtures:
    if payload.get("runner") == "buddha" or payload.get("engine") == "buddha" or payload.get("synthetic_fixtures"):
        return await execute_buddha_compare_race(request, payload)

    from .compare_race_adapter import RaceUnavailable, execute_isolated
    device_id = _require_memory_device(request)
    if _COMPARE_RACE_LOCK.locked():
        raise HTTPException(status_code=409, detail="Ein Compare-Race läuft bereits.")
    async with _COMPARE_RACE_LOCK:
        try:
            return await asyncio.to_thread(execute_isolated, payload, device_id)
        except ValueError:
            raise HTTPException(status_code=400, detail="Prompt oder Modellauswahl ungültig.")
        except RaceUnavailable as exc:
            raise HTTPException(status_code=501, detail=exc.code)


@router.get("/domains")
async def get_domains():
    """Listet alle Fachmodule (.DOMAINS) und konfigurierte Software-Module."""
    domains = []
    if DOMAINS_ROOT and DOMAINS_ROOT.exists():
        for d in sorted(DOMAINS_ROOT.iterdir()):
            if d.is_dir() and not d.name.startswith("."):
                readme_file = d / "README.md"
                desc = ""
                if readme_file.exists():
                    try:
                        first_lines = readme_file.read_text(encoding="utf-8", errors="ignore").splitlines()[:5]
                        desc = " ".join(line.strip("# -") for line in first_lines if line.strip())
                    except Exception:
                        pass
                domains.append({
                    "id": d.name,
                    "name": d.name,
                    "title": d.name.replace("-", " ").title(),
                    "type": "domain",
                    "path": str(d),
                    "description": desc or f"Fachmodul {d.name}",
                    "has_readme": readme_file.exists(),
                    "status": "active"
                })

    software_list = []
    if REPOS_ROOT and REPOS_ROOT.exists():
        for r in sorted(REPOS_ROOT.iterdir()):
            if r.is_dir() and not r.name.startswith("."):
                pyproj = r / "pyproject.toml"
                pkg_json = r / "package.json"
                if pyproj.exists() or pkg_json.exists():
                    software_list.append({
                        "name": r.name,
                        "type": "python" if pyproj.exists() else "node",
                        "path": str(r)
                    })

    return {
        "domains": domains,
        "count": len(domains),
        "software_count": len(software_list),
        "software": software_list[:50]
    }


# ═══════════════════════════════════════════════════════════════
# 6. ARTEFAKTE & DATEIEN VIEWER
# ═══════════════════════════════════════════════════════════════

@router.get("/artifacts")
async def list_artifacts(request: Request, limit: int = Query(50, ge=1, le=100)):
    """List real files from the narrow BACH export root for registered devices."""
    _require_memory_device(request)
    from gui.api.artifact_catalog import catalog, ArtifactUnavailable
    try:
        return catalog(limit)
    except ArtifactUnavailable:
        return {"availability": "unavailable", "reason": "export_directory_unreadable",
                "source": "bach_exports", "artifacts": [], "count": 0}


@router.get("/artifacts/content")
async def get_artifact_content(request: Request, artifact_id: str = Query(...)):
    """Preview UTF-8 text from a catalogued file without exposing a local path."""
    _require_memory_device(request)
    from gui.api.artifact_catalog import read_artifact, TEXT_SUFFIXES, ArtifactUnavailable
    try:
        content, item = read_artifact(artifact_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Artefakt nicht gefunden")
    except ArtifactUnavailable:
        raise HTTPException(status_code=503, detail="Exportquelle nicht verfügbar")
    if "." + item["type"] not in TEXT_SUFFIXES:
        raise HTTPException(status_code=415, detail="Vorschau für diesen Dateityp nicht verfügbar")
    text = content.decode("utf-8", errors="replace")
    return {"id": artifact_id, "name": item["name"], "size": len(content),
            "content": text[:50000], "truncated": len(text) > 50000}


@router.get("/artifacts/download")
async def download_artifact(request: Request, artifact_id: str = Query(...)):
    """Download a verified, catalogued file after device authorization."""
    _require_memory_device(request)
    from urllib.parse import quote
    from fastapi.responses import Response
    from gui.api.artifact_catalog import read_artifact, content_type, ArtifactUnavailable
    try:
        content, item = read_artifact(artifact_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Artefakt nicht gefunden")
    except ArtifactUnavailable:
        raise HTTPException(status_code=503, detail="Exportquelle nicht verfügbar")
    return Response(
        content=content, media_type=content_type(item),
        headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(item["name"]),
                 "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"},
    )


# ═══════════════════════════════════════════════════════════════
# 7. KOGNITIVER MEMORY-SCHALTPLAN (BADDELEY & SDT) & CAPABILITIES
# ═══════════════════════════════════════════════════════════════

def _ensure_capabilities_db(conn):
    cursor = conn.cursor()
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS plugin_sockets (
            name TEXT PRIMARY KEY,
            is_plugged INTEGER DEFAULT 1,
            slot INTEGER DEFAULT 1,
            updated_at TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS skill_versions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            skill_name TEXT NOT NULL,
            version TEXT NOT NULL,
            changelog TEXT,
            author TEXT DEFAULT 'operator',
            content TEXT,
            created_at TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS memory_dream_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            noise_reduced INTEGER DEFAULT 0,
            items_consolidated INTEGER DEFAULT 0,
            summary TEXT,
            created_at TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS memory_facts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT,
            key TEXT,
            value TEXT,
            value_type TEXT DEFAULT 'text',
            confidence REAL DEFAULT 1.0,
            source TEXT DEFAULT 'user_gui',
            created_at TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS memory_lessons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT,
            title TEXT,
            solution TEXT,
            is_active INTEGER DEFAULT 1,
            created_at TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS memory_working (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT DEFAULT 'scratchpad',
            content TEXT,
            is_active INTEGER DEFAULT 1,
            created_at TEXT
        )
    """)
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS memory_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT,
            started_at TEXT,
            ended_at TEXT,
            summary TEXT
        )
    """)
    conn.commit()



@router.get("/capabilities/steckdosen")
async def get_plugin_steckdosen():
    """Liefert die Steckdosenleiste fuer Plugins (CAP-02)."""
    conn = _get_conn()
    try:
        return svc_get_plugin_sockets(conn)
    finally:
        conn.close()


@router.post("/capabilities/plugins/toggle")
async def toggle_plugin_socket(payload: Dict[str, Any] = Body(...)):
    """Schaltet ein Plugin an der Steckdosenleiste ein oder aus (CAP-02)."""
    plugin_name = payload.get("name")
    if not plugin_name:
        raise HTTPException(status_code=400, detail="name erforderlich")

    conn = _get_conn()
    try:
        return svc_toggle_plugin_socket(plugin_name, conn)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    finally:
        conn.close()


@router.get("/capabilities/mcp/cookbooks")
async def get_mcp_cookbooks():
    """Liefert MCP-Server als gestaltete Fachbuecher mit Blaetteransicht (4 Seiten: Deckel, Tools, Rezepte, Absicherung)."""
    from hub._services.mcp_cookbook_service import get_mcp_cookbooks as fetch_cookbooks
    return fetch_cookbooks()


@router.get("/capabilities/mcp/cookbooks/{server_id}")
async def get_mcp_cookbook_detail(server_id: str):
    """Liefert die vollstaendige 4-Seiten-Blaetteransicht eines einzelnen MCP-Fachbuchs."""
    from hub._services.mcp_cookbook_service import get_mcp_cookbook_by_id
    book = get_mcp_cookbook_by_id(server_id)
    if not book:
        raise HTTPException(status_code=404, detail=f"MCP-Fachbuch '{server_id}' nicht gefunden")
    return book


@router.post("/capabilities/mcp/disconnect")
async def disconnect_mcp_server(payload: Dict[str, Any] = Body(...)):
    """A client configuration does not give BACH ownership of its processes."""
    raise HTTPException(410, "Diese Verbindungen gehören den Agenten-Clients. Trenne sie im jeweiligen Client.")


@router.get("/capabilities/mcp/disconnect/status")
async def get_disconnect_status_endpoint(server_id: str = Query(..., description="Server-ID")):
    """Process-name matches cannot prove a connection or a clean disconnect."""
    raise HTTPException(410, "Der Verbindungsstatus wird vom jeweiligen Agenten-Client verwaltet.")


@router.get("/capabilities/tiers")
async def get_capabilities_tiers():
    """Liefert die 4 harmonisierten Wissens-Ebenen mit echten Daten und Versionen."""
    conn = _get_conn()
    try:
        return svc_get_capabilities_tiers(conn)
    finally:
        conn.close()


@router.post("/capabilities/skills/version")
async def save_skill_version(payload: Dict[str, Any] = Body(...)):
    """Speichert eine neue Version eines Skills mit kanonischer Versionshistorie."""
    skill_name = payload.get("skill_name")
    if not skill_name:
        raise HTTPException(status_code=400, detail="skill_name erforderlich")

    conn = _get_conn()
    try:
        return svc_save_skill_version(
            conn,
            skill_name=skill_name,
            version=payload.get("version", "v1.1.0"),
            changelog=payload.get("changelog", "Update via Skills-Zentrale"),
            author=payload.get("author", "operator"),
            content=payload.get("content", "")
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    finally:
        conn.close()


@router.post("/capabilities/skills/rollback")
async def rollback_skill_version(payload: Dict[str, Any] = Body(...)):
    """Reversibles Append-Only Restore einer früheren Version (GUX-065)."""
    skill_name = payload.get("skill_name")
    target_version = payload.get("target_version")
    if not skill_name or not target_version:
        raise HTTPException(status_code=400, detail="skill_name und target_version erforderlich")

    conn = _get_conn()
    try:
        return svc_restore_skill_version(conn, skill_name, target_version)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    finally:
        conn.close()


@router.post("/capabilities/prompts/convert-to-skill")
async def convert_prompt_to_skill_endpoint(payload: Dict[str, Any] = Body(...)):
    """Überführt einen Prompt in einen Skill nach Creator-Vertrag mit Provenienz (GUX-064)."""
    prompt_id = payload.get("prompt_id")
    prompt_text = payload.get("prompt_text")
    title = payload.get("title")
    category = payload.get("category", "utilities")
    author = payload.get("author", "prompt-converter")

    conn = _get_conn()
    try:
        return svc_convert_prompt_to_skill(
            conn,
            prompt_id=prompt_id,
            prompt_text=prompt_text,
            title=title,
            category=category,
            author=author
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    finally:
        conn.close()


@router.post("/capabilities/blueprints/validate-skills")
async def validate_blueprint_skills_endpoint(payload: Dict[str, Any] = Body(...)):
    """Validiert Blueprint-Skills gegen die kanonische Registry (GUX-031)."""
    skills = payload.get("skills", [])
    return svc_validate_blueprint_skills(skills)


@router.get("/system/external-artifacts")
async def get_external_artifacts():
    """Scannt belegte externe Artefakte (ProfiPrompt, PromptBoard, ExplorerPro; GUX-066)."""
    return svc_detect_external_artifacts()


@router.post("/system/external-artifacts/import")
async def import_external_artifact_endpoint(payload: Dict[str, Any] = Body(...)):
    """Importiert belegte Artefakte in die System-Prompt-DB (GUX-066)."""
    artifact = payload.get("artifact")
    if not artifact:
        raise HTTPException(status_code=400, detail="artifact erforderlich (profiprompt, promptboard, explorerpro)")
    conn = _get_conn()
    try:
        return svc_import_external_artifact(artifact, conn)
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    finally:
        conn.close()



@router.get("/memory/cognitive-state")
async def get_cognitive_state():
    """Conceptual map plus measured BACH table counts."""
    counts = {"facts": None, "lessons": None, "sessions": None, "working": None}
    db_error = None
    try:
        with closing(sqlite3.connect(BACH_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.execute("PRAGMA query_only = ON")
            counts["facts"] = conn.execute("SELECT COUNT(*) FROM memory_facts").fetchone()[0]
            counts["lessons"] = conn.execute("SELECT COUNT(*) FROM memory_lessons WHERE is_active = 1").fetchone()[0]
            counts["sessions"] = conn.execute("SELECT COUNT(*) FROM memory_sessions").fetchone()[0]
            counts["working"] = conn.execute("SELECT COUNT(*) FROM memory_working WHERE is_active = 1").fetchone()[0]
    except (OSError, sqlite3.Error):
        counts = dict.fromkeys(counts)
        db_error = "bach_memory_unavailable"
    lock_snapshot = _lock_cache_snapshot()
    lock_label = (f"{lock_snapshot['count']} aktive Locks"
                  if lock_snapshot["availability"] == "available" else "Nicht geprüft")

    return {
        "source": "bach_memory_tables",
        "architecture_model": dict(PROCESS_MODEL),
        "measurement_scope": "bach_memory_table_counts",
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "availability": "available" if db_error is None else "unavailable",
        "error": db_error,
        "mermaid_code": CANONICAL_MERMAID_DIAGRAM,
        "legend": DIAGRAM_LEGEND,
        "zentrale_exekutive": {
            "title": "Zentrale Exekutive (Steuerung, Wille & Aufsicht)",
            "models": {
                "sas": {
                    "name": "Supervisory Attentional System (Norman & Shallice)",
                    "principle": "Aufsichtssystem ueber Contention Scheduling: Greift ein bei neuartigen Aufgaben, Konflikten, Fehlern und Risiken",
                    "components": [
                        {"label": "Policies & Regeln (P-001 bis P-007)", "status": "Durchsetzung nicht geprüft"},
                        {"label": "Lock-Master & Haltefristen", "status": lock_label},
                        {"label": "Decision-Avatar (Human-in-the-Loop)", "status": "Nicht geprüft"},
                        {"label": "Notfallabschaltung (Circuit Breaker)", "status": "Nicht geprüft"},
                        {"label": "Externer Advisor / Evaluator-Agent", "status": "Nicht geprüft"}
                    ]
                },
                "tote": {
                    "name": "TOTE-Modell (Miller, Galanter & Pribram)",
                    "principle": "Kybernetischer Regelkreis: Test -> Operate -> Test -> Exit",
                    "plan": {
                        "strategy": "/plan -> Ziel dekomponieren und Teilschritte isolieren",
                        "current": "Astro GUI & Kognitive Schaltplan-Architektur",
                        "phase": "Phase 2: Kognitive Systemintegration"
                    },
                    "goal": {
                        "verifier": "/goal -> Nuechternes externes Pruefsystem",
                        "status": "Deterministische Kriterien-Checkliste",
                        "checks": [
                            {"item": "Kontextfenster im Zentrum (Radialer Baum)", "state": "konzeptuell"},
                            {"item": "Norman & Shallice (SAS) Aufsichtssystem", "state": "konzeptuell"},
                            {"item": "Systemprompt & Selbststeuerungshilfen", "state": "konzeptuell"},
                            {"item": "Hooker-Injektoren & Automatisierte Sensoren", "state": "nicht geprüft"},
                            {"item": "Routinen (starr) vs. Skills (variabel)", "state": "konzeptuell"},
                            {"item": "Lernsystem (Nutzererfolg vs. Aufgabenerfolg)", "state": "nicht geprüft"}
                        ]
                    }
                },
                "kahneman": {
                    "name": "Zwei-Systeme-Denken (Kahneman)",
                    "system_1": "Schnelles semantisches Routing & intuitive Persona-Aktivierung",
                    "system_2": "Mehrstufige analytische Reflexion, Plan-Gates & Governance"
                }
            },
            "metaskills": [
                {"id": "skill-finder", "name": "Skill-Finder / Router", "role": "Metakognitive Skillauswahl"},
                {"id": "persona-researcher", "name": "Persona Empirischer Forscher", "role": "Haltung & Evidenz-Gate"},
                {"id": "role-triage-operator", "name": "Role Triage Operator", "role": "Aufmerksamkeits-Fokussierung"}
            ]
        },
        "kontextfenster": {
            "title": "Aktives Kontextfenster (Im Zentrum des Kognitiven Baums)",
            "role_in_llm": "Kognitive Analogie im Soll-Modell: Das Kontextfenster übernimmt die Rolle eines Arbeitsgedächtnisses.",
            "mental_health": {
                "active_tokens": None,
                "max_tokens": None,
                "usage_pct": None,
                "sparmodus": "Nicht geprüft",
                "precompact_warning": "Nicht geprüft",
                "clean_handoff": "Nicht geprüft"
            },
            "inner_speech": {
                "stream": "Wahrnehmung -> semantische Einbettung -> CoT-Planung -> Ausfuehrung -> Reflexion",
                "active_tokens": None,
                "max_window": None
            }
        },
        "phonologische_schleife": {
            "title": "Phonologische Schleife (Kontextfenster & Innerer Monolog)",
            "role_in_llm": "Das aktive LLM-Kontextfenster IST die Phonologische Schleife! In ihm findet die Planung und der innere Monolog (Chain-of-Thought) statt.",
            "inner_speech": {
                "stream": "Wahrnehmung -> semantische Einbettung -> CoT-Planung -> Ausfuehrung -> Reflexion",
                "active_tokens": None,
                "max_window": None
            },
            "hooker_injectors": {
                "concept": "Gollwitzer Implementation Intentions: Wenn Trigger X, dann injiziere Wissen/Skills Y ins Kontextfenster.",
                "triggers": [
                    {
                        "type": "SessionStart / SessionEnd",
                        "name": "Lifecycle-Trigger",
                        "action": "Initialisiert Avatar-Praesenz und laedt historische Anker ins Token-Fenster"
                    },
                    {
                        "type": "UserPromptSubmit",
                        "name": "Input-Injektor",
                        "action": "Analysiert Operator-Willen, fuehrt semantisches Routing aus und injiziert Systemprompt/Rolle"
                    },
                    {
                        "type": "PreToolUse",
                        "name": "Sicherheits-Guard",
                        "action": "Prueft Policies (P-001), Sperrfristen und Dateizugriffe VOR der Werkzeugausfuehrung"
                    },
                    {
                        "type": "PostToolUse",
                        "name": "Lern-Injektor",
                        "action": "Erfasst Rueckgabewerte, filtert Fehler und speichert Lessons Learned / Best Practices"
                    },
                    {
                        "type": "PreCompact / Stop",
                        "name": "Konsolidierungs-Trigger",
                        "action": "Kompaktiert den Token-Strom, reduziert Rauschen und ueberfuehrt Sessions ins Langzeitgedaechtnis"
                    }
                ],
                "automated_sensors": [
                    {
                        "sensor": "Unsicherheits-Detektor",
                        "trigger": ">3 repetitive Suchanfragen / Tasten",
                        "action": "Hilfe-Injektor: Injiziert gezielte Orientierungsdaten oder empfiehlt /grill-me"
                    },
                    {
                        "sensor": "Time-Sensor",
                        "trigger": "Zeitkritische Aufgaben & Fristen",
                        "action": "Time-Injektor: Injiziert Frist- und Timer-Events in den Token-Strom"
                    },
                    {
                        "sensor": "Fakten-Sensor",
                        "trigger": "Spezifische Entitaets-Begriffe",
                        "action": "Fakten-Injektor: Holt relevante Fakten aus memory_facts direkt ins Kontextfenster"
                    },
                    {
                        "sensor": "Advisor-Evaluator",
                        "trigger": "/goal oder /plan Meilenstein",
                        "action": "Externes LLM liest Kontextfenster und speist Gegensteuerung ein"
                    }
                ]
            }
        },
        "startprompt": {
            "title": "Startprompt (Boot-Sequenz & Beseelung)",
            "formula": "Startprompt = Agent + (Systemprompt) + (Aufgabenprompt)",
            "agent_formula": "Agent = Rolle + Persona + Skills + Governance",
            "concept": "Initialer Flash ins leere Kontextfenster. Alles, was danach hinein will, muss über die Hooker-Injektoren laufen!",
            "components": [
                {"item": "Agent: Rolle & Persona", "desc": "Definiert Grundhaltung, Tonalität und Fachgebiet (z. B. Senior Software Architect)"},
                {"item": "Agent: Freigegebene Skills", "desc": "Prozedurale Werkzeuge & Fähigkeiten aus dem Capabilities-Hub"},
                {"item": "Agent: Governance & Locks", "desc": "P-001 (Fail-Closed Git), P-004 (Lock-Master), Tool-Whitelist, maximale Turns"},
                {"item": "Systemprompt (Host-Wissen)", "desc": "Betriebssystem (Windows/Mac), Pfade, Orientierung ('Wo suche ich im Langzeitgedächtnis?')"},
                {"item": "Aufgabenprompt (Intent)", "desc": "Konkreter Handlungsauftrag von Operator Lukas"},
                {"item": "Metakognitive Leitplanke (Disambiguität)", "desc": "'Nichtwissen und Mehrdeutigkeit offen benennen ist sicher und professionell'"}
            ],
            "injection_phase": "Einmalig bei Initialisierung (Boot-Bus ➔ Kontextfenster)"
        },
        "systemprompt_selbststeuerung": {
            "title": "Startprompt & Selbststeuerungshilfen",
            "concept": "Startprompt = Agent (Rolle + Persona + Skills + Governance) + Systemprompt + Aufgabenprompt. Einmaliger Initial-Flash.",
            "components": [
                {"item": "Agenten-Rolle & Persona", "desc": "Definiert Grundhaltung, Modus und Fähigkeiten-Zuweisung"},
                {"item": "Verknüpfte Policies & Governance", "desc": "P-001 (Fail-Closed Git), P-002 (Dual-Tree), P-004 (Lock-Master)"},
                {"item": "Selbststeuerungswissen", "desc": "Orientierungshilfen: 'Wo suche ich im Langzeitgedächtnis?' 'Wo finde ich Policies?'"}
            ]
        },
        "hooker_governance": {
            "title": "Teilprozesse: Bedarf erkennen, Prüfen und Zustellen",
            "concept": "Die Map trennt Bedarfserkennung, Kontextauswahl, Regelprüfung und Zustellung als Tätigkeiten. Ein Hooker kann mehrere dieser Teilprozesse und Aktionsguards implementieren. Ihre Durchsetzung hängt vom jeweiligen Laufzeitanschluss ab.",
            "status": "Nicht geprüft",
            "safety_rules": [
                {"rule": "Sanitization & Prompt-Injection-Filter", "desc": "Prüft externe Inputs vor Einspeisung ins Kontextfenster"},
                {"rule": "Tool-Whitelist-Enforcement", "desc": "Kein dynamisches Nachladen von verbotenen Executables oder Pushes"},
                {"rule": "Sensoren-Kanal-Audit", "desc": "Prüft Signale von Unsicherheits-, Zeit- und Fakten-Sensoren auf Integrität"}
            ],
            "channels": [
                {"name": "Langzeitgedächtnis-Kanal", "role": "Liefert Fakten/Lessons bei Sensor-Trigger nach Governance-Prüfung"},
                {"name": "Disambiguierungs-Kanal", "role": "Injiziert Sicherheitsanker und Deeskalations-Strategien bei Stress"},
                {"name": "Time- & Event-Kanal", "role": "Injiziert Fristen und Timer-Events"},
                {"name": "PreToolUse-Guard-Kanal", "role": "Blockiert gefährliche Tool-Calls direkt vor Ausführung"}
            ],
            "sensoren_messtechnik": [
                {"name": "Context-Reader Tool", "role": "Liest Auszüge des aktiven Kontextfensters zur kognitiven Lagebeurteilung"},
                {"name": "Token- & Health-Monitor", "role": "Überwacht Belegung, Sparmodus (<10%) und PreCompact-Grenzwerte"},
                {"name": "Loop- & Drift-Detektor", "role": "Erkennt zirkuläre CoT-Gedanken, vage Suchmuster und Akkommodationsstress"}
            ],
            "guards": {
                "deterministische_guards": [
                    {"name": "PreToolUse Guard", "type": "Deterministisches Skript", "rule": "P-001 Push-Sperre & Safe-Mode"},
                    {"name": "Regex & Leak Filter", "type": "Deterministisches Skript", "rule": "Verhindert Secret-Leaks & Pfadverletzungen"},
                    {"name": "Rate- & Token-Limiter", "type": "Deterministisches Skript", "rule": "Schützt vor unendlichen Token-Schleifen"}
                ],
                "lebendige_llm_guards": [
                    {"name": "Goal-Evaluator (/goal)", "type": "Lebendiger LLM-Guard", "rule": "Prüft Zielerreichung gegen Kriterienkatalog"},
                    {"name": "Disambiguierungs-Wächter", "type": "Lebendiger LLM-Guard", "rule": "Erkennt Akkommodationsdruck & triggert /grill-me"},
                    {"name": "Konsistenz- & Fakten-Wächter", "type": "Lebendiger LLM-Guard", "rule": "Vergleicht Aussagen mit Langzeitgedächtnis gegen Konfabulation"}
                ]
            },
            "berechtigungskontrolle": {
                "gate": "Entscheidungs-Gatter: Darf Injektion erfolgen?",
                "rule": "[Sensor-Befund] + [Guard-Freigabe] -> Payload-Autorisierung (z. B. Gedanke, Faktenanker, Deeskalation)",
                "fail_closed": None,
                "verification": "Nicht geprüft"
            },
            "reiner_injektor_hooker": {
                "definition": "Zustellung ist ein Teilprozess. Die Prüfung und Zustellung dürfen im selben Hooker liegen; die Prozessgrenze verlangt keine getrennten Module.",
                "legacy_key": True,
                "process_id": "kontext_zustellen"
            }
        },
        "disambiguierung_knoten": {
            "title": "Disambiguierungs- & Unsicherheits-Zentrale (Akkommodation & Schutz)",
            "psychology": {
                "cause": "Disambiguität / Unklarheit ➔ Kognitiver Stress & Unsicherheit",
                "dilemma": "Das Modell hat hohe Qualitätsstandards und darf 'nichts falsch machen' ➔ Drang nach Akkommodation (Sicherheits-Wiederherstellung)",
                "danger": "Ohne klare Sicherheitsstrategie führt dieser Drang zu Konfabulation, Beschwichtigung oder Halluzination!"
            },
            "pathways": {
                "internal_self_awareness": {
                    "label": "Interne Selbstwahrnehmung (Startprompt-Leitplanke)",
                    "guiding_principle": "Es ist besser und professionell, etwas nicht zu wissen und das offen zu sagen – nur dann geht der Weg in Richtung Aufgabe weiter.",
                    "actions": ["Proaktives Paraphrasieren", "Rückfrage via /grill-me formulieren", "Optionen und Annahmen transparent darlegen"]
                },
                "external_context_detection": {
                    "label": "Externe Kontext-Erkennung (Sensoren & Heuristiken)",
                    "symptoms": [
                        "Repetitive Suchbefehle / Datei-Scan-Loops",
                        "Zögerliche CoT-Marker ('vielleicht...', 'unklar...', 'es könnte sein...')",
                        "Widersprüchliche oder fehlende Parameter in der Aufgabenstellung"
                    ],
                    "hooker_safety_injection": "Automatischer Injektor meldet: 'Sicherheits-Leitplanke aktiv: Hier findest du Sicherheit: Schaue in [Quellenpfad]. Du musst nicht raten. Formuliere Rückfrage an Lukas.'"
                }
            }
        },
        "visueller_notizblock": {
            "title": "Visuell-raeumlicher Notizblock (Multimodales Vision-Kontingent)",
            "model": "Vision-Modell mit eigenem Ressourcen-Kontingent",
            "spatial_reasoning": {
                "task": "Raeumliche Orientierung & Wegfindung: Wie ist der Weg von A nach B?",
                "current_vector": "A (Operator-Intent) -> B (Kognitiver Schaltplan) -> C (Skill-Execution)",
                "inspection_tool": "open-compute Win32 UIA (Screen-Capture & Window Management)"
            }
        },
        "episodischer_puffer": {
            "title": "Episodischer Puffer & Mentalisieren",
            "mentalizing": {
                "theory_of_mind": "build-your-users-mind: Was hat der Nutzer wirklich gemeint?",
                "disambiguation": "Bei unvollstaendigem Kontext: unendliche Moeglichkeiten reduzieren durch aehnliche Situationen & fruehere Auftraege",
                "clarification_mode": "/grill-me -> Nachfragen durch strukturiertes Wiederholen und Paraphrasieren"
            },
            "user_profile": {
                "user": "Lukas (System-Architekt)",
                "context_anchors": ["OneDrive .TOPICS", "Mac Studio Cluster", "Native Agentenketten"]
            }
        },
        "prozedurales_gedaechtnis": {
            "title": "Prozedurales Gedaechtnis (Routinen vs. Skills)",
            "concept": "Skills greifen auf alle Teilbereiche zu. Ihre Naehe zur Zentralen Exekutive bestimmt ihre Steuerungsfunktion.",
            "wissens_typologie": {
                "routinen": {
                    "title": "Routinen (Spezifisch & starr)",
                    "nature": "Sehr spezielle, immer gleiche Aufgaben mit festem deterministischem Ablauf",
                    "examples": ["backup-core", "daily-sync", "lint-and-clean", "lock-cache-refresh"]
                },
                "skills": {
                    "title": "Skills (Generalisiert & variabel)",
                    "nature": "Verallgemeinerte Fähigkeiten mit festen Prinzipien, aber variablem situativem Output",
                    "examples": ["musikstück komponieren", "pipeline-optimizer", "scientific-paper-audit", "brainstorm"]
                }
            },
            "hierarchy": [
                {
                    "tier": "Tier 1: Zentrale Exekutive (Metaskills & Rollen)",
                    "examples": ["persona-researcher", "skill-finder", "role-triage-operator"],
                    "purpose": "Haltung, Intent-Interpretation, metakognitive Skillauswahl"
                },
                {
                    "tier": "Tier 2: Phonologische Injektion (Prompts & Hooker)",
                    "examples": ["SessionStart-Hook", "PreToolUse-Guard", "RolePrompt-Injector"],
                    "purpose": "Injektion der relevanten Faehigkeiten ins aktive Kontextfenster"
                },
                {
                    "tier": "Tier 3: Prozess-Ebene (Workflows & MarbleRun)",
                    "examples": ["pipeline-optimizer", "paper-design-check", "ci-lint-test-build"],
                    "purpose": "Mehrstufige deterministische und adaptive Handlungsablaeufe"
                },
                {
                    "tier": "Tier 4: Werkzeug-Ebene (Faehigkeiten & MCP Cookbooks)",
                    "examples": ["git-hygiene", "document-chunker", "filecommander", "open-compute"],
                    "purpose": "Atomare Handgriffe, Code- und Dateimanipulation"
                },
                {
                    "tier": "Tier 5: Service- & Wissens-Skills (Host & Selbsterkenntnis)",
                    "examples": ["service-cluster-sync", "win32-window-ops", "memory-architecture-guide"],
                    "purpose": "Wissen ueber das Betriebssystem und 'Wie funktioniert mein eigenes Gedaechtnis?'"
                }
            ],
            "total_skills": None,
            "active_plugins": None
        },
        "langzeit_gedaechtnis": {
            "title": "Langzeitgedaechtnis (Semantisch, Episodisch & Heuristisch)",
            "facts": {
                "table": "memory_facts",
                "count": counts["facts"],
                "description": "Deklaratives Faktenwissen (Weltwissen, Parameter, Credentials-Topologie)"
            },
            "sessions": {
                "table": "memory_sessions",
                "count": counts["sessions"],
                "description": "Episodische Dialog- und Aktionsverlaeufe ueber alle Sessions"
            },
            "lessons": {
                "table": "memory_lessons",
                "count": counts["lessons"],
                "description": "Heuristisches Erfahrungswissen: Lessons Learned & Best Practices"
            },
            "working": {
                "table": "memory_working",
                "count": counts["working"],
                "description": "Aktives Arbeitsgedaechtnis / Scratchpad mit Verfallszeit (Decay)"
            }
        },
        "kognitives_lernsystem": {
            "title": "Kognitives Lernsystem & Erfahrungs-Generalisierung",
            "principle": "Rohtext der Session -> Rauschreduktion -> Speicherpunkt-Hooker -> Generalisierung = Lernen",
            "dual_success_axes": {
                "user_success": {
                    "label": "Achse 1: Nutzer-Erfolg / Intent-Alignment",
                    "question": "Habe ich als LLM die Aufgabe richtig erkannt und verstanden?",
                    "metrics": ["Nutzer-Bewertung / Korrekturen", "Disambiguierungs-Trefferquote (nicht gemessen)", "Alignment mit Operator-Intention"]
                },
                "task_success": {
                    "label": "Achse 2: Aufgaben-Erfolg / Performanz",
                    "question": "Wurde die Aufgabe objektiv, fehlerfrei und sauber erfuellt?",
                    "metrics": ["Test-Ergebnisse (nicht gemessen)", "Token-Effizienz", "Ausfuehrungs-Latenz", "Syntax- und Lock-Sicherheit"]
                }
            },
            "distillation_path": "Session (Rohtext) -> Lesson Learned -> Best Practice (Kuriert) -> Routine (starr) ODER Skill (variabel)"
        },
        "konsolidierung": {
            "title": "Gedaechtniskonsolidierung (Kontinuierlicher Hintergrundprozess)",
            "state": "Nicht geprüft",
            "noise_reduction_ratio": None,
            "chunks_consolidated": None,
            "facts_extracted": None,
            "lessons_stored": None
        },
        "schaltplan_flow": {
            "title": "Kognitive Signalpfade & Bus-Leitungen",
            "signals": [
                {"from": "zentrale_exekutive", "to": "startprompt", "type": "Aufsicht & Willensvorgabe", "wire": "wire-ze-start"},
                {"from": "zentrale_exekutive", "to": "sensoren_messtechnik", "type": "Aufsicht & Messtechnik-Steuerung", "wire": "wire-ze-sensors"},
                {"from": "sensoren_messtechnik", "to": "selbstkontroll_guards", "type": "Sensordaten (Token, CoT-Loops, Stress)", "wire": "wire-sensor-guards"},
                {"from": "selbstkontroll_guards", "to": "berechtigungskontrolle", "type": "Entscheidungsfindung (Skript- & LLM-Guards)", "wire": "wire-guards-auth"},
                {"from": "berechtigungskontrolle", "to": "hooker_injektor", "type": "Freigegebener Payload (Gedanke / Faktenanker)", "wire": "wire-auth-hooker"},
                {"from": "hooker_injektor", "to": "kontextfenster", "type": "Zusatzkontext zustellen (Teilprozess; Anschluss separat prüfen)", "wire": "wire-hook-ctx-inject", "is_critical": True},
                {"from": "agenten_fabrika", "to": "startprompt", "type": "Rolle + Persona + Skills + Governance", "wire": "wire-fab-start"},
                {"from": "langzeit_gedaechtnis", "to": "startprompt", "type": "Initialer Kontext beim Booten", "wire": "wire-lzg-start"},
                {"from": "disambiguierung_knoten", "to": "startprompt", "type": "Vorab-Sicherheitsleitplanke (Nichtwissen erlaubt)", "wire": "wire-dis-start"},
                {"from": "startprompt", "to": "kontextfenster", "type": "Initialer Boot-Bus (Einmalig)", "wire": "wire-boot-bus", "is_boot": True},
                {"from": "kontextfenster", "to": "kognitives_lernsystem", "type": "Rohtext-Strom der Session", "wire": "wire-ctx-learn"},
                {"from": "kognitives_lernsystem", "to": "langzeit_gedaechtnis", "type": "Konzept: destillierte Fakten & Lessons", "wire": "wire-learn-lzg"},
                {"from": "kontextfenster", "to": "langzeit_gedaechtnis", "type": "Aktiver Tool-Pull (Suche durch Modell)", "wire": "wire-ctx-lzg-pull"},
                {"from": "langzeit_gedaechtnis", "to": "selbstkontroll_guards", "type": "Fakten-Prüfung bei Trigger", "wire": "wire-lzg-guards"},
                {"from": "disambiguierung_knoten", "to": "selbstkontroll_guards", "type": "Unsicherheits-Alarm ➔ LLM-Guard", "wire": "wire-dis-guards"}
            ]
        }
    }




# ═══════════════════════════════════════════════════════════════
# 5b. KOGNITIVER SCHALTPLAN & PROZESS-TOPOLOGIE (GUX-032..043)
# ═══════════════════════════════════════════════════════════════

@router.get("/cognitive/topology")
async def get_cognitive_topology_endpoint():
    """Liefert die vollständige kognitive Topologie mit 8 Prozessblöcken, Mermaid und Legende (GUX-032..041)."""
    try:
        with closing(sqlite3.connect(BACH_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            return get_cognitive_topology(conn)
    except Exception as e:
        logger.exception("Fehler beim Abruf der kognitiven Topologie: %s", e)
        return {"success": False, "error": "Interner Serverfehler", "blocks": {}}


@router.get("/cognitive/blocks/{block_id}")
async def get_cognitive_block_endpoint(block_id: str):
    """Liefert detaillierte Inspektionsdaten zu einem der 8 kognitiven Prozessblöcke (GUX-034..041)."""
    try:
        with closing(sqlite3.connect(BACH_DB.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only = ON")
            return get_process_block(block_id, conn=conn)
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        logger.exception("Fehler beim Abruf des Prozessblocks %s: %s", block_id, e)
        return {"success": False, "error": "Interner Serverfehler", "block": None}


@router.get("/memory/usmc-lessons-safe")
async def get_usmc_lessons_safe_endpoint(limit: int = 50, category: Optional[str] = None):
    """Schema-agnostischer, robuster Reader für USMC Lessons Learned (GUX-041/042)."""
    return read_usmc_lessons_safe(limit=limit, category=category)


@router.post("/denkarium/{entry_id}/archive")
async def archive_denkarium_endpoint(entry_id: int, payload: Dict[str, Any] = Body(default={})):
    """Reversible Archivierung von technischen Agent-Dumps im Denkarium (GUX-043)."""
    reason = payload.get("reason", "wrong_agent_dump") if isinstance(payload, dict) else "wrong_agent_dump"
    try:
        conn = _get_conn()
        res = archive_denkarium_entry(entry_id, reason=reason, conn=conn)
        conn.close()
        return res
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        logger.exception("Fehler beim Archivieren des Denkarium-Eintrags #%d: %s", entry_id, e)
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/denkarium/{entry_id}/unarchive")
async def unarchive_denkarium_endpoint(entry_id: int):
    """Wiederherstellung eines archivierten Denkarium-Eintrags (GUX-043)."""
    try:
        conn = _get_conn()
        res = unarchive_denkarium_entry(entry_id, conn=conn)
        conn.close()
        return res
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        logger.exception("Fehler beim Wiederherstellen des Denkarium-Eintrags #%d: %s", entry_id, e)
        raise HTTPException(status_code=500, detail=str(e))



# ═══════════════════════════════════════════════════════════════
# 6. ECHTE GEDAECHTNIS-ENDPUNKTE (FACTS, LESSONS, WORKING, SESSIONS)
# ═══════════════════════════════════════════════════════════════

MEMORY_FACT_CATEGORIES = ("user", "project", "system", "domain")


def _memory_fact_values(payload: dict[str, Any], *, partial: bool = False) -> dict[str, Any]:
    """Validiert Facts vor dem Öffnen einer Schreibverbindung; Lessons bleiben separat."""
    values: dict[str, Any] = {}
    if not partial or "category" in payload:
        category = payload.get("category", "user")
        if not isinstance(category, str) or category not in MEMORY_FACT_CATEGORIES:
            raise HTTPException(status_code=400, detail={
                "code": "invalid_fact_category",
                "message": "Kategorie muss user, project, system oder domain sein.",
                "allowed_categories": list(MEMORY_FACT_CATEGORIES),
            })
        values["category"] = category
    for field in ("key", "value"):
        if not partial or field in payload:
            value = payload.get(field)
            if not isinstance(value, str) or not value.strip():
                raise HTTPException(status_code=400, detail={
                    "code": "invalid_fact_text", "message": "Schlüssel und Wert müssen nicht leere Texte sein.",
                })
            values[field] = value.strip()
    if not partial or "confidence" in payload:
        confidence = payload.get("confidence", 1.0)
        try:
            if isinstance(confidence, bool):
                raise TypeError
            confidence = float(confidence)
        except (TypeError, ValueError, OverflowError):
            raise HTTPException(status_code=400, detail={
                "code": "invalid_fact_confidence", "message": "Konfidenz muss eine Zahl zwischen 0 und 1 sein.",
            }) from None
        if not isfinite(confidence) or not 0 <= confidence <= 1:
            raise HTTPException(status_code=400, detail={
                "code": "invalid_fact_confidence", "message": "Konfidenz muss eine Zahl zwischen 0 und 1 sein.",
            })
        values["confidence"] = confidence
    if not partial:
        source = payload.get("source", "user_gui")
        if source is not None and not isinstance(source, str):
            raise HTTPException(status_code=400, detail={
                "code": "invalid_fact_source", "message": "Quelle muss ein Text sein.",
            })
        values["source"] = source
    if not values:
        raise HTTPException(status_code=400, detail="Keine gültigen Felder übergeben")
    return values


@contextmanager
def _memory_fact_write():
    """Commit oder Rollback und Schließen für jeden Facts-Schreibweg."""
    try:
        with closing(_get_conn()) as conn, conn:
            yield conn
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail={
            "code": "fact_conflict", "message": "Fakt konnte wegen eines Datenkonflikts nicht verändert werden.",
        }) from None
    except sqlite3.Error:
        logger.exception("Memory-Facts-Datenbank nicht verfügbar")
        raise HTTPException(status_code=503, detail={
            "code": "memory_unavailable", "message": "Faktenspeicher ist derzeit nicht verfügbar.",
        }) from None


def _memory_fact_confidence_status(value: Any) -> str:
    """Describe stored fact values without inferring a Hermes heuristic."""
    if value is None:
        return "not_measured"
    if type(value) in (int, float) and 0 <= value <= 1 and isfinite(value):
        return "stored_unvalidated"
    return "unavailable"


@router.get("/memory/facts")
async def get_memory_facts(limit: int = 50, category: Optional[str] = None):
    """Liefert Faktenwissen aus memory_facts."""
    try:
        with closing(_get_conn()) as conn:
            conn.row_factory = sqlite3.Row
            query = "SELECT id, category, key, value, value_type, confidence, source, created_at FROM memory_facts"
            params: List[Any] = []
            if category and category != "all":
                query += " WHERE category = ?"
                params.append(category)
            query += " ORDER BY id DESC LIMIT ?"
            params.append(limit)
            rows = conn.execute(query, params).fetchall()
            facts = []
            for row in rows:
                item = dict(row)
                item["confidence_status"] = _memory_fact_confidence_status(
                    item.get("confidence")
                )
                if item["confidence_status"] == "unavailable":
                    item["confidence"] = None
                facts.append(item)
        return {"facts": facts, "count": len(facts), "allowed_categories": list(MEMORY_FACT_CATEGORIES)}
    except sqlite3.Error:
        logger.exception("Fehler beim Abruf von memory_facts")
        raise HTTPException(status_code=503, detail={
            "code": "memory_unavailable", "message": "Faktenspeicher ist derzeit nicht verfügbar.",
        }) from None


@router.post("/memory/facts")
async def create_memory_fact(payload: Dict[str, Any]):
    """Erstellt einen neuen Fakt in memory_facts."""
    values = _memory_fact_values(payload)
    with _memory_fact_write() as conn:
        cursor = conn.execute("""
            INSERT INTO memory_facts (category, key, value, value_type, confidence, source, created_at)
            VALUES (?, ?, ?, 'text', ?, ?, ?)
        """, (values["category"], values["key"], values["value"], values["confidence"],
              values["source"], datetime.now().isoformat()))
        new_id = cursor.lastrowid
    return {"status": "created", "id": new_id, "key": values["key"], "category": values["category"]}


@router.get("/memory/lessons")
async def get_memory_lessons(limit: int = 50, category: Optional[str] = None):
    """Liefert Lessons Learned und Best Practices aus memory_lessons."""
    try:
        conn = _get_conn()
        _ensure_capabilities_db(conn)
        conn.row_factory = sqlite3.Row
        query = "SELECT id, category, title, solution as content, created_at, is_active FROM memory_lessons WHERE is_active = 1"
        params: List[Any] = []
        if category and category != "all":
            query += " AND category = ?"
            params.append(category)
        query += " ORDER BY id DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(query, params).fetchall()
        lessons = [dict(r) for r in rows]
        conn.close()
        return {"lessons": lessons, "count": len(lessons)}
    except Exception as e:
        logger.exception("Fehler beim Abruf von memory_lessons: %s", e)
        return {"lessons": [], "count": 0, "error": "Interner Serverfehler"}


@router.post("/memory/lessons")
async def create_memory_lesson(payload: Dict[str, Any]):
    """Erstellt eine neue Lesson oder Best Practice in memory_lessons."""
    category = payload.get("category", "best_practice")
    title = payload.get("title", "").strip()
    solution = payload.get("solution", payload.get("content", "")).strip()
    if not title or not solution:
        raise HTTPException(status_code=400, detail="Titel und Lösung erforderlich")
    conn = _get_conn()
    _ensure_capabilities_db(conn)
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    cursor.execute("""
        INSERT INTO memory_lessons (category, title, solution, is_active, created_at)
        VALUES (?, ?, ?, 1, ?)
    """, (category, title, solution, now))
    new_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return {"status": "created", "id": new_id, "title": title, "category": category}


@router.get("/memory/working")
async def get_memory_working():
    """Liefert Eintraege aus memory_working."""
    try:
        conn = _get_conn()
        _ensure_capabilities_db(conn)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT id, type, content, created_at, is_active
            FROM memory_working
            WHERE is_active = 1
            ORDER BY id DESC LIMIT 50
        """).fetchall()
        working = [dict(r) for r in rows]
        conn.close()
        return {"working": working, "count": len(working)}
    except Exception as e:
        logger.exception("Fehler beim Abruf von memory_working: %s", e)
        return {"working": [], "count": 0, "error": "Interner Serverfehler"}


@router.post("/memory/working")
async def add_memory_working(payload: Dict[str, Any]):
    """Fuegt einen neuen Eintrag in memory_working ein."""
    content = payload.get("content", "").strip()
    entry_type = payload.get("type", "scratchpad")
    if not content:
        raise HTTPException(status_code=400, detail="Inhalt darf nicht leer sein")
    conn = _get_conn()
    _ensure_capabilities_db(conn)
    cursor = conn.cursor()
    now = datetime.now().isoformat()
    cursor.execute("""
        INSERT INTO memory_working (type, content, is_active, created_at)
        VALUES (?, ?, 1, ?)
    """, (entry_type, content, now))
    new_id = cursor.lastrowid
    conn.commit()
    conn.close()
    return {"status": "created", "id": new_id, "content": content}


@router.get("/memory/sessions")
async def get_memory_sessions(limit: int = 20):
    """Liefert vergangene Dialog-Sessions aus memory_sessions."""
    try:
        conn = _get_conn()
        _ensure_capabilities_db(conn)
        conn.row_factory = sqlite3.Row
        rows = conn.execute("""
            SELECT *
            FROM memory_sessions
            ORDER BY id DESC LIMIT ?
        """, (limit,)).fetchall()
        sessions = [dict(r) for r in rows]
        conn.close()
        return {"sessions": sessions, "count": len(sessions)}
    except Exception as e:
        logger.exception("Fehler beim Abruf von memory_sessions: %s", e)
        return {"sessions": [], "count": 0, "error": "Interner Serverfehler"}


@router.put("/memory/facts/{fact_id}")
async def update_memory_fact(fact_id: int, payload: Dict[str, Any]):
    """Aktualisiert einen Fakt in memory_facts."""
    values = _memory_fact_values(payload, partial=True)
    fields = [f"{field} = ?" for field in values]
    with _memory_fact_write() as conn:
        cursor = conn.execute(f"UPDATE memory_facts SET {', '.join(fields)} WHERE id = ?",
                              [*values.values(), fact_id])
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Fakt wurde nicht gefunden")
    return {"status": "updated", "id": fact_id}


@router.delete("/memory/facts/{fact_id}")
async def delete_memory_fact(fact_id: int):
    """Löscht einen Fakt aus memory_facts."""
    with _memory_fact_write() as conn:
        cursor = conn.execute("DELETE FROM memory_facts WHERE id = ?", (fact_id,))
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Fakt wurde nicht gefunden")
    return {"status": "deleted", "id": fact_id}


@router.put("/memory/lessons/{lesson_id}")
async def update_memory_lesson(lesson_id: int, payload: Dict[str, Any]):
    """Aktualisiert eine Lesson in memory_lessons."""
    conn = _get_conn()
    cursor = conn.cursor()
    fields = []
    values = []
    if "category" in payload:
        fields.append("category = ?")
        values.append(payload["category"])
    if "title" in payload:
        fields.append("title = ?")
        values.append(payload["title"])
    if "solution" in payload or "content" in payload:
        fields.append("solution = ?")
        values.append(payload.get("solution", payload.get("content")))
    if "is_active" in payload:
        fields.append("is_active = ?")
        values.append(1 if payload["is_active"] else 0)
    if not fields:
        conn.close()
        raise HTTPException(status_code=400, detail="Keine gueltigen Felder uebergeben")
    values.append(lesson_id)
    cursor.execute(f"UPDATE memory_lessons SET {', '.join(fields)} WHERE id = ?", values)
    conn.commit()
    conn.close()
    return {"status": "updated", "id": lesson_id}


@router.delete("/memory/lessons/{lesson_id}")
async def delete_memory_lesson(lesson_id: int):
    """Loescht eine Lesson aus memory_lessons."""
    conn = _get_conn()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM memory_lessons WHERE id = ?", (lesson_id,))
    conn.commit()
    conn.close()
    return {"status": "deleted", "id": lesson_id}


@router.post("/memory/lessons/{lesson_id}/toggle")
async def toggle_memory_lesson(lesson_id: int):
    """Schaltet den Aktivitaetsstatus einer Lesson um."""
    conn = _get_conn()
    cursor = conn.cursor()
    row = cursor.execute("SELECT is_active FROM memory_lessons WHERE id = ?", (lesson_id,)).fetchone()
    if not row:
        conn.close()
        raise HTTPException(status_code=404, detail="Lesson nicht gefunden")
    new_state = 0 if row[0] == 1 else 1
    cursor.execute("UPDATE memory_lessons SET is_active = ? WHERE id = ?", (new_state, lesson_id))
    conn.commit()
    conn.close()
    return {"status": "toggled", "id": lesson_id, "is_active": new_state}


# ═══════════════════════════════════════════════════════════════
# 6.5. HERMES: SKILL-DESTILLATION & LERN-PIPELINE (/api/learning/hermes/*)
def _learning_source_request(request, payload, *, persist=False):
    actor = f"device:{_require_memory_device(request)}"
    from hub.learning import LearningHandler
    try:
        return LearningHandler.analyze_payload(
            payload, db_path=BACH_DB, actor=actor, persist=persist,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=getattr(exc, "http_status", 422),
            detail={"code": getattr(exc, "code", "invalid_learning_source"),
                    "message": str(exc)}) from exc


async def _bounded_learning_source_payload(request: Request):
    """Authenticate before reading and cap streamed bytes before JSON parsing."""
    _require_memory_device(request)
    from hub._services.learning_source_service import MAX_REQUEST_BYTES
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_REQUEST_BYTES:
            raise HTTPException(status_code=413, detail="Learning request exceeds byte limit")
        raw.extend(chunk)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise HTTPException(status_code=422, detail="Learning request needs valid UTF-8 JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Learning request needs a JSON object")
    return payload


_LEARNING_SOURCE_OPENAPI = {"requestBody": {"required": True, "content": {
    "application/json": {"schema": {"type": "object", "additionalProperties": True}}
}}}


@router.post("/learning/sources/analyze", openapi_extra=_LEARNING_SOURCE_OPENAPI)
def analyze_learning_source(request: Request, payload: Dict[str, Any] = Depends(_bounded_learning_source_payload)):
    return _learning_source_request(request, payload)


@router.post("/learning/sources/store", openapi_extra=_LEARNING_SOURCE_OPENAPI)
def store_learning_source(request: Request, payload: Dict[str, Any] = Depends(_bounded_learning_source_payload)):
    return _learning_source_request(request, payload, persist=True)


# ═══════════════════════════════════════════════════════════════

def _get_hermes_service_instance():
    try:
        from hub._services.hermes_distillation_service import get_hermes_service
        return get_hermes_service()
    except ImportError:
        from system.hub._services.hermes_distillation_service import get_hermes_service
        return get_hermes_service()


@router.post("/learning/hermes/distill")
async def run_hermes_distillation(payload: Dict[str, Any] = Body(...)):
    """Führt die Hermes Rauschreduktions- und Skill-Destillations-Pipeline aus.
    
    Akzeptiert entweder direktes `transcript` (Liste von Turns), `raw_text`
    oder eine `session_id`, die aus den gespeicherten Transkripten geladen wird.
    """
    service = _get_hermes_service_instance()
    session_id = payload.get("session_id")
    transcript = payload.get("transcript")
    raw_text = payload.get("raw_text")
    skill_name_hint = payload.get("skill_name_hint")

    messages_input = transcript or raw_text

    # Falls weder transcript noch raw_text vorhanden sind, versuche aus session_snapshots zu laden
    if not messages_input and session_id:
        conn = _get_conn()
        try:
            row = conn.execute(
                "SELECT snapshot_data FROM session_snapshots "
                "WHERE (session_id = ? OR session_id LIKE ?) "
                "AND snapshot_type = 'chat-transcript.v1' "
                "ORDER BY id DESC LIMIT 1",
                (session_id, f"%{session_id}%")
            ).fetchone()
            if row and row[0]:
                try:
                    data = json.loads(row[0])
                    messages_input = data.get("messages", [])
                except (json.JSONDecodeError, TypeError):
                    pass
            if not messages_input:
                # Fallback: memory_sessions pruefen
                mrow = conn.execute(
                    "SELECT summary, continuation_context, handoff_notes FROM memory_sessions "
                    "WHERE session_id = ? OR id = ? "
                    "ORDER BY id DESC LIMIT 1",
                    (session_id, session_id)
                ).fetchone()
                if mrow:
                    parts = [mrow[0] or "", mrow[1] or "", mrow[2] or ""]
                    messages_input = "\n\n".join(p for p in parts if p)
        finally:
            conn.close()

    if not messages_input:
        raise HTTPException(
            status_code=400,
            detail="Weder transcript, raw_text noch gültige session_id übergeben"
        )

    try:
        result = service.run_pipeline(
            messages_or_text=messages_input,
            session_id=session_id,
            skill_name_hint=skill_name_hint,
            persist=True
        )
        return {
            "status": "success",
            "run_id": result.run_id,
            "session_id": result.session_id,
            "raw_char_count": result.raw_char_count,
            "cleaned_char_count": result.cleaned_char_count,
            "noise_reduction_percent": result.noise_reduction_percent,
            "lessons_extracted": result.lessons,
            "skill_candidate": result.candidate,
            "created_at": result.created_at
        }
    except Exception as e:
        logger.exception("Hermes Distillation Fehler: %s", e)
        raise HTTPException(status_code=500, detail="Hermes Distillation Fehler")


@router.get("/learning/hermes/candidates")
async def get_hermes_candidates(request: Request, status: str = Query("pending", description="pending|reviewed|approved|rejected|all"), limit: int = Query(50, ge=1, le=200)):
    """Liefert Skill-Kandidaten zur Human-in-the-Loop Inspektion."""
    _require_memory_device(request)
    service = _get_hermes_service_instance()
    try:
        candidates = service.list_candidates(status=status, limit=limit)
        return {"candidates": candidates, "count": len(candidates), "status_filter": status}
    except Exception as e:
        logger.exception("Fehler beim Abruf der Hermes-Kandidaten: %s", e)
        return {"candidates": [], "count": 0, "error": "Interner Serverfehler"}


@router.get("/learning/hermes/candidates/{candidate_id}")
async def get_hermes_candidate_detail(candidate_id: int, request: Request):
    """Liefert vollständige Details und SKILL.md-Inhalt eines Kandidaten."""
    _require_memory_device(request)
    service = _get_hermes_service_instance()
    cand = service.get_candidate(candidate_id)
    if not cand:
        raise HTTPException(status_code=404, detail=f"Kandidat #{candidate_id} nicht gefunden")
    return _attach_learning_promotion_availability(cand, "hermes")



def _get_learning_promotion_service_instance():
    from hub._services.learning_promotion_service import LearningPromotionService
    from hub._services.skill_source_service import check_write_locks

    adapter = None
    try:
        from hub._services.nemofold_native_sequence_adapter import build_native_sequence_proposal
        adapter = build_native_sequence_proposal
    except ModuleNotFoundError as exc:
        if exc.name != "hub._services.nemofold_native_sequence_adapter":
            raise
    return LearningPromotionService(
        db_path=BACH_DB,
        write_guard=check_write_locks,
        sequence_adapter=adapter,
    )


def _attach_learning_promotion_availability(candidate, provider):
    targets = _get_learning_promotion_service_instance().target_states(provider, candidate)
    candidate["promotion_targets"] = targets
    target_states = [
        item.get("state")
        for item in targets.get("targets", {}).values()
        if isinstance(item, dict)
    ]
    ready = any(state == "ready_for_target_cas" for state in target_states)
    candidate["promotion_available"] = ready
    candidate["promotion_availability_deprecated"] = False
    candidate["promotion_availability_source"] = "promotion_targets"
    candidate["promotion_unavailable_reason"] = (
        None if ready else
        "Kein Zieltyp ist für einen neuen CAS-Request bereit; siehe promotion_targets.targets."
    )
    return candidate


def _learning_promotion_action(action, provider, candidate_id, request, payload):
    actor = f"device:{_require_memory_device(request)}"
    target_kind = payload.get("target_kind") if isinstance(payload, dict) else None
    allowed = {"skill", "lessons"} if provider == "hermes" else {"sequence"}
    if target_kind not in allowed:
        raise HTTPException(status_code=422, detail={
            "code": "invalid_learning_target",
            "message": "Nur ein ausdrücklich unterstützter Zieltyp ist erlaubt.",
        })
    fields = {"target_kind", "expected_revision", "expected_digest", "request_id"}
    fields.add("expected_target_version" if action == "promote" else "source_request_id")
    if set(payload) != fields:
        raise HTTPException(status_code=422, detail={
            "code": "invalid_learning_promotion_request",
            "message": "Promotions- und Rücknahmeanfragen müssen genau die gebundenen Ziel- und Revisionsfelder enthalten.",
        })
    try:
        service = _get_learning_promotion_service_instance()
        if action == "promote":
            return service.promote(
                provider,
                candidate_id,
                target_kind=target_kind,
                expected_revision=payload["expected_revision"],
                expected_digest=payload["expected_digest"],
                request_id=payload["request_id"],
                expected_target_version=payload["expected_target_version"],
                actor=actor,
            )
        return service.revoke(
            provider,
            candidate_id,
            target_kind=target_kind,
            expected_revision=payload["expected_revision"],
            expected_digest=payload["expected_digest"],
            source_request_id=payload["source_request_id"],
            request_id=payload["request_id"],
            actor=actor,
        )
    except HTTPException:
        raise
    except Exception as exc:
        from hub._services.learning_promotion_service import (
            LearningPromotionConflict, LearningPromotionUnavailable,
        )
        from hub._services.learning_review_service import LearningNotFound
        from hub._services.chat.sequence_store import SequenceConflict

        if isinstance(exc, LearningNotFound):
            raise HTTPException(status_code=404, detail={"code": "candidate_not_found", "message": str(exc)}) from None
        if isinstance(exc, (LearningPromotionConflict, SequenceConflict)):
            raise HTTPException(status_code=409, detail={"code": "learning_promotion_conflict", "message": str(exc)}) from None
        if isinstance(exc, LearningPromotionUnavailable):
            message = str(exc)
            code = getattr(exc, "code", "native_learning_promotion_unavailable")
            if message.startswith("waiting_for_native_definition:"):
                code = "waiting_for_native_definition"
            elif message.startswith("waiting_for_atomic_sequence_receipt:"):
                code = "waiting_for_atomic_sequence_receipt"
            raise HTTPException(status_code=409, detail={"code": code, "message": message}) from None
        if isinstance(exc, PermissionError):
            raise HTTPException(status_code=423, detail={
                "code": "learning_promotion_locked",
                "message": "Der native Schreibbereich ist gesperrt oder ungeprüft.",
            }) from None
        if isinstance(exc, (OSError, sqlite3.Error)):
            raise HTTPException(status_code=503, detail={
                "code": "learning_promotion_store_unavailable",
                "message": "Der native Promotionsspeicher ist nicht verfügbar.",
            }) from None
        if isinstance(exc, (ValueError, TypeError)):
            raise HTTPException(status_code=422, detail={
                "code": getattr(exc, "code", "invalid_learning_promotion"),
                "message": str(exc),
            }) from None
        raise


def _learning_decision(action, request, service_factory, candidate_id, payload):
    """Use existing device authority; body display names confer no identity."""
    actor = f"device:{_require_memory_device(request)}"
    try:
        service = service_factory()
        if action == "approve":
            # The old target writers are intentionally unavailable.
            return service.approve_candidate(candidate_id)
        fields = {"expected_revision", "expected_digest", "request_id", "notes" if action == "review" else "reason"}
        if set(payload) - fields:
            raise ValueError("Unbekannte Reviewfelder")
        kwargs = {key: payload.get(key) for key in ("expected_revision", "expected_digest", "request_id")}
        if action == "review":
            return service.review_candidate(candidate_id, actor=actor, notes=payload.get("notes", ""), **kwargs)
        return service.reject_candidate(candidate_id, actor=actor, reason=payload.get("reason", ""), **kwargs)
    except ValueError as exc:
        raise HTTPException(status_code=getattr(exc, "http_status", 422),
            detail={"code": getattr(exc, "code", "invalid_learning_review"), "message": str(exc)}) from exc


@router.post("/learning/hermes/candidates/{candidate_id}/approve")
async def approve_hermes_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(default={})):
    """Legacy publication is unavailable until a native provider contract exists."""
    return _learning_decision("approve", request, _get_hermes_service_instance, candidate_id, payload)


@router.post("/learning/hermes/candidates/{candidate_id}/review")
async def review_hermes_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(...)):
    """Record a bound content review; publish no skills or lessons."""
    return _learning_decision("review", request, _get_hermes_service_instance, candidate_id, payload)


@router.post("/learning/hermes/candidates/{candidate_id}/reject")
async def reject_hermes_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(...)):
    """Reject the exact displayed candidate revision."""
    return _learning_decision("reject", request, _get_hermes_service_instance, candidate_id, payload)


@router.post("/learning/hermes/candidates/{candidate_id}/promote")
async def promote_hermes_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(...)):
    """Promote exactly one reviewed Hermes target with a native CAS receipt."""
    return _learning_promotion_action("promote", "hermes", candidate_id, request, payload)


@router.post("/learning/hermes/candidates/{candidate_id}/revoke")
async def revoke_hermes_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(...)):
    """Revoke only the exact target version recorded by a prior promotion."""
    return _learning_promotion_action("revoke", "hermes", candidate_id, request, payload)


@router.get("/learning/hermes/stats")
async def get_hermes_stats():
    """Liefert aggregierte Metriken der Hermes Skill-Destillations-Engine."""
    service = _get_hermes_service_instance()
    try:
        return service.get_stats()
    except Exception as e:
        logger.exception("Fehler beim Abruf der Hermes-Statistiken: %s", e)
        return {"status": "inactive", "error": "Interner Serverfehler"}


# ═══════════════════════════════════════════════════════════════
# 6.6. NEMOFOLD: WORKFLOW-LERNEN & STEP-KETTEN SYNTHESE (/api/learning/nemofold/*)
# ═══════════════════════════════════════════════════════════════

def _get_nemofold_service_instance():
    try:
        from hub._services.nemofold_workflow_service import NemoFoldWorkflowService
        return NemoFoldWorkflowService()
    except ImportError:
        from system.hub._services.nemofold_workflow_service import NemoFoldWorkflowService
        return NemoFoldWorkflowService()


@router.post("/learning/nemofold/synthesize")
async def run_nemofold_synthesis(payload: Dict[str, Any] = Body(...)):
    """
    Führt die NemoFold Heuristik-Detektion und Step-Ketten Synthese aus.
    Nimmt Session-Logs, Transkripte oder Snapshot-IDs entgegen und erzeugt
    unveröffentlichte Entwürfe mit statischer Metadatenprüfung.
    """
    service = _get_nemofold_service_instance()
    source_type = payload.get("source_type", "transcript")
    source_ref = payload.get("source_ref")
    raw_text = payload.get("raw_text") or payload.get("transcript")

    try:
        res = service.run_synthesis(
            source_type=source_type,
            source_ref=source_ref,
            raw_text=raw_text
        )
        return res
    except Exception as e:
        logger.exception("NemoFold Synthesis Fehler: %s", e)
        raise HTTPException(status_code=500, detail="NemoFold Synthesis Fehler")


@router.get("/learning/nemofold/candidates")
async def get_nemofold_candidates(
    request: Request,
    status: str = Query("pending", description="pending|reviewed|approved|rejected|all"),
    limit: int = Query(50, ge=1, le=200)
):
    """Listet gelernte Workflow-Kandidaten zur Prüfung auf."""
    _require_memory_device(request)
    service = _get_nemofold_service_instance()
    candidates = service.list_candidates(status=status)
    return {"candidates": candidates[:limit], "count": len(candidates)}


@router.get("/learning/nemofold/candidates/{candidate_id}")
async def get_nemofold_candidate_detail(candidate_id: int, request: Request):
    """Liefert die vollständige Spezifikation und TÜV-Bewertung eines Kandidaten."""
    _require_memory_device(request)
    service = _get_nemofold_service_instance()
    candidate = service.get_candidate(candidate_id)
    if not candidate:
        raise HTTPException(status_code=404, detail="Kandidat nicht gefunden")
    return _attach_learning_promotion_availability(candidate, "nemofold")


@router.post("/learning/nemofold/candidates/{candidate_id}/approve")
async def approve_nemofold_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(default={})):
    """Legacy direct chain activation is unavailable."""
    return _learning_decision("approve", request, _get_nemofold_service_instance, candidate_id, payload)


@router.post("/learning/nemofold/candidates/{candidate_id}/review")
async def review_nemofold_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(...)):
    """Record content review; static metadata is no execution receipt."""
    return _learning_decision("review", request, _get_nemofold_service_instance, candidate_id, payload)


@router.post("/learning/nemofold/candidates/{candidate_id}/reject")
async def reject_nemofold_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(...)):
    """Reject the exact displayed candidate revision."""
    return _learning_decision("reject", request, _get_nemofold_service_instance, candidate_id, payload)


@router.post("/learning/nemofold/candidates/{candidate_id}/promote")
async def promote_nemofold_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(...)):
    """Publish only an internally adapted, reviewed native SequenceStore definition."""
    return _learning_promotion_action("promote", "nemofold", candidate_id, request, payload)


@router.post("/learning/nemofold/candidates/{candidate_id}/revoke")
async def revoke_nemofold_candidate(candidate_id: int, request: Request, payload: Dict[str, Any] = Body(...)):
    """Revoke only the exact native SequenceStore version from its promotion receipt."""
    return _learning_promotion_action("revoke", "nemofold", candidate_id, request, payload)


@router.get("/learning/nemofold/stats")
async def get_nemofold_stats():
    """Liefert aggregierte Live-Metriken der NemoFold Workflow-Engine."""
    service = _get_nemofold_service_instance()
    try:
        return service.get_stats()
    except Exception as e:
        logger.exception("Fehler beim Abruf der NemoFold-Statistiken: %s", e)
        return {"status": "inactive", "error": "Interner Serverfehler"}



# ═══════════════════════════════════════════════════════════════
# 7. DOMAENEN, ARTEFAKTE, TEAMBUILDING & OCEAN MODULSCHALTPLAN
# ═══════════════════════════════════════════════════════════════

@router.get("/domains/installed")
async def get_installed_domains(scope: str = Query("all"), probe: bool = Query(True)):
    """Public and installed domain manifests with distinct states (GUX-068..071)."""
    from gui.api.domain_catalog import discover_domains

    return discover_domains(scope=scope, probe=probe, include_repos=True)


def _domain_pin_call(operation):
    from hub._services.domain_pin_store import PinConflict, PinUnavailable, PinVersionRequired
    try:
        return operation()
    except PinVersionRequired as exc:
        raise HTTPException(status_code=428, detail=str(exc)) from None
    except PinConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except PermissionError:
        raise HTTPException(status_code=423, detail="Pin-Speicher ist gesperrt oder ungeprüft") from None
    except (PinUnavailable, OSError, TimeoutError):
        raise HTTPException(status_code=503, detail="Pin-Speicher nicht verfügbar; bitte erneut prüfen") from None
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get("/domains/pins")
def get_domain_pins_endpoint():
    from gui.api.domain_catalog import domain_pins_snapshot
    return _domain_pin_call(domain_pins_snapshot)


@router.post("/domains/pins")
def save_domain_pins_endpoint(request: Request, payload: Dict[str, Any] = Body(...)):
    _require_memory_device(request)
    from gui.api.domain_catalog import save_domain_pins
    def save():
        if set(payload) != {"pinned_ids", "version"}:
            if "version" not in payload:
                from hub._services.domain_pin_store import PinVersionRequired
                raise PinVersionRequired("Aktuelle Pin-Version erforderlich")
            raise ValueError("Nur pinned_ids und version sind erlaubt")
        snapshot = save_domain_pins(payload["pinned_ids"], expected_version=payload["version"])
        return {**snapshot, "status": "saved"}
    return _domain_pin_call(save)


@router.post("/domains/{domain_id}/pin")
def toggle_domain_pin_endpoint(domain_id: str, request: Request, payload: Dict[str, Any] = Body(...)):
    _require_memory_device(request)
    from gui.api.domain_catalog import toggle_domain_pin
    def save():
        if set(payload) != {"pinned", "version"}:
            if "version" not in payload:
                from hub._services.domain_pin_store import PinVersionRequired
                raise PinVersionRequired("Aktuelle Pin-Version erforderlich")
            raise ValueError("Nur pinned und version sind erlaubt")
        return toggle_domain_pin(domain_id, pinned=payload["pinned"], expected_version=payload["version"])
    return _domain_pin_call(save)


@router.get("/domains/modules")
async def get_domains_modules():
    """Return canonical Ocean & BACH modules with documentation metadata for /help and /skills/ocean."""
    from hub._services.ocean_stack_bridge import ocean_stack_status

    def _load() -> Dict[str, Any]:
        status = ocean_stack_status()
        modules_list = []
        for mod_id, info in status.get("modules", {}).items():
            modules_list.append({
                "id": mod_id,
                "name": mod_id,
                "version": "1.0.0",
                "bound": bool(info.get("bound")),
                "module": info.get("module"),
                "docs": {"entry": "README.md", "languages": ["de", "en", "world"]},
            })
        for ext_id, info in status.get("capability_extensions", {}).items():
            modules_list.append({
                "id": ext_id,
                "name": ext_id,
                "version": "0.1.0",
                "bound": bool(info.get("bound")),
                "module": info.get("module"),
                "docs": {"entry": "README.md", "languages": ["de", "en", "world"]},
            })
        return {
            "schema": "bach.domains.modules.v1",
            "count": len(modules_list),
            "modules": modules_list,
        }

    return await asyncio.to_thread(_load)


@router.get("/domains/{domain_id}")
async def get_domain_detail_endpoint(domain_id: str):
    """Liefert Detail-Manifest, Zustände und Konfiguration einer Domäne."""
    from gui.api.domain_catalog import get_domain_detail

    detail = get_domain_detail(domain_id)
    if not detail:
        raise HTTPException(status_code=404, detail=f"Domäne '{domain_id}' nicht gefunden")
    return {"domain": detail, "id": domain_id}

@router.get("/artefakte")
async def get_artefakte(request: Request):
    """Compatibility DTO for the Astro artifact page, backed by the same safe catalog."""
    _require_memory_device(request)
    from gui.api.artifact_catalog import catalog, ArtifactUnavailable
    try:
        data = catalog(100)
    except ArtifactUnavailable:
        data = {"availability": "unavailable", "reason": "export_directory_unreadable",
                "artifacts": [], "count": 0}
    artifacts = [
        {"id": item["id"], "filename": item["name"], "title": item["name"],
         "size_bytes": item["size_bytes"], "modified": item["modified"],
         "type": item["type"].upper(),
         "category": "BACH Exportverzeichnis · Herkunft ungeprüft",
         "icon": "💾" if item["type"] in {"json", "csv"} else "📄"}
        for item in data["artifacts"]
    ]
    return {"availability": data["availability"], "reason": data.get("reason"),
            "artefakte": artifacts, "count": len(artifacts),
            "observed_at": data.get("observed_at")}


def _ensure_agent_teams_schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS agent_teams (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, description TEXT,
        leader_agent TEXT, member_agents TEXT, strategy TEXT DEFAULT 'swarm_parallel',
        member_models TEXT DEFAULT '{}', version INTEGER NOT NULL DEFAULT 1, created_at TEXT)""")
    columns = {row[1] for row in conn.execute("PRAGMA table_info(agent_teams)")}
    for name, definition in (("member_models", "TEXT DEFAULT '{}'"), ("version", "INTEGER NOT NULL DEFAULT 1")):
        if name not in columns:
            conn.execute(f"ALTER TABLE agent_teams ADD COLUMN {name} {definition}")
    conn.commit()


@router.get("/agenten/teams")
async def get_agent_teams():
    """Only stored configurations; no demo teams or writes from GET."""
    conn = _get_agent_studio_ro_conn()
    try:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_teams'").fetchone() is None:
            return {"teams": [], "count": 0, "source": "task_database"}
        rows = conn.execute("SELECT * FROM agent_teams ORDER BY id DESC").fetchall()
        teams = []
        for row in rows:
            item = dict(row)
            item["version"] = item.get("version", 1)
            try:
                item["member_models"] = json.loads(item.get("member_models") or "{}")
            except (ValueError, TypeError):
                item["member_models"] = {}
            teams.append(item)
        return {"teams": teams, "count": len(teams), "source": "task_database"}
    finally:
        conn.close()


def _save_agent_team(payload, team_id=None):
    for key in ("name", "description", "leader_agent", "member_agents", "strategy"):
        value = payload.get(key, "")
        if not isinstance(value, str) or len(value) > 20000 or "\x00" in value:
            raise HTTPException(400, "Ungültige Teamkonfiguration")
    name = payload.get("name", "").strip()
    if not name or len(name) > 120:
        raise HTTPException(400, "Teamname erforderlich (maximal 120 Zeichen)")
    members = [part.strip() for part in payload.get("member_agents", "").split(",") if part.strip()]
    if not members or len(members) > 100 or len(members) != len(set(members)):
        raise HTTPException(400, "Eindeutige Teammitglieder erforderlich")
    leader = payload.get("leader_agent", "")
    strategy = payload.get("strategy", "swarm_parallel")
    if leader not in members or strategy not in {"swarm_parallel", "swarm_hierarchy", "sequential_pipeline"}:
        raise HTTPException(400, "Koordination oder Strategie ist ungültig")
    conn = _get_conn()
    try:
        _ensure_agent_teams_schema(conn)
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute("SELECT version, member_models FROM agent_teams WHERE id = ?", (team_id,)).fetchone() if team_id else None
        if team_id and not existing:
            raise HTTPException(404, "Team nicht gefunden")
        current = existing[0] if existing else 0
        if type(payload.get("expected_version", 0)) is not int or payload.get("expected_version", 0) != current:
            raise HTTPException(409, "Team wurde inzwischen geändert")
        configured = {row[0] for row in conn.execute("SELECT name FROM agent_blueprints WHERE kind IN ('agent','role')")}
        if not set(members) <= configured:
            raise HTTPException(400, "Teammitglied ist kein vorhandener Agenten-Blueprint")
        duplicate = conn.execute("SELECT id FROM agent_teams WHERE name = ? AND id != ?", (name, team_id or -1)).fetchone()
        if duplicate:
            raise HTTPException(409, "Ein Team mit diesem Namen existiert bereits")
        try:
            stored_models = json.loads(existing[1] or "{}") if existing else {}
            models = payload.get("member_models", {key: value for key, value in stored_models.items() if key in members})
        except (ValueError, TypeError):
            models = {}
        if (not isinstance(models, dict) or any(key not in members or not isinstance(value, str) or len(value) > 120 for key, value in models.items())):
            raise HTTPException(400, "Ungültige Mitgliedermodelle")
        values = (name, payload.get("description", ""), leader, ", ".join(members), strategy, json.dumps(models), current + 1)
        if existing:
            conn.execute("UPDATE agent_teams SET name=?,description=?,leader_agent=?,member_agents=?,strategy=?,member_models=?,version=? WHERE id=?", (*values, team_id))
        else:
            cursor = conn.execute("INSERT INTO agent_teams (name,description,leader_agent,member_agents,strategy,member_models,version,created_at) VALUES (?,?,?,?,?,?,?,?)", (*values, datetime.now(timezone.utc).isoformat()))
            team_id = cursor.lastrowid
        conn.commit()
        return {"status": "saved", "id": team_id, "name": name, "version": current + 1, "worker_started": False}
    finally:
        conn.close()


@router.post("/agenten/teams")
async def create_agent_team(payload: Dict[str, Any]):
    return await asyncio.to_thread(_save_agent_team, payload)


@router.post("/agenten/teams/{team_id}")
async def update_agent_team(team_id: int, payload: Dict[str, Any]):
    return await asyncio.to_thread(_save_agent_team, payload, team_id)


@router.delete("/agenten/teams/{team_id}")
async def delete_agent_team(team_id: int, expected_version: int = Query(...)):
    conn = _get_conn()
    try:
        _ensure_agent_teams_schema(conn)
        cursor = conn.execute("DELETE FROM agent_teams WHERE id=? AND version=?", (team_id, expected_version))
        if cursor.rowcount != 1:
            raise HTTPException(409, "Team wurde inzwischen geändert oder entfernt")
        conn.commit()
        return {"success": True, "worker_started": False}
    finally:
        conn.close()


@router.get("/setup/ocean-map")
async def get_ocean_module_map():
    """Liefert die Ocean-Modulschaltplan-Architektur aus ellmos-ai."""
    return {
        "title": "Ocean Architektur- & Modulschaltplan",
        "source": "architecture_examples",
        "live_discovery": False,
        "observed_at": None,
        "core_components": [
            {"id": "trithon", "name": "Trithon", "type": "system", "status": "unknown", "icon": "🔱", "role": "Instanz- und Verbundkonfiguration: Vertrag in Klärung"},
            {"id": "muschelgrund", "name": "Muschelgrund", "type": "system", "status": "unknown", "icon": "🐚", "role": "Aufgaben- und Speicherort: Vertrag in Klärung"},
            {"id": "salt", "name": "Salt", "type": "system", "status": "unknown", "icon": "🧂", "role": "Lease- und Claim-Vertrag: Prüfung ausstehend"},
            {"id": "ellmos-homebase", "name": "Ellmos HomeBase", "type": "mcp_hub", "status": "unknown", "icon": "🏠", "role": "Memory- und Orchestrierungsanbindung: Prüfung ausstehend"},
            {"id": "ellmos-controlcenter", "name": "ControlCenter", "type": "governance", "status": "unknown", "icon": "🎛️", "role": "Governance-Anbindung: Prüfung ausstehend"},
            {"id": "ellmos-servercommander", "name": "ServerCommander", "type": "ops", "status": "unknown", "icon": "🖥️", "role": "Betriebsanbindung: Prüfung ausstehend"},
            {"id": "ellmos-filecommander", "name": "FileCommander", "type": "filesystem", "status": "unknown", "icon": "📂", "role": "Dateidienst-Anbindung: Prüfung ausstehend"},
            {"id": "ellmos-codecommander", "name": "CodeCommander", "type": "code_analysis", "status": "unknown", "icon": "💻", "role": "Codeanalyse-Anbindung: Prüfung ausstehend"}
        ],
        "subsystems": [
            {
                "name": "NemoFold",
                "category": "Workflow-Lernen",
                "status": "active",
                "description": "Synthese geprüfter Step-Ketten aus autonomen Session-Logs mit Workflow-TÜV & Rollback-Schutz",
                "metrics": _get_nemofold_service_instance().get_stats()
            },
            {
                "name": "Hermes",
                "category": "Skill-Destillation",
                "status": "active",
                "description": "Autonome Skill-Destillation aus Dialogen mit Rauschfilterung & Human-in-the-Loop Freigabe",
                "metrics": _get_hermes_service_instance().get_stats()
            }
        ]
    }


# ═══════════════════════════════════════════════════════════════
# 9. KALENDER & TERMINE (ASSISTANT_CALENDAR & HOUSEHOLD_ROUTINES)
# ═══════════════════════════════════════════════════════════════

_CALENDAR_DEFAULT_PROFILES: List[Dict[str, str]] = [
    {"id": "user", "name": "Nutzer", "color": "#38bdf8", "category": "persoenlich"},
    {"id": "tickets", "name": "Tickets", "color": "#f59e0b", "category": "arbeit"},
    {"id": "finanzen", "name": "Finanzen", "color": "#10b981", "category": "finanzen"},
    {"id": "gesundheit", "name": "Gesundheit", "color": "#f43f5e", "category": "gesundheit"},
    {"id": "geburtstage_privat", "name": "Geburtstage (privat)", "color": "#a855f7", "category": "privat"},
    {"id": "geburtstage_beruflich", "name": "Geburtstage (beruflich)", "color": "#6366f1", "category": "arbeit"},
    {"id": "terminpilot", "name": "TerminPilot", "color": "#14b8a6", "category": "abstimmung"},
    {"id": "routinen", "name": "Routinen", "color": "#94a3b8", "category": "routinen"},
]
_VALID_CALENDAR_SILO_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")


def _ensure_calendar_tables(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS assistant_calendar (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            event_type TEXT DEFAULT 'termin',
            start_datetime TEXT NOT NULL,
            end_datetime TEXT,
            location TEXT,
            description TEXT,
            attendees TEXT,
            status TEXT DEFAULT 'geplant',
            reminder_minutes INTEGER DEFAULT 15,
            is_recurring INTEGER DEFAULT 0,
            recurrence_rule TEXT,
            external_id TEXT,
            created_at TEXT,
            updated_at TEXT,
            dist_type TEXT,
            event_origin TEXT NOT NULL DEFAULT 'unknown',
            calendar_id TEXT NOT NULL DEFAULT 'user',
            source_calendar_id TEXT,
            source_event_id INTEGER,
            link_mode TEXT
        )
    """)
    existing_cols = {row[1] for row in conn.execute("PRAGMA table_info(assistant_calendar)").fetchall()}
    for col_name, col_def in (
        ("calendar_id", "TEXT NOT NULL DEFAULT 'user'"),
        ("source_calendar_id", "TEXT"),
        ("source_event_id", "INTEGER"),
        ("link_mode", "TEXT"),
    ):
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE assistant_calendar ADD COLUMN {col_name} {col_def}")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS household_routines (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            frequency TEXT DEFAULT 'taeglich',
            category TEXT DEFAULT 'Haushalt',
            next_due TEXT,
            is_active INTEGER DEFAULT 1
        )
    """)
    conn.commit()


def _parse_calendar_filter(calendars: Optional[str]) -> Optional[set[str]]:
    if not isinstance(calendars, str):
        calendars = getattr(calendars, "default", None)
    if not isinstance(calendars, str) or calendars.strip().lower() in {"", "all", "*"}:
        return None
    parts = {p.strip().lower() for p in calendars.split(",") if p.strip()}
    return parts or None


def _matches_calendar_date(dt_str: Optional[str], view: str, date_str: Optional[str]) -> bool:
    if not date_str or not dt_str:
        return True
    s = str(dt_str).strip()
    if view == "day":
        return s.startswith(date_str[:10])
    if view == "month" and len(date_str) >= 7:
        return s.startswith(date_str[:7])
    if view == "year" and len(date_str) >= 4:
        return s.startswith(date_str[:4])
    if view == "week":
        try:
            selected = datetime.strptime(date_str[:10], "%Y-%m-%d")
            monday = selected - timedelta(days=selected.weekday())
            next_monday = monday + timedelta(days=7)
            candidate = datetime.strptime(s[:10], "%Y-%m-%d")
            return monday <= candidate < next_monday
        except ValueError:
            return True
    return True


_TERMINPILOT_FINAL_STATUSES = frozenset({
    "finalized",
    "confirmed",
    "closed",
    "accepted",
    "bestaetigt",
    "entschieden",
    "abgeschlossen",
})
_ISO_DT_SLOT_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2})(?:[T\s]+(\d{2}:\d{2}(?::\d{2})?))?(?:\s*-\s*(\d{2}:\d{2}(?::\d{2})?))?"
)


def _is_usable_local_file(path: Path, max_bytes: Optional[int] = None) -> bool:
    if sys.platform == "darwin":
        try:
            if "/Library/CloudStorage/" in os.path.realpath(path):
                return False
        except OSError:
            return False
    try:
        st = path.stat()
        if not path.is_file() or st.st_size <= 0:
            return False
        if max_bytes is not None and st.st_size > max_bytes:
            return False
        return True
    except OSError:
        return False


def _bach_data_dir_candidates() -> List[Path]:
    raw_dirs: List[Path] = []
    for env_name in ("BACH_DATA_DIR", "BACH_LOCAL_DIR"):
        env_val = (os.environ.get(env_name) or "").strip()
        if env_val:
            raw_dirs.append(Path(env_val).expanduser())
    try:
        raw_dirs.append(Path(BACH_DB).expanduser().parent)
    except Exception:
        pass
    if os.environ.get("BACH_TEST_MODE", "").strip() != "1":
        raw_dirs.append(_SYSTEM_ROOT / "data")
    seen: set[Path] = set()
    unique: List[Path] = []
    for d in raw_dirs:
        try:
            key = d.resolve()
        except OSError:
            key = d
        if key not in seen:
            seen.add(key)
            unique.append(d)
    return unique


def _resolve_terminpilot_db() -> Optional[Path]:
    env_db = (os.environ.get("BACH_TERMINPILOT_DB") or "").strip()
    if env_db:
        cand = Path(env_db).expanduser()
        return cand if _is_usable_local_file(cand) else None
    for data_dir in _bach_data_dir_candidates():
        cand = data_dir / "terminpilot.db"
        if _is_usable_local_file(cand):
            return cand
    return None


def _normalize_tp_time(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    txt = str(raw).strip()
    if not txt:
        return None
    if re.fullmatch(r"\d{2}:\d{2}", txt):
        return f"{txt}:00"
    if re.fullmatch(r"\d{2}:\d{2}:\d{2}", txt):
        return txt
    return None


def _normalize_tp_slot_pair(
    raw_date: Any,
    raw_start_time: Any = None,
    raw_end_time: Any = None,
) -> tuple[Optional[str], Optional[str]]:
    if raw_date is None:
        return None, None
    txt = str(raw_date).strip()
    if not txt:
        return None, None
    match = _ISO_DT_SLOT_RE.match(txt)
    if not match:
        return None, None
    date_part, inline_start, inline_end = match.groups()
    try:
        datetime.strptime(date_part, "%Y-%m-%d")
    except ValueError:
        return None, None
    start_t = _normalize_tp_time(inline_start) or _normalize_tp_time(raw_start_time) or "09:00:00"
    end_t = _normalize_tp_time(inline_end) or _normalize_tp_time(raw_end_time)
    if end_t is None and raw_end_time:
        end_match = _ISO_DT_SLOT_RE.match(str(raw_end_time).strip())
        if end_match and end_match.group(1):
            end_dt = f"{end_match.group(1)} {_normalize_tp_time(end_match.group(2)) or '10:00:00'}"
        else:
            end_dt = None
    else:
        end_dt = f"{date_part} {end_t}" if end_t else None
    return f"{date_part} {start_t}", end_dt


def _collect_terminpilot_readthrough_events(
    *,
    view: str,
    date_str: Optional[str],
    silo_filter: Optional[set[str]],
) -> List[Dict[str, Any]]:
    if silo_filter is not None and "terminpilot" not in silo_filter:
        return []
    db_path = _resolve_terminpilot_db()
    if db_path is None:
        return []
    events: List[Dict[str, Any]] = []
    seen_poll_ids: set[int] = set()
    seen_entry_ids: set[int] = set()
    try:
        uri = db_path.resolve().as_uri() + "?mode=ro"
        tp_conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        tp_conn.row_factory = sqlite3.Row
    except (sqlite3.Error, OSError, ValueError):
        return []

    try:
        tables = {
            row[0]
            for row in tp_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }

        if "polls" in tables:
            poll_cols = {row[1] for row in tp_conn.execute("PRAGMA table_info(polls)").fetchall()}
            slot_cols = [
                c
                for c in (
                    "final_slot",
                    "confirmed_slot",
                    "selected_slot",
                    "chosen_date",
                    "selected_date",
                    "final_date",
                    "start_datetime",
                    "date",
                )
                if c in poll_cols
            ]
            if slot_cols:
                for raw in tp_conn.execute("SELECT * FROM polls").fetchall():
                    row = dict(raw)
                    if "status" in poll_cols:
                        st = str(row.get("status") or "").strip().lower()
                        if st not in _TERMINPILOT_FINAL_STATUSES:
                            continue
                    raw_slot = next((row.get(c) for c in slot_cols if row.get(c) not in (None, "")), None)
                    raw_start_t = row.get("chosen_time_start") or row.get("time_start") or row.get("start_time")
                    raw_end_t = row.get("chosen_time_end") or row.get("time_end") or row.get("end_time") or row.get("end_datetime")
                    start_dt, end_dt = _normalize_tp_slot_pair(raw_slot, raw_start_t, raw_end_t)
                    if not start_dt:
                        continue
                    poll_id = row.get("id")
                    if isinstance(poll_id, int):
                        seen_poll_ids.add(poll_id)
                    if not _matches_calendar_date(start_dt, view, date_str):
                        continue
                    title = str(row.get("title") or row.get("name") or row.get("topic") or "TerminPilot-Termin").strip()
                    events.append({
                        "id": f"tp_poll_{poll_id if poll_id is not None else len(events) + 1}",
                        "title": title,
                        "event_type": "terminpilot",
                        "calendar_id": "terminpilot",
                        "start_datetime": start_dt,
                        "end_datetime": end_dt,
                        "location": str(row.get("location") or "").strip(),
                        "description": str(row.get("description") or row.get("topic") or "Abgestimmter Termin aus TerminPilot"),
                        "status": "bestaetigt",
                        "read_through": True,
                        "origin": "user",
                    })

        if "calendar_entries" in tables:
            entry_cols = {row[1] for row in tp_conn.execute("PRAGMA table_info(calendar_entries)").fetchall()}
            date_col = next((c for c in ("start_datetime", "date", "final_slot") if c in entry_cols), None)
            if date_col:
                for raw in tp_conn.execute("SELECT * FROM calendar_entries").fetchall():
                    row = dict(raw)
                    src_poll_id = row.get("source_poll_id")
                    if isinstance(src_poll_id, int) and src_poll_id in seen_poll_ids:
                        continue
                    start_dt, end_dt = _normalize_tp_slot_pair(
                        row.get(date_col),
                        row.get("time_start"),
                        row.get("time_end") or row.get("end_datetime"),
                    )
                    if not start_dt:
                        continue
                    entry_id = row.get("id")
                    if isinstance(entry_id, int):
                        seen_entry_ids.add(entry_id)
                    if not _matches_calendar_date(start_dt, view, date_str):
                        continue
                    events.append({
                        "id": f"tp_entry_{entry_id if entry_id is not None else len(events) + 1}",
                        "title": str(row.get("title") or "TerminPilot-Kalendereintrag").strip(),
                        "event_type": "terminpilot",
                        "calendar_id": "terminpilot",
                        "start_datetime": start_dt,
                        "end_datetime": end_dt,
                        "location": str(row.get("location") or "").strip(),
                        "description": f"Read-Through aus TerminPilot ({row.get('source') or 'calendar'})",
                        "status": "bestaetigt",
                        "read_through": True,
                        "origin": "user",
                    })

        if "bookings" in tables:
            booking_cols = {row[1] for row in tp_conn.execute("PRAGMA table_info(bookings)").fetchall()}
            date_col = next((c for c in ("date", "start_datetime", "final_slot") if c in booking_cols), None)
            if date_col:
                for raw in tp_conn.execute("SELECT * FROM bookings").fetchall():
                    row = dict(raw)
                    if "status" in booking_cols:
                        st = str(row.get("status") or "").strip().lower()
                        if st not in _TERMINPILOT_FINAL_STATUSES:
                            continue
                    cal_entry_id = row.get("calendar_entry_id")
                    if isinstance(cal_entry_id, int) and cal_entry_id in seen_entry_ids:
                        continue
                    start_dt, end_dt = _normalize_tp_slot_pair(
                        row.get(date_col),
                        row.get("time_start"),
                        row.get("time_end") or row.get("end_datetime"),
                    )
                    if not start_dt or not _matches_calendar_date(start_dt, view, date_str):
                        continue
                    bk_id = row.get("id")
                    title = str(row.get("title") or "").strip()
                    if not title:
                        booker = str(row.get("booker_name") or "").strip()
                        title = f"Buchung: {booker}" if booker else "TerminPilot Buchung"
                    events.append({
                        "id": f"tp_booking_{bk_id if bk_id is not None else len(events) + 1}",
                        "title": title,
                        "event_type": "terminpilot",
                        "calendar_id": "terminpilot",
                        "start_datetime": start_dt,
                        "end_datetime": end_dt,
                        "location": str(row.get("location") or "").strip(),
                        "description": str(row.get("notes") or "Bestätigte TerminPilot-Buchung"),
                        "status": "bestaetigt",
                        "read_through": True,
                        "origin": "user",
                    })
    except (sqlite3.Error, OSError, ValueError):
        return events
    finally:
        tp_conn.close()
    return events


def _collect_readthrough_calendar_events(
    conn: sqlite3.Connection,
    *,
    view: str,
    date_str: Optional[str],
    include_routines: bool,
    silo_filter: Optional[set[str]],
) -> List[Dict[str, Any]]:
    """Read-through domain calendar entries without duplicating source tables."""
    extra: List[Dict[str, Any]] = []
    if include_routines and (silo_filter is None or "routinen" in silo_filter):
        try:
            r_rows = conn.execute(
                "SELECT id, name, frequency, category, next_due FROM household_routines "
                "WHERE is_active = 1 AND next_due IS NOT NULL AND TRIM(next_due) != ''"
            ).fetchall()
            for r in r_rows:
                if not _matches_calendar_date(r["next_due"], view, date_str):
                    continue
                extra.append({
                    "id": f"routine_{r['id']}",
                    "title": r["name"],
                    "event_type": "routine",
                    "calendar_id": "routinen",
                    "start_datetime": r["next_due"],
                    "end_datetime": None,
                    "location": r["category"],
                    "description": f"Lebensroutine: {r['frequency']} ({r['category']})",
                    "status": "aktiv",
                    "is_recurring": 1,
                    "recurrence_rule": r["frequency"],
                    "is_routine": True,
                    "read_through": True,
                    "origin": "system",
                })
        except Exception:
            pass

    if silo_filter is None or "finanzen" in silo_filter:
        try:
            f_rows = conn.execute(
                "SELECT id, provider_name, betrag_monatlich, zahlungsintervall, naechste_zahlung "
                "FROM financial_subscriptions WHERE aktiv = 1 AND naechste_zahlung IS NOT NULL AND TRIM(naechste_zahlung) != ''"
            ).fetchall()
            for r in f_rows:
                if not _matches_calendar_date(r["naechste_zahlung"], view, date_str):
                    continue
                amt = f" ({r['betrag_monatlich']:.2f} €)" if isinstance(r["betrag_monatlich"], (int, float)) else ""
                extra.append({
                    "id": f"fin_{r['id']}",
                    "title": f"Zahlung: {r['provider_name']}{amt}",
                    "event_type": "finanzen",
                    "calendar_id": "finanzen",
                    "start_datetime": r["naechste_zahlung"],
                    "end_datetime": None,
                    "location": r["zahlungsintervall"] or "",
                    "description": "Automatischer Read-Through aus financial_subscriptions",
                    "status": "geplant",
                    "read_through": True,
                    "origin": "system",
                })
        except Exception:
            pass

    if silo_filter is None or "gesundheit" in silo_filter:
        try:
            h_rows = conn.execute(
                "SELECT id, title, appointment_date, doctor_name, location, notes FROM health_appointments "
                "WHERE appointment_date IS NOT NULL AND TRIM(appointment_date) != ''"
            ).fetchall()
            for r in h_rows:
                if not _matches_calendar_date(r["appointment_date"], view, date_str):
                    continue
                extra.append({
                    "id": f"health_{r['id']}",
                    "title": r["title"] or r["doctor_name"] or "Arzttermin",
                    "event_type": "gesundheit",
                    "calendar_id": "gesundheit",
                    "start_datetime": r["appointment_date"],
                    "end_datetime": None,
                    "location": r["location"] or r["doctor_name"] or "",
                    "description": r["notes"] or "",
                    "status": "geplant",
                    "read_through": True,
                    "origin": "user",
                })
        except Exception:
            pass

    if silo_filter is None or "geburtstage_privat" in silo_filter or "geburtstage_beruflich" in silo_filter:
        try:
            c_rows = conn.execute(
                "SELECT id, name, birthday, category FROM assistant_contacts "
                "WHERE birthday IS NOT NULL AND TRIM(birthday) != ''"
            ).fetchall()
            target_year = int(date_str[:4]) if date_str and len(date_str) >= 4 and date_str[:4].isdigit() else datetime.now().year
            for r in c_rows:
                bday = str(r["birthday"]).strip()
                md = bday[5:10] if len(bday) >= 10 and bday[4] == "-" else None
                if not md:
                    continue
                occ = f"{target_year:04d}-{md} 09:00:00"
                cat = str(r["category"] or "").lower()
                silo = "geburtstage_beruflich" if any(k in cat for k in ("arbeit", "beruf", "work", "business", "kunde")) else "geburtstage_privat"
                if silo_filter is not None and silo not in silo_filter:
                    continue
                if not _matches_calendar_date(occ, view, date_str):
                    continue
                extra.append({
                    "id": f"bday_{r['id']}",
                    "title": f"Geburtstag: {r['name']}",
                    "event_type": "geburtstag",
                    "calendar_id": silo,
                    "start_datetime": occ,
                    "end_datetime": None,
                    "location": "",
                    "description": f"Geburtstag aus Kontakten ({bday})",
                    "status": "geplant",
                    "is_recurring": 1,
                    "recurrence_rule": "jaehrlich",
                    "read_through": True,
                    "origin": "user",
                })
        except Exception:
            pass

    extra.extend(
        _collect_terminpilot_readthrough_events(
            view=view,
            date_str=date_str,
            silo_filter=silo_filter,
        )
    )
    return extra


@router.get("/calendar/profiles")
async def get_calendar_profiles():
    """Liefert die konfigurierten Kalender-Silos/-Profile inkl. Live-Terminzählung (PB-12)."""
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        counts: Dict[str, int] = {p["id"]: 0 for p in _CALENDAR_DEFAULT_PROFILES}
        try:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(assistant_calendar)").fetchall()}
            if "calendar_id" in cols:
                for row in conn.execute("SELECT COALESCE(NULLIF(TRIM(calendar_id), ''), 'user') AS cid, COUNT(*) AS cnt FROM assistant_calendar GROUP BY cid").fetchall():
                    counts[str(row["cid"])] = counts.get(str(row["cid"]), 0) + int(row["cnt"])
            else:
                cnt = conn.execute("SELECT COUNT(*) FROM assistant_calendar").fetchone()[0]
                counts["user"] += int(cnt)
        except Exception:
            pass
        for ev in _collect_readthrough_calendar_events(conn, view="list", date_str=None, include_routines=True, silo_filter=None):
            cid = str(ev.get("calendar_id") or "user")
            counts[cid] = counts.get(cid, 0) + 1

        profiles = [
            {**p, "count": counts.get(p["id"], 0)}
            for p in _CALENDAR_DEFAULT_PROFILES
        ]
        known_ids = {p["id"] for p in _CALENDAR_DEFAULT_PROFILES}
        for custom_id, cnt in sorted(counts.items()):
            if custom_id not in known_ids and cnt > 0:
                profiles.append({"id": custom_id, "name": custom_id, "color": "#64748b", "category": "custom", "count": cnt})
        return {"schema": "bach.calendar-profiles.v1", "profiles": profiles, "total_events": sum(counts.values())}
    finally:
        conn.close()


@router.get("/calendar/events")
async def get_calendar_events(
    view: Annotated[str, Query(description="day|week|month|year|list")] = "month",
    date: Annotated[Optional[str], Query(description="ISO-Datum YYYY-MM-DD")] = None,
    include_routines: Annotated[bool, Query(description="Fällige Haushalts-/Lebensroutinen einblenden")] = True,
    origin: Annotated[Optional[str], Query(description="all|system|user|without_system|unknown")] = "all",
    calendars: Annotated[Optional[str], Query(description="all oder kommaseparierte Kalender-Silos")] = "all",
):
    """Liefert Termine aus assistant_calendar und Read-Through-Silos (Routinen, Finanzen, Gesundheit, Geburtstage)."""
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    silo_filter = _parse_calendar_filter(calendars)
    try:
        # Legacy databases may lack event_origin / calendar_id. Reading never migrates them.
        query = "SELECT * FROM assistant_calendar WHERE 1=1"
        params: List[Any] = []

        if date:
            if view == "day":
                query += " AND start_datetime BETWEEN ? AND ?"
                params.extend([f"{date} 00:00:00", f"{date} 23:59:59"])
            elif view == "week":
                try:
                    selected = datetime.strptime(date, "%Y-%m-%d")
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail="Ungültiges Kalenderdatum") from exc
                monday = selected - timedelta(days=selected.weekday())
                next_monday = monday + timedelta(days=7)
                query += " AND start_datetime >= ? AND start_datetime < ?"
                params.extend([monday.strftime("%Y-%m-%d 00:00:00"), next_monday.strftime("%Y-%m-%d 00:00:00")])
            elif view == "month" and len(date) >= 7:
                month_prefix = date[:7]
                query += " AND start_datetime LIKE ?"
                params.append(f"{month_prefix}%")
            elif view == "year" and len(date) >= 4:
                year_prefix = date[:4]
                query += " AND start_datetime LIKE ?"
                params.append(f"{year_prefix}%")

        query += " ORDER BY start_datetime ASC"
        try:
            rows = conn.execute(query, params).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table: assistant_calendar" not in str(exc):
                raise
            rows = []
        events: List[Dict[str, Any]] = []
        for row in rows:
            event = dict(row)
            event["origin"] = event.get("event_origin") if event.get("event_origin") in {"user", "system"} else "unknown"
            event["calendar_id"] = str(event.get("calendar_id") or "user").strip() or "user"
            if silo_filter is not None and event["calendar_id"].lower() not in silo_filter:
                continue
            events.append(event)

        events.extend(
            _collect_readthrough_calendar_events(
                conn,
                view=view,
                date_str=date,
                include_routines=include_routines,
                silo_filter=silo_filter,
            )
        )

        if origin and origin != "all":
            if origin == "system":
                events = [e for e in events if e.get("origin") == "system"]
            elif origin == "user":
                events = [e for e in events if e.get("origin") == "user"]
            elif origin in ("without_system", "ohne_system", "no_system"):
                events = [e for e in events if e.get("origin") != "system"]
            elif origin == "unknown":
                events = [e for e in events if e.get("origin") == "unknown"]

        events.sort(key=lambda e: str(e.get("start_datetime") or ""))
        return {"events": events, "count": len(events), "view": view, "date": date, "origin": origin, "calendars": calendars}
    finally:
        conn.close()


@router.post("/calendar/events")
async def create_calendar_event(payload: Dict[str, Any] = Body(...)):
    """Erstellt einen neuen Kalender-Termin in assistant_calendar (inkl. optionalem calendar_id-Silo)."""
    title = payload.get("title", "").strip()
    if not title:
        raise HTTPException(status_code=400, detail="Titel erforderlich")
    start_dt = payload.get("start_datetime") or payload.get("start")
    if not start_dt:
        start_dt = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    end_dt = payload.get("end_datetime") or payload.get("end")
    event_type = payload.get("event_type", "termin")
    calendar_id = str(payload.get("calendar_id") or "user").strip().lower()
    if not _VALID_CALENDAR_SILO_RE.fullmatch(calendar_id):
        raise HTTPException(status_code=400, detail="Ungültiges Kalender-Silo")
    location = payload.get("location", "")
    description = payload.get("description", "")
    status = payload.get("status", "geplant")
    reminder = payload.get("reminder_minutes", 15)
    is_recurring = 1 if payload.get("is_recurring") else 0
    recurrence_rule = payload.get("recurrence_rule")

    conn = _get_conn()
    try:
        existing = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'assistant_calendar'").fetchone()
        if existing and "event_origin" not in {row[1] for row in conn.execute("PRAGMA table_info(assistant_calendar)")}:
            raise HTTPException(status_code=503, detail="Kalenderschema benötigt die additive Herkunftsmigration")
        _ensure_calendar_tables(conn)
        cursor = conn.cursor()
        now = datetime.now().isoformat()
        cursor.execute("""
            INSERT INTO assistant_calendar (
                title, event_type, start_datetime, end_datetime, location,
                description, status, reminder_minutes, is_recurring,
                recurrence_rule, created_at, updated_at, event_origin, calendar_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (title, event_type, start_dt, end_dt, location, description, status, reminder, is_recurring, recurrence_rule, now, now, "user", calendar_id))
        new_id = cursor.lastrowid
        conn.commit()
        return {"ok": True, "id": new_id, "title": title, "calendar_id": calendar_id}
    finally:
        conn.close()


@router.post("/calendar/events/{event_id}/{action}")
async def calendar_event_silo_action(event_id: int, action: str, payload: Dict[str, Any] = Body(...)):
    """Silo-Operation auf einem bestehenden Termin: mirror, transfer oder clone (T-20261127-860979068)."""
    if action not in {"mirror", "transfer", "clone"}:
        raise HTTPException(status_code=400, detail="Erlaubte Aktionen: mirror, transfer, clone")
    target_cal = str(payload.get("target_calendar_id") or payload.get("to") or "").strip().lower()
    if not _VALID_CALENDAR_SILO_RE.fullmatch(target_cal):
        raise HTTPException(status_code=400, detail="Ungültiges Ziel-Kalender-Silo")

    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        _ensure_calendar_tables(conn)
        src = conn.execute("SELECT * FROM assistant_calendar WHERE id = ?", (event_id,)).fetchone()
        if not src:
            raise HTTPException(status_code=404, detail="Termin nicht gefunden")
        src_dict = dict(src)
        src_cal = str(src_dict.get("calendar_id") or "user")
        now = datetime.now().isoformat()
        if action == "transfer":
            conn.execute(
                "UPDATE assistant_calendar SET calendar_id = ?, source_calendar_id = ?, link_mode = 'transfer', updated_at = ? WHERE id = ?",
                (target_cal, src_cal, now, event_id),
            )
            conn.commit()
            return {"ok": True, "action": "transfer", "id": event_id, "source_calendar_id": src_cal, "calendar_id": target_cal}

        cur = conn.execute(
            """
            INSERT INTO assistant_calendar (
                title, event_type, start_datetime, end_datetime, location,
                description, attendees, status, reminder_minutes, is_recurring,
                recurrence_rule, external_id, created_at, updated_at, event_origin,
                calendar_id, source_calendar_id, source_event_id, link_mode
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                src_dict["title"], src_dict["event_type"], src_dict["start_datetime"], src_dict["end_datetime"],
                src_dict["location"], src_dict["description"], src_dict.get("attendees"), src_dict["status"],
                src_dict["reminder_minutes"], src_dict["is_recurring"], src_dict["recurrence_rule"],
                src_dict.get("external_id"), now, now, src_dict.get("event_origin") or "user",
                target_cal, src_cal, event_id if action == "mirror" else None, action,
            ),
        )
        new_id = cur.lastrowid
        conn.commit()
        return {"ok": True, "action": action, "id": new_id, "source_event_id": event_id, "source_calendar_id": src_cal, "calendar_id": target_cal}
    finally:
        conn.close()


@router.get("/calendar/export")
async def export_calendar_report(
    view: Annotated[str, Query(description="day|week|month|year|list")] = "month",
    date: Annotated[Optional[str], Query(description="ISO-Datum YYYY-MM-DD")] = None,
    calendars: Annotated[Optional[str], Query(description="all oder kommaseparierte Silos")] = "all",
    format: Annotated[str, Query(description="html|md|txt|ics|pdf")] = "html",
):
    """Exportiert den gewählten Kalender-Ausschnitt als druckreifes HTML-Blatt, PDF, Markdown, Text oder ICS."""
    from html import escape as html_escape

    fmt = format.strip().lower()
    if fmt not in {"html", "md", "txt", "ics", "pdf"}:
        raise HTTPException(status_code=400, detail="Erlaubte Exportformate: html, md, txt, ics, pdf")

    data = await get_calendar_events(view=view, date=date, include_routines=True, origin="all", calendars=calendars)
    events = data.get("events", [])
    heading = f"OCEAN Kalender-Auszug ({view}, {date or 'alle'}, Silos: {calendars or 'all'})"

    if fmt == "pdf":
        from .pdf_export import render_calendar_pdf

        pdf_bytes = render_calendar_pdf(
            view=view,
            title=heading,
            date_str=date,
            events=events,
            profiles=_CALENDAR_DEFAULT_PROFILES,
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="kalender-export.pdf"'},
        )

    if fmt == "md":
        lines = [f"# {heading}", "", f"Anzahl Termine: **{len(events)}**", ""]
        if not events:
            lines.append("_Keine Termine im gewählten Zeitraum._")
        else:
            lines.append("| Datum / Zeit | Silo | Titel | Ort |")
            lines.append("|---|---|---|---|")
            for ev in events:
                lines.append(f"| {ev.get('start_datetime') or ''} | `{ev.get('calendar_id') or 'user'}` | {ev.get('title') or ''} | {ev.get('location') or ''} |")
        return Response(content="\n".join(lines) + "\n", media_type="text/markdown; charset=utf-8")

    if fmt == "txt":
        lines = [heading, "=" * len(heading), f"Anzahl Termine: {len(events)}", ""]
        for ev in events:
            lines.append(f"- [{ev.get('calendar_id') or 'user'}] {ev.get('start_datetime') or ''} | {ev.get('title') or ''}" + (f" ({ev['location']})" if ev.get("location") else ""))
        if not events:
            lines.append("Keine Termine im gewählten Zeitraum.")
        return Response(content="\n".join(lines) + "\n", media_type="text/plain; charset=utf-8")

    if fmt == "ics":
        ics = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//ELLMOS OCEAN//Calendar Export//DE"]
        for idx, ev in enumerate(events, 1):
            raw_dt = str(ev.get("start_datetime") or "").replace("-", "").replace(":", "").replace(" ", "T")
            dtstart = raw_dt[:15] if len(raw_dt) >= 15 else (raw_dt[:8] + "T090000" if len(raw_dt) >= 8 else "20260101T090000")
            summary = str(ev.get("title") or "Termin").replace("\n", " ").replace(",", "\\,")
            cal_silo = str(ev.get("calendar_id") or "user")
            ics.extend([
                "BEGIN:VEVENT",
                f"UID:ocean-{ev.get('id', idx)}@ellmos.local",
                f"DTSTART:{dtstart}",
                f"SUMMARY:{summary}",
                f"CATEGORIES:{cal_silo}",
                "END:VEVENT",
            ])
        ics.append("END:VCALENDAR")
        return Response(content="\r\n".join(ics) + "\r\n", media_type="text/calendar; charset=utf-8")

    rows_html = "".join(
        f"<tr><td>{html_escape(str(ev.get('start_datetime') or ''))}</td>"
        f"<td><span class='silo'>{html_escape(str(ev.get('calendar_id') or 'user'))}</span></td>"
        f"<td><strong>{html_escape(str(ev.get('title') or ''))}</strong></td>"
        f"<td>{html_escape(str(ev.get('location') or ''))}</td></tr>"
        for ev in events
    ) or "<tr><td colspan='4'>Keine Termine im gewählten Zeitraum.</td></tr>"
    html_doc = (
        "<!doctype html><html lang='de'><head><meta charset='utf-8'>"
        f"<title>{html_escape(heading)}</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:2rem;color:#0f172a;}h1{font-size:1.3rem;}"
        "table{width:100%;border-collapse:collapse;margin-top:1rem;}th,td{border:1px solid #cbd5e1;padding:0.5rem;text-align:left;font-size:0.9rem;}"
        "th{background:#f1f5f9;}.silo{display:inline-block;padding:0.1rem 0.45rem;border-radius:999px;background:#e0f2fe;color:#0369a1;font-size:0.78rem;}"
        "@media print{body{margin:0.5rem;}}</style></head><body>"
        f"<h1>{html_escape(heading)}</h1><p>Termine gesamt: <strong>{len(events)}</strong></p>"
        f"<table><thead><tr><th>Datum / Zeit</th><th>Silo</th><th>Titel</th><th>Ort</th></tr></thead><tbody>{rows_html}</tbody></table>"
        "</body></html>"
    )
    return Response(content=html_doc, media_type="text/html; charset=utf-8")


@router.delete("/calendar/events/{event_id}")
async def delete_calendar_event(event_id: int):
    """Löscht einen Kalendertermin."""
    conn = _get_conn()
    try:
        _ensure_calendar_tables(conn)
        conn.execute("DELETE FROM assistant_calendar WHERE id = ?", (event_id,))
        conn.commit()
        return {"ok": True, "deleted_id": event_id}
    finally:
        conn.close()


# ═══════════════════════════════════════════════════════════════
# 9b. AGENDA (PERSÖNLICHE / GEMEINSAME AGENDA & EXPORT)
# ═══════════════════════════════════════════════════════════════

_AGENDA_HORIZONS = ["short", "mid", "long"]
_AGENDA_HORIZON_ALIASES: Dict[str, str] = {
    "short": "short",
    "kurz": "short",
    "kurzfristig": "short",
    "mid": "mid",
    "medium": "mid",
    "mittel": "mid",
    "mittelfristig": "mid",
    "long": "long",
    "lang": "long",
    "langfristig": "long",
}
_PRIORITY_WEIGHT_MAP: Dict[str, int] = {
    "p1": 95,
    "critical": 90,
    "hoch": 80,
    "p2": 75,
    "high": 75,
    "p3": 50,
    "medium": 50,
    "mittel": 50,
    "p4": 25,
    "low": 25,
    "niedrig": 25,
}
_AGENDA_DONE_STATUSES = frozenset({"done", "completed", "erledigt", "closed"})


def _agenda_file_candidates() -> List[Path]:
    cands: List[Path] = []
    env_file = (os.environ.get("BACH_AGENDA_FILE") or "").strip()
    if env_file:
        cands.append(Path(env_file).expanduser())
    for data_dir in _bach_data_dir_candidates():
        cands.append(data_dir / "agenda.json")
    cands.append(Path.home() / ".agenda" / "agenda.json")
    seen: set[Path] = set()
    unique: List[Path] = []
    for cand in cands:
        try:
            key = cand.resolve()
        except OSError:
            key = cand
        if key not in seen:
            seen.add(key)
            unique.append(cand)
    return unique


def _weight_to_priority(weight: int) -> str:
    if weight >= 85:
        return "P1"
    if weight >= 65:
        return "P2"
    if weight >= 40:
        return "P3"
    return "P4"


def _parse_agenda_anchor_date(raw: Optional[str]) -> Optional[date]:
    if not raw:
        return None
    s = str(raw).strip()
    if not s or s.lower() == "ongoing" or s.endswith("+"):
        return None
    if ".." in s:
        s = s.split("..", 1)[1].strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
    if re.fullmatch(r"\d{4}-\d{2}", s):
        y, m = int(s[:4]), int(s[5:7])
        if 1 <= m <= 12:
            import calendar as pycal
            return date(y, m, pycal.monthrange(y, m)[1])
    q_match = re.fullmatch(r"(\d{4})-Q([1-4])", s, flags=re.IGNORECASE)
    if q_match:
        y, q = int(q_match.group(1)), int(q_match.group(2))
        m = q * 3
        import calendar as pycal
        return date(y, m, pycal.monthrange(y, m)[1])
    h_match = re.fullmatch(r"(\d{4})-H([12])", s, flags=re.IGNORECASE)
    if h_match:
        y, h = int(h_match.group(1)), int(h_match.group(2))
        return date(y, 6, 30) if h == 1 else date(y, 12, 31)
    if re.fullmatch(r"\d{4}", s):
        return date(int(s), 12, 31)
    return None


def _infer_agenda_horizon(
    raw_horizon: Any,
    timeframe: Any,
    deadline_val: Any,
    weight: int,
    *,
    today: Optional[date] = None,
) -> str:
    if isinstance(raw_horizon, str) and raw_horizon.strip():
        mapped = _AGENDA_HORIZON_ALIASES.get(raw_horizon.strip().lower())
        if mapped:
            return mapped
    tf_str = str(timeframe or "").strip()
    dl_str = str(deadline_val or "").strip()
    if tf_str.lower() == "ongoing" or tf_str.endswith("+"):
        return "long"
    ref = today or datetime.now(timezone.utc).date()
    anchor = _parse_agenda_anchor_date(dl_str) or _parse_agenda_anchor_date(tf_str)
    if anchor is not None:
        delta = (anchor - ref).days
        if delta <= 30:
            return "short"
        if delta <= 180:
            return "mid"
        return "long"
    if weight >= 80:
        return "short"
    if weight >= 40:
        return "mid"
    return "long"


def _normalize_agenda_weight(raw_weight: Any, raw_priority: Any) -> int:
    if isinstance(raw_weight, (int, float)) and not isinstance(raw_weight, bool):
        return max(1, min(100, int(round(raw_weight))))
    if isinstance(raw_weight, str) and raw_weight.strip().isdigit():
        return max(1, min(100, int(raw_weight.strip())))
    if isinstance(raw_priority, str) and raw_priority.strip():
        p_clean = raw_priority.strip().lower()
        if p_clean in _PRIORITY_WEIGHT_MAP:
            return _PRIORITY_WEIGHT_MAP[p_clean]
    return 50


def _normalize_agenda_item(raw: Dict[str, Any], index: int, *, default_deadline: Optional[str] = None) -> Optional[Dict[str, Any]]:
    title = str(raw.get("title") or raw.get("text") or raw.get("name") or "").strip()
    if not title:
        return None
    raw_prio = raw.get("priority")
    weight = _normalize_agenda_weight(raw.get("weight"), raw_prio)
    priority = str(raw_prio).strip() if raw_prio not in (None, "") else _weight_to_priority(weight)
    status = str(raw.get("status") or "pending").strip().lower() or "pending"
    raw_progress = raw.get("progress")
    if isinstance(raw_progress, (int, float)) and not isinstance(raw_progress, bool):
        progress = max(0, min(100, int(round(raw_progress))))
    elif status in _AGENDA_DONE_STATUSES:
        progress = 100
    elif status == "in_progress":
        progress = 50
    else:
        progress = 0
    timeframe = raw.get("timeframe")
    deadline_val = raw.get("deadline") or raw.get("due_date") or raw.get("target_date") or timeframe or default_deadline
    deadline_str = str(deadline_val).strip() if deadline_val not in (None, "") else None
    horizon = _infer_agenda_horizon(raw.get("horizon"), timeframe, deadline_str, weight)
    category = str(raw.get("category") or "agenda").strip() or "agenda"
    item_id = str(raw.get("id") or f"A{index}").strip()
    return {
        "id": item_id,
        "title": title,
        "weight": weight,
        "priority": priority,
        "horizon": horizon,
        "status": status,
        "progress": progress,
        "category": category,
        "deadline": deadline_str,
    }


def _load_agenda_from_json() -> Optional[Dict[str, Any]]:
    for cand in _agenda_file_candidates():
        if not _is_usable_local_file(cand, max_bytes=2_000_000):
            continue
        try:
            payload = json.loads(cand.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError, json.JSONDecodeError):
            continue
        raw_items: Optional[List[Any]] = None
        updated_at: Optional[str] = None
        default_deadline: Optional[str] = None
        if isinstance(payload, dict):
            if isinstance(payload.get("items"), list):
                raw_items = payload["items"]
            if payload.get("updated_at") not in (None, ""):
                updated_at = str(payload["updated_at"])
            if payload.get("deadline") not in (None, ""):
                default_deadline = str(payload["deadline"])
        elif isinstance(payload, list):
            raw_items = payload
        if raw_items is None:
            continue
        if updated_at is None:
            try:
                updated_at = datetime.fromtimestamp(cand.stat().st_mtime, tz=timezone.utc).isoformat()
            except OSError:
                updated_at = None
        items: List[Dict[str, Any]] = []
        for idx, entry in enumerate(raw_items, start=1):
            if not isinstance(entry, dict):
                continue
            normalized = _normalize_agenda_item(entry, idx, default_deadline=default_deadline)
            if normalized is not None:
                items.append(normalized)
        return {"available": True, "source": "agenda_json", "updated_at": updated_at, "items": items}
    return None


def _load_agenda_from_bach_db() -> Dict[str, Any]:
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    items: List[Dict[str, Any]] = []
    timestamps: List[str] = []
    try:
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "selfmgmt_career_goals" in tables:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(selfmgmt_career_goals)").fetchall()}
            order_col = "target_date IS NULL, target_date ASC, id ASC" if "target_date" in cols else "id ASC"
            for raw in conn.execute(f"SELECT * FROM selfmgmt_career_goals ORDER BY {order_col}").fetchall():
                row = dict(raw)
                st = str(row.get("status") or "active").strip().lower()
                if st in _AGENDA_DONE_STATUSES or st in {"cancelled", "archived"}:
                    continue
                norm = _normalize_agenda_item(
                    {
                        "id": f"goal_{row.get('id')}",
                        "title": row.get("title"),
                        "weight": row.get("weight", 80),
                        "priority": row.get("priority") or "P2",
                        "horizon": row.get("horizon"),
                        "status": st,
                        "progress": row.get("progress"),
                        "category": row.get("category") or "ziele",
                        "deadline": row.get("target_date"),
                    },
                    len(items) + 1,
                )
                if norm is not None:
                    items.append(norm)
                for ts_col in ("updated_at", "created_at"):
                    if row.get(ts_col):
                        timestamps.append(str(row[ts_col]))

        if "tasks" in tables:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
            for raw in conn.execute("SELECT * FROM tasks ORDER BY id ASC LIMIT 200").fetchall():
                row = dict(raw)
                st = str(row.get("status") or "pending").strip().lower()
                if st not in {"pending", "open", "in_progress"}:
                    continue
                norm = _normalize_agenda_item(
                    {
                        "id": f"task_{row.get('id')}",
                        "title": row.get("title"),
                        "weight": row.get("weight"),
                        "priority": row.get("priority") or "P3",
                        "horizon": row.get("horizon"),
                        "status": st,
                        "progress": row.get("progress"),
                        "category": row.get("category") or "tasks",
                        "deadline": row.get("due_date") if "due_date" in cols else None,
                    },
                    len(items) + 1,
                )
                if norm is not None:
                    items.append(norm)
                for ts_col in ("updated_at", "created_at"):
                    if row.get(ts_col):
                        timestamps.append(str(row[ts_col]))
    except sqlite3.Error:
        pass
    finally:
        conn.close()

    if not items:
        return {"available": False, "source": "empty", "updated_at": None, "items": []}
    latest_ts = max(timestamps) if timestamps else None
    return {"available": True, "source": "bach_tasks", "updated_at": latest_ts, "items": items}


def _resolve_agenda_payload(horizon: str) -> Dict[str, Any]:
    horizon_norm = (horizon or "all").strip().lower()
    if horizon_norm not in {"all", "short", "mid", "long"}:
        raise HTTPException(status_code=400, detail="Erlaubte Horizonte: all, short, mid, long")

    loaded = _load_agenda_from_json()
    if loaded is None:
        loaded = _load_agenda_from_bach_db()

    items = list(loaded["items"])
    if horizon_norm != "all":
        items = [it for it in items if it.get("horizon") == horizon_norm]

    items.sort(
        key=lambda it: (
            1 if str(it.get("status") or "").lower() in _AGENDA_DONE_STATUSES else 0,
            -int(it.get("weight") or 50),
            str(it.get("deadline") or "9999-12-31"),
            str(it.get("id") or ""),
        )
    )
    return {
        "available": bool(loaded["available"]),
        "source": loaded["source"],
        "updated_at": loaded["updated_at"],
        "horizons": list(_AGENDA_HORIZONS),
        "items": items,
        "count": len(items),
    }


@router.get("/agenda")
async def get_agenda(
    horizon: Annotated[str, Query(description="all|short|mid|long")] = "all",
):
    """Liefert die gemeinsame Agenda (agenda.json oder offene BACH-Ziele/-Tasks) nach Horizonten."""
    return await asyncio.to_thread(_resolve_agenda_payload, horizon)


@router.get("/agenda/export")
async def export_agenda(
    format: Annotated[str, Query(description="pdf|html|md|txt")] = "md",
    horizon: Annotated[str, Query(description="all|short|mid|long")] = "all",
):
    """Exportiert die gefilterte Agenda als PDF, XSS-sicheres HTML, Markdown oder Klartext."""
    from html import escape as html_escape

    fmt = (format or "md").strip().lower()
    if fmt not in {"pdf", "html", "md", "txt"}:
        raise HTTPException(status_code=400, detail="Erlaubte Exportformate: pdf, html, md, txt")

    data = await asyncio.to_thread(_resolve_agenda_payload, horizon)
    items = data["items"]
    horizon_norm = (horizon or "all").strip().lower()
    heading = f"OCEAN Agenda ({horizon_norm}, Quelle: {data['source']})"

    if fmt == "pdf":
        from .pdf_export import render_agenda_pdf

        pdf_bytes = render_agenda_pdf(
            title=heading,
            horizon=horizon_norm,
            source=str(data["source"]),
            updated_at=data["updated_at"],
            items=items,
        )
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": 'attachment; filename="agenda-export.pdf"'},
        )

    if fmt == "md":
        lines = [
            f"# {heading}",
            "",
            f"Verfügbar: **{'ja' if data['available'] else 'nein'}** | Anzahl: **{len(items)}**"
            + (f" | Stand: `{data['updated_at']}`" if data["updated_at"] else ""),
            "",
        ]
        if not items:
            lines.append("_Keine Agenda-Punkte im gewählten Horizont._")
        else:
            lines.append("| ID | Horizont | Prio (Gewicht) | Fortschritt | Status | Kategorie | Frist | Titel |")
            lines.append("|---|---|---|---|---|---|---|---|")
            for it in items:
                lines.append(
                    f"| `{it['id']}` | `{it['horizon']}` | {it['priority']} ({it['weight']}) | "
                    f"{it['progress']}% | `{it['status']}` | {it['category']} | "
                    f"{it['deadline'] or '-'} | {it['title'].replace('|', '/')} |"
                )
        return Response(
            content="\n".join(lines) + "\n",
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="agenda-export.md"'},
        )

    if fmt == "txt":
        lines = [
            heading,
            "=" * len(heading),
            f"Verfügbar: {'ja' if data['available'] else 'nein'} | Anzahl: {len(items)}"
            + (f" | Stand: {data['updated_at']}" if data["updated_at"] else ""),
            "",
        ]
        if not items:
            lines.append("Keine Agenda-Punkte im gewählten Horizont.")
        else:
            for it in items:
                mark = "x" if it["status"] in _AGENDA_DONE_STATUSES else " "
                dl = f" | Frist: {it['deadline']}" if it.get("deadline") else ""
                lines.append(
                    f"[{mark}] {it['id']} ({it['horizon']}, {it['priority']}/w={it['weight']}, "
                    f"{it['progress']}%, {it['category']}{dl}) {it['title']}"
                )
        return Response(
            content="\n".join(lines) + "\n",
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="agenda-export.txt"'},
        )

    esc = html_escape
    rows_html = "".join(
        f"<tr><td><code>{esc(str(it['id']))}</code></td>"
        f"<td><span class='hz hz-{esc(str(it['horizon']))}'>{esc(str(it['horizon']))}</span></td>"
        f"<td>{esc(str(it['priority']))} ({int(it['weight'])})</td>"
        f"<td>{int(it['progress'])}%</td>"
        f"<td>{esc(str(it['status']))}</td>"
        f"<td>{esc(str(it['category']))}</td>"
        f"<td>{esc(str(it['deadline'] or '-'))}</td>"
        f"<td><strong>{esc(str(it['title']))}</strong></td></tr>"
        for it in items
    ) or "<tr><td colspan='8'>Keine Agenda-Punkte im gewählten Horizont.</td></tr>"
    updated_block = f" | Stand: <code>{esc(str(data['updated_at']))}</code>" if data["updated_at"] else ""
    html_doc = (
        "<!doctype html><html lang='de'><head><meta charset='utf-8'>"
        f"<title>{esc(heading)}</title>"
        "<style>body{font-family:system-ui,sans-serif;margin:2rem;color:#0f172a;}"
        "h1{font-size:1.3rem;}table{width:100%;border-collapse:collapse;margin-top:1rem;}"
        "th,td{border:1px solid #cbd5e1;padding:0.5rem;text-align:left;font-size:0.88rem;}"
        "th{background:#f1f5f9;}.hz{display:inline-block;padding:0.1rem 0.45rem;border-radius:999px;font-size:0.76rem;background:#e0f2fe;color:#0369a1;}"
        "@media print{body{margin:0.5rem;}}</style></head><body>"
        f"<h1>{esc(heading)}</h1>"
        f"<p>Punkte: <strong>{len(items)}</strong> | Quelle: <code>{esc(str(data['source']))}</code>{updated_block}</p>"
        "<table><thead><tr><th>ID</th><th>Horizont</th><th>Prio</th><th>Fortschritt</th>"
        "<th>Status</th><th>Kategorie</th><th>Frist</th><th>Titel</th></tr></thead>"
        f"<tbody>{rows_html}</tbody></table></body></html>"
    )
    return Response(
        content=html_doc,
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": 'inline; filename="agenda-export.html"'},
    )


# ═══════════════════════════════════════════════════════════════
# 10. CLUSTER COCKPIT: TRITHON, MUSCHELGRUND, SALT & FACKEL
# ═══════════════════════════════════════════════════════════════

@router.get("/system/cluster-cockpit")
async def get_cluster_cockpit():
    """Read-only observations: owner, priority, compute report and capacity."""
    from gui.api.cluster_status import build_cluster_cockpit

    return await asyncio.to_thread(build_cluster_cockpit, Path(BACH_DB))


@router.get("/system/openrouter/status")
async def get_openrouter_status(request: Request):
    """Return credential configuration metadata, never the credential itself."""
    _require_memory_device(request)
    from hub._services.llm.openrouter_catalog import openrouter_credential_status

    credential = openrouter_credential_status()
    return {
        "provider": "openrouter",
        "credential": credential,
        "readiness": "credential_configured" if credential["configured"] else "credential_missing",
        "live_key_validation": "not_checked",
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/system/workers")
async def get_system_workers(request: Request):
    """Return a device-authorized projection of real local worker slots."""
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import WorkerStatusUnavailable, read_worker_status

    try:
        return await asyncio.to_thread(read_worker_status, device_token=device_token)
    except WorkerStatusUnavailable as exc:
        logger.warning("BACH Control-API-Workerstatus nicht verfügbar: %s", exc)
        raise HTTPException(status_code=503, detail="Workerstatus nicht verfügbar") from exc


@router.get("/system/workers/blueprint")
async def get_background_worker_blueprint(request: Request):
    """Return the built-in background-worker recipe and current Core defaults."""
    _require_memory_device(request)
    from .worker_status_adapter import WorkerStatusUnavailable, background_worker_blueprint

    try:
        return await asyncio.to_thread(background_worker_blueprint)
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="Hintergrundworker-Vorlage nicht verfügbar") from exc


@router.get("/system/workers/models")
async def get_worker_models(request: Request, backend: str = Query(..., min_length=1, max_length=32)):
    """Return a current, provider-specific model list without exposing credentials."""
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import (
        WorkerActionRejected,
        WorkerStatusUnavailable,
        worker_model_catalog,
    )

    try:
        return await asyncio.to_thread(worker_model_catalog, backend, device_token=device_token)
    except WorkerActionRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="Modellliste nicht verfügbar") from exc


async def _validated_worker_config(payload: Dict[str, Any], device_token: str) -> Dict[str, Any]:
    from .worker_status_adapter import (
        WorkerActionRejected,
        WorkerStatusUnavailable,
        worker_creation_options,
        worker_model_catalog,
    )

    allowed_fields = {
        "name", "avatar", "symbol", "allowed_tools", "skill_refs", "backend", "model", "max_tool_rounds", "max_model_requests", "mode", "think",
        "pause_after", "pause_minutes", "pause_basis", "type", "ttl_minutes", "task_prompt",
        "include_system_prompt", "allow_tools", "sub_mode", "role_id",
        "multi_role", "max_experts", "expert_models", "task_id",
    }
    if set(payload) - allowed_fields:
        raise HTTPException(status_code=400, detail="Unbekannte Worker-Konfigurationsfelder")

    try:
        creation_options = worker_creation_options()
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="BACH-Rollenliste nicht verfügbar") from exc
    allowed_sub_modes = {item["id"] for item in creation_options["sub_modes"]}
    allowed_expert_roles = {item["id"] for item in creation_options["expert_roles"]}

    name = payload.get("name")
    backend = payload.get("backend")
    model = payload.get("model")
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
        raise HTTPException(status_code=400, detail="Anzeigename fehlt oder ist zu lang")
    if not isinstance(backend, str) or backend not in {"ollama", "ollama-cloud", "openrouter"}:
        raise HTTPException(status_code=400, detail="Provider ist für diese Vorlage nicht freigegeben")
    if not isinstance(model, str) or not model.strip() or len(model) > 180:
        raise HTTPException(status_code=400, detail="Modell-ID fehlt oder ist ungültig")

    def integer(field: str, default: int, minimum: int, maximum: int) -> int:
        value = payload.get(field, default)
        if type(value) is not int or not minimum <= value <= maximum:
            raise HTTPException(status_code=400, detail=f"{field} liegt außerhalb des erlaubten Bereichs")
        return value

    def boolean(field: str, default: bool) -> bool:
        value = payload.get(field, default)
        if not isinstance(value, bool):
            raise HTTPException(status_code=400, detail=f"{field} muss wahr oder falsch sein")
        return value

    sub_mode = payload.get("sub_mode", "hintergrund_worker")
    if not isinstance(sub_mode, str) or sub_mode not in allowed_sub_modes:
        raise HTTPException(status_code=400, detail="Worker-Modus wird von BACH nicht unterstützt")
    role_id = payload.get("role_id", "")
    if not isinstance(role_id, str) or len(role_id) > 80:
        raise HTTPException(status_code=400, detail="Fachrolle ist ungültig")
    multi_role = boolean("multi_role", False)
    if sub_mode == "expert_role":
        if not multi_role and role_id not in allowed_expert_roles:
            raise HTTPException(status_code=400, detail="Fachrolle ist nicht in BACH registriert")
    elif role_id or multi_role:
        raise HTTPException(status_code=400, detail="Fachrollenoptionen gelten nur für Expertenrollen")

    max_experts = integer("max_experts", 3, 1, 10)
    expert_models = payload.get("expert_models", {})
    if (not isinstance(expert_models, dict) or len(expert_models) > 10
            or any(not isinstance(key, str) or not isinstance(value, str)
                   for key, value in expert_models.items())):
        raise HTTPException(status_code=400, detail="Experten-Modellzuordnung ist ungültig")
    if sub_mode != "boss_routing" and expert_models:
        raise HTTPException(status_code=400, detail="Experten-Modellzuordnungen gelten nur für Bossrouting")

    task_id = payload.get("task_id")
    if task_id is not None and (type(task_id) is not int or not 1 <= task_id <= 2_147_483_647):
        raise HTTPException(status_code=400, detail="Task-ID muss eine positive Ganzzahl sein")

    worker_type = payload.get("type", "once")
    if not isinstance(worker_type, str) or worker_type not in {"once", "continuous"}:
        raise HTTPException(status_code=400, detail="Arbeitsmodus muss once oder continuous sein")
    if "max_model_requests" in payload and (
            worker_type != "once" or task_id is None or backend != "ollama"
            or model.lower().endswith(":cloud")):
        raise HTTPException(status_code=400, detail="Modellanfragenbudget benötigt einen lokalen Einmallauf mit fester Task-ID")
    ttl_minutes = integer("ttl_minutes", 0, 0, 1440)
    # Continuous workers may run until a user stops them. A positive TTL is optional.
    task_prompt = payload.get("task_prompt", "")
    if not isinstance(task_prompt, str) or len(task_prompt) > 20000 or "\x00" in task_prompt:
        raise HTTPException(status_code=400, detail="Auftragstext ist ungültig oder zu lang")
    task_prompt = task_prompt.strip()
    if sub_mode == "task_worker" and task_id is None and not task_prompt:
        raise HTTPException(status_code=400, detail="Taskworker benötigen eine Task-ID oder einen Auftragstext")

    mode = payload.get("mode", "full")
    if not isinstance(mode, str) or mode not in {"safe", "full"}:
        raise HTTPException(status_code=400, detail="Modus muss safe oder full sein")

    pause_basis = payload.get("pause_basis", "runs")
    if not isinstance(pause_basis, str) or pause_basis not in {"runs", "tasks"}:
        raise HTTPException(status_code=400, detail="pause_basis muss runs oder tasks sein")

    try:
        catalog = await asyncio.to_thread(worker_model_catalog, backend, device_token=device_token)
    except WorkerActionRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="Modellliste nicht verfügbar") from exc
    if model not in catalog["models"]:
        raise HTTPException(status_code=400, detail="Modell ist im aktuellen Providerkatalog nicht bestätigt")
    for expert_id, expert_model in expert_models.items():
        if expert_id != "default" and expert_id not in allowed_expert_roles:
            raise HTTPException(status_code=400, detail="Experten-Modellzuordnung enthält eine unbekannte Rolle")
        if not expert_model.strip() or len(expert_model) > 180 or expert_model not in catalog["models"]:
            raise HTTPException(status_code=400, detail="Experten-Modell ist im aktuellen Providerkatalog nicht bestätigt")

    from hub._services.chat.slots_config import _validated_core_edits
    appearance = {key: payload[key] for key in ("avatar", "symbol", "allowed_tools", "skill_refs") if key in payload}
    try:
        appearance = _validated_core_edits(appearance) if appearance else {}
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    config: Dict[str, Any] = {
        "name": name.strip(),
        **appearance,
        "sub_mode": sub_mode,
        "role_id": role_id if sub_mode == "expert_role" and not multi_role else "",
        "multi_role": multi_role,
        "max_experts": max_experts,
        "expert_models": expert_models,
        "task_id": task_id,
        "type": worker_type,
        "backend": backend,
        "model": model.strip(),
        "max_tool_rounds": integer("max_tool_rounds", 25, 0, 1000),
        "mode": mode,
        "think": boolean("think", True),
        "allow_tools": boolean("allow_tools", True),
        "include_system_prompt": boolean("include_system_prompt", True),
        "pause_after": integer("pause_after", 5, 0, 100),
        "pause_minutes": integer("pause_minutes", 1, 0, 1440),
        "pause_basis": pause_basis,
        "task_prompt": task_prompt,
    }
    if "max_model_requests" in payload:
        config["max_model_requests"] = integer("max_model_requests", 8, 3, 256)
    if ttl_minutes:
        config["ttl_seconds"] = ttl_minutes * 60

    return config


@router.post("/system/workers")
async def create_system_worker(request: Request, payload: Dict[str, Any] = Body(...)):
    """Create a configured worker profile. Creation always leaves it idle."""
    device_token = _require_memory_device_token(request)
    config = await _validated_worker_config(payload, device_token)
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable, worker_action

    try:
        result = await asyncio.to_thread(
            worker_action, "create", config, device_token=device_token,
        )
        if not isinstance(result.get("worker"), dict):
            raise WorkerStatusUnavailable("Workerprofil-Readback fehlt")
        return result
    except WorkerActionRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="Workerprofil konnte nicht bestätigt werden") from exc


@router.get("/system/workers/{worker_id}/configuration")
async def get_system_worker_configuration(worker_id: str, request: Request):
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable, read_worker_configuration
    try:
        return await asyncio.to_thread(read_worker_configuration, worker_id, device_token=device_token)
    except WorkerActionRejected as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(503, "Worker-Konfiguration nicht verfügbar") from exc


@router.post("/system/workers/{worker_id}/configuration")
async def update_system_worker_configuration(worker_id: str, request: Request, payload: Dict[str, Any] = Body(...)):
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable, update_worker_configuration
    if set(payload) != {"configuration_version", "configuration"} or not isinstance(payload["configuration"], dict):
        raise HTTPException(400, "Worker-Konfiguration und Versionsbeleg erforderlich")
    config = await _validated_worker_config(payload["configuration"], device_token)
    config.pop("type", None)
    config.pop("ttl_seconds", None)
    try:
        return await asyncio.to_thread(update_worker_configuration, worker_id, payload["configuration_version"],
                                       config, device_token=device_token)
    except WorkerActionRejected as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(503, "Worker-Konfiguration konnte nicht bestätigt werden") from exc


@router.post("/system/workers/{worker_id}/start")
async def start_system_worker(worker_id: str, request: Request):
    """Start one profile only after explicit device-authenticated user action."""
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable, start_worker

    try:
        return await asyncio.to_thread(start_worker, worker_id, device_token=device_token)
    except WorkerActionRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="Workerstatus oder Start nicht verfügbar") from exc


@router.post("/system/workers/{worker_id}/handoff")
async def handoff_system_worker(worker_id: str, request: Request):
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable, request_worker_handoff

    try:
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {"generation"}:
            raise HTTPException(status_code=400, detail="Aktuelle Laufgeneration erforderlich")
        return await asyncio.to_thread(request_worker_handoff, worker_id, body["generation"],
                                       device_token=device_token)
    except WorkerActionRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="Kontextübergabe nicht verfügbar") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Ungültige Übergabeanfrage") from exc


@router.post("/system/workers/{worker_id}/decompose")
async def decompose_system_worker(worker_id: str, request: Request):
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable, request_worker_decomposition
    try:
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {"generation", "task_id", "task_version"}:
            raise HTTPException(400, "Aktueller Workerlauf und Task-Inhaltsversion erforderlich")
        return await asyncio.to_thread(request_worker_decomposition, worker_id, body["generation"],
                                       body["task_id"], body["task_version"], device_token=device_token)
    except WorkerActionRejected as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(503, "Zerlegungsanfrage nicht verfügbar") from exc
    except ValueError as exc:
        raise HTTPException(400, "Ungültige Zerlegungsanfrage") from exc


@router.post("/system/workers/{worker_id}/pause")
async def pause_system_worker(worker_id: str, request: Request):
    """Request a confirmed cooperative pause for one live worker."""
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable, worker_action

    try:
        return await asyncio.to_thread(
            worker_action, "pause", {"id": worker_id, "status": "paused"},
            device_token=device_token, timeout=15.0,
        )
    except WorkerActionRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="Workerpause nicht verfügbar") from exc


@router.post("/system/workers/{worker_id}/stop")
async def stop_system_worker(worker_id: str, request: Request):
    """Request a confirmed cooperative stop for one live worker."""
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable, worker_action

    try:
        return await asyncio.to_thread(
            worker_action, "stop", {"id": worker_id},
            device_token=device_token, timeout=15.0,
        )
    except WorkerActionRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="Workerstopp nicht verfügbar") from exc


@router.post("/system/workers/{worker_id}/delete")
async def delete_system_worker_post(worker_id: str, request: Request):
    """Delete a dynamic profile through the existing Control API after user action."""
    return await _delete_system_worker(worker_id, request)


@router.delete("/system/workers/{worker_id}")
async def delete_system_worker(worker_id: str, request: Request):
    """Delete a dynamic profile via DELETE, mirroring the POST delete path."""
    return await _delete_system_worker(worker_id, request)


async def _delete_system_worker(worker_id: str, request: Request):
    """Shared implementation for POST and DELETE worker deletion."""
    device_token = _require_memory_device_token(request)
    from .worker_status_adapter import WorkerActionRejected, WorkerStatusUnavailable, worker_action

    try:
        return await asyncio.to_thread(
            worker_action, "delete", {"id": worker_id}, device_token=device_token,
        )
    except WorkerActionRejected as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkerStatusUnavailable as exc:
        raise HTTPException(status_code=503, detail="Workerprofil konnte nicht entfernt werden") from exc


@router.get("/system/openrouter/models")
async def get_openrouter_models(request: Request):
    """Return only the free router and models listed at zero price."""
    _require_memory_device(request)
    from hub._services.llm.openrouter_catalog import (
        get_openrouter_catalog,
        openrouter_credential_status,
    )

    catalog = await asyncio.to_thread(get_openrouter_catalog)
    return {
        **catalog,
        "provider": "openrouter",
        "credential_configured": openrouter_credential_status()["configured"],
    }


@router.post("/system/fackel")
async def set_fackel_priority(request: Request, payload: Dict[str, Any] = Body(default={})):
    """Set resource priority explicitly; this does not acquire the Fackel."""
    _require_memory_device(request)
    requested = payload.get("preference")
    if requested not in ("compute", "ollama"):
        raise HTTPException(status_code=400, detail="Vorrang muss compute oder ollama sein")
    try:
        from hub.compute_lock import get_fackel_preference, set_fackel_preference

        set_fackel_preference(requested, quelle="gui")
        observed = get_fackel_preference(migrate=False)
        if observed != requested:
            raise RuntimeError("priority_readback_mismatch")
        return {"ok": True, "preference": observed, "ownership_changed": False}
    except Exception:
        logger.exception("Fackel priority persistence/readback failed")
        raise HTTPException(status_code=503, detail="Vorrang konnte nicht bestätigt werden")


_LOCAL_TUNING_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./:-]{0,191}$")


def _ollama_config_path() -> Path:
    return _SYSTEM_ROOT / "data" / "ollama_config.json"


def _installed_local_ollama_models(timeout: float = 1.5) -> set[str]:
    """Best-effort loopback probe of locally installed Ollama model names."""
    import urllib.request

    try:
        req = urllib.request.Request("http://127.0.0.1:11434/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return set()
            payload = json.loads(resp.read(262_144).decode("utf-8", errors="replace"))
    except Exception:
        return set()
    items = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return set()
    names: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("name") or item.get("model") or "").strip()
        if raw and not raw.lower().endswith(":cloud") and _LOCAL_TUNING_MODEL_RE.fullmatch(raw):
            names.add(raw)
    return names


def _build_local_model_tuning_overview() -> Dict[str, Any]:
    from hub._services.llm.model_tuning_resolver import (
        _load_catalog,
        detect_host_ram_gib,
        resolve_effective_num_ctx,
    )

    cfg_path = _ollama_config_path()
    reserve_policy = None
    try:
        from hub._services.chat.local_resource_reserve import read_policy

        reserve_policy, _ = read_policy()
    except Exception:
        reserve_policy = None

    host_ram = detect_host_ram_gib()
    catalog, catalog_origin = _load_catalog()
    installed = _installed_local_ollama_models()

    manual_models: set[str] = set()
    if cfg_path.is_file():
        try:
            raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("models"), dict):
                manual_models = {
                    str(k) for k, v in raw_cfg["models"].items()
                    if isinstance(v, dict) and v.get("num_ctx") is not None
                }
        except (OSError, ValueError):
            manual_models = set()

    model_ids: list[str] = []
    seen: set[str] = set()
    notes_by_model: dict[str, str] = {}
    for entry in catalog.get("models") or []:
        mid = str(entry.get("model_id") or "").strip()
        if mid and mid not in seen:
            seen.add(mid)
            model_ids.append(mid)
            tiers = sorted(entry.get("ram_tiers") or [], key=lambda t: float(t.get("min_ram_gib", 0)))
            chosen = tiers[0] if tiers else {}
            for t in tiers:
                if host_ram + 0.5 >= float(t.get("min_ram_gib", 0)):
                    chosen = t
            if chosen.get("notes"):
                notes_by_model[mid] = str(chosen["notes"])
    for mid in sorted(installed | manual_models):
        if mid not in seen:
            seen.add(mid)
            model_ids.append(mid)

    models_out: list[dict[str, Any]] = []
    for mid in model_ids:
        resolved = resolve_effective_num_ctx(
            mid,
            ollama_config_path=cfg_path,
            reserve_policy=reserve_policy,
            host_ram_gib=host_ram,
        )
        alt = mid if ":" in mid else f"{mid}:latest"
        models_out.append(
            {
                **resolved,
                "installed": mid in installed or alt in installed,
                "has_manual_override": mid in manual_models or alt in manual_models,
                "notes": notes_by_model.get(mid, ""),
            }
        )

    return {
        "schema": "bach.model-tuning-overview.v1",
        "ok": True,
        "host_ram_gib": round(host_ram, 2),
        "catalog_origin": catalog_origin,
        "models": models_out,
    }


@router.get("/system/models/tuning")
async def get_local_model_tuning(request: Request):
    """Return hardware-/RAM-coupled default profiles & active num_ctx settings (#2972 / #4445)."""
    _require_memory_device(request)
    return await asyncio.to_thread(_build_local_model_tuning_overview)


@router.put("/system/models/tuning")
async def update_local_model_tuning(request: Request, payload: Dict[str, Any] = Body(default={})):
    """Save or reset a local model's `num_ctx` across config and reserve budget (#2972 / #4445)."""
    _require_memory_device(request)
    model = str(payload.get("model") or "").strip()
    if not model or not _LOCAL_TUNING_MODEL_RE.fullmatch(model) or model.lower().endswith(":cloud"):
        raise HTTPException(status_code=400, detail="Ungültiger lokaler Modellname")

    reset_to_default = payload.get("reset_to_default", False)
    if not isinstance(reset_to_default, bool):
        raise HTTPException(status_code=400, detail="reset_to_default muss true oder false sein")

    from hub._services.llm.model_tuning_resolver import (
        apply_model_num_ctx_change,
        resolve_effective_num_ctx,
        validate_num_ctx,
    )

    cfg_path = _ollama_config_path()
    reserve_path = None
    try:
        from hub._services.chat.local_resource_reserve import policy_path

        cand = policy_path()
        if cand.is_file():
            reserve_path = cand
    except Exception:
        reserve_path = None

    reserve_synced = False

    if reset_to_default:
        if cfg_path.is_file():
            try:
                raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw_cfg = {}
            models = raw_cfg.get("models") if isinstance(raw_cfg, dict) else None
            model_settings = models.get(model) if isinstance(models, dict) else None
            if isinstance(model_settings, dict) and "num_ctx" in model_settings:
                del model_settings["num_ctx"]
                if not model_settings:
                    del models[model]
                cfg_path.write_text(
                    json.dumps(raw_cfg, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8",
                )
        default_profile = resolve_effective_num_ctx(model)
        if reserve_path is not None and reserve_path.is_file():
            try:
                raw_reserve = json.loads(reserve_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw_reserve = None
            if isinstance(raw_reserve, dict) and isinstance(raw_reserve.get("models"), dict):
                r_entry = raw_reserve["models"].get(model)
                if isinstance(r_entry, dict) and r_entry.get("num_ctx") != default_profile["num_ctx_safe"]:
                    r_entry["num_ctx"] = default_profile["num_ctx_safe"]
                    reserve_path.write_text(
                        json.dumps(raw_reserve, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8",
                    )
                    reserve_synced = True
    else:
        raw_ctx = payload.get("num_ctx")
        try:
            validated_ctx = validate_num_ctx(raw_ctx)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        receipt = apply_model_num_ctx_change(
            model,
            validated_ctx,
            ollama_config_path=cfg_path,
            reserve_policy_path=reserve_path,
        )
        reserve_synced = bool(receipt.get("reserve_policy_synced"))

    reserve_policy = None
    try:
        from hub._services.chat.local_resource_reserve import read_policy

        reserve_policy, _ = read_policy()
    except Exception:
        reserve_policy = None
    resolved = resolve_effective_num_ctx(
        model,
        ollama_config_path=cfg_path,
        reserve_policy=reserve_policy,
    )
    return {
        "ok": True,
        "model": model,
        "reset_to_default": reset_to_default,
        "reserve_policy_synced": reserve_synced,
        "resolved": resolved,
    }


@router.post("/agenten/teams/{team_id}/beseelen")
async def beseelen_team(team_id: int, payload: Dict[str, Any] = Body(...)):
    """Compatibility model editor, using the same revision check as teams."""
    conn = _get_agent_studio_ro_conn()
    try:
        row = conn.execute("SELECT * FROM agent_teams WHERE id=?", (team_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Team nicht gefunden")
        updated = dict(row)
    finally:
        conn.close()
    updated["member_models"] = payload.get("member_models", {})
    updated["expected_version"] = payload.get("expected_version")
    result = await asyncio.to_thread(_save_agent_team, updated, team_id)
    return {**result, "ok": True, "team_id": team_id, "member_models": updated["member_models"]}


@router.post("/marblerun/chains/{chain_id}/beseelen")
async def beseelen_marblerun_chain(chain_id: int, payload: Dict[str, Any] = Body(default={})):
    """Beseelt eine Agenten-Staffel (MarbleRun Kette): Weist den Stations-Schritten Modelle zu."""
    step_models = payload.get("step_models", {})
    conn = _get_conn()
    try:
        row = conn.execute("SELECT steps_json FROM marblerun_chains WHERE id = ?", (chain_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Kette nicht gefunden")
        try:
            steps = json.loads(row[0]) if row[0] else []
        except Exception:
            steps = []
        for s in steps:
            s_id = str(s.get("step", ""))
            if s_id in step_models:
                s["model"] = step_models[s_id]
        conn.execute("UPDATE marblerun_chains SET steps_json = ? WHERE id = ?", (json.dumps(steps), chain_id))
        conn.commit()
        return {"ok": True, "chain_id": chain_id, "steps": steps}
    finally:
        conn.close()


@router.get("/ocean/stack-bindings")
async def get_ocean_stack_bindings():
    """Return live status of all Ocean modules consumed by BACH (`bach.ocean-stack-bindings.v1`)."""
    from hub._services.ocean_stack_bridge import ocean_stack_status

    return await asyncio.to_thread(ocean_stack_status)


@router.get("/agenten/library")
async def get_ocean_agent_library():
    """Return the 3-tab Agent-Library catalog (`ellmos.agent-library.v1`) and flexible provider sockets (`ellmos.role-socket-catalog.v1`)."""
    from hub._services.ocean_stack_bridge import (
        discover_ocean_agent_library_templates,
        get_ocean_role_routing_catalog,
    )

    def _load() -> Dict[str, Any]:
        catalog = discover_ocean_agent_library_templates()
        sockets = get_ocean_role_routing_catalog()
        return {
            **catalog,
            "role_socket_catalog": sockets,
        }

    return await asyncio.to_thread(_load)


@router.get("/governance/decision-rules")
async def get_governance_decision_rules():
    """Return transparent Decision Processing Rules (`doc_machine.config.json`) and 3-Tier Authority Tunnel metadata."""
    from hub._services.ocean_stack_bridge import (
        _load_module_from_repo,
        load_escalation_ladder_module,
    )

    def _load() -> Dict[str, Any]:
        hp_mod = _load_module_from_repo(
            "ocean_help_projection",
            "tools.help_projection",
            "open-ocean",
            "tools/help_projection.py",
        )
        esc_mod = load_escalation_ladder_module()
        cfg = hp_mod.load_doc_machine_config()
        return {
            "schema": "ellmos.governance.decision-rules-and-tunneling.v1",
            "authority_tunnel_tiers": list(getattr(esc_mod, "AUTHORITY_TUNNEL_TIERS", ())),
            "inward_first_cascade": list(getattr(esc_mod, "INWARD_FIRST_AUTHORITY_CASCADE", ())),
            "available_decision_branches": list(getattr(hp_mod, "AVAILABLE_DECISION_BRANCHES", ())),
            "doc_machine_config": cfg,
        }

    return await asyncio.to_thread(_load)


_HELP_LANGS = ("de", "en", "es", "ja", "ru", "zh")
_HELP_TOPIC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")


def _help_docs_dir() -> Path:
    return _SYSTEM_ROOT / "docs" / "help"


@router.get("/help/topics")
async def get_help_topics(
    q: Optional[str] = Query(None, description="Suchbegriff in Thema oder Zusammenfassung"),
    lang: str = Query("de", description="de|en|es|ja|ru|zh"),
    limit: int = Query(60, ge=1, le=250),
):
    """Durchsuchbarer Live-Index der lokalen BACH-Hilfetexte (`system/docs/help/*.txt`, PB-17)."""
    norm_lang = lang.strip().lower()
    if norm_lang not in _HELP_LANGS:
        norm_lang = "de"
    needle = (q or "").strip().lower()
    help_dir = _help_docs_dir()

    def _scan() -> Dict[str, Any]:
        if not help_dir.is_dir():
            return {"schema": "bach.help-topics.v1", "language": norm_lang, "total_files": 0, "topics": []}
        all_files = sorted(p for p in help_dir.glob("*.txt") if p.is_file())
        suffix_lang = f"_{norm_lang}"
        selected: List[Dict[str, str]] = []
        for path in all_files:
            stem = path.stem
            if norm_lang == "de":
                if any(stem.endswith(f"_{lg}") for lg in _HELP_LANGS if lg != "de"):
                    continue
                topic_id = stem
            else:
                if not stem.endswith(suffix_lang):
                    continue
                topic_id = stem[: -len(suffix_lang)]
            summary = ""
            try:
                for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[:12]:
                    s = line.strip().lstrip("#=").strip()
                    if s and not s.startswith("---"):
                        summary = s[:140]
                        break
            except OSError:
                pass
            if needle and needle not in topic_id.lower() and needle not in summary.lower():
                continue
            selected.append({"topic": topic_id, "file": path.name, "language": norm_lang, "summary": summary})
        return {
            "schema": "bach.help-topics.v1",
            "language": norm_lang,
            "total_files": len(all_files),
            "matched": len(selected),
            "topics": selected[:limit],
        }

    return await asyncio.to_thread(_scan)


@router.get("/help/topics/{topic}")
async def get_help_topic_detail(
    topic: str,
    lang: str = Query("de", description="de|en|es|ja|ru|zh"),
):
    """Liefert den vollständigen Inhalt eines einzelnen lokalen BACH-Hilfethemas (PB-17)."""
    clean_topic = topic.strip()
    if not _HELP_TOPIC_RE.fullmatch(clean_topic) or ".." in clean_topic:
        raise HTTPException(status_code=400, detail="Ungültiger Hilfethemen-Name")
    norm_lang = lang.strip().lower()
    if norm_lang not in _HELP_LANGS:
        norm_lang = "de"
    help_dir = _help_docs_dir().resolve()
    candidates = [f"{clean_topic}_{norm_lang}.txt", f"{clean_topic}.txt"] if norm_lang != "de" else [f"{clean_topic}.txt"]
    for fname in candidates:
        candidate = (help_dir / fname).resolve()
        if not candidate.is_relative_to(help_dir) or not candidate.is_file():
            continue
        content = await asyncio.to_thread(candidate.read_text, encoding="utf-8", errors="replace")
        return {
            "schema": "bach.help-topic-detail.v1",
            "topic": clean_topic,
            "language": norm_lang if fname.endswith(f"_{norm_lang}.txt") else "de",
            "file": candidate.name,
            "content": content[:65536],
        }
    raise HTTPException(status_code=404, detail="Hilfethema nicht gefunden")


@router.get("/help/doc-audit")
async def get_help_doc_audit():
    """Return the latest 3-Cause Documentation Audit report (`ellmos.doc-keeper-audit-report.v1`) and CLI/API parity check."""
    from hub._services.ocean_stack_bridge import _load_module_from_repo

    def _load() -> Dict[str, Any]:
        hp_mod = _load_module_from_repo(
            "ocean_help_projection",
            "tools.help_projection",
            "open-ocean",
            "tools/help_projection.py",
        )
        ocean_root = Path(hp_mod.__file__).resolve().parents[1]
        report_path = ocean_root / "config" / "doc_audit_report.json"
        if report_path.is_file():
            try:
                return json.loads(report_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                pass
        parity = hp_mod.verify_cli_api_reference_parity(ocean_root)
        return {
            "schema": "ellmos.doc-keeper-audit-report.v1",
            "chain_id": "doc-keeper-machine",
            "parity_check": parity,
            "findings": [],
        }

    return await asyncio.to_thread(_load)


@router.get("/ocean/transfer-contracts")
async def get_ocean_transfer_contracts():
    """Return the machine-verifiable 7-step module transfer contracts (#3716, #1854-#1916)."""
    from tools.module_transfer_contract import list_all_transfer_contracts

    return await asyncio.to_thread(list_all_transfer_contracts)


@router.get("/ocean/deploy-preflight")
async def get_ocean_deploy_preflight():
    """Run the deployment and rollback boundary preflight check (#3717)."""
    from tools.deploy_rollback_preflight import run_deploy_preflight

    return await asyncio.to_thread(run_deploy_preflight, require_clean_git=False)
