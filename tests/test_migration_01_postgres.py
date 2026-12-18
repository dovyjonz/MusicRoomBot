import asyncio
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from unittest import IsolatedAsyncioTestCase, skipUnless
from uuid import uuid4

import asyncpg
from sqlalchemy.engine import make_url

from tests.postgres_support import POSTGRES_TEST_DATABASE_URL

ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ROOT / "alembic.ini"
PREVIOUS_HEAD = "a3f9c1e7b2d4"


@skipUnless(
    POSTGRES_TEST_DATABASE_URL,
    "set MUSICROOM_POSTGRES_TEST_DATABASE_URL to run migration tests",
)
class SchemaMigrationPostgresTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        assert POSTGRES_TEST_DATABASE_URL is not None
        self._url = make_url(POSTGRES_TEST_DATABASE_URL)
        self._connect_kwargs: dict[str, object] = {
            "host": self._url.host or "localhost",
            "port": self._url.port or 5432,
            "user": self._url.username,
        }
        if self._url.password is not None:
            self._connect_kwargs["password"] = self._url.password
        self._admin_database = self._url.database or "postgres"
        self._db_name = f"musicroom_mig_01_{uuid4().hex[:12]}"
        self._db_url = self._url.set(database=self._db_name).render_as_string(
            hide_password=False
        )
        conn = await asyncpg.connect(
            database=self._admin_database,
            **self._connect_kwargs,
        )
        try:
            await conn.execute(f'CREATE DATABASE "{self._db_name}"')
        finally:
            await conn.close()

    async def asyncTearDown(self) -> None:
        conn = await asyncpg.connect(
            database=self._admin_database,
            **self._connect_kwargs,
        )
        try:
            await conn.execute(
                f'DROP DATABASE IF EXISTS "{self._db_name}" WITH (FORCE)'
            )
        finally:
            await conn.close()

    async def _run_alembic(self, *args: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["DATABASE_URL"] = self._db_url
        return await asyncio.to_thread(
            subprocess.run,
            [
                sys.executable,
                "-m",
                "alembic",
                "-c",
                str(ALEMBIC_INI),
                *args,
            ],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    async def _connect(self) -> asyncpg.Connection:
        return await asyncpg.connect(
            database=self._db_name,
            **self._connect_kwargs,
        )

    async def test_upgrade_from_previous_head_and_downgrade_guard(self) -> None:
        initial = await self._run_alembic("upgrade", PREVIOUS_HEAD)
        self.assertEqual(
            0,
            initial.returncode,
            initial.stdout + initial.stderr,
        )

        conn = await self._connect()
        try:
            user_id = await conn.fetchval(
                """
                INSERT INTO users (
                    tg_user_id, tg_username, full_name, allowed, banned,
                    warnings, ban_count
                )
                VALUES ($1, $2, $3, true, false, 0, 0)
                RETURNING id
                """,
                1001,
                "alice",
                "Alice",
            )
            club_id = await conn.fetchval(
                "INSERT INTO clubs (name) VALUES ($1) RETURNING id",
                "Jazz Club",
            )
            slot_id = await conn.fetchval(
                """
                INSERT INTO weekly_slots (weekday, hour, group_name, club_id)
                VALUES ($1, $2, $3, $4)
                RETURNING id
                """,
                1,
                18,
                "Jazz",
                club_id,
            )
            orphan_leader_id = await conn.fetchval(
                """
                INSERT INTO club_leaders (club_id, user_id)
                VALUES (NULL, $1)
                RETURNING id
                """,
                user_id,
            )
            cancellation_id = await conn.fetchval(
                """
                INSERT INTO club_slot_cancellations (
                    club_id, weekly_slot_id, date, cancelled_by_user_id
                )
                VALUES ($1, $2, $3, $4)
                RETURNING id
                """,
                club_id,
                slot_id,
                date(2026, 5, 19),
                user_id,
            )
            await conn.execute(
                """
                INSERT INTO club_slot_cancellations (
                    club_id, weekly_slot_id, date, cancelled_by_user_id
                )
                VALUES ($1, $2, $3, $4)
                """,
                None,
                slot_id,
                date(2026, 5, 26),
                user_id,
            )
            booking_id = await conn.fetchval(
                """
                INSERT INTO bookings (user_id, date, hour, is_weekly)
                VALUES ($1, $2, $3, false)
                RETURNING id
                """,
                user_id,
                date(2026, 6, 1),
                10,
            )
            old_gift_id = await conn.fetchval(
                """
                INSERT INTO gift_offers (
                    booking_id, giver_user_id, recipient_user_id, status
                )
                VALUES ($1, $2, $3, 'pending')
                RETURNING id
                """,
                booking_id,
                user_id,
                user_id,
            )
            new_gift_id = await conn.fetchval(
                """
                INSERT INTO gift_offers (
                    booking_id, giver_user_id, recipient_user_id, status
                )
                VALUES ($1, $2, $3, 'pending')
                RETURNING id
                """,
                booking_id,
                user_id,
                user_id,
            )

            swap_values = (
                user_id,
                user_id,
                date(2026, 6, 1),
                11,
                date(2026, 6, 2),
                12,
            )
            old_swap_id = await conn.fetchval(
                """
                INSERT INTO swap_offers (
                    giver_user_id, receiver_user_id,
                    give_date, give_hour, want_date, want_hour, status
                )
                VALUES ($1, $2, $3, $4, $5, $6, 'pending')
                RETURNING id
                """,
                *swap_values,
            )
            new_swap_id = await conn.fetchval(
                """
                INSERT INTO swap_offers (
                    giver_user_id, receiver_user_id,
                    give_date, give_hour, want_date, want_hour, status
                )
                VALUES ($1, $2, $3, $4, $5, $6, 'pending')
                RETURNING id
                """,
                *swap_values,
            )
            other_swap_id = await conn.fetchval(
                """
                INSERT INTO swap_offers (
                    giver_user_id, receiver_user_id,
                    give_date, give_hour, want_date, want_hour, status
                )
                VALUES ($1, $2, $3, $4, $5, $6, 'pending')
                RETURNING id
                """,
                user_id,
                user_id,
                date(2026, 6, 1),
                11,
                date(2026, 6, 2),
                13,
            )
        finally:
            await conn.close()

        upgraded = await self._run_alembic("upgrade", "head")
        self.assertEqual(0, upgraded.returncode, upgraded.stdout + upgraded.stderr)

        conn = await self._connect()
        try:
            leader_rows = await conn.fetchval("SELECT COUNT(*) FROM club_leaders")
            self.assertEqual(0, leader_rows)
            self.assertIsNotNone(orphan_leader_id)

            club_id_nullable = await conn.fetchval(
                """
                SELECT is_nullable
                FROM information_schema.columns
                WHERE table_name = 'club_leaders' AND column_name = 'club_id'
                """
            )
            self.assertEqual("NO", club_id_nullable)

            cancelled_by_nullable = await conn.fetchval(
                """
                SELECT is_nullable
                FROM information_schema.columns
                WHERE table_name = 'club_slot_cancellations'
                  AND column_name = 'cancelled_by_user_id'
                """
            )
            self.assertEqual("YES", cancelled_by_nullable)
            delete_rule = await conn.fetchval(
                """
                SELECT delete_rule
                FROM information_schema.referential_constraints
                WHERE constraint_name =
                    'club_slot_cancellations_cancelled_by_user_id_fkey'
                """
            )
            self.assertEqual("SET NULL", delete_rule)
            saved_cancellations = await conn.fetchval(
                """
                SELECT COUNT(*)
                FROM club_slot_cancellations
                WHERE cancelled_by_user_id = $1
                """,
                user_id,
            )
            self.assertEqual(2, saved_cancellations)
            saved_cancellation_id = await conn.fetchval(
                """
                SELECT id
                FROM club_slot_cancellations
                WHERE club_id = $1 AND weekly_slot_id = $2
                """,
                club_id,
                slot_id,
            )
            self.assertEqual(cancellation_id, saved_cancellation_id)

            club_indexes = {
                row["indexname"]: row["indexdef"]
                for row in await conn.fetch(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE tablename = 'clubs'"
                )
            }
            self.assertIn("ix_clubs_name", club_indexes)
            self.assertIn("UNIQUE INDEX", club_indexes["ix_clubs_name"])
            self.assertNotIn("clubs_name_key", club_indexes)
            lower_index = club_indexes.get("uq_clubs_name_lower")
            self.assertIsNotNone(lower_index)
            assert lower_index is not None
            self.assertIn("UNIQUE INDEX", lower_index)
            self.assertIn("lower(", lower_index)
            with self.assertRaises(asyncpg.UniqueViolationError):
                async with conn.transaction():
                    await conn.execute(
                        "INSERT INTO clubs (name) VALUES ($1)",
                        "jazz club",
                    )

            warning_events_table = await conn.fetchval(
                "SELECT to_regclass('public.warning_events')"
            )
            self.assertIsNotNone(warning_events_table)

            gift_statuses = {
                row["id"]: row["status"]
                for row in await conn.fetch("SELECT id, status FROM gift_offers")
            }
            self.assertEqual("cancelled", gift_statuses[old_gift_id])
            self.assertEqual("pending", gift_statuses[new_gift_id])

            swap_statuses = {
                row["id"]: row["status"]
                for row in await conn.fetch("SELECT id, status FROM swap_offers")
            }
            self.assertEqual("cancelled", swap_statuses[old_swap_id])
            self.assertEqual("pending", swap_statuses[new_swap_id])
            self.assertEqual("pending", swap_statuses[other_swap_id])

            await conn.execute(
                """
                UPDATE club_slot_cancellations
                SET cancelled_by_user_id = NULL
                WHERE id = $1
                """,
                cancellation_id,
            )
            failed_downgrade = await self._run_alembic("downgrade", "-1")
            self.assertNotEqual(0, failed_downgrade.returncode)
            failed_output = failed_downgrade.stdout + failed_downgrade.stderr
            self.assertIn("RuntimeError", failed_output)
            self.assertIn("cancelled_by_user_id IS NULL", failed_output)
            self.assertIsNotNone(
                await conn.fetchval("SELECT to_regclass('public.warning_events')")
            )

            await conn.execute(
                """
                UPDATE club_slot_cancellations
                SET cancelled_by_user_id = $1
                WHERE id = $2
                """,
                user_id,
                cancellation_id,
            )
            downgraded = await self._run_alembic("downgrade", "-1")
            self.assertEqual(
                0, downgraded.returncode, downgraded.stdout + downgraded.stderr
            )

            self.assertIsNone(
                await conn.fetchval("SELECT to_regclass('public.warning_events')")
            )
            club_id_nullable = await conn.fetchval(
                """
                SELECT is_nullable
                FROM information_schema.columns
                WHERE table_name = 'club_leaders' AND column_name = 'club_id'
                """
            )
            self.assertEqual("YES", club_id_nullable)
            cancelled_by_nullable = await conn.fetchval(
                """
                SELECT is_nullable
                FROM information_schema.columns
                WHERE table_name = 'club_slot_cancellations'
                  AND column_name = 'cancelled_by_user_id'
                """
            )
            self.assertEqual("NO", cancelled_by_nullable)
        finally:
            await conn.close()
