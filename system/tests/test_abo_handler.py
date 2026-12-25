# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Tests for AboHandler (hub/abo.py)."""

import json
import sqlite3
import sys
from pathlib import Path

import pytest

SYSTEM_ROOT = Path(__file__).parent.parent
if str(SYSTEM_ROOT) not in sys.path:
    sys.path.insert(0, str(SYSTEM_ROOT))

from hub.abo import AboHandler


@pytest.fixture
def abo_env(tmp_path, monkeypatch):
    """AboHandler with temporary DB."""
    base = tmp_path / "bach" / "system"
    data = base / "data"
    data.mkdir(parents=True)
    db_path = data / "bach.db"

    conn = sqlite3.connect(str(db_path))
    conn.execute("""
        CREATE TABLE abo_subscriptions (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL, anbieter TEXT NOT NULL,
            kategorie TEXT, betrag_monatlich REAL,
            zahlungsintervall TEXT DEFAULT 'monatlich',
            kuendigungslink TEXT, erkannt_am TEXT,
            bestaetigt INTEGER DEFAULT 0, aktiv INTEGER DEFAULT 1,
            created_at TEXT, updated_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE abo_payments (
            id INTEGER PRIMARY KEY,
            subscription_id INTEGER, posten_id INTEGER,
            betrag REAL, datum TEXT, created_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE abo_patterns (
            id INTEGER PRIMARY KEY,
            pattern TEXT NOT NULL, anbieter TEXT NOT NULL,
            kategorie TEXT, kuendigungslink TEXT,
            dist_type INTEGER DEFAULT 2
        )
    """)
    conn.execute("""
        CREATE TABLE scheduler_jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            profile_name TEXT,
            description TEXT,
            job_type TEXT NOT NULL,
            schedule TEXT,
            command TEXT NOT NULL,
            script_path TEXT,
            arguments TEXT,
            is_active INTEGER DEFAULT 0,
            timeout_seconds INTEGER DEFAULT 300,
            retry_on_fail INTEGER DEFAULT 0,
            max_retries INTEGER DEFAULT 3,
            last_run TEXT,
            next_run TEXT,
            run_count INTEGER DEFAULT 0,
            created_at TEXT,
            updated_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE scheduler_runs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id INTEGER,
            started_at TEXT,
            finished_at TEXT,
            duration_seconds REAL,
            result TEXT,
            output TEXT,
            error TEXT,
            triggered_by TEXT
        )
    """)
    conn.commit()
    conn.close()

    handler = AboHandler(base)
    monkeypatch.setattr(handler, "user_db", db_path)
    return handler, base, db_path


class TestAboBasic:
    def test_profile_name(self, abo_env):
        handler, _, _ = abo_env
        assert handler.profile_name == "abo"

    def test_operations(self, abo_env):
        handler, _, _ = abo_env
        ops = handler.get_operations()
        assert "scan" in ops
        assert "list" in ops
        assert "confirm" in ops
        assert "costs" in ops

    def test_help(self, abo_env):
        handler, _, _ = abo_env
        ok, msg = handler.handle("help", [])
        assert ok is True
        assert "ABOSERVICE" in msg

    def test_unknown_operation(self, abo_env):
        handler, _, _ = abo_env
        ok, msg = handler.handle("nope", [])
        assert ok is False
        assert "Unbekannte Operation" in msg


class TestAboInit:
    def test_init_dry_run(self, abo_env):
        handler, _, _ = abo_env
        ok, msg = handler.handle("init", [], dry_run=True)
        assert ok is True
        assert "DRY-RUN" in msg

    def test_init_creates_tables(self, abo_env):
        handler, base, db_path = abo_env
        # Tables already exist from fixture, init should still succeed
        ok, msg = handler.handle("init", [])
        assert ok is True
        assert "initialisiert" in msg


