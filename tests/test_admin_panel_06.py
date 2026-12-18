import io
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.base import StorageKey
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Chat, Message
from aiogram.types import User as TgUser

from app.bot.handlers import (
    admin_bookings,
    admin_bulk,
    admin_commands_config,
    admin_commands_users,
    admin_commands_warnings,
    admin_config_flow,
    admin_dashboard,
    admin_inputs,
    admin_shared,
    admin_users,
    admin_warnings,
)
from app.bot.handlers.admin_booking_messages import (
    weekly_draft_expired_text,
    weekly_slot_info,
)
from app.bot.handlers.admin_bookings import (
    _remove_booking_days_with_bookings,
    _render_remove_booking_day_picker,
    admin_weekly_confirm,
    admin_weekly_group_input,
    admin_weekly_menu,
    admin_weekly_pickday,
    admin_weekly_pickhour,
    handle_remove_booking_confirm,
    handle_remove_booking_day,
)
from app.bot.handlers.admin_config_messages import (
    build_working_hours_confirm_text,
    build_working_hours_prompt,
)
from app.bot.handlers.admin_inputs import (
    admin_custom_value_input,
    admin_geocenter_input,
    admin_reason_input,
    admin_rules_input,
    admin_username_input,
    admin_working_hours_input,
)
from app.bot.handlers.admin_shared import (
    USERS_PER_PAGE,
    AdminInputStates,
    canon_username,
)
from app.bot.handlers.admin_warnings import (
    admin_u_warn_add,
    admin_u_warn_confirm_add,
    admin_warn_list,
)
from app.bot.ui import edit_or_answer
from app.models.user import User
from app.services.admin_user_commands import (
    AMBIGUOUS_USERNAME,
    AmbiguousUsernameError,
    BulkMemberSyncResult,
    RevokedBulkUser,
)
from app.services.config_runtime import OPTIONAL_INT_CONFIG_KEYS
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase


def _session_cm(db):
    session_cm = AsyncMock()
    session_cm.__aenter__.return_value = db
    session_cm.__aexit__.return_value = False
    return session_cm


def _callback(data: str, *, user_id: int = 1, username: str = "admin", bot=None):
    return SimpleNamespace(
        data=data,
        bot=bot or SimpleNamespace(),
        from_user=SimpleNamespace(id=user_id, username=username),
        message=SimpleNamespace(
            answer=AsyncMock(), edit_text=AsyncMock(), delete=AsyncMock()
        ),
        answer=AsyncMock(),
    )


def _buttons(markup):
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class AdminAuthAndValidationTests(IsolatedAsyncioTestCase):
    def test_admin_slot_messages_use_plain_punctuation(self) -> None:
        slot = SimpleNamespace(weekday=0, hour=18, group_name="Band")
        self.assertEqual(weekly_slot_info(slot), "Monday 18:00, Band")
        self.assertIn("Working hours: Monday", build_working_hours_prompt(0, 9, 23))
        self.assertIn("09:00 - 23:00", build_working_hours_confirm_text(0, 9, 23))

    async def test_out_of_range_user_callbacks_return_outdated_menu(self) -> None:
        for module, handler, prefix, uses_state in (
            (admin_users, admin_users.admin_u_view, "admin_u_view_", True),
            (admin_users, admin_users.admin_u_act, "admin_u_act_ban_", False),
            (admin_users, admin_users.admin_u_confirm, "admin_u_confirm_ban_", True),
            (
                admin_warnings,
                admin_warnings.admin_u_warn_add,
                "admin_u_warn_add_",
                True,
            ),
            (
                admin_warnings,
                admin_warnings.admin_u_warn_remove,
                "admin_u_warn_remove_",
                False,
            ),
            (
                admin_warnings,
                admin_warnings.admin_u_warn_revert,
                "admin_u_warn_revert_",
                False,
            ),
            (
                admin_warnings,
                admin_warnings.admin_u_warn_reset,
                "admin_u_warn_reset_",
                False,
            ),
        ):
            for value in ("0", "-1", "2147483648", "invalid"):
                with (
                    self.subTest(prefix=prefix, value=value),
                    patch.object(
                        module, "check_admin_callback", AsyncMock(return_value=True)
                    ),
                    patch.object(module, "AsyncSessionLocal") as session,
                    patch.object(module, "edit_or_answer", AsyncMock()) as render,
                ):
                    callback = _callback(prefix + value)
                    await handler(callback, *([AsyncMock()] if uses_state else []))
                    session.assert_not_called()
                    self.assertEqual(
                        render.await_args.args[1], admin_shared.LEGACY_MENU_TEXT
                    )

    async def test_userlist_callbacks_reject_non_admin(self) -> None:
        for handler, data in (
            (admin_users.userlist_prev, "userlist_prev_1"),
            (admin_users.userlist_next, "userlist_next_2"),
            (admin_users.userlist_close, "userlist_close"),
        ):
            with self.subTest(data=data):
                callback = _callback(data)
                with (
                    patch.object(
                        admin_users,
                        "check_admin_callback",
                        AsyncMock(return_value=False),
                    ),
                    patch.object(
                        admin_users, "render_user_page", AsyncMock()
                    ) as render,
                    patch.object(
                        admin_users, "safe_answer_callback", AsyncMock()
                    ) as safe_answer,
                ):
                    await handler(callback)

                render.assert_not_awaited()
                safe_answer.assert_not_awaited()
                callback.message.delete.assert_not_awaited()

    def test_canon_username_returns_none_for_bare_at(self) -> None:
        self.assertIsNone(canon_username("@"))
        self.assertIsNone(canon_username(" @ "))
        self.assertIsNone(canon_username(""))
        self.assertEqual(canon_username(" @Jane "), "jane")

    async def test_ban_user_rejects_empty_username(self) -> None:
        message = SimpleNamespace(
            text="/ban_user @ reason",
            bot=SimpleNamespace(),
            answer=AsyncMock(),
        )
        with (
            patch.object(
                admin_commands_users,
                "check_admin_and_reply",
                AsyncMock(return_value=True),
            ),
            patch.object(admin_commands_users, "ban_user", AsyncMock()) as ban_user,
        ):
            await admin_commands_users.cmd_ban_user(message)

        ban_user.assert_not_awaited()
        message.answer.assert_awaited_once_with("Usage: /ban_user @username [reason]")

    async def test_add_warning_rejects_empty_username(self) -> None:
        message = SimpleNamespace(
            text="/add_warning @ reason", bot=SimpleNamespace(), answer=AsyncMock()
        )
        with (
            patch.object(
                admin_commands_warnings,
                "check_admin_and_reply",
                AsyncMock(return_value=True),
            ),
            patch.object(
                admin_commands_warnings, "get_user_by_username", AsyncMock()
            ) as get_user,
        ):
            await admin_commands_warnings.cmd_add_warning(message)

        get_user.assert_not_awaited()
        message.answer.assert_awaited_once_with(
            "Usage: /add_warning @username [reason]"
        )

    async def test_add_warning_rejects_ambiguous_username(self) -> None:
        message = SimpleNamespace(
            text="/add_warning @jane reason", bot=SimpleNamespace(), answer=AsyncMock()
        )
        with (
            patch.object(
                admin_commands_warnings,
                "check_admin_and_reply",
                AsyncMock(return_value=True),
            ),
            patch.object(
                admin_commands_warnings,
                "AsyncSessionLocal",
                return_value=_session_cm(SimpleNamespace()),
            ),
            patch.object(
                admin_commands_warnings,
                "get_user_by_username",
                AsyncMock(side_effect=AmbiguousUsernameError("ambiguous_username")),
            ),
        ):
            await admin_commands_warnings.cmd_add_warning(message)

        message.answer.assert_awaited_once_with(AMBIGUOUS_USERNAME)

    async def test_user_find_rejects_empty_and_ambiguous_username(self) -> None:
        state = AsyncMock()
        state.get_data.return_value = {"admin_action": "user_find"}
        message = SimpleNamespace(text="@", answer=AsyncMock())
        with (
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(admin_inputs, "get_user_by_username", AsyncMock()) as get_user,
        ):
            await admin_username_input(message, state)
        get_user.assert_not_awaited()
        message.answer.assert_awaited_once_with("Send a valid username like @username.")

        state = AsyncMock()
        state.get_data.return_value = {"admin_action": "user_find"}
        message = SimpleNamespace(text="@jane", answer=AsyncMock())
        with (
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_inputs,
                "AsyncSessionLocal",
                return_value=_session_cm(SimpleNamespace()),
            ),
            patch.object(
                admin_inputs,
                "get_user_by_username",
                AsyncMock(side_effect=AmbiguousUsernameError("ambiguous_username")),
            ),
        ):
            await admin_username_input(message, state)
        state.clear.assert_awaited_once()
        self.assertEqual(message.answer.await_args.args[0], AMBIGUOUS_USERNAME)


