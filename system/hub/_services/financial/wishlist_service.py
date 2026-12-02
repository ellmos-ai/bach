# BACH Adapter: konsum-wunschliste (wishlist_planner_core)
# SPDX-License-Identifier: MIT
"""Local consumer wishlist service (U3A) for BACH.

Stores deferrable one-off consumer wishes locally in ``bach.db`` (``wish_items``,
``dist_type=0``) and applies integer-cent cooling-off, headroom, credit comparison,
and snowball prioritization without logging PII.
"""
from __future__ import annotations

import calendar
import logging
import math
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger("bach.financial.wishlist")

VALID_WISH_STATUSES = (
    "cooling_off",
    "review_due",
    "approved",
    "saving",
    "funded",
    "discarded",
)

REVIEW_QUESTION_DE = "Willst du es immer noch?"

WISH_ITEMS_DDL = """
CREATE TABLE IF NOT EXISTS wish_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    category TEXT DEFAULT '',
    rationale TEXT DEFAULT '',
    price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
    saved_cents INTEGER NOT NULL DEFAULT 0 CHECK (saved_cents >= 0),
    created_at TEXT NOT NULL,
    cooling_off_days INTEGER NOT NULL,
    review_at TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),
    status TEXT NOT NULL DEFAULT 'cooling_off',
    monthly_rate_cents INTEGER NOT NULL DEFAULT 0 CHECK (monthly_rate_cents >= 0),
    target_date TEXT,
    credit_alt_apr_bps INTEGER NOT NULL DEFAULT 1190 CHECK (credit_alt_apr_bps >= 0),
    dist_type INTEGER DEFAULT 0,
    updated_at TEXT DEFAULT (datetime('now'))
);
"""


def _coerce_date(value: date | str | None, *, fallback: date | None = None) -> date:
    if value is None:
        return fallback if fallback is not None else date.today()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value.strip()[:10])
    raise TypeError(f"Expected date or ISO string, got {type(value).__name__}")


def _add_months(start: date, months: int) -> date:
    if months <= 0:
        return start
    zero_based_month = (start.month - 1) + months
    year = start.year + zero_based_month // 12
    month = (zero_based_month % 12) + 1
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(start.day, last_day))


def default_cooling_off_days(price_cents: int) -> int:
    if price_cents < 0:
        raise ValueError("price_cents must be >= 0")
    if price_cents < 10_000:
        return 7
    if price_cents <= 50_000:
        return 14
    return 30


def calculate_post_5th_headroom_cents(
    balance_cents: int,
    fixed_costs_cents: int,
    subscriptions_cents: int,
    credit_installments_cents: int,
    irregular_reserve_cents: int,
    safety_buffer_cents: int,
) -> int:
    values = (
        fixed_costs_cents,
        subscriptions_cents,
        credit_installments_cents,
        irregular_reserve_cents,
        safety_buffer_cents,
    )
    if any(v < 0 for v in values):
        raise ValueError("Cost, reserve, and safety buffer amounts must be >= 0")
    surplus = (
        int(balance_cents)
        - int(fixed_costs_cents)
        - int(subscriptions_cents)
        - int(credit_installments_cents)
        - int(irregular_reserve_cents)
        - int(safety_buffer_cents)
    )
    return max(0, surplus)