class TestAboTrackerImport:
    @staticmethod
    def _payload():
        return {
            "schema": "abotracker-export-v1",
            "schema_version": 1,
            "exported_at": "2026-08-15T05:00:00Z",
            "providers": [
                {
                    "name": "StreamCo",
                    "cancellation_url": "https://example.test/cancel",
                    "last_payment_date": "2026-08-01",
                    "models": [
                        {
                            "name": "Premium",
                            "price_per_month": 12.5,
                            "billing_cycle": "monthly",
                            "status_level": 2,
                            "status_label": "confirmed",
                            "is_currently_paid": True,
                        }
                    ],
                }
            ],
        }

    def test_import_is_idempotent(self, abo_env, tmp_path):
        handler, _, db_path = abo_env
        source = tmp_path / "abos.json"
        source.write_text(json.dumps(self._payload()), encoding="utf-8")

        ok1, msg1 = handler.handle("import", [str(source)])
        ok2, msg2 = handler.handle("import", [str(source)])

        assert ok1 and ok2
        assert "1 neu" in msg1
        assert "1 aktualisiert" in msg2
        conn = sqlite3.connect(db_path)
        row = conn.execute("SELECT * FROM abo_subscriptions").fetchone()
        assert conn.execute("SELECT COUNT(*) FROM abo_subscriptions").fetchone()[0] == 1
        assert row[4] == 12.5
        assert row[8] == 1
        assert row[9] == 1
        conn.close()

    def test_dry_run_does_not_write(self, abo_env, tmp_path):
        handler, _, db_path = abo_env
        source = tmp_path / "abos.json"
        source.write_text(json.dumps(self._payload()), encoding="utf-8")

        ok, msg = handler.handle("import", [str(source)], dry_run=True)

        assert ok and "DRY-RUN" in msg
        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT COUNT(*) FROM abo_subscriptions").fetchone()[0] == 0
        conn.close()

    def test_wrong_schema_rejected(self, abo_env, tmp_path):
        handler, _, _ = abo_env
        source = tmp_path / "abos.json"
        source.write_text('{"schema":"wrong"}', encoding="utf-8")

        ok, msg = handler.handle("import", [str(source)])

        assert not ok
        assert "Falsches Schema" in msg

    def test_wrong_schema_version_rejected(self, abo_env, tmp_path):
        handler, _, _ = abo_env
        payload = self._payload()
        payload["schema_version"] = 2
        source = tmp_path / "abos.json"
        source.write_text(json.dumps(payload), encoding="utf-8")

        ok, msg = handler.handle("import", [str(source)])

        assert not ok
        assert "Falsche Schema-Version" in msg

    @staticmethod
    def _write(tmp_path, payload):
        source = tmp_path / "abos.json"
        source.write_text(json.dumps(payload), encoding="utf-8")
        return source

    def test_missing_amount_stays_unknown_and_update_keeps_known_amount(self, abo_env, tmp_path):
        handler, _, db_path = abo_env
        handler.handle("import", [str(self._write(tmp_path, self._payload()))])
        payload = self._payload()
        payload["providers"][0]["models"][0]["price_per_month"] = None
        payload["providers"][0]["models"].append(
            {"name": "Extra", "billing_cycle": "monthly", "status_level": 2, "is_currently_paid": True}
        )
        ok, msg = handler.handle("import", [str(self._write(tmp_path, payload))])
        assert ok and "1 neu" in msg and "1 aktualisiert" in msg
        conn = sqlite3.connect(db_path)
        amounts = dict(conn.execute("SELECT name, betrag_monatlich FROM abo_subscriptions"))
        conn.close()
        assert amounts == {"Premium": 12.5, "Extra": None}

    def test_likely_but_unpaid_is_not_active(self, abo_env, tmp_path):
        handler, _, db_path = abo_env
        payload = self._payload()
        model = payload["providers"][0]["models"][0]
        model.update(status_level=1, status_label="likely", is_currently_paid=False)
        handler.handle("import", [str(self._write(tmp_path, payload))])
        conn = sqlite3.connect(db_path)
        aktiv, bestaetigt = conn.execute("SELECT aktiv, bestaetigt FROM abo_subscriptions").fetchone()
        conn.close()
        assert (aktiv, bestaetigt) == (0, 0)

    def test_warns_on_same_provider_with_other_name(self, abo_env, tmp_path):
        handler, _, db_path = abo_env
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO abo_subscriptions (name, anbieter, betrag_monatlich, aktiv) "
            "VALUES ('Streamco Abo', 'STREAM-CO GmbH', 12.5, 1)"
        )
        conn.commit()
        conn.close()
        ok, msg = handler.handle("import", [str(self._write(tmp_path, self._payload()))])
        assert ok and "1 neu" in msg
        assert "[WARN] 1 neue" in msg and "StreamCo / Premium" in msg

    def test_no_warning_for_unrelated_provider(self, abo_env, tmp_path):
        handler, _, db_path = abo_env
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO abo_subscriptions (name, anbieter, aktiv) VALUES ('Cloud', 'Wolke AG', 1)")
        conn.commit()
        conn.close()
        ok, msg = handler.handle("import", [str(self._write(tmp_path, self._payload()))])
        assert ok and "[WARN]" not in msg

    def test_export_leaves_unknown_amount_empty(self, abo_env):
        handler, base, db_path = abo_env
        conn = sqlite3.connect(db_path)
        conn.execute("INSERT INTO abo_subscriptions (name, anbieter, betrag_monatlich, aktiv) VALUES ('A', 'Alpha', NULL, 1)")
        conn.execute("INSERT INTO abo_subscriptions (name, anbieter, betrag_monatlich, aktiv) VALUES ('B', 'Beta', 4.5, 1)")
        conn.commit()
        conn.close()
        ok, _msg = handler.handle("export", [])
        assert ok
        lines = (base / "data" / "abo_export.csv").read_text(encoding="utf-8").splitlines()
        assert "Alpha;;;" in lines[1] and "Beta;;4.50;" in lines[2]

    def test_schedule_import_upserts_active_job(self, abo_env, tmp_path):
        handler, _, db_path = abo_env
        source = tmp_path / "abos.json"
        source.write_text(json.dumps(self._payload()), encoding="utf-8")

        ok1, _ = handler.handle("schedule-import", [str(source), "--interval", "12h"])
        ok2, _ = handler.handle("schedule-import", [str(source), "--interval", "24h"])

        assert ok1 and ok2
        conn = sqlite3.connect(db_path)
        row = conn.execute(
            "SELECT schedule, arguments, is_active FROM scheduler_jobs "
            "WHERE name='alltag-import-abotracker'"
        ).fetchone()
        assert row[0] == "24h"
        assert row[1].startswith('abo import "')
        assert str(source.resolve()) in row[1]
        assert row[2] == 1
        assert conn.execute("SELECT COUNT(*) FROM scheduler_jobs").fetchone()[0] == 1
        conn.close()

    def test_scheduled_import_executes_with_space_in_path(
        self, abo_env, tmp_path, monkeypatch
    ):
        handler, _, db_path = abo_env
        source_dir = tmp_path / "Export mit Leerzeichen"
        source_dir.mkdir()
        source = source_dir / "abos.json"
        source.write_text(json.dumps(self._payload()), encoding="utf-8")
        handler.base_path = SYSTEM_ROOT
        monkeypatch.setenv("BACH_DB", str(db_path))

        ok, _ = handler.handle("schedule-import", [str(source), "--interval", "24h"])
        assert ok

        from gui.daemon_service import DaemonService

        service = DaemonService(db_path)
        service.load_jobs()
        result = service.run_job(next(iter(service.jobs)), triggered_by="test")

        assert result["success"] is True, result
        assert "AboTracker-Import: 1 neu" in result["output"]
        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT COUNT(*) FROM abo_subscriptions").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM scheduler_runs").fetchone()[0] == 1
        conn.close()


