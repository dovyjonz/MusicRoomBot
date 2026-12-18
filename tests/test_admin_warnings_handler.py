from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app.bot.handlers.admin_shared import LEGACY_MENU_TEXT
from app.bot.handlers.admin_warnings import (
    admin_u_warn_remove,
    admin_u_warn_reset,
    admin_u_warn_revert,
    admin_warn_legacy_callback,
)
from app.models.user import User


def _session_cm(db):
    session_cm = AsyncMock()
    session_cm.__aenter__.return_value = db
    session_cm.__aexit__.return_value = False
    return session_cm


class AdminWarningsHandlerTests(IsolatedAsyncioTestCase):
    async def test_remove_by_id_renders_user_summary(self) -> None:
        callback = SimpleNamespace(
            data="admin_u_warn_remove_7",
            bot=SimpleNamespace(),
            from_user=SimpleNamespace(id=1),
        )
        user = User(id=7, tg_username="jane_doe", warnings=2)
        db = SimpleNamespace(get=AsyncMock(return_value=user))

        with (
            patch(
                "app.bot.handlers.admin_warnings.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.admin_warnings.safe_answer_callback", new=AsyncMock()
            ),
            patch(
                "app.bot.handlers.admin_warnings.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_warnings.remove_warning",
                new=AsyncMock(return_value=1),
            ) as remove_warning,
            patch(
                "app.bot.handlers.admin_warnings.render_user_summary", new=AsyncMock()
            ) as render_user_summary,
        ):
            await admin_u_warn_remove(callback)

        db.get.assert_awaited_once_with(User, 7)
        remove_warning.assert_awaited_once_with(db=db, user_id=7)
        self.assertEqual(user.warnings, 1)
        render_user_summary.assert_awaited_once_with(callback, user)

    async def test_revert_by_id_renders_user_summary(self) -> None:
        callback = SimpleNamespace(
            data="admin_u_warn_revert_7",
            bot=SimpleNamespace(),
            from_user=SimpleNamespace(id=1),
        )
        user = SimpleNamespace(
            id=7,
            tg_username="jane_doe",
            warnings=3,
            ban_count=2,
            banned=True,
            banned_until=object(),
        )
        result = SimpleNamespace(warnings=2, ban_count=1)
        db = SimpleNamespace(get=AsyncMock(return_value=user))

        with (
            patch(
                "app.bot.handlers.admin_warnings.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.admin_warnings.safe_answer_callback", new=AsyncMock()
            ),
            patch(
                "app.bot.handlers.admin_warnings.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_warnings.revert_latest_warning",
                new=AsyncMock(return_value=result),
            ) as revert_latest_warning,
            patch(
                "app.bot.handlers.admin_warnings.render_user_summary", new=AsyncMock()
            ) as render_user_summary,
        ):
            await admin_u_warn_revert(callback)

        db.get.assert_awaited_once_with(User, 7)
        revert_latest_warning.assert_awaited_once_with(
            db=db,
            bot=callback.bot,
            user_db_id=7,
            decrement_ban_count=True,
        )
        self.assertEqual(user.warnings, 2)
        self.assertEqual(user.ban_count, 1)
        self.assertFalse(user.banned)
        self.assertIsNone(user.banned_until)
        render_user_summary.assert_awaited_once_with(callback, user)

    async def test_reset_by_id_renders_user_summary(self) -> None:
        callback = SimpleNamespace(
            data="admin_u_warn_reset_7",
            bot=SimpleNamespace(),
            from_user=SimpleNamespace(id=1),
        )
        user = User(id=7, tg_username="jane_doe", warnings=2)
        db = SimpleNamespace(get=AsyncMock(return_value=user))

        with (
            patch(
                "app.bot.handlers.admin_warnings.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.admin_warnings.safe_answer_callback", new=AsyncMock()
            ),
            patch(
                "app.bot.handlers.admin_warnings.AsyncSessionLocal",
                return_value=_session_cm(db),
            ),
            patch(
                "app.bot.handlers.admin_warnings.reset_user_warnings",
                new=AsyncMock(return_value=2),
            ) as reset_user_warnings,
            patch(
                "app.bot.handlers.admin_warnings.render_user_summary", new=AsyncMock()
            ) as render_user_summary,
        ):
            await admin_u_warn_reset(callback)

        db.get.assert_awaited_once_with(User, 7)
        reset_user_warnings.assert_awaited_once_with(db=db, user_id=7)
        self.assertEqual(user.warnings, 0)
        render_user_summary.assert_awaited_once_with(callback, user)

    async def test_legacy_direct_warning_callback_returns_refresh_prompt(self) -> None:
        callback = SimpleNamespace(
            data="admin_warn_remove_direct_jane_doe",
            bot=SimpleNamespace(),
            from_user=SimpleNamespace(id=1),
        )

        with (
            patch(
                "app.bot.handlers.admin_warnings.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.admin_warnings.safe_answer_callback", new=AsyncMock()
            ),
            patch(
                "app.bot.handlers.admin_warnings.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await admin_warn_legacy_callback(callback)

        edit_or_answer.assert_awaited_once()
        self.assertEqual(edit_or_answer.await_args.args[1], LEGACY_MENU_TEXT)
