from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app.bot.handlers.admin_shared import LEGACY_MENU_TEXT
from app.bot.handlers.admin_users import (
    admin_u_act,
    admin_u_confirm,
    admin_u_view,
    admin_users_legacy_callback,
)
from app.models.user import User
from app.services.admin_user_commands import AddAdminResult, RevokeAccessResult


def _session_cm(db):
    session_cm = AsyncMock()
    session_cm.__aenter__.return_value = db
    session_cm.__aexit__.return_value = False
    return session_cm


def _callback(data: str, *, user_id: int = 1, username: str | None = "admin"):
    return SimpleNamespace(
        data=data,
        bot=SimpleNamespace(),
        from_user=SimpleNamespace(id=user_id, username=username),
    )


class AdminUsersHandlerTests(IsolatedAsyncioTestCase):
    async def test_view_loads_user_by_id_and_clears_state(self) -> None:
        callback = _callback("admin_u_view_7")
        db = SimpleNamespace(get=AsyncMock(return_value=User(id=7, full_name="NoName")))
        state = AsyncMock()

        with (
            patch(
                "app.bot.handlers.admin_users.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_users.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_users.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_users.render_user_summary", new=AsyncMock()
            ) as render_user_summary,
        ):
            await admin_u_view(callback, state)

        state.clear.assert_awaited_once()
        db.get.assert_awaited_once_with(User, 7)
        render_user_summary.assert_awaited_once()
        self.assertIs(render_user_summary.await_args.args[1].id, 7)

    async def test_direct_allow_uses_id_mutation_and_renders_summary(self) -> None:
        callback = _callback("admin_u_act_allow_7")
        db = SimpleNamespace(get=AsyncMock(return_value=User(id=7, allowed=False)))
        user = User(id=7, tg_user_id=123, allowed=True)

        with (
            patch(
                "app.bot.handlers.admin_users.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_users.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_users.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_users.allow_user_by_id",
                new=AsyncMock(return_value=user),
            ) as allow_user_by_id,
            patch(
                "app.bot.handlers.admin_users.send_access_granted_dm", new=AsyncMock()
            ) as send_dm,
            patch(
                "app.bot.handlers.admin_users.render_user_summary", new=AsyncMock()
            ) as render_user_summary,
            patch(
                "app.bot.handlers.admin_users.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await admin_u_act(callback)

        allow_user_by_id.assert_awaited_once_with(db, 7)
        send_dm.assert_awaited_once_with(callback.bot, 123)
        render_user_summary.assert_awaited_once_with(callback, user)
        edit_or_answer.assert_not_awaited()

    async def test_ban_action_asks_for_confirmation_by_id(self) -> None:
        callback = _callback("admin_u_act_ban_7")
        user = User(id=7, full_name="NoName", allowed=True, banned=False)
        db = SimpleNamespace(get=AsyncMock(return_value=user))

        with (
            patch(
                "app.bot.handlers.admin_users.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_users.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_users.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_users.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await admin_u_act(callback)

        buttons = [
            button.callback_data
            for row in edit_or_answer.await_args.kwargs["reply_markup"].inline_keyboard
            for button in row
        ]
        self.assertIn("admin_u_confirm_ban_7", buttons)
        self.assertIn("admin_u_view_7", buttons)

    async def test_confirm_unallow_kicks_returned_telegram_user_id(self) -> None:
        callback = _callback("admin_u_confirm_unallow_7")
        user = User(id=7, tg_user_id=123, tg_username="jane")
        db = SimpleNamespace(get=AsyncMock(return_value=user))

        with (
            patch(
                "app.bot.handlers.admin_users.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_users.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_users.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_users.revoke_user_access_by_id",
                new=AsyncMock(
                    return_value=RevokeAccessResult(user_found=True, tg_user_id=123)
                ),
            ) as revoke_user_access_by_id,
            patch(
                "app.bot.handlers.admin_users.kick_from_members_chat", new=AsyncMock()
            ) as kick_from_members_chat,
            patch(
                "app.bot.handlers.admin_users.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await admin_u_confirm(callback, AsyncMock())

        revoke_user_access_by_id.assert_awaited_once_with(db, 7)
        kick_from_members_chat.assert_awaited_once_with(callback.bot, 123)
        edit_or_answer.assert_awaited_once()
        self.assertEqual(
            edit_or_answer.await_args.args[1], "🚫 *Access revoked*: @jane"
        )

    async def test_confirm_unallow_skips_kick_when_user_has_no_telegram_id(
        self,
    ) -> None:
        callback = _callback("admin_u_confirm_unallow_7")
        user = User(id=7, tg_user_id=None, tg_username="jane")
        db = SimpleNamespace(get=AsyncMock(return_value=user))

        with (
            patch(
                "app.bot.handlers.admin_users.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_users.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_users.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_users.revoke_user_access_by_id",
                new=AsyncMock(
                    return_value=RevokeAccessResult(user_found=True, tg_user_id=None)
                ),
            ),
            patch(
                "app.bot.handlers.admin_users.kick_from_members_chat", new=AsyncMock()
            ) as kick_from_members_chat,
            patch("app.bot.handlers.admin_users.edit_or_answer", new=AsyncMock()),
        ):
            await admin_u_confirm(callback, AsyncMock())

        kick_from_members_chat.assert_not_awaited()

    async def test_confirm_delete_blocks_self_delete(self) -> None:
        callback = _callback("admin_u_confirm_delete_7", user_id=7, username="alice")
        user = User(id=7, tg_user_id=77, tg_username="alice")
        db = SimpleNamespace(get=AsyncMock(return_value=user))

        with (
            patch(
                "app.bot.handlers.admin_users.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_users.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_users.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_users.delete_user_by_id", new=AsyncMock()
            ) as delete_user_by_id,
            patch(
                "app.bot.handlers.admin_users.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await admin_u_confirm(callback, AsyncMock())

        delete_user_by_id.assert_not_awaited()
        self.assertEqual(
            edit_or_answer.await_args.args[1], "You cannot delete yourself."
        )

    async def test_confirm_add_admin_maps_already_admin_result_to_existing_message(
        self,
    ) -> None:
        callback = _callback("admin_u_confirm_addadmin_7")
        user = User(id=7, tg_user_id=123, tg_username="jane")
        db = SimpleNamespace(get=AsyncMock(return_value=user))

        with (
            patch(
                "app.bot.handlers.admin_users.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_users.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_users.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_users.add_admin_by_id",
                new=AsyncMock(return_value=AddAdminResult.ALREADY_ADMIN),
            ) as add_admin_by_id,
            patch(
                "app.bot.handlers.admin_users.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await admin_u_confirm(callback, AsyncMock())

        add_admin_by_id.assert_awaited_once_with(db, 7)
        edit_or_answer.assert_awaited_once()
        self.assertEqual(
            edit_or_answer.await_args.args[1], "This user is already an admin."
        )

    async def test_legacy_confirm_delete_returns_refresh_prompt_without_deleting(
        self,
    ) -> None:
        callback = _callback("admin_users_confirm_delete_alice")

        with (
            patch(
                "app.bot.handlers.admin_users.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_users.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_users.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await admin_users_legacy_callback(callback, AsyncMock())

        edit_or_answer.assert_awaited_once()
        self.assertEqual(edit_or_answer.await_args.args[1], LEGACY_MENU_TEXT)
        self.assertEqual(
            edit_or_answer.await_args.args[1],
            "This menu is outdated. Please reopen Users.",
        )