class TestAboList:
    def test_list_empty(self, abo_env):
        handler, _, _ = abo_env
        ok, msg = handler.handle("list", [])
        assert ok is True

    def test_list_with_entries(self, abo_env):
        handler, _, db_path = abo_env
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "INSERT INTO abo_subscriptions (name, anbieter, kategorie, betrag_monatlich, aktiv) "
            "VALUES (?, ?, ?, ?, ?)",
            ("Netflix Standard", "Netflix", "Streaming", 12.99, 1),
        )
        conn.execute(
            "INSERT INTO abo_subscriptions (name, anbieter, kategorie, betrag_monatlich, aktiv) "
            "VALUES (?, ?, ?, ?, ?)",
            ("Spotify Family", "Spotify", "Musik", 14.99, 1),
        )
        conn.commit()
        conn.close()

        ok, msg = handler.handle("list", [])
        assert ok is True
        assert "Netflix" in msg
        assert "Spotify" in msg


class TestAboCosts:
    def test_costs_empty(self, abo_env):
        handler, _, _ = abo_env
        ok, msg = handler.handle("costs", [])
        assert ok is True

    def test_costs_with_data(self, abo_env):
        handler, _, db_path = abo_env
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "INSERT INTO abo_subscriptions (name, anbieter, kategorie, betrag_monatlich, aktiv) "
            "VALUES (?, ?, ?, ?, ?)",
            ("Netflix", "Netflix", "Streaming", 12.99, 1),
        )
        conn.commit()
        conn.close()

        ok, msg = handler.handle("costs", [])
        assert ok is True
        assert "12" in msg or "Streaming" in msg


class TestAboConfirmDismiss:
    def test_confirm_existing(self, abo_env):
        handler, _, db_path = abo_env
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "INSERT INTO abo_subscriptions (name, anbieter, bestaetigt) VALUES (?, ?, ?)",
            ("Test Abo", "TestProvider", 0),
        )
        conn.commit()
        conn.close()

        ok, msg = handler.handle("confirm", ["1"])
        assert ok is True

        conn = sqlite3.connect(str(db_path))
        row = conn.execute("SELECT bestaetigt FROM abo_subscriptions WHERE id=1").fetchone()
        conn.close()
        assert row[0] == 1

    def test_dismiss_existing(self, abo_env):
        handler, _, db_path = abo_env
        conn = sqlite3.connect(str(db_path))
        conn.execute(
            "INSERT INTO abo_subscriptions (name, anbieter, aktiv) VALUES (?, ?, ?)",
            ("Dismissed", "Provider", 1),
        )
        conn.commit()
        conn.close()

        ok, msg = handler.handle("dismiss", ["1"])
        assert ok is True