def compare_savings_vs_credit(
    price_cents: int,
    saved_cents: int,
    monthly_rate_cents: int,
    apr_bps: int = 1190,
    *,
    start_date: date | str | None = None,
) -> dict[str, Any]:
    if price_cents < 0 or saved_cents < 0 or monthly_rate_cents < 0 or apr_bps < 0:
        raise ValueError("Amounts, monthly rate, and APR bps must be >= 0")

    base_date = _coerce_date(start_date)
    remaining_cents = max(0, int(price_cents) - int(saved_cents))

    if remaining_cents == 0:
        return {
            "price_cents": int(price_cents),
            "saved_cents": int(saved_cents),
            "remaining_cents": 0,
            "monthly_rate_cents": int(monthly_rate_cents),
            "apr_bps": int(apr_bps),
            "months_to_goal": 0,
            "target_date": base_date.isoformat(),
            "saving_total_cents": int(price_cents),
            "credit_total_cents": int(price_cents),
            "interest_saved_cents": 0,
            "monthly_credit_payment_cents": 0,
            "feasible": True,
        }

    if monthly_rate_cents == 0:
        return {
            "price_cents": int(price_cents),
            "saved_cents": int(saved_cents),
            "remaining_cents": remaining_cents,
            "monthly_rate_cents": 0,
            "apr_bps": int(apr_bps),
            "months_to_goal": None,
            "target_date": None,
            "saving_total_cents": int(price_cents),
            "credit_total_cents": None,
            "interest_saved_cents": 0,
            "monthly_credit_payment_cents": None,
            "feasible": False,
        }

    months = math.ceil(remaining_cents / monthly_rate_cents)
    target_date = _add_months(base_date, months).isoformat()
    monthly_rate_float = (apr_bps / 10_000.0) / 12.0

    if monthly_rate_float == 0.0:
        credit_repayment_total = remaining_cents
    elif months == 1:
        credit_repayment_total = round(remaining_cents * (1.0 + monthly_rate_float))
    else:
        annuity = (
            remaining_cents
            * monthly_rate_float
            / (1.0 - math.pow(1.0 + monthly_rate_float, -months))
        )
        credit_repayment_total = max(remaining_cents, round(annuity * months))

    interest_saved_cents = max(0, credit_repayment_total - remaining_cents)
    return {
        "price_cents": int(price_cents),
        "saved_cents": int(saved_cents),
        "remaining_cents": remaining_cents,
        "monthly_rate_cents": int(monthly_rate_cents),
        "apr_bps": int(apr_bps),
        "months_to_goal": months,
        "target_date": target_date,
        "saving_total_cents": int(price_cents),
        "credit_total_cents": int(saved_cents) + credit_repayment_total,
        "interest_saved_cents": interest_saved_cents,
        "monthly_credit_payment_cents": math.ceil(credit_repayment_total / months),
        "feasible": True,
    }


def ensure_wish_schema(conn: sqlite3.Connection) -> None:
    conn.execute(WISH_ITEMS_DDL)


def _sync_due_reviews(conn: sqlite3.Connection, today_iso: str) -> int:
    cur = conn.execute(
        """
        UPDATE wish_items
        SET status = 'review_due', updated_at = datetime('now')
        WHERE status = 'cooling_off' AND substr(review_at, 1, 10) <= ?
        """,
        (today_iso,),
    )
    return int(cur.rowcount or 0)


def _row_to_dict(row: sqlite3.Row, today_date: date) -> dict[str, Any]:
    review_date = _coerce_date(row["review_at"], fallback=today_date)
    days_remaining = max(0, (review_date - today_date).days)
    status = str(row["status"])
    monthly_rate_cents = int(row["monthly_rate_cents"] or 0)
    apr_bps = int(row["credit_alt_apr_bps"] or 1190)
    price_cents = int(row["price_cents"])
    saved_cents = int(row["saved_cents"] or 0)
    remaining_cents = max(0, price_cents - saved_cents)

    comparison = compare_savings_vs_credit(
        price_cents,
        saved_cents,
        monthly_rate_cents,
        apr_bps=apr_bps,
        start_date=today_date,
    )
    return {
        "id": int(row["id"]),
        "title": str(row["title"]),
        "category": str(row["category"] or ""),
        "rationale": str(row["rationale"] or ""),
        "price_cents": price_cents,
        "saved_cents": saved_cents,
        "remaining_cents": remaining_cents,
        "created_at": str(row["created_at"]),
        "cooling_off_days": int(row["cooling_off_days"]),
        "review_at": str(row["review_at"]),
        "days_remaining": days_remaining,
        "priority": int(row["priority"]),
        "status": status,
        "review_question": REVIEW_QUESTION_DE if status == "review_due" else None,
        "monthly_rate_cents": monthly_rate_cents,
        "target_date": row["target_date"] or comparison["target_date"],
        "months_to_goal": comparison["months_to_goal"],
        "credit_alt_apr_bps": apr_bps,
        "interest_saved_cents": comparison["interest_saved_cents"],
        "dist_type": int(row["dist_type"] or 0),
    }


