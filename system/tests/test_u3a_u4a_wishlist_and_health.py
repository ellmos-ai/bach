# -*- coding: utf-8 -*-
"""Contract and privacy tests for U4A (Zero-PII Health Adapter) and U3A (Consumer Wishlist)."""
from __future__ import annotations

import json
import logging
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

SYSTEM_ROOT = Path(__file__).resolve().parents[1]
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from core.registry import HandlerRegistry  # noqa: E402
from gui import server  # noqa: E402
from hub._services.financial.wishlist_service import (  # noqa: E402
    WishlistService,
    calculate_post_5th_headroom_cents,
)
from hub._services.life_overview_service import (  # noqa: E402
    _is_cloud_synced_health_path,
    get_financial_wishlist,
    get_health_energy_summary,
)
from hub.wish import WishHandler  # noqa: E402

HEALTH_SCHEMA = """
CREATE TABLE diagnoses (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    icd_code TEXT,
    onset_date TEXT,
    status TEXT DEFAULT 'aktiv',
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE symptoms (
    id TEXT PRIMARY KEY,
    diagnosis_id TEXT,
    name TEXT NOT NULL,
    severity INTEGER,
    recorded_at TEXT NOT NULL,
    note TEXT
);
CREATE TABLE examination_plans (
    id TEXT PRIMARY KEY,
    diagnosis_id TEXT,
    exam_name TEXT NOT NULL,
    planned_date TEXT,
    done_date TEXT,
    note TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE energy_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at TEXT NOT NULL,
    spoon_budget INTEGER NOT NULL
);
"""


def _create_synthetic_health_db(db_path: Path, today: date) -> Path:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(db_path)) as conn:
        conn.executescript(HEALTH_SCHEMA)
        conn.execute(
            """
            INSERT INTO diagnoses (id, name, icd_code, onset_date, status, note, created_at, updated_at)
            VALUES
              ('d1', 'GEHEIME_DIAGNOSE_ALPHA', 'F90.0', '2026-01-10', 'aktiv', 'Klartext Notiz Geheim', '2026-11-01', '2026-11-01'),
              ('d2', 'GEHEIME_DIAGNOSE_BETA', 'I10', '2025-05-01', 'remission', 'Inaktiver Befund', '2026-10-01', '2026-10-01'),
              ('d3', 'GEHEIME_DIAGNOSE_GAMMA', 'G43.9', '2026-03-01', 'aktiv', 'Noch eine aktive Notiz', '2026-11-15', '2026-11-15')
            """
        )
        conn.execute(
            """
            INSERT INTO symptoms (id, diagnosis_id, name, severity, recorded_at, note)
            VALUES ('s1', 'd1', 'SECRETMIGRAINE', 6, ?, 'Klartext Symptom Notiz')
            """,
            ((today - timedelta(days=2)).isoformat() + "T09:30:00",),
        )
        conn.execute(
            """
            INSERT INTO examination_plans (id, diagnosis_id, exam_name, planned_date, done_date, note, created_at)
            VALUES
              ('e1', 'd1', 'SECRET_MRT_TERMIN', ?, NULL, 'Nuechtern kommen', '2026-11-20'),
              ('e2', 'd1', 'SECRET_BLUTBILD', ?, ?, 'Erledigt', '2026-11-05'),
              ('e3', 'd3', 'SECRET_SPAET_TERMIN', ?, NULL, 'Ueber 30 Tage hinaus', '2026-11-21')
            """,
            (
                (today + timedelta(days=7)).isoformat(),
                (today - timedelta(days=1)).isoformat(),
                (today - timedelta(days=1)).isoformat(),
                (today + timedelta(days=45)).isoformat(),
            ),
        )
        conn.execute(
            """
            INSERT INTO energy_logs (recorded_at, spoon_budget)
            VALUES
              (?, 4),
              (?, 7)
            """,
            (
                (today - timedelta(days=1)).isoformat() + "T08:00:00",
                today.isoformat() + "T08:15:00",
            ),
        )
    return db_path


