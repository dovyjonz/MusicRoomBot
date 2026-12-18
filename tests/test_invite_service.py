from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app.services.invite_service import (
    is_user_in_member_chat,
    send_access_granted_dm,
)


class InviteServiceTests(IsolatedAsyncioTestCase):
    async def test_member_status_enum(self):
        from aiogram.enums import ChatMemberStatus as Status

        with patch("app.services.invite_service.get_runtime_config", return_value=-100):
            for status in [
                Status.MEMBER,
                Status.ADMINISTRATOR,
                Status.CREATOR,
                Status.LEFT,
                Status.KICKED,
            ]:
                bot = SimpleNamespace(
                    get_chat_member=AsyncMock(
                        return_value=SimpleNamespace(status=status)
                    )
                )
                self.assertIs(
                    await is_user_in_member_chat(bot, 123),
                    status not in [Status.LEFT, Status.KICKED],
                )

    async def test_send_access_granted_dm_sends_invite_when_user_not_in_chat(
        self,
    ) -> None:
        bot = SimpleNamespace(
            get_chat_member=AsyncMock(return_value=SimpleNamespace(status="left")),
            create_chat_invite_link=AsyncMock(
                return_value=SimpleNamespace(invite_link="https://t.me/+ab_cd_ef")
            ),
            send_message=AsyncMock(),
        )

        with patch(
            "app.services.invite_service.get_runtime_config",
            new=AsyncMock(return_value=-100),
        ):
            result = await send_access_granted_dm(bot, 123)

        self.assertTrue(result.delivered)
        self.assertFalse(result.already_in_chat)
        self.assertTrue(result.invite_link_sent)
        bot.get_chat_member.assert_awaited_once_with(chat_id=-100, user_id=123)
        bot.create_chat_invite_link.assert_awaited_once_with(
            chat_id=-100,
            member_limit=1,
            creates_join_request=False,
        )
        text = bot.send_message.await_args.args[1]
        self.assertEqual(bot.send_message.await_args.kwargs["parse_mode"], "HTML")
        self.assertIn("Members chat link", text)
        self.assertIn("https://t.me/+ab_cd_ef", text)

    async def test_send_access_granted_dm_skips_invite_when_user_already_in_chat(
        self,
    ) -> None:
        bot = SimpleNamespace(
            get_chat_member=AsyncMock(return_value=SimpleNamespace(status="member")),
            create_chat_invite_link=AsyncMock(),
            send_message=AsyncMock(),
        )

        with patch(
            "app.services.invite_service.get_runtime_config",
            new=AsyncMock(return_value=-100),
        ):
            result = await send_access_granted_dm(bot, 123)

        self.assertTrue(result.delivered)
        self.assertTrue(result.already_in_chat)
        self.assertFalse(result.invite_link_sent)
        bot.create_chat_invite_link.assert_not_awaited()
        text = bot.send_message.await_args.args[1]
        self.assertIn("already in the members chat", text)
        self.assertNotIn("Members chat link", text)

    async def test_is_user_in_member_chat_handles_restricted_membership_flag(
        self,
    ) -> None:
        bot = SimpleNamespace(
            get_chat_member=AsyncMock(
                return_value=SimpleNamespace(status="restricted", is_member=True)
            ),
        )

        with patch(
            "app.services.invite_service.get_runtime_config",
            new=AsyncMock(return_value=-100),
        ):
            self.assertTrue(await is_user_in_member_chat(bot, 123))

    async def test_partial_kick_reports_failure(self):
        from app.services.kick_service import kick_from_members_chat

        bot = AsyncMock()
        bot.unban_chat_member.side_effect = RuntimeError("denied")
        with (
            patch("app.services.kick_service.get_runtime_config", return_value=-100),
            self.assertLogs("app.services.kick_service", level="ERROR") as logs,
        ):
            self.assertFalse(await kick_from_members_chat(bot, 123))
        self.assertIn("ban succeeded but unban failed", logs.output[0])
