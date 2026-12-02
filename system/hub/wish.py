# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""
WishHandler - Konsum-Wunschliste & Sparziel-Planer CLI (U3A)
============================================================

Operationen:
  add       Neuen Konsumwunsch mit Bewaehrungsfrist erfassen
  list      Wunschliste anzeigen (aktualisiert faellige Reviews)
  review    Faelligen Wunsch pruefen (approve | postpone | discard)
  plan      Freien Monatsspielraum nach Schneeball-Prinzip verteilen
  compare   Ansparen vs. Ratenkredit vergleichen
  help      Hilfe anzeigen
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import List, Tuple

from hub.base import BaseHandler
from hub._services.financial.wishlist_service import (
    WishlistService,
    compare_savings_vs_credit,
)


def _eur_to_cents(raw: str) -> int:
    text = str(raw).strip().replace(",", ".")
    return int(round(float(text) * 100))


def _fmt_eur(cents: int) -> str:
    return f"{cents / 100:.2f} EUR"


class WishHandler(BaseHandler):
    """CLI handler for ``bach wish <operation>``."""

    def __init__(self, base_path_or_app):
        super().__init__(base_path_or_app)
        self.user_db_path = self._canonical_db

    @property
    def profile_name(self) -> str:
        return "wish"

    @property
    def target_file(self) -> Path:
        return self.user_db_path

    def get_operations(self) -> dict:
        return {
            "add": "Neuen Konsumwunsch erfassen",
            "list": "Wunschliste anzeigen",
            "review": "Wunsch bewerten (approve | postpone | discard)",
            "plan": "Sparplan fuer freien Spielraum berechnen",
            "compare": "Ansparen vs. Ratenkredit vergleichen",
            "help": "Hilfe anzeigen",
        }

    def _service(self) -> WishlistService:
        return WishlistService(self.user_db_path)

    @staticmethod
    def _get_arg(args: List[str], flag: str, default: str | None = None) -> str | None:
        for i, a in enumerate(args):
            if a == flag and i + 1 < len(args):
                return args[i + 1]
            if a.startswith(flag + "="):
                return a.split("=", 1)[1]
        return default

    @staticmethod
    def _positional_args(args: List[str]) -> List[str]:
        skip_next = False
        result: List[str] = []
        flags_with_value = {
            "--price", "--price-cents", "--saved", "--saved-cents",
            "--rate", "--rate-cents", "--days", "--priority", "--prio",
            "--category", "--cat", "--rationale", "--apr-bps",
            "--headroom", "--headroom-cents", "--today", "--postpone-days",
        }
        for a in args:
            if skip_next:
                skip_next = False
                continue
            if a in flags_with_value:
                skip_next = True
                continue
            if a.startswith("-"):
                continue
            result.append(a)
        return result

    def handle(self, operation: str, args: List[str], dry_run: bool = False) -> Tuple[bool, str]:
        op = (operation or "help").lower().replace("_", "-")
        if op == "add":
            return self._add(args, dry_run)
        if op == "list":
            return self._list(args)
        if op == "review":
            return self._review(args, dry_run)
        if op == "plan":
            return self._plan(args)
        if op == "compare":
            return self._compare(args)
        if op in ("", "help"):
            return self._help()
        return False, f"Unbekannte Operation: {operation}\nNutze: bach wish help"

    def _add(self, args: List[str], dry_run: bool) -> Tuple[bool, str]:
        pos = self._positional_args(args)
        title = pos[0] if pos else None
        if not title:
            return False, (
                'Usage: bach wish add "Titel" --price 299.00 '
                "[--rate 50.00] [--priority 3] [--category Hardware] [--days 14]"
            )

        price_cents_str = self._get_arg(args, "--price-cents")
        price_eur_str = self._get_arg(args, "--price")
        try:
            if price_cents_str is not None:
                price_cents = int(price_cents_str)
            elif price_eur_str is not None:
                price_cents = _eur_to_cents(price_eur_str)
            else:
                return False, "Fehler: --price oder --price-cents erforderlich."

            saved_cents = int(self._get_arg(args, "--saved-cents") or 0)
            if self._get_arg(args, "--saved") is not None:
                saved_cents = _eur_to_cents(self._get_arg(args, "--saved") or "0")

            rate_cents = int(self._get_arg(args, "--rate-cents") or 0)
            if self._get_arg(args, "--rate") is not None:
                rate_cents = _eur_to_cents(self._get_arg(args, "--rate") or "0")

            days_str = self._get_arg(args, "--days")
            days = int(days_str) if days_str is not None else None
            prio = int(self._get_arg(args, "--priority") or self._get_arg(args, "--prio") or 3)
            apr_bps = int(self._get_arg(args, "--apr-bps") or 1190)
        except ValueError as exc:
            return False, f"Ungueltiges Zahlenformat: {exc}"

        category = self._get_arg(args, "--category") or self._get_arg(args, "--cat") or ""
        rationale = self._get_arg(args, "--rationale") or ""
        today_str = self._get_arg(args, "--today")

        if dry_run:
            return True, f"[DRY-RUN] Wuerde Wunsch '{title}' ({_fmt_eur(price_cents)}) anlegen."

        try:
            item = self._service().add_wish(
                title,
                price_cents,
                category=category,
                rationale=rationale,
                saved_cents=saved_cents,
                cooling_off_days=days,
                priority=prio,
                monthly_rate_cents=rate_cents,
                credit_alt_apr_bps=apr_bps,
                today=today_str,
            )
        except ValueError as exc:
            return False, f"Fehler: {exc}"

        return True, (
            f"[OK] Wunsch #{item['id']}: {item['title']} | {_fmt_eur(item['price_cents'])} | "
            f"Status: {item['status']} | Pruefung ab: {item['review_at']}"
        )

    def _list(self, args: List[str]) -> Tuple[bool, str]:
        today_str = self._get_arg(args, "--today")
        include_discarded = "--all" in args
        items = self._service().list_wishes(today=today_str, include_discarded=include_discarded)
        if not items:
            return True, "[WISH] Keine Konsumwuensche erfasst."

        lines = ["[WISH] Konsum-Wunschliste", ""]
        for item in items:
            extra = ""
            if item["status"] == "cooling_off":
                extra = f" (Abkuehlung: noch {item['days_remaining']} Tage bis {item['review_at']})"
            elif item["status"] == "review_due":
                extra = f" -> {item['review_question']}"
            elif item["interest_saved_cents"] > 0:
                extra = f" | Zinsersparnis: {_fmt_eur(item['interest_saved_cents'])}"
            lines.append(
                f"  [{item['id']:>3}] {item['title']} | {_fmt_eur(item['saved_cents'])}/{_fmt_eur(item['price_cents'])} | "
                f"Prio {item['priority']} | {item['status']}{extra}"
            )
        return True, "\n".join(lines)

    def _review(self, args: List[str], dry_run: bool) -> Tuple[bool, str]:
        pos = self._positional_args(args)
        if len(pos) < 2:
            return False, "Usage: bach wish review <id> <approve|postpone|discard> [--postpone-days 14]"

        try:
            wish_id = int(pos[0])
        except ValueError:
            return False, f"Ungueltige Wunsch-ID: {pos[0]}"

        decision = pos[1].lower()
        postpone_str = self._get_arg(args, "--postpone-days") or self._get_arg(args, "--days")
        postpone_days = int(postpone_str) if postpone_str is not None else None
        today_str = self._get_arg(args, "--today")

        if dry_run:
            return True, f"[DRY-RUN] Wuerde Wunsch #{wish_id} mit '{decision}' bewerten."

        try:
            item = self._service().review_wish(
                wish_id,
                decision=decision,
                postpone_days=postpone_days,
                today=today_str,
            )
        except (KeyError, ValueError) as exc:
            return False, f"Fehler: {exc}"

        return True, (
            f"[OK] Wunsch #{item['id']} ({item['title']}): neuer Status '{item['status']}', "
            f"Pruefdatum {item['review_at']}."
        )

    def _plan(self, args: List[str]) -> Tuple[bool, str]:
        pos = self._positional_args(args)
        headroom_cents_str = self._get_arg(args, "--headroom-cents")
        headroom_eur_str = self._get_arg(args, "--headroom") or (pos[0] if pos else None)
        try:
            if headroom_cents_str is not None:
                headroom_cents = int(headroom_cents_str)
            elif headroom_eur_str is not None:
                headroom_cents = _eur_to_cents(headroom_eur_str)
            else:
                return False, "Usage: bach wish plan --headroom <EUR> [--apr-bps 1190]"
            apr_bps = int(self._get_arg(args, "--apr-bps") or 1190)
        except ValueError as exc:
            return False, f"Ungueltiges Zahlenformat: {exc}"

        today_str = self._get_arg(args, "--today")
        plan = self._service().plan_wishes(headroom_cents, apr_bps=apr_bps, today=today_str)
        allocs = plan["allocations"]
        if not allocs:
            return True, "[WISH] Keine freigegebenen Sparwuensche (approved/saving) fuer die Planung vorhanden."

        lines = [
            f"[WISH] Sparplan (Spielraum: {_fmt_eur(plan['available_headroom_cents'])})",
            "",
        ]
        for entry in allocs:
            lines.append(
                f"  #{entry['rank']} [{entry['id']}] {entry['title']}: "
                f"{_fmt_eur(entry['allocated_monthly_cents'])}/Monat | "
                f"Rest {_fmt_eur(entry['remaining_cents'])} | "
                f"Ziel {entry['target_date'] or 'offen'} | "
                f"Zinsersparnis {_fmt_eur(entry['interest_saved_cents'])}"
            )
        lines.append("")
        lines.append(
            f"  Gesamte Zinsersparnis: {_fmt_eur(plan['total_interest_saved_cents'])} | "
            f"Restspielraum: {_fmt_eur(plan['unallocated_headroom_cents'])}"
        )
        return True, "\n".join(lines)

    def _compare(self, args: List[str]) -> Tuple[bool, str]:
        price_cents_str = self._get_arg(args, "--price-cents")
        price_eur_str = self._get_arg(args, "--price")
        rate_cents_str = self._get_arg(args, "--rate-cents")
        rate_eur_str = self._get_arg(args, "--rate")
        try:
            price_cents = int(price_cents_str) if price_cents_str is not None else _eur_to_cents(price_eur_str or "")
            rate_cents = int(rate_cents_str) if rate_cents_str is not None else _eur_to_cents(rate_eur_str or "")
            saved_cents = int(self._get_arg(args, "--saved-cents") or 0)
            if self._get_arg(args, "--saved") is not None:
                saved_cents = _eur_to_cents(self._get_arg(args, "--saved") or "0")
            apr_bps = int(self._get_arg(args, "--apr-bps") or 1190)
        except ValueError:
            return False, "Usage: bach wish compare --price <EUR> --rate <EUR> [--saved <EUR>] [--apr-bps 1190]"

        today_str = self._get_arg(args, "--today")
        comp = compare_savings_vs_credit(
            price_cents,
            saved_cents,
            rate_cents,
            apr_bps=apr_bps,
            start_date=today_str or date.today(),
        )
        return True, (
            f"[WISH] Ansparen vs. Ratenkredit ({apr_bps / 100:.2f}% eff. p.a.):\n"
            f"  Restbetrag: {_fmt_eur(comp['remaining_cents'])} | "
            f"Laufzeit: {comp['months_to_goal']} Monate (Ziel: {comp['target_date']})\n"
            f"  Ansparen gesamt: {_fmt_eur(comp['saving_total_cents'])}\n"
            f"  Ratenkredit gesamt: {_fmt_eur(comp['credit_total_cents'] or comp['saving_total_cents'])}\n"
            f"  Eingesparte Zinsen: {_fmt_eur(comp['interest_saved_cents'])}"
        )

    def _help(self) -> Tuple[bool, str]:
        return True, (
            "BACH Wunschliste (U3A — Bewaehrungsfrist statt Kleinkredit)\n"
            "===========================================================\n"
            "  bach wish add \"Titel\" --price 299.00 [--rate 50.00] [--priority 3]\n"
            "  bach wish list [--all]\n"
            "  bach wish review <id> <approve|postpone|discard> [--postpone-days 14]\n"
            "  bach wish plan --headroom 200.00 [--apr-bps 1190]\n"
            "  bach wish compare --price 500.00 --rate 100.00 [--apr-bps 1190]"
        )