class TestAboPatterns:
    def test_patterns_empty(self, abo_env):
        handler, _, _ = abo_env
        ok, msg = handler.handle("patterns", [])
        assert ok is True


class TestAboScannerRegression:
    """Regressionstests gegen Einzelkauf-Fehlalarme und harten 'user'-Default (T-20261224-834014627)."""

    @staticmethod
    def _create_steuer_tables(db_path):
        conn = sqlite3.connect(str(db_path))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS steuer_profile (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                name TEXT,
                aktiv INTEGER DEFAULT 1
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS steuer_posten (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL,
                steuerjahr INTEGER NOT NULL,
                rechnungssteller TEXT,
                brutto REAL,
                datum TEXT
            )
        """)
        conn.commit()
        conn.close()

    @staticmethod
    def _insert_rows(db_path, username, steuerjahr, vendor, entries):
        conn = sqlite3.connect(str(db_path))
        conn.executemany(
            "INSERT INTO steuer_posten (username, steuerjahr, rechnungssteller, brutto, datum) "
            "VALUES (?, ?, ?, ?, ?)",
            [(username, steuerjahr, vendor, amount, date) for amount, date in entries],
        )
        conn.commit()
        conn.close()

    def test_scan_rejects_single_purchase_clusters_and_detects_real_abos(self, abo_env, monkeypatch):
        monkeypatch.delenv("BACH_USERNAME", raising=False)
        handler, _, db_path = abo_env
        self._create_steuer_tables(db_path)

        conn = sqlite3.connect(str(db_path))
        conn.execute("INSERT INTO steuer_profile (username, name, aktiv) VALUES ('alex', 'Alex', 1)")
        conn.execute(
            "INSERT INTO abo_patterns (pattern, anbieter, kategorie) VALUES ('google workspace', 'Google Workspace', 'Cloud')"
        )
        conn.commit()
        conn.close()

        # 1) 12 Einzelkaeufe beim selben Haendler mit schwankenden Betraegen (monatlich verteilt)
        amazon_orders = [
            (amt, f"2025-{m:02d}-10")
            for m, amt in enumerate([8.99, 49.00, 14.50, 129.99, 19.95, 34.20, 7.50, 88.00, 22.10, 61.40, 11.99, 45.00], 1)
        ]
        self._insert_rows(db_path, "alex", 2025, "Amazon", amazon_orders)

        # 2) Gehaeufte Einzelkaeufe mit identischem Preis an aufeinanderfolgenden Tagen
        temu_burst = [
            (19.99, "2025-03-01"),
            (19.99, "2025-03-01"),
            (19.99, "2025-03-03"),
            (19.99, "2025-03-05"),
        ]
        self._insert_rows(db_path, "alex", 2025, "Temu", temu_burst)

        # 3) 2 identische Einzelkaeufe mit 3 Tagen Abstand
        otto_two = [(29.90, "2025-06-01"), (29.90, "2025-06-04")]
        self._insert_rows(db_path, "alex", 2025, "Otto", otto_two)

        # 4) Pattern-Match, aber stark schwankende/unregelmaessige Rechnungen
        gw_mixed = [
            (12.00, "2025-01-01"),
            (180.00, "2025-01-04"),
            (12.00, "2025-02-15"),
            (95.00, "2025-06-20"),
            (12.00, "2025-06-21"),
            (250.00, "2025-09-10"),
        ]
        self._insert_rows(db_path, "alex", 2025, "Google Workspace", gw_mixed)

        # 5) Echtes Monatsabo mit kleiner Preisanpassung (ohne Pattern)
        real_monthly = [
            (12.99, f"2025-{m:02d}-01") if m < 12 else (13.99, "2025-12-01")
            for m in range(1, 13)
        ]
        self._insert_rows(db_path, "alex", 2025, "RealCloud GmbH", real_monthly)

        # 6) Echtes Quartalsabo (konstanter Betrag alle ~90 Tage)
        real_quarterly = [
            (49.00, "2025-01-15"),
            (49.00, "2025-04-15"),
            (49.00, "2025-07-15"),
            (49.00, "2025-10-15"),
        ]
        self._insert_rows(db_path, "alex", 2025, "QuartalTool AG", real_quarterly)

        # Scanner laeuft direkt ueber die Repo-Tools; base_path auf SYSTEM_ROOT setzen
        handler.base_path = SYSTEM_ROOT
        assert handler.username == "alex"
        ok, msg = handler.handle("scan", ["--jahr", "2025"])
        assert ok is True, msg

        conn = sqlite3.connect(str(db_path))
        detected = {row[0] for row in conn.execute("SELECT anbieter FROM abo_subscriptions").fetchall()}
        conn.close()

        assert detected == {"RealCloud GmbH", "QuartalTool AG"}
