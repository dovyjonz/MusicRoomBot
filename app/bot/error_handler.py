# app/bot/error_handler.py
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from aiogram import Bot
from aiogram.methods import AnswerCallbackQuery
from aiogram.types import ErrorEvent, Update
from aiogram.types.update import UpdateTypeLookupError

log = logging.getLogger(__name__)

GENERIC_ERROR_TEXT = "Something went wrong. Please try again in a moment."


@dataclass
class CallbackAnswerStatus:
    query_id: str
    answered: bool = False


_callback_answer_status: ContextVar[CallbackAnswerStatus | None] = ContextVar(
    "callback_answer_status", default=None
)


async def track_callback_update(handler, event: Update, data: dict[str, Any]):
    if event.callback_query is None:
        return await handler(event, data)
    status = CallbackAnswerStatus(event.callback_query.id)
    # Keep the status available to the error handler after the request scope exits.
    data["callback_answer_status"] = status
    token = _callback_answer_status.set(status)
    try:
        return await handler(event, data)
    finally:
        _callback_answer_status.reset(token)


async def track_callback_answer(make_request, bot: Bot, method):
    result = await make_request(bot, method)
    status = _callback_answer_status.get()
    if (
        status is not None
        and isinstance(method, AnswerCallbackQuery)
        and method.callback_query_id == status.query_id
        and result is True
    ):
        status.answered = True
    return result


async def on_error(
    event: ErrorEvent,
    bot: Bot,
    callback_answer_status: CallbackAnswerStatus | None = None,
) -> bool:
    """Log any unhandled handler exception and tell the user something failed."""
    update = event.update
    message = update.message or (
        update.callback_query.message if update.callback_query else None
    )
    chat_id = message.chat.id if message else None
    chat_type = message.chat.type if message else None
    message_thread_id = getattr(message, "message_thread_id", None) if message else None
    try:
        update_type = update.event_type
    except UpdateTypeLookupError:
        update_type = "unknown"

    log.error(
        "Unhandled error while processing update",
        exc_info=event.exception,
        extra={
            "update_id": update.update_id,
            "update_type": update_type,
            "chat_id": chat_id,
        },
    )

    if update.callback_query:
        try:
            if await update.callback_query.answer(GENERIC_ERROR_TEXT, show_alert=True):
                return True
        except Exception:
            log.warning("Failed to answer callback query after error", exc_info=True)
        if (
            chat_type in {"group", "supergroup"}
            and callback_answer_status is not None
            and callback_answer_status.answered
        ):
            log.warning(
                "Skipping error message in group chat for callback update",
                extra={"update_id": update.update_id, "chat_id": chat_id},
            )
            return True

    if chat_id is not None:
        try:
            if message_thread_id is not None:
                await bot.send_message(
                    chat_id, GENERIC_ERROR_TEXT, message_thread_id=message_thread_id
                )
            else:
                await bot.send_message(chat_id, GENERIC_ERROR_TEXT)
        except Exception:
            log.warning("Failed to send error message to chat", exc_info=True)

    return True
