from datetime import date, timedelta
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch

from sqlalchemy import func, select

from app.bot.handlers import admin_bookings
from app.core.reset_gate import is_reset_in_progress, set_reset_in_progress
from app.models.booking import Booking
from app.models.user import User
from app.services import scheduler_service
from app.services.booking_service import cancel_booking_by_admin
from app.services.time_service import today_tz
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase


def _session_cm(db):
    session_cm = AsyncMock()
    session_cm.__aenter__.return_value = db
    session_cm.__aexit__.return_value = False
    return session_cm


class _SessionFactory:
    def __init__(self, sessionmaker) -> None:
        self._sessionmaker = sessionmaker
        self._cm = None

    async def __aenter__(self):
        self._cm = self._sessionmaker()
        return await self._cm.__aenter__()

    async def __aexit__(self, exc_type, exc, traceback):
        if self._cm is not None:
            return await self._cm.__aexit__(exc_type, exc, traceback)
        return False


class WeeklyResetJobTests(IsolatedAsyncioTestCase):
    async def test_weekly_job_announces_reset_without_clearing_claim(self) -> None:
        set_reset_in_progress(False)
        bot = SimpleNamespace(send_message=AsyncMock())

        async def fake_config(key: str):
            return {
                "admin_chat_id": -100,
                "member_chat_id": -200,
                "member_topic_id": 7,
            }.get(key)

        session = AsyncMock()
        session.execute.return_value = SimpleNamespace(scalar=lambda: True)
        with (
            patch.object(scheduler_service, "get_runtime_config", new=fake_config),
            patch.object(
                scheduler_service,
                "AsyncSessionLocal",
                new=Mock(return_value=_session_cm(session)),
            ),
        ):
            await scheduler_service.weekly_reset_job(bot)

        self.assertFalse(is_reset_in_progress())
        executed = [str(call.args[0]) for call in session.execute.await_args_list]
        self.assertEqual(len(executed), 2)
        self.assertIn("pg_try_advisory_lock", executed[0])
        self.assertIn("pg_advisory_unlock", executed[1])
        texts = [call.args[1] for call in bot.send_message.await_args_list]
        self.assertEqual(
            texts,
            [
                "Weekly reset completed.",
                "Weekly reset completed. The new booking week is open.",
            ],
        )
        for message in texts:
            self.assertNotIn("cleared", message.lower())
            self.assertNotIn("—", message)
            self.assertNotIn("–", message)
        member_call = bot.send_message.await_args_list[1]
        self.assertEqual(member_call.kwargs["message_thread_id"], 7)


class AdminRemovalGuardTests(IsolatedAsyncioTestCase):
    def _callback(self, data: str):
        return SimpleNamespace(
            data=data,
            from_user=SimpleNamespace(id=1),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
            answer=AsyncMock(),
        )

    def test_removable_dates_exclude_past_days(self) -> None:
        week = [date(2026, 5, 11) + timedelta(days=offset) for offset in range(7)]
        with (
            patch.object(admin_bookings, "get_current_week_dates", return_value=week),
            patch.object(admin_bookings, "today_tz", return_value=date(2026, 5, 14)),
        ):
            dates = admin_bookings._removable_dates()

        self.assertEqual(dates[0], date(2026, 5, 14))
        self.assertNotIn(date(2026, 5, 13), dates)
        self.assertIn(date(2026, 5, 24), dates)

    async def test_removable_days_skip_started_slots(self) -> None:
        today = date(2026, 5, 14)
        yesterday = date(2026, 5, 13)
        db = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    SimpleNamespace(
                        all=lambda: [
                            (yesterday, 18),
                            (today, 8),
                            (today, 20),
                        ]
                    ),
                    SimpleNamespace(all=lambda: []),
                    SimpleNamespace(all=lambda: [(10, today.weekday(), 18)]),
                ]
            )
        )

        with (
            patch.object(
                admin_bookings,
                "_removable_dates",
                return_value=[yesterday, today],
            ),
            patch.object(
                admin_bookings,
                "is_future_slot",
                side_effect=lambda target_date, hour: (
                    target_date == today and hour >= 18
                ),
            ),
        ):
            dates = await admin_bookings._remove_booking_days_with_bookings(db)

        self.assertEqual(dates, [today])

    async def test_day_listing_hides_already_started_bookings(self) -> None:
        today = date(2026, 5, 14)
        past_booking = SimpleNamespace(id=1, date=today, hour=8)
        future_booking = SimpleNamespace(id=2, date=today, hour=20)
        user = SimpleNamespace(id=1, full_name="Member", tg_username="member")
        db = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    SimpleNamespace(
                        all=lambda: [(past_booking, user), (future_booking, user)]
                    ),
                    SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [])),
                    SimpleNamespace(all=lambda: []),
                ]
            )
        )
        callback = self._callback(f"rmbday_{today.isoformat()}")

        with (
            patch.object(
                admin_bookings, "is_admin_by_tg_id", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_bookings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(
                admin_bookings,
                "is_future_slot",
                side_effect=lambda target_date, hour: hour >= 18,
            ),
            patch.object(admin_bookings, "safe_answer_callback", AsyncMock()),
        ):
            await admin_bookings.handle_remove_booking_day(callback)

        markup = callback.message.edit_text.await_args.kwargs["reply_markup"]
        callback_data = [
            button.callback_data for row in markup.inline_keyboard for button in row
        ]
        self.assertIn("rmbconfirm_b_2", callback_data)
        self.assertNotIn("rmbconfirm_b_1", callback_data)

    async def test_confirm_refuses_started_booking(self) -> None:
        today = date(2026, 5, 14)
        booking = SimpleNamespace(id=3, date=today, hour=8)
        user = SimpleNamespace(full_name="Name", tg_username="name")
        db = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(first=lambda: (booking, user))
            )
        )
        callback = self._callback("rmbconfirm_b_3")

        with (
            patch.object(
                admin_bookings, "is_admin_by_tg_id", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_bookings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_bookings, "is_future_slot", return_value=False),
        ):
            await admin_bookings.handle_remove_booking_confirm(callback)

        callback.answer.assert_awaited_once_with(
            "Booking has already started.", show_alert=True
        )
        callback.message.edit_text.assert_not_awaited()

    async def test_do_refuses_booking_that_started_after_preview(self) -> None:
        booking = SimpleNamespace(id=3, date=date(2026, 5, 14), hour=8)
        user = SimpleNamespace(full_name="Name", tg_username="name")
        db = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(first=lambda: (booking, user))
            )
        )
        callback = self._callback("rmbdo_b_3")
        cancel = AsyncMock(return_value=True)

        with (
            patch.object(
                admin_bookings, "is_admin_by_tg_id", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_bookings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_bookings, "is_future_slot", return_value=False),
            patch.object(admin_bookings, "cancel_booking_by_admin", cancel),
        ):
            await admin_bookings.handle_remove_booking_do(callback)

        callback.answer.assert_awaited_once_with(
            "Booking has already started.", show_alert=True
        )
        cancel.assert_not_awaited()

    async def test_confirm_refuses_started_weekly_occurrence(self) -> None:
        slot = SimpleNamespace(id=7, weekday=3, hour=8, group_name="Band")
        db = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(first=lambda: (slot, "Band Club"))
            )
        )
        callback = self._callback("rmbconfirm_w_7_2026-05-14")

        with (
            patch.object(
                admin_bookings, "is_admin_by_tg_id", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_bookings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_bookings, "is_future_slot", return_value=False),
        ):
            await admin_bookings.handle_remove_booking_confirm(callback)

        callback.answer.assert_awaited_once_with(
            "Booking has already started.", show_alert=True
        )
        callback.message.edit_text.assert_not_awaited()


