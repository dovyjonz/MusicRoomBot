import asyncio
import math
from contextlib import AsyncExitStack
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage
from sqlalchemy import select

from app.bot.handlers.location import handle_location
from app.core.config import TIMEZONE
from app.models.booking import Booking
from app.models.user import User
from app.models.warning_event import WarningEvent
from app.services import attendance_service
from app.services.geo_service import GeoConfig, normalize_geo_config, process_geo_checks
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase


class GeoServiceTests(TestCase):
    def test_normalize_geo_config_parses_numeric_values(self) -> None:
        self.assertEqual(
            normalize_geo_config("51.1", "71.2", "80"),
            GeoConfig(center_lat=51.1, center_lon=71.2, radius=80.0),
        )

    def test_normalize_geo_config_defaults_invalid_center_together(self) -> None:
        self.assertEqual(
            normalize_geo_config("bad", "71.2", "80"),
            GeoConfig(center_lat=None, center_lon=None, radius=80.0),
        )

    def test_normalize_geo_config_defaults_invalid_radius(self) -> None:
        self.assertEqual(
            normalize_geo_config("51.1", "71.2", None),
            GeoConfig(center_lat=51.1, center_lon=71.2, radius=50.0),
        )

    def test_normalize_geo_config_rejects_non_finite_values(self) -> None:
        config = normalize_geo_config("nan", "nan", "nan")

        self.assertIsNone(config.center_lat)
        self.assertIsNone(config.center_lon)
        self.assertEqual(config.radius, 50.0)
        self.assertFalse(math.isnan(config.radius))

    def test_normalize_geo_config_rejects_inf_and_non_positive_radius(self) -> None:
        for radius in ("inf", "-inf", "0", "-5"):
            config = normalize_geo_config("51.1", "71.2", radius)
            self.assertEqual(config.radius, 50.0, radius)

        config = normalize_geo_config("inf", "-inf", "80")
        self.assertIsNone(config.center_lat)
        self.assertIsNone(config.center_lon)


class GeoPromptTests(IsolatedAsyncioTestCase):
    async def test_geo_prompt_uses_location_request_keyboard(self) -> None:
        query_result = SimpleNamespace(
            all=lambda: [(7, 3, 10)],
        )
        read_session = AsyncMock()
        read_session.execute.return_value = query_result
        read_cm = AsyncMock()
        read_cm.__aenter__.return_value = read_session
        read_cm.__aexit__.return_value = False

        write_session = AsyncMock()
        write_cm = AsyncMock()
        write_cm.__aenter__.return_value = write_session
        write_cm.__aexit__.return_value = False

        write_session.execute.return_value = SimpleNamespace(all=lambda: [])
        bot = AsyncMock()

        with (
            patch(
                "app.services.geo_service.AsyncSessionLocal",
                side_effect=[read_cm, write_cm, write_cm],
            ),
            patch(
                "app.services.geo_service.now_tz",
                return_value=datetime(2026, 5, 19, 14, 0, tzinfo=ZoneInfo(TIMEZONE)),
            ),
            patch(
                "app.services.attendance_service.get_runtime_config",
                new=AsyncMock(return_value="120"),
            ),
            patch(
                "app.services.geo_service.is_first_in_chain",
                new=AsyncMock(return_value=True),
            ),
        ):
            await process_geo_checks(bot)

        bot.send_message.assert_awaited_once()
        reply_markup = bot.send_message.await_args.kwargs["reply_markup"]
        button = reply_markup.keyboard[0][0]
        self.assertEqual(button.text, "📍 Send Location")
        self.assertTrue(button.request_location)
        write_session.commit.assert_awaited_once()

    async def test_geo_expiry_query_excludes_already_verified_bookings(self) -> None:
        read_session = AsyncMock()
        read_session.execute.return_value = SimpleNamespace(all=lambda: [])
        read_cm = AsyncMock()
        read_cm.__aenter__.return_value = read_session
        read_cm.__aexit__.return_value = False

        bot = AsyncMock()

        with (
            patch("app.services.geo_service.AsyncSessionLocal", return_value=read_cm),
            patch(
                "app.services.geo_service.now_tz",
                return_value=datetime(2026, 5, 19, 14, 11, tzinfo=ZoneInfo(TIMEZONE)),
            ),
            patch(
                "app.services.attendance_service.get_runtime_config",
                new=AsyncMock(return_value="10"),
            ),
        ):
            await process_geo_checks(bot)

        expiry_stmt = read_session.execute.await_args_list[-1].args[0]
        where_criteria = expiry_stmt.whereclause
        self.assertIn(str(Booking.attendance_verified.is_(False)), str(where_criteria))


