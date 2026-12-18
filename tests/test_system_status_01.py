from datetime import datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from app.bot.handlers.admin_commands import cmd_system_status
from app.bot.handlers.admin_system import admin_system_status
from app.services.system_status import collect_system_status


def _status(timezone: str = "Europe/Berlin") -> dict:
    return {
        "timezone": timezone,
        "config": {
            "weekly_limit": 2,
            "reminder_hours": 2,
            "late_minutes": 10,
            "slot_length": 60,
            "geo_radius": 50.0,
            "geo_center_lat": None,
            "geo_center_lon": None,
            "admin_chat_id": None,
        },
        "total_users": 1,
        "allowed_users": 1,
        "week_bookings": 0,
        "metrics": {"counters": [], "timings": []},
    }


class CollectSystemStatusTimezoneTests(IsolatedAsyncioTestCase):
    async def test_collect_system_status_exposes_configured_timezone(self) -> None:
        session = AsyncMock()
        session.execute.return_value = SimpleNamespace(scalar=lambda: 0)
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = session
        session_cm.__aexit__.return_value = False

        with (
            patch("app.services.system_status.TIMEZONE", "Europe/Berlin"),
            patch(
                "app.services.system_status.AsyncSessionLocal", return_value=session_cm
            ),
            patch(
                "app.services.system_status.get_runtime_all",
                new=AsyncMock(return_value={"weekly_limit": 2}),
            ),
        ):
            status = await collect_system_status()

        self.assertEqual("Europe/Berlin", status["timezone"])
        self.assertEqual({"weekly_limit": 2}, status["config"])


class SystemStatusHandlerTimezoneTests(IsolatedAsyncioTestCase):
    async def test_callback_status_renders_status_timezone(self) -> None:
        callback = SimpleNamespace(
            data="admin_sys_status",
            bot=SimpleNamespace(),
            from_user=SimpleNamespace(id=1),
        )
        now = datetime(2026, 5, 19, 14, 0, tzinfo=ZoneInfo("Europe/Berlin"))

        with (
            patch(
                "app.bot.handlers.admin_system.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.admin_system.safe_answer_callback",
                new=AsyncMock(),
            ),
            patch(
                "app.bot.handlers.admin_system.collect_system_status",
                new=AsyncMock(return_value=_status("Europe/Berlin")),
            ),
            patch("app.bot.handlers.admin_system.now_tz", return_value=now),
            patch(
                "app.bot.handlers.admin_system.edit_or_answer",
                new=AsyncMock(),
            ) as edit_or_answer,
            patch("app.bot.handlers.admin_system.admin_back_kb", return_value=None),
        ):
            await admin_system_status(callback)

        text = edit_or_answer.await_args.args[1]
        self.assertIn("Time now (Europe/Berlin): 2026-05-19 14:00:00", text)

    async def test_command_status_renders_status_timezone(self) -> None:
        message = SimpleNamespace(answer=AsyncMock())
        now = datetime(2026, 5, 19, 14, 0, tzinfo=ZoneInfo("Europe/Berlin"))

        with (
            patch(
                "app.bot.handlers.admin_commands.check_admin_and_reply",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.admin_commands.collect_system_status",
                new=AsyncMock(return_value=_status("Europe/Berlin")),
            ),
            patch(
                "app.bot.handlers.admin_commands.get_scheduler_jobs",
                return_value=[],
            ),
            patch("app.bot.handlers.admin_commands.now_tz", return_value=now),
        ):
            await cmd_system_status(message)

        text = message.answer.await_args.args[0]
        self.assertIn("Time now (Europe/Berlin): 2026-05-19 14:00:00", text)