class WishlistService:
    """SQLite-backed consumer wishlist and savings planner."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        ensure_wish_schema(conn)
        return conn

    def add_wish(
        self,
        title: str,
        price_cents: int,
        *,
        category: str = "",
        rationale: str = "",
        saved_cents: int = 0,
        cooling_off_days: int | None = None,
        priority: int = 3,
        monthly_rate_cents: int = 0,
        credit_alt_apr_bps: int = 1190,
        today: date | str | None = None,
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        if not clean_title:
            raise ValueError("title must not be empty")
        if price_cents < 0 or saved_cents < 0 or monthly_rate_cents < 0 or credit_alt_apr_bps < 0:
            raise ValueError("cent amounts and APR bps must be >= 0")
        if not 1 <= int(priority) <= 5:
            raise ValueError("priority must be between 1 and 5")

        today_date = _coerce_date(today)
        days = (
            default_cooling_off_days(int(price_cents))
            if cooling_off_days is None
            else int(cooling_off_days)
        )
        if days < 0:
            raise ValueError("cooling_off_days must be >= 0")
        review_date = today_date + timedelta(days=days)
        status = "review_due" if days == 0 else "cooling_off"
        comparison = compare_savings_vs_credit(
            int(price_cents),
            int(saved_cents),
            int(monthly_rate_cents),
            apr_bps=int(credit_alt_apr_bps),
            start_date=today_date,
        )

        with closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    """
                    INSERT INTO wish_items (
                        title, category, rationale, price_cents, saved_cents,
                        created_at, cooling_off_days, review_at, priority, status,
                        monthly_rate_cents, target_date, credit_alt_apr_bps, dist_type
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (
                        clean_title,
                        str(category or "").strip(),
                        str(rationale or "").strip(),
                        int(price_cents),
                        int(saved_cents),
                        today_date.isoformat(),
                        days,
                        review_date.isoformat(),
                        int(priority),
                        status,
                        int(monthly_rate_cents),
                        comparison["target_date"],
                        int(credit_alt_apr_bps),
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM wish_items WHERE id = ?",
                    (cur.lastrowid,),
                ).fetchone()
        logger.info("Added wishlist item id=%s status=%s", cur.lastrowid, status)
        return _row_to_dict(row, today_date)

    def list_wishes(
        self,
        *,
        today: date | str | None = None,
        include_discarded: bool = True,
    ) -> list[dict[str, Any]]:
        today_date = _coerce_date(today)
        today_iso = today_date.isoformat()

        with closing(self._connect()) as conn:
            with conn:
                _sync_due_reviews(conn, today_iso)
            if include_discarded:
                rows = conn.execute(
                    "SELECT * FROM wish_items ORDER BY priority DESC, created_at ASC, id ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM wish_items
                    WHERE status != 'discarded'
                    ORDER BY priority DESC, created_at ASC, id ASC
                    """
                ).fetchall()
        return [_row_to_dict(r, today_date) for r in rows]

    def review_wish(
        self,
        wish_id: int,
        decision: str = "approve",
        *,
        postpone_days: int | None = None,
        today: date | str | None = None,
    ) -> dict[str, Any]:
        today_date = _coerce_date(today)
        norm_decision = str(decision or "").strip().lower()
        if norm_decision not in ("approve", "postpone", "discard"):
            raise ValueError("decision must be approve, postpone, or discard")

        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT * FROM wish_items WHERE id = ?",
                (int(wish_id),),
            ).fetchone()
            if row is None:
                raise KeyError(f"Wish item #{wish_id} not found")

            price_cents = int(row["price_cents"])
            saved_cents = int(row["saved_cents"] or 0)
            new_review_at = str(row["review_at"])
            new_cooling_days = int(row["cooling_off_days"])

            if norm_decision == "approve":
                if saved_cents >= price_cents and price_cents > 0:
                    new_status = "funded"
                elif saved_cents > 0 or int(row["monthly_rate_cents"] or 0) > 0:
                    new_status = "saving"
                else:
                    new_status = "approved"
            elif norm_decision == "postpone":
                extra_days = (
                    int(postpone_days)
                    if postpone_days is not None
                    else default_cooling_off_days(price_cents)
                )
                if extra_days < 1:
                    raise ValueError("postpone_days must be >= 1")
                new_cooling_days = extra_days
                new_review_at = (today_date + timedelta(days=extra_days)).isoformat()
                new_status = "cooling_off"
            else:
                new_status = "discarded"

            with conn:
                conn.execute(
                    """
                    UPDATE wish_items
                    SET status = ?, cooling_off_days = ?, review_at = ?, updated_at = datetime('now')
                    WHERE id = ?
                    """,
                    (new_status, new_cooling_days, new_review_at, int(wish_id)),
                )
            updated = conn.execute(
                "SELECT * FROM wish_items WHERE id = ?",
                (int(wish_id),),
            ).fetchone()
        logger.info("Reviewed wishlist item id=%s decision=%s", wish_id, norm_decision)
        return _row_to_dict(updated, today_date)

    def plan_wishes(
        self,
        available_headroom_cents: int,
        *,
        apr_bps: int = 1190,
        today: date | str | None = None,
    ) -> dict[str, Any]:
        today_date = _coerce_date(today)
        wishes = self.list_wishes(today=today_date, include_discarded=False)
        remaining_headroom = max(0, int(available_headroom_cents))
        headroom_base = max(1, remaining_headroom)

        candidates: list[tuple[tuple[Any, ...], dict[str, Any], int]] = []
        for w in wishes:
            if w["status"] not in ("approved", "saving"):
                continue
            if w["remaining_cents"] <= 0:
                continue
            created = _coerce_date(w["created_at"], fallback=today_date)
            wait_days = max(0, (today_date - created).days)
            affordability_ratio = w["remaining_cents"] / headroom_base
            score = round(
                w["priority"] * 100.0
                + min(wait_days, 365) * 0.5
                - min(affordability_ratio, 50.0) * 2.0,
                4,
            )
            sort_key = (
                -score,
                -w["priority"],
                -wait_days,
                w["remaining_cents"],
                w["created_at"],
                w["title"].casefold(),
            )
            candidates.append((sort_key, w, wait_days))

        candidates.sort(key=lambda entry: entry[0])

        allocations: list[dict[str, Any]] = []
        total_interest_saved = 0
        for rank, (sort_key, w, wait_days) in enumerate(candidates, start=1):
            score = round(-sort_key[0], 4)
            desired_cap = (
                min(w["remaining_cents"], w["monthly_rate_cents"])
                if w["monthly_rate_cents"] > 0
                else w["remaining_cents"]
            )
            allocated = min(remaining_headroom, desired_cap)
            remaining_headroom -= allocated

            effective_rate = allocated if allocated > 0 else w["monthly_rate_cents"]
            effective_apr = int(apr_bps if apr_bps is not None else w["credit_alt_apr_bps"])
            comp = compare_savings_vs_credit(
                w["price_cents"],
                w["saved_cents"],
                effective_rate,
                apr_bps=effective_apr,
                start_date=today_date,
            )
            total_interest_saved += comp["interest_saved_cents"]
            allocations.append(
                {
                    "rank": rank,
                    "id": w["id"],
                    "title": w["title"],
                    "status": w["status"],
                    "priority": w["priority"],
                    "wait_days": wait_days,
                    "score": score,
                    "price_cents": w["price_cents"],
                    "saved_cents": w["saved_cents"],
                    "remaining_cents": w["remaining_cents"],
                    "allocated_monthly_cents": allocated,
                    "months_to_goal": comp["months_to_goal"],
                    "target_date": comp["target_date"],
                    "interest_saved_cents": comp["interest_saved_cents"],
                }
            )

        return {
            "today": today_date.isoformat(),
            "available_headroom_cents": max(0, int(available_headroom_cents)),
            "unallocated_headroom_cents": remaining_headroom,
            "total_interest_saved_cents": total_interest_saved,
            "allocations": allocations,
        }


def get_wishlist_snapshot(
    db_path: Path,
    *,
    today: date | str | None = None,
    sanitizer=None,
) -> dict[str, Any]:
    """Read-only API snapshot for ``GET /api/financial/wishlist`` (no PII)."""
    path = Path(db_path)
    if not path.is_file():
        return {
            "status": "unavailable",
            "schema": "bach.financial_wishlist.v1",
            "data_source": "unavailable",
            "data-source": "unavailable",
            "source_checked": False,
            "reason_code": "wishlist_source_unavailable",
            "summary": {
                "total_count": 0,
                "cooling_off_count": 0,
                "review_due_count": 0,
                "active_saving_count": 0,
                "funded_count": 0,
                "discarded_count": 0,
                "total_target_cents": 0,
                "total_saved_cents": 0,
                "total_interest_saved_cents": 0,
            },
            "items": [],
        }

    today_date = _coerce_date(today)
    today_iso = today_date.isoformat()
    scrub = sanitizer if callable(sanitizer) else (lambda x: x)

    try:
        uri = path.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            tbl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'wish_items'"
            ).fetchone()
            if not tbl:
                return {
                    "status": "ok",
                    "schema": "bach.financial_wishlist.v1",
                    "data_source": "measured",
                    "data-source": "measured",
                    "source_checked": True,
                    "summary": {
                        "total_count": 0,
                        "cooling_off_count": 0,
                        "review_due_count": 0,
                        "active_saving_count": 0,
                        "funded_count": 0,
                        "discarded_count": 0,
                        "total_target_cents": 0,
                        "total_saved_cents": 0,
                        "total_interest_saved_cents": 0,
                    },
                    "items": [],
                }
            rows = conn.execute(
                "SELECT * FROM wish_items ORDER BY priority DESC, created_at ASC, id ASC"
            ).fetchall()
    except Exception as exc:
        logger.info("Wishlist snapshot unavailable: %s", type(exc).__name__)
        return {
            "status": "unavailable",
            "schema": "bach.financial_wishlist.v1",
            "data_source": "unavailable",
            "data-source": "unavailable",
            "source_checked": False,
            "reason_code": "wishlist_source_unavailable",
            "summary": {
                "total_count": 0,
                "cooling_off_count": 0,
                "review_due_count": 0,
                "active_saving_count": 0,
                "funded_count": 0,
                "discarded_count": 0,
                "total_target_cents": 0,
                "total_saved_cents": 0,
                "total_interest_saved_cents": 0,
            },
            "items": [],
        }

    items: list[dict[str, Any]] = []
    counts = {
        "cooling_off": 0,
        "review_due": 0,
        "approved": 0,
        "saving": 0,
        "funded": 0,
        "discarded": 0,
    }
    total_target_cents = 0
    total_saved_cents = 0
    total_interest_saved_cents = 0

    for row in rows:
        item = _row_to_dict(row, today_date)
        # Reflect due cooling-off without mutating read-only connection
        if item["status"] == "cooling_off" and item["review_at"][:10] <= today_iso:
            item["status"] = "review_due"
            item["days_remaining"] = 0
            item["review_question"] = REVIEW_QUESTION_DE

        status = item["status"]
        if status in counts:
            counts[status] += 1
        if status != "discarded":
            total_target_cents += item["price_cents"]
            total_saved_cents += item["saved_cents"]
            total_interest_saved_cents += item["interest_saved_cents"]

        items.append(
            {
                "id": item["id"],
                "title": scrub(item["title"]),
                "category": scrub(item["category"]),
                "price_cents": item["price_cents"],
                "saved_cents": item["saved_cents"],
                "remaining_cents": item["remaining_cents"],
                "cooling_off_days": item["cooling_off_days"],
                "review_at": item["review_at"],
                "days_remaining": item["days_remaining"],
                "priority": item["priority"],
                "status": status,
                "review_question": item["review_question"],
                "monthly_rate_cents": item["monthly_rate_cents"],
                "target_date": item["target_date"],
                "months_to_goal": item["months_to_goal"],
                "credit_alt_apr_bps": item["credit_alt_apr_bps"],
                "interest_saved_cents": item["interest_saved_cents"],
            }
        )

    return {
        "status": "ok",
        "schema": "bach.financial_wishlist.v1",
        "data_source": "measured",
        "data-source": "measured",
        "source_checked": True,
        "summary": {
            "total_count": len(items),
            "cooling_off_count": counts["cooling_off"],
            "review_due_count": counts["review_due"],
            "active_saving_count": counts["approved"] + counts["saving"],
            "funded_count": counts["funded"],
            "discarded_count": counts["discarded"],
            "total_target_cents": total_target_cents,
            "total_saved_cents": total_saved_cents,
            "total_interest_saved_cents": total_interest_saved_cents,
        },
        "items": items,
    }