@skipUnless(POSTGRES_TEST_DATABASE_URL, "requires disposable Postgres")
class GeoAttendancePostgresTests(PostgresSchemaTestCase):
    now = datetime(2026, 5, 19, 14, tzinfo=ZoneInfo(TIMEZONE))

    async def asyncSetUp(self):
        await super().asyncSetUp()
        stack = await self.enterAsyncContext(AsyncExitStack())
        self.geo_clock = stack.enter_context(
            patch("app.services.geo_service.now_tz", return_value=self.now)
        )
        self.location_clock = stack.enter_context(
            patch("app.bot.handlers.location.now_tz", return_value=self.now)
        )
        for module in (
            "app.services.attendance_service",
            "app.services.warning_service",
        ):
            stack.enter_context(patch(f"{module}.now_tz", return_value=self.now))
        for module in ("app.services.geo_service", "app.bot.handlers.location"):
            stack.enter_context(patch(f"{module}.AsyncSessionLocal", self.sessionmaker))
            stack.enter_context(
                patch(f"{module}.notify_warning_outcome", new_callable=AsyncMock)
            )
        stack.enter_context(
            patch(
                "app.services.attendance_service.get_runtime_config",
                new=AsyncMock(
                    side_effect={"late_minutes": "10", "slot_length": "60"}.__getitem__
                ),
            )
        )
        stack.enter_context(
            patch(
                "app.bot.handlers.location.get_geo_config",
                new=AsyncMock(return_value=GeoConfig(0, 0, 50)),
            )
        )
        async with self.sessionmaker() as db:
            user = User(tg_user_id=10, allowed=True)
            db.add(user)
            await db.commit()
            self.user_id = user.id

    async def _book(self, hour, *, day=None, finalized=False):
        async with self.sessionmaker() as db:
            booking = Booking(
                user_id=self.user_id,
                date=day or self.now.date(),
                hour=hour,
                absence_reported=finalized,
                attendance_verified=finalized,
            )
            db.add(booking)
            await db.commit()
            return booking.id

    async def _state(self):
        async with self.sessionmaker() as db:
            bookings = (
                await db.scalars(select(Booking).order_by(Booking.date, Booking.hour))
            ).all()
            warnings = (await db.get(User, self.user_id)).warnings
            events = (await db.scalars(select(WarningEvent))).all()
            self.assertEqual(warnings, len(events))
            return bookings, warnings

    async def _race(self, *, late=False, expiry_wins=False):
        self.geo_clock.return_value = self.now.replace(minute=10)
        self.location_clock.return_value = self.now.replace(minute=10 if late else 9)
        bot = AsyncMock()
        message = SimpleNamespace(
            location=SimpleNamespace(latitude=0, longitude=0),
            from_user=SimpleNamespace(id=10),
            answer=AsyncMock(),
            bot=bot,
        )
        ready = asyncio.Barrier(2)
        locked = asyncio.Event()
        challenger_ready = asyncio.Event()
        lock_chain = attendance_service._lock_pending_chain

        async def coordinate(db, user_id, booking, *, may_ban):
            await ready.wait()
            # Both callers read the same pending row in separate sessions.
            if not late and may_ban == expiry_wins:
                chain = await lock_chain(db, user_id, booking, may_ban=may_ban)
                locked.set()
                await challenger_ready.wait()
                return chain
            if not late:
                await locked.wait()
                challenger_ready.set()
            return await lock_chain(db, user_id, booking, may_ban=may_ban)

        with patch.object(
            attendance_service, "_lock_pending_chain", side_effect=coordinate
        ):
            await asyncio.wait_for(
                asyncio.gather(handle_location(message), process_geo_checks(bot)),
                timeout=5,
            )
        return message.answer.await_args.args[0], bot

    async def test_verification_wins_race_with_expiry(self):
        await self._book(14)
        reply, bot = await self._race()
        (booking,), warnings = await self._state()
        self.assertTrue(booking.absence_reported and booking.attendance_verified)
        self.assertEqual(warnings, 0)
        self.assertIn("Check-in confirmed", reply)
        bot.send_message.assert_not_awaited()

    async def test_expiry_wins_race_and_location_reports_persisted_absence(self):
        await self._book(14)
        reply, bot = await self._race(expiry_wins=True)
        (booking,), warnings = await self._state()
        self.assertTrue(booking.absence_reported)
        self.assertFalse(booking.attendance_verified)
        self.assertEqual(warnings, 1)
        self.assertIn("Marked absent", reply)
        self.assertIsNotNone(bot.send_message.await_args.kwargs["reply_markup"])

    async def test_late_location_racing_expiry_warns_once_for_two_slots(self):
        # Insert in reverse slot order so booking IDs do not follow chain order.
        await self._book(15)
        await self._book(14)
        reply, _ = await self._race(late=True)
        bookings, warnings = await self._state()
        self.assertEqual(len(bookings), 2)
        self.assertTrue(
            all(b.absence_reported and b.location_prompted for b in bookings)
        )
        self.assertFalse(any(b.attendance_verified for b in bookings))
        self.assertEqual(warnings, 1)
        self.assertIn("Marked absent", reply)

    async def test_warning_failure_rolls_back_absence_and_can_retry(self):
        booking_id = await self._book(14)
        real_record = attendance_service.record_warning_in_tx

        async def fail_after_warning(db, **kwargs):
            await real_record(db, **kwargs)
            raise RuntimeError("warning failure")

        async with self.sessionmaker() as db:
            booking = await db.get(Booking, booking_id)
            with (
                patch.object(
                    attendance_service,
                    "record_warning_in_tx",
                    side_effect=fail_after_warning,
                ),
                self.assertRaisesRegex(RuntimeError, "warning failure"),
            ):
                await attendance_service.mark_chain_absent_and_warn(
                    db, self.user_id, booking
                )
            booking = await db.get(Booking, booking_id, populate_existing=True)
            self.assertFalse(booking.absence_reported)
            self.assertIsNone(booking.attendance_recorded_at)
        _, warnings = await self._state()
        self.assertEqual(warnings, 0)
        self.geo_clock.return_value = self.now.replace(minute=10)
        await process_geo_checks(AsyncMock())
        (booking,), warnings = await self._state()
        self.assertTrue(booking.absence_reported)
        self.assertEqual(warnings, 1)

    async def test_blocked_prompt_stops_retrying_and_booking_expires(self):
        await self._book(14)
        bot = AsyncMock()
        bot.send_message.side_effect = TelegramForbiddenError(
            method=SendMessage(chat_id=10, text="Test"),
            message="Forbidden",
        )
        await process_geo_checks(bot)
        await process_geo_checks(bot)
        bot.send_message.assert_awaited_once()
        (booking,), warnings = await self._state()
        self.assertTrue(booking.location_prompted)
        self.assertEqual(warnings, 0)

        self.geo_clock.return_value = self.now.replace(minute=10)
        bot.send_message.side_effect = None
        await process_geo_checks(bot)
        (booking,), warnings = await self._state()
        self.assertTrue(booking.absence_reported)
        self.assertEqual(warnings, 1)
        self.assertIsNotNone(bot.send_message.await_args.kwargs["reply_markup"])

    async def test_downtime_recovers_yesterday_but_leaves_older_booking_alone(self):
        await self._book(23, day=self.now.date() - timedelta(days=2))
        await self._book(23, day=self.now.date() - timedelta(days=1))
        self.geo_clock.return_value = self.now.replace(hour=1, minute=20)
        await process_geo_checks(AsyncMock())
        (older, yesterday), warnings = await self._state()
        self.assertFalse(older.absence_reported)
        self.assertTrue(yesterday.absence_reported)
        self.assertEqual(warnings, 1)

    async def test_placeholder_booking_is_never_marked_absent(self):
        async with self.sessionmaker() as db:
            placeholder = User(tg_user_id=None, tg_username="ghost", allowed=True)
            db.add(placeholder)
            await db.flush()
            db.add(Booking(user_id=placeholder.id, date=self.now.date(), hour=12))
            await db.commit()
            placeholder_id = placeholder.id
        await process_geo_checks(AsyncMock())
        async with self.sessionmaker() as db:
            booking = await db.scalar(
                select(Booking).where(Booking.user_id == placeholder_id)
            )
            user = await db.get(User, placeholder_id)
            self.assertFalse(booking.absence_reported)
            self.assertEqual(user.warnings, 0)
            self.assertFalse(user.banned)

    async def test_new_slot_after_finalized_previous_slot_prompts_and_expires(self):
        await self._book(14, finalized=True)
        await self._book(15)
        bot = AsyncMock()
        self.geo_clock.return_value = self.now.replace(hour=15)
        await process_geo_checks(bot)
        bot.send_message.assert_awaited_once()
        self.assertTrue(
            bot.send_message.await_args.kwargs["reply_markup"]
            .keyboard[0][0]
            .request_location
        )
        self.geo_clock.return_value = self.now.replace(hour=15, minute=10)
        await process_geo_checks(bot)
        (previous, current), warnings = await self._state()
        self.assertTrue(previous.attendance_verified)
        self.assertTrue(current.absence_reported)
        self.assertFalse(current.attendance_verified)
        self.assertEqual(warnings, 1)

    async def test_location_in_second_slot_uses_pending_chain_deadline(self):
        await self._book(14)
        await self._book(15)
        now = self.now.replace(hour=15, minute=2)
        self.location_clock.return_value = now
        message = SimpleNamespace(
            location=SimpleNamespace(latitude=0, longitude=0),
            from_user=SimpleNamespace(id=10),
            answer=AsyncMock(),
            bot=AsyncMock(),
        )
        with patch("app.services.attendance_service.now_tz", return_value=now):
            await handle_location(message)

        bookings, warnings = await self._state()
        self.assertTrue(
            all(b.absence_reported and not b.attendance_verified for b in bookings)
        )
        self.assertEqual(warnings, 1)
        self.assertIn("Marked absent", message.answer.await_args.args[0])