class AdminConfirmationFlowTests(IsolatedAsyncioTestCase):
    def _state(self) -> FSMContext:
        storage = MemoryStorage()
        key = StorageKey(bot_id=1, chat_id=1, user_id=1)
        return FSMContext(storage=storage, key=key)

    async def test_warning_reason_payload_survives_and_clears(self) -> None:
        state = self._state()
        user = User(
            id=7,
            tg_username=None,
            full_name="NoName",
            allowed=True,
            banned=False,
            warnings=0,
            ban_count=0,
            banned_until=None,
        )
        db = SimpleNamespace(get=AsyncMock(return_value=user))
        with (
            patch.object(
                admin_warnings, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(admin_warnings, "safe_answer_callback", AsyncMock()),
            patch.object(
                admin_warnings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_warnings, "edit_or_answer", AsyncMock()),
        ):
            await admin_u_warn_add(_callback("admin_u_warn_add_7"), state)
        self.assertEqual(await state.get_state(), AdminInputStates.waiting_reason)

        message = SimpleNamespace(
            text="Late arrival", from_user=SimpleNamespace(id=1), answer=AsyncMock()
        )
        with (
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_inputs, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
        ):
            await admin_reason_input(message, state)
        self.assertIsNone(await state.get_state())
        data = await state.get_data()
        self.assertEqual(data["admin_reason"], "Late arrival")
        self.assertEqual(data["admin_user_id"], 7)
        confirm, back = _buttons(message.answer.await_args.kwargs["reply_markup"])
        self.assertEqual(back, "admin_u_view_7")
        self.assertLessEqual(len(confirm.encode()), 64)

        fresh = User(
            id=7,
            tg_username=None,
            full_name="NoName",
            allowed=True,
            banned=False,
            warnings=1,
        )
        db2 = SimpleNamespace(get=AsyncMock(return_value=fresh))
        with (
            patch.object(
                admin_warnings, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(admin_warnings, "safe_answer_callback", AsyncMock()),
            patch.object(
                admin_warnings, "AsyncSessionLocal", return_value=_session_cm(db2)
            ),
            patch.object(
                admin_warnings, "add_warning", AsyncMock(return_value=1)
            ) as add_warning,
            patch.object(admin_warnings, "render_user_summary", AsyncMock()) as render,
        ):
            await admin_u_warn_confirm_add(_callback(confirm), state)
        self.assertIsNone(await state.get_state())
        self.assertEqual(await state.get_data(), {})
        add_warning.assert_awaited_once()
        self.assertEqual(add_warning.await_args.kwargs["reason"], "Late arrival")
        self.assertEqual(add_warning.await_args.kwargs["user_id"], 7)
        render.assert_awaited_once()

    async def test_old_warning_confirmation_cannot_confirm_second_warning(self) -> None:
        state = self._state()
        user = SimpleNamespace(id=7, tg_username="jane", full_name="Jane")
        db = SimpleNamespace(get=AsyncMock(return_value=user))
        message = SimpleNamespace(text="-", answer=AsyncMock())
        with (
            patch.object(
                admin_warnings, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_warnings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(
                admin_inputs, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_warnings, "edit_or_answer", AsyncMock()),
            patch.object(admin_warnings, "render_user_summary", AsyncMock()),
            patch.object(
                admin_warnings, "add_warning", AsyncMock(return_value=1)
            ) as add_warning,
        ):
            await admin_u_warn_add(_callback("admin_u_warn_add_7"), state)
            await admin_reason_input(message, state)
            old_confirm = _buttons(message.answer.await_args.kwargs["reply_markup"])[0]
            await admin_u_warn_confirm_add(_callback(old_confirm), state)
            self.assertEqual(
                add_warning.await_args.kwargs["reason"], "Manual admin warning"
            )

            await admin_u_warn_add(_callback("admin_u_warn_add_7"), state)
            stale = _callback(old_confirm)
            await admin_u_warn_confirm_add(stale, state)
            stale.answer.assert_awaited_once_with(
                "This preview is outdated. Please start again.", show_alert=True
            )
            self.assertEqual(await state.get_state(), AdminInputStates.waiting_reason)
            message.text = "Second reason"
            await admin_reason_input(message, state)
            confirm = _buttons(message.answer.await_args.kwargs["reply_markup"])[0]
            await admin_u_warn_confirm_add(_callback(old_confirm), state)
            add_warning.assert_awaited_once()
            await admin_u_warn_confirm_add(_callback(confirm), state)
            self.assertEqual(add_warning.await_count, 2)
            self.assertEqual(add_warning.await_args.kwargs["reason"], "Second reason")

    async def test_warning_back_clears_payload(self) -> None:
        state = self._state()
        await state.set_state(AdminInputStates.waiting_reason)
        await state.update_data(admin_user_id=7, admin_reason="Late")
        user = SimpleNamespace(
            id=7, tg_username="jane", full_name="Jane", allowed=True, banned=False
        )
        db = SimpleNamespace(get=AsyncMock(return_value=user))
        with (
            patch.object(
                admin_users, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(admin_users, "safe_answer_callback", AsyncMock()),
            patch.object(
                admin_users, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_users, "render_user_summary", AsyncMock()),
        ):
            await admin_users.admin_u_view(_callback("admin_u_view_7"), state)
        self.assertIsNone(await state.get_state())
        self.assertEqual(await state.get_data(), {})

    async def test_old_rules_confirmation_cannot_publish_newer_preview(self) -> None:
        state = self._state()
        message = SimpleNamespace(text="First rules", answer=AsyncMock())
        db = SimpleNamespace()
        with (
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_config_flow,
                "get_runtime_config",
                AsyncMock(return_value="Current"),
            ),
            patch.object(
                admin_config_flow, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(
                admin_config_flow, "set_config_value", AsyncMock()
            ) as save_config,
            patch.object(admin_config_flow, "edit_or_answer", AsyncMock()),
        ):
            flow = admin_config_flow.handle_admin_config_callback
            entry = "admin_cfg_rules"
            await flow(_callback(entry), state, entry)
            await admin_rules_input(message, state)
            old_confirm = _buttons(message.answer.await_args.kwargs["reply_markup"])[0]

            await flow(_callback(entry), state, entry)
            self.assertNotIn("admin_rules_preview", await state.get_data())
            message.text = "Second rules"
            await admin_rules_input(message, state)
            confirm = _buttons(message.answer.await_args.kwargs["reply_markup"])[0]
            stale = _callback(old_confirm)
            await flow(stale, state, old_confirm)
            stale.answer.assert_awaited_once_with(
                "This preview is outdated. Please start again.", show_alert=True
            )
            save_config.assert_not_awaited()
            await flow(_callback(confirm), state, confirm)
        save_config.assert_awaited_once_with(db, "rules_text", "Second rules")
        self.assertIsNone(await state.get_state())
        self.assertEqual(await state.get_data(), {})

    async def test_old_hours_confirmation_cannot_apply_range_to_new_weekday(
        self,
    ) -> None:
        state = self._state()
        message = SimpleNamespace(text="9-23", answer=AsyncMock())
        db = SimpleNamespace()
        with (
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_config_flow, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(
                admin_config_flow, "set_config_value", AsyncMock()
            ) as save_config,
            patch.object(admin_config_flow, "edit_or_answer", AsyncMock()) as render,
        ):
            flow = admin_config_flow.handle_admin_config_callback
            monday = "admin_cfg_hourscustom_0"
            tuesday = "admin_cfg_hourscustom_1"
            await flow(_callback(monday), state, monday)
            await admin_working_hours_input(message, state)
            old_confirm = _buttons(message.answer.await_args.kwargs["reply_markup"])[0]

            await flow(_callback(tuesday), state, tuesday)
            stale = _callback(old_confirm)
            await flow(stale, state, old_confirm)
            stale.answer.assert_awaited_once_with(
                "This preview is outdated. Please start again.", show_alert=True
            )
            self.assertEqual(
                await state.get_state(), AdminInputStates.waiting_working_hours
            )
            self.assertNotIn("admin_working_start", await state.get_data())
            message.text = "10-22"
            await admin_working_hours_input(message, state)
            custom_confirm = _buttons(message.answer.await_args.kwargs["reply_markup"])[
                0
            ]

            preset = "admin_cfg_hourspreset_2_8_20"
            await flow(_callback(preset), state, preset)
            confirm = _buttons(render.await_args.kwargs["reply_markup"])[0]
            await flow(_callback(custom_confirm), state, custom_confirm)
            save_config.assert_not_awaited()
            await flow(_callback(confirm), state, confirm)
        save_config.assert_awaited_once_with(db, "working_hours_Wednesday", "8-20")
        self.assertIsNone(await state.get_state())
        self.assertEqual(await state.get_data(), {})

    async def test_old_weekly_confirmation_cannot_reserve_with_newer_draft(
        self,
    ) -> None:
        state = self._state()
        db = SimpleNamespace(
            execute=AsyncMock(return_value=SimpleNamespace(all=lambda: []))
        )
        message = SimpleNamespace(text="Monday Band", answer=AsyncMock())
        result = SimpleNamespace(cancelled_bookings=[])
        with (
            patch.object(
                admin_bookings, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_bookings, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_bookings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(
                admin_bookings, "get_working_hours", AsyncMock(return_value=(9, 23))
            ),
            patch.object(
                admin_bookings, "reserve_weekly_slot", AsyncMock(return_value=result)
            ) as reserve,
            patch.object(
                admin_bookings, "notify_weekly_slot_bookings_cancelled", AsyncMock()
            ),
            patch.object(admin_bookings, "render_weekly_menu", AsyncMock()),
            patch.object(admin_bookings, "edit_or_answer", AsyncMock()),
        ):
            await admin_weekly_pickday(_callback("admin_weekly_pickday_0"), state)
            await admin_weekly_pickhour(_callback("admin_weekly_pickhour_18"), state)
            await admin_weekly_group_input(message, state)
            old_confirm, back = _buttons(
                message.answer.await_args.kwargs["reply_markup"]
            )

            await admin_weekly_menu(_callback(back), state)
            await admin_weekly_pickday(_callback("admin_weekly_pickday_1"), state)
            await admin_weekly_pickhour(_callback("admin_weekly_pickhour_19"), state)
            message.text = "Tuesday Band"
            await admin_weekly_group_input(message, state)
            confirm = _buttons(message.answer.await_args.kwargs["reply_markup"])[0]
            stale = _callback(old_confirm)
            await admin_weekly_confirm(stale, state)
            stale.answer.assert_awaited_once_with(
                "This preview is outdated. Please start again.", show_alert=True
            )
            reserve.assert_not_awaited()
            await admin_weekly_confirm(_callback(confirm), state)
        reserve.assert_awaited_once_with(
            db, weekday=1, hour=19, group_name="Tuesday Band", club_id=None
        )
        self.assertIsNone(await state.get_state())
        self.assertEqual(await state.get_data(), {})

    async def test_back_menu_callbacks_clear_payloads(self) -> None:
        state = self._state()
        await state.set_state(AdminInputStates.waiting_rules)
        await state.update_data(admin_rules_preview="Draft")
        with (
            patch.object(
                admin_dashboard, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(admin_dashboard, "safe_answer_callback", AsyncMock()),
            patch.object(admin_dashboard, "render_config_menu", AsyncMock()),
        ):
            await admin_dashboard.admin_cfg_callback(_callback("admin_cfg"), state)
        self.assertIsNone(await state.get_state())
        self.assertEqual(await state.get_data(), {})

        await state.set_state(AdminInputStates.waiting_weekly_group)
        await state.update_data(admin_weekly_group="Band")
        with (
            patch.object(
                admin_bookings, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(admin_bookings, "safe_answer_callback", AsyncMock()),
            patch.object(admin_bookings, "render_weekly_menu", AsyncMock()),
        ):
            await admin_weekly_menu(_callback("admin_bookings_weekly"), state)
        self.assertIsNone(await state.get_state())
        self.assertEqual(await state.get_data(), {})


class AdminConfigBoundsTests(IsolatedAsyncioTestCase):
    async def _inline_custom(self, key: str, value: str):
        state = AsyncMock()
        state.get_data.return_value = {
            "admin_action": "cfg_custom",
            "admin_config_key": key,
        }
        message = SimpleNamespace(text=value, answer=AsyncMock())
        db = SimpleNamespace()
        with (
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_inputs, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(
                admin_inputs, "set_config_value", AsyncMock()
            ) as set_config_value,
        ):
            await admin_custom_value_input(message, state)
        return set_config_value, message, state

    async def test_inline_custom_int_bounds(self) -> None:
        cases = {
            "late_minutes": ("0", "60", "1", "59"),
            "slot_length": ("14", "241", "15", "240"),
            "weekly_limit": ("0", "51", "1", "50"),
            "reminder_hours": ("-1", "25", "0", "24"),
        }
        for key, (low, high, low_valid, high_valid) in cases.items():
            for value in (low, high):
                with self.subTest(key=key, value=value):
                    set_value, message, state = await self._inline_custom(key, value)
                    set_value.assert_not_awaited()
                    state.clear.assert_not_awaited()
                    self.assertTrue(
                        message.answer.await_args.args[0].startswith("Invalid value:")
                    )
            for value in (low_valid, high_valid):
                with self.subTest(key=key, value=value):
                    set_value, message, state = await self._inline_custom(key, value)
                    set_value.assert_awaited_once()
                    state.clear.assert_awaited_once()
                    self.assertEqual(
                        message.answer.await_args.args[0], f"{key} updated to {value}."
                    )

    async def test_inline_custom_geo_radius_rejects_bad_bounds_and_non_finite(
        self,
    ) -> None:
        for value in ("5", "10000.1", "-1", "nan", "inf"):
            with self.subTest(value=value):
                set_value, message, state = await self._inline_custom(
                    "geo_radius", value
                )
                set_value.assert_not_awaited()
                state.clear.assert_not_awaited()
                self.assertTrue(
                    message.answer.await_args.args[0].startswith("Invalid value:")
                )
        for value in ("10", "10000"):
            with self.subTest(value=value):
                set_value, message, state = await self._inline_custom(
                    "geo_radius", value
                )
                set_value.assert_awaited_once()
                state.clear.assert_awaited_once()

    async def _slash(self, handler, text: str):
        message = SimpleNamespace(
            text=text,
            from_user=SimpleNamespace(id=1),
            bot=SimpleNamespace(),
            answer=AsyncMock(),
        )
        db = SimpleNamespace()
        with (
            patch.object(
                admin_commands_config,
                "check_admin_and_reply",
                AsyncMock(return_value=True),
            ),
            patch.object(
                admin_commands_config, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(
                admin_commands_config, "set_config_value", AsyncMock()
            ) as set_config_value,
        ):
            await handler(message)
        return set_config_value, message, db

    async def test_slash_config_bounds(self) -> None:
        cases = (
            (
                admin_commands_config.cmd_set_late_minutes,
                "/set_late_minutes 0",
                "/set_late_minutes 60",
                "/set_late_minutes 1",
                "/set_late_minutes 59",
            ),
            (
                admin_commands_config.cmd_set_slot_length,
                "/set_slot_length 14",
                "/set_slot_length 241",
                "/set_slot_length 15",
                "/set_slot_length 240",
            ),
            (
                admin_commands_config.cmd_set_weekly_limit,
                "/set_weekly_limit 0",
                "/set_weekly_limit 51",
                "/set_weekly_limit 1",
                "/set_weekly_limit 50",
            ),
            (
                admin_commands_config.cmd_set_reminder_hours,
                "/set_reminder_hours -1",
                "/set_reminder_hours 25",
                "/set_reminder_hours 0",
                "/set_reminder_hours 24",
            ),
            (
                admin_commands_config.cmd_set_geo_radius,
                "/set_geo_radius 5",
                "/set_geo_radius nan",
                "/set_geo_radius 10",
                "/set_geo_radius 10000",
            ),
        )
        for handler, low, high, low_valid, high_valid in cases:
            for text in (low, high, low_valid, high_valid):
                with self.subTest(text=text):
                    set_value, message, db = await self._slash(handler, text)
                    if text in (low, high):
                        set_value.assert_not_awaited()
                        self.assertTrue(
                            message.answer.await_args.args[0].startswith(
                                "Invalid value:"
                            )
                        )
                    else:
                        set_value.assert_awaited_once()
        set_value, message, db = await self._slash(
            admin_commands_config.cmd_set_geocenter, "/set_geocenter 91 0"
        )
        set_value.assert_not_awaited()
        self.assertEqual(
            message.answer.await_args.args[0], "Invalid lat: must be <= 90.0"
        )
        set_value, message, db = await self._slash(
            admin_commands_config.cmd_set_geocenter, "/set_geocenter 0 -181"
        )
        set_value.assert_not_awaited()
        self.assertEqual(
            message.answer.await_args.args[0], "Invalid lon: must be >= -180.0"
        )

    async def test_inline_geocenter_bounds(self) -> None:
        for text, expected in (
            ("91 0", "Invalid latitude: must be <= 90"),
            ("0 -181", "Invalid longitude: must be >= -180"),
        ):
            with self.subTest(text=text):
                state = AsyncMock()
                message = SimpleNamespace(text=text, answer=AsyncMock())
                with patch.object(
                    admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
                ):
                    await admin_geocenter_input(message, state)
                self.assertEqual(message.answer.await_args.args[0], expected)

    async def test_none_clears_all_six_chat_ids_inline_and_slash(self) -> None:
        for key in sorted(OPTIONAL_INT_CONFIG_KEYS):
            with self.subTest(mode="inline", key=key):
                set_value, message, state = await self._inline_custom_chat(key)
                set_value.assert_awaited_once_with(
                    set_value.await_args.args[0], key, ""
                )
                state.clear.assert_awaited_once()
                self.assertEqual(message.answer.await_args.args[0], f"{key} cleared.")

        mapping = {
            admin_commands_config.cmd_set_admin_chat_id: "admin_chat_id",
            admin_commands_config.cmd_set_warning_chat_id: "warning_chat_id",
            admin_commands_config.cmd_set_member_chat_id: "member_chat_id",
            admin_commands_config.cmd_set_member_topic_id: "member_topic_id",
            admin_commands_config.cmd_set_equipment_topic_id: "equipment_topic_id",
            admin_commands_config.cmd_set_access_chat_id: "access_chat_id",
        }
        for handler, key in mapping.items():
            with self.subTest(mode="slash", key=key):
                set_value, message, db = await self._slash(
                    handler, f"/{handler.__name__.removeprefix('cmd_')} none"
                )
                set_value.assert_awaited_once_with(db, key, "")
                self.assertEqual(message.answer.await_args.args[0], f"{key} cleared.")

    async def _inline_custom_chat(self, key: str):
        state = AsyncMock()
        state.get_data.return_value = {
            "admin_action": "cfg_chat_id",
            "admin_config_key": key,
        }
        message = SimpleNamespace(text="none", answer=AsyncMock())
        db = SimpleNamespace()
        with (
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_inputs, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(
                admin_inputs, "set_config_value", AsyncMock()
            ) as set_config_value,
        ):
            await admin_custom_value_input(message, state)
        return set_config_value, message, state


class AdminBulkExtraTests(IsolatedAsyncioTestCase):
    async def test_invalid_utf8_and_cp1251_bytes_raise_csv_parse_error(self) -> None:
        with self.assertRaises(admin_bulk.CsvParseError):
            admin_bulk.parse_members_csv(b"full_name,username\nAlice,@alice\n\x98")

    async def test_invalid_csv_clears_state(self) -> None:
        state = AsyncMock()
        bot = SimpleNamespace(
            get_file=AsyncMock(return_value=SimpleNamespace(file_path="p")),
            download_file=AsyncMock(
                return_value=io.BytesIO(b"full_name,username\nAlice,@alice\n\x98")
            ),
        )
        message = SimpleNamespace(
            document=SimpleNamespace(
                file_name="members.csv", mime_type="text/csv", file_id="f1"
            ),
            bot=bot,
            from_user=SimpleNamespace(id=1),
            answer=AsyncMock(),
        )
        with (
            patch.object(
                admin_bulk, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(admin_bulk, "sync_members_from_csv", AsyncMock()) as sync,
        ):
            await admin_bulk.handle_bulk_csv(message, state)
        state.clear.assert_awaited_once()
        sync.assert_not_awaited()
        self.assertIn("Could not read the CSV file", message.answer.await_args.args[0])
        self.assertIn(
            "admin_bulk", _buttons(message.answer.await_args.kwargs["reply_markup"])
        )

    async def test_dms_revoked_users_when_member_chat_unset(self) -> None:
        state = AsyncMock()
        bot = SimpleNamespace(
            get_file=AsyncMock(return_value=SimpleNamespace(file_path="p")),
            download_file=AsyncMock(
                return_value=io.BytesIO(b"full_name,username\nA,a\n")
            ),
            send_message=AsyncMock(),
            ban_chat_member=AsyncMock(),
            unban_chat_member=AsyncMock(),
        )
        message = SimpleNamespace(
            document=SimpleNamespace(
                file_name="members.csv", mime_type="text/csv", file_id="f1"
            ),
            bot=bot,
            from_user=SimpleNamespace(id=1),
            answer=AsyncMock(),
        )
        sync_result = BulkMemberSyncResult(
            updated_revoked=2,
            revoked_admins_skipped=0,
            revoked_users=[
                RevokedBulkUser(tg_user_id=5, tg_username="a"),
                RevokedBulkUser(tg_user_id=6, tg_username="b"),
            ],
            names_updated=1,
            skipped_no_username=2,
        )
        db = SimpleNamespace()
        config = AsyncMock(
            side_effect=lambda key: None if key == "member_chat_id" else "https://form"
        )
        with (
            patch.object(
                admin_bulk, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(admin_bulk, "AsyncSessionLocal", return_value=_session_cm(db)),
            patch.object(
                admin_bulk, "sync_members_from_csv", AsyncMock(return_value=sync_result)
            ),
            patch.object(admin_bulk, "get_runtime_config", config),
        ):
            await admin_bulk.handle_bulk_csv(message, state)
        state.clear.assert_awaited_once()
        bot.ban_chat_member.assert_not_awaited()
        dm_targets = [call.args[0] for call in bot.send_message.await_args_list]
        self.assertEqual(dm_targets, [5, 6])
        summary = message.answer.await_args.args[0]
        self.assertIn("Skipped (no username): 2", summary)

    async def test_dms_revoked_users_even_when_kick_fails(self) -> None:
        state = AsyncMock()
        bot = SimpleNamespace(
            get_file=AsyncMock(return_value=SimpleNamespace(file_path="p")),
            download_file=AsyncMock(
                return_value=io.BytesIO(b"full_name,username\nA,a\n")
            ),
            send_message=AsyncMock(),
            ban_chat_member=AsyncMock(side_effect=RuntimeError("kick failed")),
            unban_chat_member=AsyncMock(),
        )
        message = SimpleNamespace(
            document=SimpleNamespace(
                file_name="members.csv", mime_type="text/csv", file_id="f1"
            ),
            bot=bot,
            from_user=SimpleNamespace(id=1),
            answer=AsyncMock(),
        )
        sync_result = BulkMemberSyncResult(
            updated_revoked=1,
            revoked_admins_skipped=0,
            revoked_users=[RevokedBulkUser(tg_user_id=5, tg_username="a")],
        )
        db = SimpleNamespace()
        config = AsyncMock(
            side_effect=lambda key: (
                "-100" if key == "member_chat_id" else "https://form"
            )
        )
        with (
            patch.object(
                admin_bulk, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(admin_bulk, "AsyncSessionLocal", return_value=_session_cm(db)),
            patch.object(
                admin_bulk, "sync_members_from_csv", AsyncMock(return_value=sync_result)
            ),
            patch.object(admin_bulk, "is_admin", AsyncMock(return_value=False)),
            patch.object(admin_bulk, "get_runtime_config", config),
        ):
            await admin_bulk.handle_bulk_csv(message, state)
        bot.ban_chat_member.assert_awaited_once()
        self.assertEqual(
            [call.args[0] for call in bot.send_message.await_args_list], [5]
        )
        self.assertIn("failed: 1", message.answer.await_args.args[0])


class RenderSummaryAndChunkingTests(IsolatedAsyncioTestCase):
    async def test_render_user_summary_skips_elapsed_bookings(self) -> None:
        bookings = [
            SimpleNamespace(date=date(2026, 5, 1), hour=9),
            SimpleNamespace(date=date(2026, 5, 1), hour=15),
        ]
        db = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(
                    scalars=lambda: SimpleNamespace(all=lambda: bookings)
                )
            )
        )
        user = SimpleNamespace(
            id=1,
            tg_username=None,
            full_name="NoName",
            allowed=True,
            banned=False,
            ban_count=0,
            banned_until=None,
            warnings=0,
        )
        fixed_now = datetime(2026, 5, 1, 12, tzinfo=UTC)
        with (
            patch.object(
                admin_shared, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_shared, "today_tz", return_value=date(2026, 5, 1)),
            patch.object(admin_shared, "now_tz", return_value=fixed_now),
            patch.object(
                admin_shared,
                "slot_start",
                side_effect=lambda d, h: datetime.combine(d, time(h, tzinfo=UTC)),
            ),
            patch.object(admin_shared, "edit_or_answer", AsyncMock()) as edit,
        ):
            await admin_shared.render_user_summary(_callback("admin_u_view_1"), user)
        text = edit.await_args.args[1]
        self.assertIn("Next booking: Friday, 2026-05-01 at 15:00", text)

        bookings[:] = [bookings[0]]
        with (
            patch.object(
                admin_shared, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_shared, "today_tz", return_value=date(2026, 5, 1)),
            patch.object(admin_shared, "now_tz", return_value=fixed_now),
            patch.object(
                admin_shared,
                "slot_start",
                side_effect=lambda d, h: datetime.combine(d, time(h, tzinfo=UTC)),
            ),
            patch.object(admin_shared, "edit_or_answer", AsyncMock()) as edit,
        ):
            await admin_shared.render_user_summary(_callback("admin_u_view_1"), user)
        self.assertIn("Next booking: None", edit.await_args.args[1])

    def test_format_user_page_stays_under_telegram_limit(self) -> None:
        users = [
            SimpleNamespace(
                tg_username="u" * 64,
                full_name="N" * 300,
                allowed=True,
            )
            for _ in range(USERS_PER_PAGE + 5)
        ]
        text = admin_shared.format_user_page(users, 1)
        self.assertLessEqual(len(text), 4096)
        self.assertEqual(len(text.splitlines()), 2 + USERS_PER_PAGE)

    async def test_admin_warn_list_chunks_long_output(self) -> None:
        users = [
            SimpleNamespace(
                id=i,
                tg_username=None,
                full_name="N" * 250,
                warnings=1,
                banned=False,
                allowed=True,
                banned_until=None,
            )
            for i in range(40)
        ]
        db = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(
                    scalars=lambda: SimpleNamespace(all=lambda: users)
                )
            )
        )
        callback = _callback("admin_users_warn_list")
        with (
            patch.object(
                admin_warnings, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(admin_warnings, "safe_answer_callback", AsyncMock()),
            patch.object(
                admin_warnings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_warnings, "edit_or_answer", AsyncMock()) as edit,
        ):
            await admin_warn_list(callback)
        chunks = [edit.await_args.args[1]] + [
            call.args[0] for call in callback.message.answer.await_args_list
        ]
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 4096)

    async def test_cmd_list_banned_chunks_long_output(self) -> None:
        rows = [
            SimpleNamespace(
                tg_username=f"user{i}", ban_reason="r" * 200, banned_until=None
            )
            for i in range(40)
        ]
        db = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(
                    scalars=lambda: SimpleNamespace(all=lambda: rows)
                )
            )
        )
        message = SimpleNamespace(text="/list_banned", answer=AsyncMock())
        with (
            patch.object(
                admin_commands_users,
                "check_admin_and_reply",
                AsyncMock(return_value=True),
            ),
            patch.object(
                admin_commands_users, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
        ):
            await admin_commands_users.cmd_list_banned(message)
        self.assertGreater(len(message.answer.await_args_list), 1)
        for call in message.answer.await_args_list:
            self.assertLessEqual(len(call.args[0]), 4096)
            self.assertEqual(call.kwargs["parse_mode"], "Markdown")


class EditOrAnswerTests(IsolatedAsyncioTestCase):
    async def test_message_target_never_edits(self) -> None:
        message = SimpleNamespace(
            edit_text=AsyncMock(), answer=AsyncMock(return_value="sent")
        )
        result = await edit_or_answer(message, "hello", parse_mode="Markdown")
        message.edit_text.assert_not_awaited()
        message.answer.assert_awaited_once_with(
            "hello", reply_markup=None, parse_mode="Markdown"
        )
        self.assertEqual(result, "sent")

    async def test_callback_not_modified_is_noop(self) -> None:
        chat = Chat(id=42, type="private")
        user = TgUser(id=42, is_bot=False, first_name="T")
        msg = Message(message_id=1, date=datetime.now(UTC), chat=chat)
        callback = CallbackQuery(
            id="c1", from_user=user, chat_instance="x", message=msg, data="d"
        )
        bad_request = TelegramBadRequest(
            method=None, message="Bad Request: message is not modified"
        )
        with (
            patch.object(
                Message, "edit_text", new=AsyncMock(side_effect=bad_request)
            ) as edit,
            patch.object(Message, "answer", new=AsyncMock()) as answer,
        ):
            await edit_or_answer(callback, "same")
        edit.assert_awaited_once()
        answer.assert_not_awaited()

    async def test_callback_other_bad_request_falls_back_to_answer(self) -> None:
        chat = Chat(id=42, type="private")
        user = TgUser(id=42, is_bot=False, first_name="T")
        msg = Message(message_id=1, date=datetime.now(UTC), chat=chat)
        callback = CallbackQuery(
            id="c1", from_user=user, chat_instance="x", message=msg, data="d"
        )
        bad_request = TelegramBadRequest(
            method=None, message="Bad Request: message to edit not found"
        )
        with (
            patch.object(Message, "edit_text", new=AsyncMock(side_effect=bad_request)),
            patch.object(
                Message, "answer", new=AsyncMock(return_value="fallback")
            ) as answer,
        ):
            result = await edit_or_answer(callback, "new")
        answer.assert_awaited_once_with("new", reply_markup=None, parse_mode=None)
        self.assertEqual(result, "fallback")


class AdminBookingsAndInputsExtraTests(IsolatedAsyncioTestCase):
    async def test_remove_booking_empty_uses_back_markup(self) -> None:
        with (
            patch.object(
                admin_bookings,
                "AsyncSessionLocal",
                return_value=_session_cm(SimpleNamespace()),
            ),
            patch.object(
                admin_bookings,
                "_remove_booking_days_with_bookings",
                AsyncMock(return_value=[]),
            ),
            patch.object(admin_bookings, "edit_or_answer", AsyncMock()) as edit,
        ):
            await _render_remove_booking_day_picker(_callback("admin_bookings_remove"))
        self.assertIn(
            "admin_bookings", _buttons(edit.await_args.kwargs["reply_markup"])
        )

    async def test_remove_booking_days_excludes_past_weekly_slots(self) -> None:
        future_date = date(2026, 5, 11)
        past_date = future_date - timedelta(days=7)
        db = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    SimpleNamespace(all=lambda: []),
                    SimpleNamespace(all=lambda: []),
                    SimpleNamespace(all=lambda: [(10, future_date.weekday(), 18)]),
                ]
            )
        )
        with (
            patch.object(
                admin_bookings,
                "_removable_dates",
                return_value=[past_date, future_date],
            ),
            patch.object(
                admin_bookings,
                "is_future_slot",
                side_effect=lambda d, h: d == future_date and h == 18,
            ),
        ):
            dates = await _remove_booking_days_with_bookings(db)
        self.assertEqual(dates, [future_date])

    async def test_remove_booking_day_filters_cancelled_before_empty_state(
        self,
    ) -> None:
        target_date = date(2026, 5, 11)
        slot = SimpleNamespace(id=5, hour=18, group_name="Band", club_id=1)
        db = SimpleNamespace(
            execute=AsyncMock(
                side_effect=[
                    SimpleNamespace(all=lambda: []),
                    SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: [5])),
                    SimpleNamespace(all=lambda: [(slot, "Club")]),
                ]
            )
        )
        callback = _callback(f"rmbday_{target_date.isoformat()}")
        with (
            patch.object(
                admin_bookings, "is_admin_by_tg_id", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_bookings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_bookings, "is_future_slot", return_value=True),
            patch.object(
                admin_bookings,
                "_render_remove_booking_day_picker",
                AsyncMock(),
            ) as render_picker,
        ):
            await handle_remove_booking_day(callback)
        render_picker.assert_awaited_once()
        callback.message.edit_text.assert_not_awaited()

    async def test_remove_booking_confirm_answers_callback_on_success(self) -> None:
        booking = SimpleNamespace(id=3, date=date(2026, 5, 11), hour=18, user_id=1)
        user = SimpleNamespace(full_name="Name", tg_username="name")
        db = SimpleNamespace(
            execute=AsyncMock(
                return_value=SimpleNamespace(first=lambda: (booking, user))
            )
        )
        callback = _callback("rmbconfirm_b_3")
        with (
            patch.object(
                admin_bookings, "is_admin_by_tg_id", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_bookings, "safe_answer_callback", AsyncMock()
            ) as safe_answer,
            patch.object(
                admin_bookings, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(admin_bookings, "is_future_slot", return_value=True),
        ):
            await handle_remove_booking_confirm(callback)
        safe_answer.assert_awaited_once_with(callback)
        callback.message.edit_text.assert_awaited_once()

    async def test_weekly_pickhour_missing_weekday_shows_expiry(self) -> None:
        state = AsyncMock()
        state.get_data.return_value = {}
        callback = _callback("admin_weekly_pickhour_18")
        with (
            patch.object(
                admin_bookings, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(admin_bookings, "safe_answer_callback", AsyncMock()),
            patch.object(admin_bookings, "edit_or_answer", AsyncMock()) as edit,
        ):
            await admin_weekly_pickhour(callback, state)
        state.clear.assert_awaited_once()
        self.assertEqual(edit.await_args.args[1], weekly_draft_expired_text())
        self.assertIn(
            "admin_bookings_weekly", _buttons(edit.await_args.kwargs["reply_markup"])
        )

    async def test_weekly_group_missing_draft_shows_expiry(self) -> None:
        state = AsyncMock()
        state.get_data.return_value = {}
        message = SimpleNamespace(
            text="Band", from_user=SimpleNamespace(id=1), answer=AsyncMock()
        )
        with patch.object(
            admin_bookings, "check_admin_and_reply", AsyncMock(return_value=True)
        ):
            await admin_weekly_group_input(message, state)
        state.clear.assert_awaited_once()
        self.assertEqual(message.answer.await_args.args[0], weekly_draft_expired_text())
        self.assertIn(
            "admin_bookings_weekly",
            _buttons(message.answer.await_args.kwargs["reply_markup"]),
        )

    async def test_equipment_review_bad_request_does_not_block_topic_post_or_state(
        self,
    ) -> None:
        request = SimpleNamespace(
            id=21,
            status="approved",
            comments="c",
            review_chat_id=1,
            review_message_id=2,
            equipment_post_chat_id=3,
            equipment_post_message_id=4,
        )
        db = SimpleNamespace()
        bot = SimpleNamespace(
            edit_message_text=AsyncMock(
                side_effect=[
                    TelegramBadRequest(
                        method=None, message="Bad Request: message is not modified"
                    ),
                    None,
                ]
            )
        )
        state = AsyncMock()
        state.get_data.return_value = {
            "admin_action": "equipreq_field",
            "equipment_request_id": 21,
            "equipment_request_field": "comments",
        }
        message = SimpleNamespace(text="new", bot=bot, answer=AsyncMock())
        with (
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            ),
            patch.object(
                admin_inputs, "AsyncSessionLocal", return_value=_session_cm(db)
            ),
            patch.object(
                admin_inputs,
                "get_equipment_request_with_ranges",
                AsyncMock(return_value=request),
            ),
            patch.object(
                admin_inputs,
                "update_equipment_request_field",
                AsyncMock(return_value=request),
            ),
            patch.object(
                admin_inputs, "render_equipment_request_status", return_value="status"
            ),
            patch.object(
                admin_inputs, "render_equipment_topic_post", return_value="post"
            ),
            patch.object(
                admin_inputs, "equipment_request_admin_status_kb", return_value=None
            ),
        ):
            await admin_inputs.admin_equipment_request_value_input(message, state)
        self.assertEqual(bot.edit_message_text.await_count, 2)
        state.clear.assert_awaited_once()
        self.assertEqual(
            message.answer.await_args.args[0], "Equipment request updated."
        )


@skipUnless(POSTGRES_TEST_DATABASE_URL, "requires disposable Postgres")
class AdminPanelPostgresTests(PostgresSchemaTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.edit = AsyncMock()
        self.bot = AsyncMock()
        self.bot.send_message.return_value = SimpleNamespace(message_id=9)
        for module in (admin_users, admin_warnings, admin_inputs, admin_shared):
            self.enterContext(
                patch.object(module, "AsyncSessionLocal", self.sessionmaker)
            )
        for module in (admin_users, admin_warnings):
            self.enterContext(
                patch.object(
                    module, "check_admin_callback", AsyncMock(return_value=True)
                )
            )
            self.enterContext(patch.object(module, "safe_answer_callback", AsyncMock()))
            self.enterContext(patch.object(module, "edit_or_answer", self.edit))
        self.enterContext(patch.object(admin_shared, "edit_or_answer", self.edit))
        self.enterContext(
            patch.object(
                admin_inputs, "check_admin_and_reply", AsyncMock(return_value=True)
            )
        )
        self.enterContext(
            patch.object(admin_users, "send_access_granted_dm", AsyncMock())
        )
        self.enterContext(
            patch(
                "app.services.warning_service.get_many",
                AsyncMock(
                    return_value={
                        "warning_chat_id": None,
                        "admin_chat_id": None,
                        "member_chat_id": None,
                        "member_topic_id": None,
                    }
                ),
            )
        )

    async def test_user_panel_actions_work_for_user_without_username(self) -> None:
        async with self.sessionmaker() as db:
            user = User(
                tg_user_id=None, tg_username=None, full_name="NoHandle", allowed=False
            )
            db.add(user)
            await db.commit()
            uid = user.id

        state = AsyncMock()
        await admin_users.admin_u_view(
            _callback(f"admin_u_view_{uid}", bot=self.bot), state
        )
        rendered = self.edit.await_args.args[1]
        self.assertIn("Full name: NoHandle", rendered)
        self.assertIn(
            f"admin_u_act_allow_{uid}",
            _buttons(self.edit.await_args.kwargs["reply_markup"]),
        )

        await admin_users.admin_u_act(
            _callback(f"admin_u_act_allow_{uid}", bot=self.bot)
        )
        async with self.sessionmaker() as db:
            self.assertTrue((await db.get(User, uid)).allowed)

        from aiogram.fsm.storage.memory import MemoryStorage

        fsm_state = FSMContext(
            storage=MemoryStorage(),
            key=StorageKey(bot_id=1, chat_id=1, user_id=1),
        )
        await admin_warnings.admin_u_warn_add(
            _callback(f"admin_u_warn_add_{uid}", bot=self.bot), fsm_state
        )
        message = SimpleNamespace(
            text="Late arrival", from_user=SimpleNamespace(id=1), answer=AsyncMock()
        )
        await admin_inputs.admin_reason_input(message, fsm_state)
        confirm = _buttons(message.answer.await_args.kwargs["reply_markup"])[0]
        await admin_warnings.admin_u_warn_confirm_add(
            _callback(confirm, bot=self.bot), fsm_state
        )
        async with self.sessionmaker() as db:
            self.assertEqual((await db.get(User, uid)).warnings, 1)

        await admin_users.admin_u_act(_callback(f"admin_u_act_ban_{uid}", bot=self.bot))
        self.assertEqual(
            self.edit.await_args.args[1],
            "🔴 *Ban NoHandle?*\n\nThis revokes access and removes them from the members chat.",
        )
        await admin_users.admin_u_confirm(
            _callback(f"admin_u_confirm_ban_{uid}", bot=self.bot), AsyncMock()
        )
        async with self.sessionmaker() as db:
            banned = await db.get(User, uid)
            self.assertTrue(banned.banned)
            self.assertEqual(banned.ban_count, 1)

        await admin_users.admin_u_confirm(
            _callback(f"admin_u_confirm_delete_{uid}", bot=self.bot), AsyncMock()
        )
        async with self.sessionmaker() as db:
            self.assertIsNone(await db.get(User, uid))
