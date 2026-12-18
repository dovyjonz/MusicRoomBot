from datetime import date
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app.bot.handlers.admin_commands_config import cmd_add_weekly
from app.models.weekly_slot import WeeklySlot
from app.services.club_service import WeeklySlotReservation


class AddWeeklyCommandTests(IsolatedAsyncioTestCase):
    def _message(self, text: str):
        return SimpleNamespace(
            text=text,
            from_user=SimpleNamespace(id=1),
            bot=SimpleNamespace(send_message=AsyncMock()),
            answer=AsyncMock(),
        )

    async def test_add_weekly_rejects_invalid_hours(self) -> None:
        for hour in ("99", "-1"):
            message = self._message(f"/add_weekly Monday {hour} Band")
            with (
                patch(
                    "app.bot.handlers.admin_commands_config.check_admin_and_reply",
                    new=AsyncMock(return_value=True),
                ),
                patch(
                    "app.bot.handlers.admin_commands_config.reserve_weekly_slot",
                    new=AsyncMock(),
                ) as reserve,
            ):
                await cmd_add_weekly(message)

            reserve.assert_not_awaited()
            message.answer.assert_awaited_once_with("Hour must be between 0 and 23.")

    async def test_add_weekly_rejects_non_integer_hour(self) -> None:
        message = self._message("/add_weekly Monday abc Band")
        with patch(
            "app.bot.handlers.admin_commands_config.check_admin_and_reply",
            new=AsyncMock(return_value=True),
        ):
            await cmd_add_weekly(message)

        message.answer.assert_awaited_once_with("Hour must be an integer.")

    async def test_add_weekly_accepts_lowercase_weekday_and_uses_shared_command(
        self,
    ) -> None:
        message = self._message("/add_weekly monday 18 Band")
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = AsyncMock()
        session_cm.__aexit__.return_value = False
        result = WeeklySlotReservation(
            status="assigned",
            slot=WeeklySlot(id=1, weekday=0, hour=18, group_name="Band"),
            cancelled_bookings=(
                (1001, date(2026, 3, 30), 18),
                (1002, date(2026, 4, 6), 18),
            ),
        )
        with (
            patch(
                "app.bot.handlers.admin_commands_config.check_admin_and_reply",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.admin_commands_config.AsyncSessionLocal",
                return_value=session_cm,
            ),
            patch(
                "app.bot.handlers.admin_commands_config.reserve_weekly_slot",
                new=AsyncMock(return_value=result),
            ) as reserve,
            patch(
                "app.bot.handlers.admin_commands_config.notify_weekly_slot_bookings_cancelled",
                new=AsyncMock(),
            ) as notify,
        ):
            await cmd_add_weekly(message)

        reserve.assert_awaited_once()
        self.assertEqual(reserve.await_args.kwargs["weekday"], 0)
        self.assertEqual(reserve.await_args.kwargs["hour"], 18)
        self.assertEqual(reserve.await_args.kwargs["group_name"], "Band")
        self.assertIsNone(reserve.await_args.kwargs["club_id"])
        notify.assert_awaited_once_with(message.bot, result.cancelled_bookings)
        self.assertIn(
            "Weekly slot set: Monday 18:00 for Band.",
            message.answer.await_args.args[0],
        )
        self.assertIn(
            "2 conflicting booking(s) found and cancelled.",
            message.answer.await_args.args[0],
        )

    async def test_add_weekly_rejects_invalid_weekday(self) -> None:
        message = self._message("/add_weekly Funday 18 Band")
        with patch(
            "app.bot.handlers.admin_commands_config.check_admin_and_reply",
            new=AsyncMock(return_value=True),
        ):
            await cmd_add_weekly(message)

        self.assertIn("Invalid weekday name", message.answer.await_args.args[0])
