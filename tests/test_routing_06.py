from datetime import UTC, datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import Chat, Location, Message, Update, User

from app.bot.handlers import (
    admin_clubs,
    admin_commands,
    admin_dashboard,
    admin_users,
    admin_warnings,
    equipment_request,
    location,
    my_bookings,
)
from app.bot.handlers.admin_shared import AdminInputStates
from app.bot.handlers.equipment_request import EquipmentRequestStates
from app.bot.handlers.my_bookings import GiftBookingStates
from app.bot.main import build_dispatcher
from app.services.geo_service import GeoConfig


class FakeBot:
    id = 42

    def __init__(self) -> None:
        self.calls = []

    async def __call__(self, method, timeout=None):
        self.calls.append(method)
        return None


DP = build_dispatcher()


def _message_update(
    *, text: str | None = None, location: Location | None = None
) -> Update:
    message = Message(
        message_id=1,
        date=datetime.now(UTC),
        chat=Chat(id=42, type="private"),
        from_user=User(id=42, is_bot=False, first_name="T", username="admin"),
        text=text,
        location=location,
    )
    return Update(update_id=1, message=message)


class DispatcherRoutingTests(IsolatedAsyncioTestCase):
    async def _dispatch_with_state(self, state, update: Update):
        bot = FakeBot()
        dp = DP
        key = StorageKey(bot_id=bot.id, chat_id=42, user_id=42)
        await dp.storage.set_state(key, state)
        await dp.storage.set_data(key, {"draft": "keep"})
        await dp.feed_update(bot, update)
        return bot, key, dp

    async def test_location_routes_to_location_router_during_member_wizards(
        self,
    ) -> None:
        for state in (
            EquipmentRequestStates.waiting_club_name,
            GiftBookingStates.waiting_username,
        ):
            with self.subTest(state=state):
                update = _message_update(location=Location(latitude=0, longitude=0))
                with patch(
                    "app.bot.handlers.location.get_geo_config",
                    AsyncMock(return_value=GeoConfig(None, None, 50)),
                ):
                    bot, key, dp = await self._dispatch_with_state(state, update)

                for wizard_router in (equipment_request.router, my_bookings.router):
                    self.assertLess(
                        dp.sub_routers.index(location.router),
                        dp.sub_routers.index(wizard_router),
                    )
                self.assertIn(
                    "Check-in location is unconfigured. Please contact an admin.",
                    [getattr(call, "text", None) for call in bot.calls],
                )
                self.assertEqual(await dp.storage.get_state(key), state)
                self.assertEqual(await dp.storage.get_data(key), {"draft": "keep"})

    async def test_admin_slash_command_routes_to_commands_during_member_wizards(
        self,
    ) -> None:
        for state in (
            EquipmentRequestStates.waiting_club_name,
            GiftBookingStates.waiting_username,
        ):
            with self.subTest(state=state):
                update = _message_update(text="/system_status")
                with (
                    patch.object(
                        admin_commands,
                        "check_admin_and_reply",
                        AsyncMock(return_value=True),
                    ),
                    patch.object(
                        admin_commands,
                        "collect_system_status",
                        AsyncMock(return_value={"config": {}, "timezone": "UTC"}),
                    ),
                    patch.object(admin_commands, "get_scheduler_jobs", return_value=[]),
                ):
                    bot, key, dp = await self._dispatch_with_state(state, update)

                self.assertTrue(
                    any(
                        "System Status:" in getattr(call, "text", "")
                        for call in bot.calls
                    )
                )
                self.assertEqual(await dp.storage.get_state(key), state)
                self.assertEqual(await dp.storage.get_data(key), {"draft": "keep"})

    async def test_admin_slash_command_after_back_from_club_name(self) -> None:
        bot = FakeBot()
        dp = DP
        key = StorageKey(bot_id=bot.id, chat_id=42, user_id=42)
        state = FSMContext(storage=dp.storage, key=key)
        await state.set_state(AdminInputStates.waiting_club_name)
        await state.update_data(admin_action="club_add")
        callback = SimpleNamespace(
            data="admin_clubs",
            bot=bot,
            from_user=SimpleNamespace(id=42, username="admin"),
            message=SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock()),
        )
        with (
            patch.object(
                admin_dashboard,
                "check_admin_callback",
                AsyncMock(return_value=True),
            ),
            patch.object(admin_dashboard, "safe_answer_callback", AsyncMock()),
            patch.object(admin_dashboard, "render_clubs_menu", AsyncMock()),
        ):
            await admin_dashboard.admin_clubs_callback(callback, state)
        self.assertIsNone(await state.get_state())
        self.assertEqual(await state.get_data(), {})

        with (
            patch.object(
                admin_commands,
                "check_admin_and_reply",
                AsyncMock(return_value=True),
            ),
            patch.object(
                admin_commands,
                "collect_system_status",
                AsyncMock(return_value={"config": {}, "timezone": "UTC"}),
            ),
            patch.object(admin_commands, "get_scheduler_jobs", return_value=[]),
        ):
            await dp.feed_update(bot, _message_update(text="/system_status"))
        self.assertTrue(
            any("System Status:" in getattr(call, "text", "") for call in bot.calls)
        )
        self.assertIsNone(await state.get_state())
        self.assertEqual(await state.get_data(), {})

    async def test_admin_slash_command_wins_over_admin_club_name_state(self) -> None:
        update = _message_update(text="/system_status")
        with (
            patch.object(
                admin_commands,
                "check_admin_and_reply",
                AsyncMock(return_value=True),
            ),
            patch.object(
                admin_commands,
                "collect_system_status",
                AsyncMock(return_value={"config": {}, "timezone": "UTC"}),
            ),
            patch.object(admin_commands, "get_scheduler_jobs", return_value=[]),
        ):
            bot, key, dp = await self._dispatch_with_state(
                AdminInputStates.waiting_club_name, update
            )
        self.assertTrue(
            any("System Status:" in getattr(call, "text", "") for call in bot.calls)
        )
        self.assertEqual(
            await dp.storage.get_state(key), AdminInputStates.waiting_club_name
        )
        self.assertEqual(await dp.storage.get_data(key), {"draft": "keep"})

    async def test_bulk_admin_commands_win_during_club_name_entry(self) -> None:
        for module, command, expected in (
            (admin_users, "/unban_all_users", "Unban all banned users?"),
            (admin_warnings, "/reset_all_warnings", "Reset warnings for all users?"),
        ):
            with (
                self.subTest(command=command),
                patch.object(
                    module, "check_admin_and_reply", AsyncMock(return_value=True)
                ),
                patch.object(
                    admin_clubs, "check_admin_and_reply", AsyncMock(return_value=True)
                ),
                patch.object(admin_clubs, "AsyncSessionLocal"),
                patch.object(
                    admin_clubs,
                    "create_club",
                    AsyncMock(return_value=("invalid", None)),
                ) as create_club,
            ):
                bot, key, dp = await self._dispatch_with_state(
                    AdminInputStates.waiting_club_name, _message_update(text=command)
                )
                create_club.assert_not_awaited()
                self.assertTrue(
                    any(
                        getattr(call, "text", "").startswith(expected)
                        for call in bot.calls
                    )
                )
                self.assertEqual(
                    await dp.storage.get_state(key), AdminInputStates.waiting_club_name
                )
                self.assertEqual(await dp.storage.get_data(key), {"draft": "keep"})
