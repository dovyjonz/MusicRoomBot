from datetime import datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch
from zoneinfo import ZoneInfo

from aiogram.types import Chat, Location, Message

from app.bot.handlers.location import (
    handle_location,
    location_permission_error,
    prompt_inline_location,
    router,
)
from app.core.config import TIMEZONE
from app.services.geo_service import GeoConfig
from app.services.time_service import now_tz


class LocationHandlerTests(IsolatedAsyncioTestCase):
    async def test_check_in_builds_menu_before_session_exit(self) -> None:
        now = now_tz().replace(minute=0, second=0, microsecond=0)
        message = SimpleNamespace(
            location=SimpleNamespace(
                latitude=0.0,
                longitude=0.0,
                horizontal_accuracy=None,
            ),
            from_user=SimpleNamespace(id=10),
            answer=AsyncMock(),
        )
        user = SimpleNamespace(id=20)
        booking = SimpleNamespace(
            id=30,
            user_id=user.id,
            date=now.date(),
            hour=now.astimezone(ZoneInfo(TIMEZONE)).hour,
            absence_reported=False,
            attendance_verified=False,
        )
        session = AsyncMock()
        session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=user))
        session.scalars.return_value = []
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = session
        session_cm.__aexit__.return_value = False
        menu = SimpleNamespace(keyboard=[])

        async def build_menu(db, tg_id):
            self.assertIs(db, session)
            session_cm.__aexit__.assert_not_awaited()
            return menu

        with (
            patch("app.bot.handlers.location.now_tz", return_value=now),
            patch(
                "app.bot.handlers.location.AsyncSessionLocal", return_value=session_cm
            ),
            patch(
                "app.bot.handlers.location.is_admin", new=AsyncMock(return_value=False)
            ),
            patch(
                "app.bot.handlers.location.get_geo_config",
                new=AsyncMock(return_value=GeoConfig(0.0, 0.0, 50.0)),
            ),
            patch(
                "app.bot.handlers.location.get_late_minutes",
                new=AsyncMock(return_value=10),
            ),
            patch(
                "app.bot.handlers.location.get_current_booking",
                new=AsyncMock(return_value=booking),
            ),
            patch("app.bot.handlers.location.get_main_menu_kb", side_effect=build_menu),
            patch(
                "app.bot.handlers.location.mark_attendance_chain_verified",
                new=AsyncMock(return_value=True),
            ) as mark_attendance,
        ):
            await handle_location(message)

        mark_attendance.assert_awaited_once()
        session.commit.assert_not_awaited()
        self.assertIn("✅ *Check-in confirmed*", message.answer.await_args.args[0])
        self.assertIs(message.answer.await_args.kwargs["reply_markup"], menu)

    async def _send_admin_location(self, booking):
        message = SimpleNamespace(
            location=SimpleNamespace(latitude=0.0, longitude=0.0),
            from_user=SimpleNamespace(id=10),
            answer=AsyncMock(),
        )
        user = SimpleNamespace(id=20)
        session = AsyncMock()
        session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=user))
        session.scalars.return_value = []
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = session
        session_cm.__aexit__.return_value = False

        with (
            patch(
                "app.bot.handlers.location.now_tz",
                return_value=now_tz().replace(minute=0, second=0, microsecond=0),
            ),
            patch(
                "app.bot.handlers.location.AsyncSessionLocal", return_value=session_cm
            ),
            patch(
                "app.bot.handlers.location.is_admin", new=AsyncMock(return_value=True)
            ),
            patch(
                "app.bot.handlers.location.get_geo_config",
                new=AsyncMock(return_value=GeoConfig(0.0, 0.0, 50.0)),
            ),
            patch(
                "app.bot.handlers.location.get_late_minutes",
                new=AsyncMock(return_value=10),
            ),
            patch(
                "app.bot.handlers.location.get_current_booking",
                new=AsyncMock(return_value=booking),
            ),
            patch(
                "app.bot.handlers.location.get_main_menu_kb",
                new=AsyncMock(return_value=SimpleNamespace(keyboard=[])),
            ),
            patch(
                "app.bot.handlers.location.mark_attendance_chain_verified",
                new=AsyncMock(return_value=True),
            ) as mark_attendance,
        ):
            await handle_location(message)

        return message.answer.await_args.args[0], mark_attendance

    async def test_admin_with_current_booking_checks_in(self) -> None:
        now = now_tz().replace(minute=0, second=0, microsecond=0)
        booking = SimpleNamespace(
            id=30,
            user_id=20,
            date=now.date(),
            hour=now.hour,
            absence_reported=False,
            attendance_verified=False,
        )

        reply, mark_attendance = await self._send_admin_location(booking)

        mark_attendance.assert_awaited_once()
        self.assertIn("✅ *Check-in confirmed*", reply)

    async def test_admin_without_booking_gets_distance_check(self) -> None:
        reply, mark_attendance = await self._send_admin_location(None)

        mark_attendance.assert_not_awaited()
        self.assertIn("Admin distance check", reply)

    async def test_permission_error_restores_main_menu(self) -> None:
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=10),
            answer=AsyncMock(),
        )
        session = AsyncMock()
        session.execute.return_value = Mock(scalar_one_or_none=Mock(return_value=None))
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = session
        session_cm.__aexit__.return_value = False
        menu = SimpleNamespace(keyboard=[])

        with (
            patch(
                "app.bot.handlers.location.AsyncSessionLocal", return_value=session_cm
            ),
            patch(
                "app.bot.handlers.location.get_main_menu_kb",
                new=AsyncMock(return_value=menu),
            ),
        ):
            await location_permission_error(message)

        message.answer.assert_awaited_once()
        self.assertIs(message.answer.await_args.kwargs["reply_markup"], menu)
        self.assertEqual(message.answer.await_args.kwargs["parse_mode"], "Markdown")

    async def test_permission_error_filter_accepts_button_text_only(self) -> None:
        handler = next(
            handler
            for handler in router.message.handlers
            if handler.callback is location_permission_error
        )
        message = Message(
            message_id=1,
            date=datetime(2026, 5, 19, tzinfo=ZoneInfo(TIMEZONE)),
            chat=Chat(id=1, type="private"),
            text="📍 Send Location",
        )
        matched, _ = await handler.check(message)
        self.assertTrue(matched)
        with_location = message.model_copy(
            update={"location": Location(latitude=0, longitude=0)}
        )
        matched, _ = await handler.check(with_location)
        self.assertFalse(matched)

    async def test_unconfigured_center_returns_admin_notice(self) -> None:
        message = SimpleNamespace(
            location=Location(latitude=0, longitude=0),
            from_user=SimpleNamespace(id=10),
            answer=AsyncMock(),
        )
        with patch(
            "app.bot.handlers.location.get_geo_config",
            new=AsyncMock(return_value=GeoConfig(None, None, 50)),
        ):
            await handle_location(message)
        message.answer.assert_awaited_once_with(
            "Check-in location is unconfigured. Please contact an admin."
        )

    async def test_inline_prompt_reports_registration_or_finalized_status(self) -> None:
        message = Message(
            message_id=1,
            date=now_tz(),
            chat=Chat(id=1, type="private"),
        )
        for user, verified, expected in (
            (None, False, "/start"),
            (SimpleNamespace(id=20), True, "Already checked in"),
            (SimpleNamespace(id=20), False, "Marked absent"),
        ):
            with self.subTest(expected=expected):
                booking = SimpleNamespace(
                    absence_reported=True, attendance_verified=verified
                )
                callback = SimpleNamespace(
                    answer=AsyncMock(),
                    message=message,
                    from_user=SimpleNamespace(id=10),
                )
                session_cm = AsyncMock()
                session_cm.__aenter__.return_value.execute.return_value = Mock(
                    scalar_one_or_none=Mock(return_value=user)
                )
                with (
                    patch(
                        "app.bot.handlers.location.AsyncSessionLocal",
                        return_value=session_cm,
                    ),
                    patch(
                        "app.bot.handlers.location.get_current_booking",
                        new=AsyncMock(return_value=booking),
                    ),
                    patch(
                        "app.bot.handlers.location.edit_or_answer",
                        new_callable=AsyncMock,
                    ) as edit,
                ):
                    await prompt_inline_location(callback)
                callback.answer.assert_awaited_once()
                self.assertIs(edit.await_args.args[0], message)
                self.assertIn(expected, edit.await_args.args[1])