def test_u4a_missing_health_store_returns_empty_configured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEDIZIN_STORE", raising=False)
    missing = tmp_path / ".ellmos" / "health" / "store.db"
    result = get_health_energy_summary(health_store_path=missing)
    assert not missing.exists()
    assert result == {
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


@pytest.mark.parametrize("cloud_folder", ["OneDrive", "Dropbox", "iCloudDrive", "Google Drive"])
def test_u4a_cloud_paths_are_rejected_fail_closed(
    tmp_path: Path, cloud_folder: str, caplog: pytest.LogCaptureFixture
) -> None:
    today = date(2026, 12, 2)
    cloud_db = _create_synthetic_health_db(tmp_path / cloud_folder / "health" / "store.db", today)
    assert _is_cloud_synced_health_path(cloud_db) is True

    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        result = get_health_energy_summary(health_store_path=cloud_db, today=today)

    assert result["status"] == "unavailable"
    assert result["data_source"] == "unavailable"
    assert result["data-source"] == "unavailable"
    assert result["local_only"] is True
    assert result["zero_pii"] is True
    assert result["reason_code"] == "cloud_path_forbidden"
    assert result["spoon_budget"] is None
    assert "GEHEIME_DIAGNOSE" not in caplog.text


def test_u4a_measured_health_store_reads_only_numeric_aggregates_and_zero_pii(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    today = date(2026, 12, 2)
    db_file = _create_synthetic_health_db(tmp_path / "local_health" / "store.db", today)
    monkeypatch.setenv("MEDIZIN_STORE", str(db_file))

    caplog.clear()
    with caplog.at_level(logging.DEBUG):
        result = get_health_energy_summary(today=today)

    assert result == {
        "status": "ok",
        "data_source": "measured",
        "data-source": "measured",
        "local_only": True,
        "zero_pii": True,
        "upcoming_exams_30d": 1,
        "active_entries_count": 2,
        "spoon_budget": 7,
        "last_recorded_at": today.isoformat(),
    }

    serialized = json.dumps(result)
    for forbidden in (
        "GEHEIME_DIAGNOSE",
        "F90.0",
        "I10",
        "SECRETMIGRAINE",
        "SECRET_MRT_TERMIN",
        "Klartext",
        "Nuechtern",
    ):
        assert forbidden not in serialized
        assert forbidden not in caplog.text


def test_u4a_fallback_bach_health_metrics_db_and_fastapi_overview(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    today = date.today()
    fake_home = tmp_path / "home"
    fallback_db = _create_synthetic_health_db(fake_home / ".bach" / "health_metrics.db", today)
    assert fallback_db.is_file()

    monkeypatch.delenv("MEDIZIN_STORE", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    bach_db = tmp_path / "bach.db"
    with sqlite3.connect(str(bach_db)) as conn:
        conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, status TEXT)")
        conn.execute("CREATE TABLE routines (id INTEGER PRIMARY KEY, is_active INTEGER, next_due_at TEXT)")
        conn.execute("CREATE TABLE marblerun_chains (id INTEGER PRIMARY KEY, is_active INTEGER)")

    monkeypatch.setattr(server, "BACH_DB", bach_db)
    client = TestClient(server.app)

    overview_res = client.get("/api/life/overview")
    assert overview_res.status_code == 200
    health_block = overview_res.json()["health_energy"]
    assert health_block["data_source"] == "measured"
    assert health_block["zero_pii"] is True
    assert health_block["spoon_budget"] == 7
    assert health_block["upcoming_exams_30d"] == 1
    assert health_block["active_entries_count"] == 2

    import asyncio

    prov_data = asyncio.run(server.get_life_providers())
    assert prov_data["health"]["available"] is True
    assert prov_data["health"]["status"] == "measured"


def test_u3a_wishlist_service_lifecycle_headroom_and_plan(tmp_path: Path) -> None:
    db_file = tmp_path / "bach_wish.db"
    service = WishlistService(db_file)

    assert calculate_post_5th_headroom_cents(300_000, 120_000, 20_000, 15_000, 25_000, 80_000) == 40_000

    w1 = service.add_wish(
        "Refurbished ThinkPad",
        48_000,
        category="Hardware",
        rationale="Privat fuer Mobilitaet",
        saved_cents=8_000,
        priority=5,
        monthly_rate_cents=20_000,
        today="2026-11-01",
    )
    assert w1["cooling_off_days"] == 14
    assert w1["review_at"] == "2026-11-15"
    assert w1["status"] == "cooling_off"
    assert w1["dist_type"] == 0

    w2 = service.add_wish(
        "Drehmomentschluessel",
        9_000,
        category="Werkzeug",
        priority=3,
        monthly_rate_cents=5_000,
        today="2026-12-01",
    )
    assert w2["cooling_off_days"] == 7
    assert w2["review_at"] == "2026-12-08"

    listed = service.list_wishes(today="2026-12-02")
    by_id = {w["id"]: w for w in listed}
    assert by_id[w1["id"]]["status"] == "review_due"
    assert by_id[w1["id"]]["review_question"] == "Willst du es immer noch?"
    assert by_id[w2["id"]]["status"] == "cooling_off"
    assert by_id[w2["id"]]["days_remaining"] == 6

    approved = service.review_wish(w1["id"], decision="approve", today="2026-12-02")
    assert approved["status"] == "saving"

    postponed = service.review_wish(w2["id"], decision="postpone", postpone_days=10, today="2026-12-02")
    assert postponed["status"] == "cooling_off"
    assert postponed["review_at"] == "2026-12-12"

    plan = service.plan_wishes(available_headroom_cents=25_000, today="2026-12-02")
    assert len(plan["allocations"]) == 1
    assert plan["allocations"][0]["title"] == "Refurbished ThinkPad"
    assert plan["allocations"][0]["allocated_monthly_cents"] == 20_000
    assert plan["allocations"][0]["months_to_goal"] == 2
    assert plan["allocations"][0]["interest_saved_cents"] > 0

    discarded = service.review_wish(w2["id"], decision="discard", today="2026-12-02")
    assert discarded["status"] == "discarded"


def test_u3a_wishlist_cli_handler_and_registry(tmp_path: Path) -> None:
    registry = HandlerRegistry()
    registry.discover(SYSTEM_ROOT / "hub")

    db_dir = tmp_path / "data"
    db_dir.mkdir()
    (db_dir / "bach.db").touch()
    handler = registry.get("wish", base_path=tmp_path)
    assert isinstance(handler, WishHandler)

    ok_dry, msg_dry = handler.handle("add", ["Monitor", "--price", "200.00"], dry_run=True)
    assert ok_dry and "[DRY-RUN]" in msg_dry

    ok_add, msg_add = handler.handle(
        "add",
        ["Monitor", "--price", "200.00", "--rate", "50.00", "--priority", "4", "--today", "2026-11-01"],
    )
    assert ok_add and "Monitor" in msg_add

    ok_list, msg_list = handler.handle("list", ["--today", "2026-12-02"])
    assert ok_list and "Willst du es immer noch?" in msg_list

    ok_rev, msg_rev = handler.handle("review", ["1", "approve", "--today", "2026-12-02"])
    assert ok_rev and "saving" in msg_rev

    ok_plan, msg_plan = handler.handle("plan", ["--headroom", "120.00", "--today", "2026-12-02"])
    assert ok_plan and "Zinsersparnis" in msg_plan

    ok_cmp, msg_cmp = handler.handle("compare", ["--price", "500.00", "--rate", "100.00", "--today", "2026-12-02"])
    assert ok_cmp and "Eingesparte Zinsen" in msg_cmp


def test_u3a_wishlist_api_endpoint_and_pii_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing_db = tmp_path / "missing.db"
    unavailable = get_financial_wishlist(missing_db)
    assert unavailable["status"] == "unavailable"
    assert unavailable["data_source"] == "unavailable"
    assert unavailable["reason_code"] == "wishlist_source_unavailable"
    assert not missing_db.exists()

    bach_db = tmp_path / "bach_api.db"
    service = WishlistService(bach_db)
    w = service.add_wish(
        "Drucker fuer Max Mustermann DE89370400440532013000",
        25_000,
        category="Buero john.doe@example.org",
        rationale="Persoenliche Begruendung darf nicht im API-Snapshot landen",
        monthly_rate_cents=5_000,
        today="2026-11-01",
    )
    service.review_wish(w["id"], decision="approve", today="2026-12-02")

    monkeypatch.setattr(server, "BACH_DB", bach_db)
    client = TestClient(server.app)
    res = client.get("/api/financial/wishlist")
    assert res.status_code == 200
    payload = res.json()

    assert payload["schema"] == "bach.financial_wishlist.v1"
    assert payload["data_source"] == "measured"
    assert payload["data-source"] == "measured"
    assert payload["source_checked"] is True
    assert payload["summary"]["total_count"] == 1
    assert payload["summary"]["active_saving_count"] == 1
    assert payload["summary"]["total_interest_saved_cents"] > 0

    raw = json.dumps(payload)
    assert "DE89370400440532013000" not in raw
    assert "john.doe@example.org" not in raw
    assert "Max Mustermann" not in raw
    assert "Persoenliche Begruendung" not in raw
