from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from aiogram import Bot, Dispatcher
from aiogram.methods import AnswerCallbackQuery, SendMessage
from aiogram.types import CallbackQuery, Chat, ErrorEvent, Message, Update, User

from app.bot.error_handler import (
    GENERIC_ERROR_TEXT,
    on_error,
    track_callback_answer,
    track_callback_update,
)
from app.bot.ui import safe_answer_callback

CHAT = Chat(id=42, type="private")
USER = User(id=42, is_bot=False, first_name="T")


def _message_update() -> Update:
    message = Message(
        message_id=1, date=datetime(2026, 5, 19, tzinfo=UTC), chat=CHAT, from_user=USER
    )
    return Update(update_id=10, message=message)


class ErrorHandlerTests(IsolatedAsyncioTestCase):
    async def test_message_update_logs_and_replies_in_chat(self) -> None:
        bot = AsyncMock()
        event = ErrorEvent(update=_message_update(), exception=RuntimeError("boom"))

        with self.assertLogs("app.bot.error_handler", level="ERROR") as logs:
            handled = await on_error(event, bot)

        self.assertTrue(handled)
        bot.send_message.assert_awaited_once_with(42, GENERIC_ERROR_TEXT)
        self.assertIn("Unhandled error", logs.output[0])

    async def test_callback_update_answers_the_callback(self) -> None:
        bot = AsyncMock()
        message = Message(
            message_id=1, date=datetime(2026, 5, 19, tzinfo=UTC), chat=CHAT
        )
        callback = CallbackQuery(
            id="c1", from_user=USER, chat_instance="x", message=message, data="d"
        )
        answer = AsyncMock()
        object.__setattr__(callback, "answer", answer)
        update = Update(update_id=11, callback_query=callback)

        with self.assertLogs("app.bot.error_handler", level="ERROR"):
            handled = await on_error(
                ErrorEvent(update=update, exception=ValueError()), bot
            )

        self.assertTrue(handled)
        answer.assert_awaited_once_with(GENERIC_ERROR_TEXT, show_alert=True)
        bot.send_message.assert_not_awaited()

    async def test_update_without_chat_only_logs(self) -> None:
        bot = AsyncMock()
        update = Update(update_id=12)

        with self.assertLogs("app.bot.error_handler", level="ERROR"):
            handled = await on_error(
                ErrorEvent(update=update, exception=ValueError()), bot
            )

        self.assertTrue(handled)
        bot.send_message.assert_not_awaited()

    async def test_failure_to_notify_user_does_not_raise(self) -> None:
        bot = AsyncMock()
        bot.send_message.side_effect = RuntimeError("blocked")

        with self.assertLogs("app.bot.error_handler", level="WARNING"):
            handled = await on_error(
                ErrorEvent(update=_message_update(), exception=ValueError()), bot
            )

        self.assertTrue(handled)

    async def test_forum_topic_message_passes_thread_id(self) -> None:
        bot = AsyncMock()
        chat = Chat(id=42, type="supergroup")
        message = Message(
            message_id=2,
            date=datetime(2026, 5, 19, tzinfo=UTC),
            chat=chat,
            from_user=USER,
            message_thread_id=7,
            is_topic_message=True,
        )
        update = Update(update_id=13, message=message)

        with self.assertLogs("app.bot.error_handler", level="ERROR"):
            await on_error(
                ErrorEvent(update=update, exception=RuntimeError("boom")), bot
            )

        bot.send_message.assert_awaited_once_with(
            42, GENERIC_ERROR_TEXT, message_thread_id=7
        )

    async def _group_callback_error_calls(self, *, already_answered: bool):
        bot = Bot("42:fake")
        bot.session.middleware.register(track_callback_answer)
        self.addAsyncCleanup(bot.session.close)
        dispatcher = Dispatcher()
        dispatcher.update.outer_middleware(track_callback_update)
        dispatcher.errors.register(on_error)

        @dispatcher.callback_query()
        async def failing_callback(callback: CallbackQuery):
            await safe_answer_callback(callback)
            raise RuntimeError("handler failed")

        message = Message(
            message_id=1,
            date=datetime(2026, 5, 19, tzinfo=UTC),
            chat=Chat(id=42, type="supergroup"),
            message_thread_id=7,
            is_topic_message=True,
        )
        callback = CallbackQuery(
            id="c1", from_user=USER, chat_instance="x", message=message, data="d"
        )
        methods = []

        async def request(bot, method, **kwargs):
            methods.append(method)
            if isinstance(method, AnswerCallbackQuery):
                if already_answered and method.text is None:
                    return True
                raise RuntimeError("query is too old")
            return message

        with (
            patch.object(bot.session, "make_request", AsyncMock(side_effect=request)),
            self.assertLogs("app.bot.error_handler", level="WARNING"),
        ):
            await dispatcher.feed_update(
                bot, Update(update_id=14, callback_query=callback)
            )
        self.assertEqual(sum(isinstance(m, AnswerCallbackQuery) for m in methods), 2)
        return [method for method in methods if isinstance(method, SendMessage)]

    async def test_unanswered_group_callback_falls_back_to_topic(self) -> None:
        messages = await self._group_callback_error_calls(already_answered=False)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].text, GENERIC_ERROR_TEXT)
        self.assertEqual(messages[0].message_thread_id, 7)

    async def test_answered_group_callback_skips_fallback_on_answer_failure(
        self,
    ) -> None:
        messages = await self._group_callback_error_calls(already_answered=True)
        self.assertEqual(messages, [])