@skipUnless(
    POSTGRES_TEST_DATABASE_URL,
    "set MUSICROOM_POSTGRES_TEST_DATABASE_URL to run Postgres history tests",
)
class HistoryPostgresTests(PostgresSchemaTestCase):
    async def test_weekly_job_keeps_past_bookings(self) -> None:
        past_day = today_tz() - timedelta(days=1)
        async with self.sessionmaker() as db:
            db.add(
                User(
                    id=1,
                    tg_user_id=1001,
                    tg_username="member",
                    full_name="Member",
                    allowed=True,
                )
            )
            await db.flush()
            db.add(
                Booking(
                    user_id=1,
                    date=past_day,
                    hour=10,
                    is_weekly=False,
                )
            )
            await db.commit()

        bot = SimpleNamespace(send_message=AsyncMock())
        with (
            patch.object(
                scheduler_service,
                "AsyncSessionLocal",
                new=Mock(side_effect=lambda: _SessionFactory(self.sessionmaker)),
            ),
            patch.object(
                scheduler_service,
                "get_runtime_config",
                new=AsyncMock(return_value=None),
            ),
        ):
            await scheduler_service.weekly_reset_job(bot)

        async with self.sessionmaker() as db:
            rows = (
                (
                    await db.execute(
                        select(Booking).where(
                            Booking.date == past_day, Booking.hour == 10
                        )
                    )
                )
                .scalars()
                .all()
            )

        self.assertEqual(len(rows), 1)

    async def test_cancel_booking_by_admin_refuses_past_slot(self) -> None:
        past_day = date(2020, 1, 1)
        future_day = date(2099, 1, 1)
        async with self.sessionmaker() as db:
            db.add(
                User(
                    id=1,
                    tg_user_id=1001,
                    tg_username="member",
                    full_name="Member",
                    allowed=True,
                )
            )
            await db.flush()
            db.add_all(
                [
                    Booking(id=1, user_id=1, date=past_day, hour=10),
                    Booking(id=2, user_id=1, date=future_day, hour=10),
                ]
            )
            await db.commit()

        async with self.sessionmaker() as db:
            past_cancelled = await cancel_booking_by_admin(db, 1)
            future_cancelled = await cancel_booking_by_admin(db, 2)

        self.assertFalse(past_cancelled)
        self.assertTrue(future_cancelled)
        async with self.sessionmaker() as db:
            remaining_ids = (
                (await db.execute(select(Booking.id).order_by(Booking.id)))
                .scalars()
                .all()
            )
        self.assertEqual(remaining_ids, [1])

    async def test_remove_picker_does_not_list_past_booking_dates(self) -> None:
        past_day = today_tz() - timedelta(days=1)
        future_day = today_tz() + timedelta(days=1)
        async with self.sessionmaker() as db:
            db.add(
                User(
                    id=1,
                    tg_user_id=1001,
                    tg_username="member",
                    full_name="Member",
                    allowed=True,
                )
            )
            await db.flush()
            db.add_all(
                [
                    Booking(id=1, user_id=1, date=past_day, hour=18),
                    Booking(id=2, user_id=1, date=future_day, hour=18),
                ]
            )
            await db.commit()

        async with self.sessionmaker() as db:
            dates = await admin_bookings._remove_booking_days_with_bookings(db)
            count = (await db.execute(select(func.count(Booking.id)))).scalar_one()

        self.assertEqual(count, 2)
        self.assertNotIn(past_day, dates)
        self.assertIn(future_day, dates)
