# app/bot/handlers/flash_book.py
import logging
from contextlib import suppress
from datetime import date

from aiogram import Bot, F, Router, types
from aiogram.exceptions import TelegramBadRequest
from sqlalchemy import select

from app.bot.constants.dates import WEEKDAYS
from app.bot.flash_book_store import pending
from app.bot.flash_book_store import pop as pop_flash_message
from app.bot.handlers.booking_flow import within_working_hours
from app.core.database import AsyncSessionLocal
from app.core.limits import BusyError, acquire_booking_slot, release_booking_slot
from app.core.reset_gate import is_reset_in_progress
from app.models.user import User
from app.services.booking_service import safe_create_booking
from app.services.date_service import get_current_week_dates
from app.services.time_service import now_tz, slot_start

log = logging.getLogger(__name__)
router = Router()


def _parse_flash_callback(data: str) -> tuple[date, int] | None:
    # flash_book_{YYYY-MM-DD}_{hour}
    try:
        parts = data.removeprefix("flash_book_").rsplit("_", 1)
        return date.fromisoformat(parts[0]), int(parts[1])
    except (ValueError, IndexError):
        return None


def _slot_text(b_date: date, b_hour: int) -> str:
    return f"{WEEKDAYS[b_date.weekday()]} · {b_hour:02d}:00"


async def notify_slot_taken(
    bot: Bot, b_date: date, b_hour: int, booker_name: str, *, fallback=None
) -> None:
    """Edit the flash-book group message to show the slot was booked. Use the callback message after a restart."""
    entry = pop_flash_message(b_date, b_hour)
    text = f"✅ Freed slot taken: {_slot_text(b_date, b_hour)}\nBooked by {booker_name}"
    if not entry:
        if fallback:
            with suppress(TelegramBadRequest):
                await fallback.edit_text(text)
        return
    chat_id, message_id, thread_id = entry
    try:
        await bot.edit_message_text(
            text,
            chat_id=chat_id,
            message_id=message_id,
        )
    except Exception:
        log.exception(
            "Failed to edit flash-book message after booking",
            extra={
                "chat_id": chat_id,
                "message_id": message_id,
                "thread_id": thread_id,
                "date": b_date.isoformat(),
                "hour": b_hour,
            },
        )


@router.callback_query(F.data.startswith("flash_book_"))
async def handle_flash_book(callback: types.CallbackQuery) -> None:
    if is_reset_in_progress():
        await callback.answer(
            "Weekly reset in progress. Please try again shortly.", show_alert=True
        )
        return
    parsed = _parse_flash_callback(callback.data)
    if (
        not parsed
        or not 0 <= parsed[1] <= 23
        or parsed[0] not in get_current_week_dates()
    ):
        await callback.answer("Invalid slot data.", show_alert=True)
        return

    b_date, b_hour = parsed

    booking_dt = slot_start(b_date, b_hour)
    if booking_dt <= now_tz():
        await callback.answer("⏰ This slot is in the past.", show_alert=True)
        pop_flash_message(b_date, b_hour)
        with suppress(TelegramBadRequest):
            await callback.message.edit_reply_markup(reply_markup=None)
        return

    try:
        await acquire_booking_slot()
    except BusyError:
        await callback.answer("High load. Try again in a few seconds.", show_alert=True)
        return
    try:
        await _book(callback, b_date, b_hour)
    finally:
        release_booking_slot()


async def _book(callback, b_date, b_hour):
    async with AsyncSessionLocal() as db:
        user = (
            await db.execute(
                select(User).where(User.tg_user_id == callback.from_user.id)
            )
        ).scalar_one_or_none()

        if not user:
            await callback.answer("You're not registered.", show_alert=True)
            return
        if user.banned:
            await callback.answer("Your account is suspended.", show_alert=True)
            return
        if not user.allowed:
            await callback.answer("You don't have access yet.", show_alert=True)
            return
        if not await within_working_hours(db, b_date, b_hour):
            await callback.answer(
                "This slot is outside working hours.", show_alert=True
            )
            return
        name = user.full_name or user.tg_username or "Unknown user"
        status, _ = await safe_create_booking(
            db, user.id, b_date, b_hour, booking_source="flash"
        )

    slot = _slot_text(b_date, b_hour)

    if status == "success":
        await callback.answer(f"✅ Booked: {slot}")
        await notify_slot_taken(
            callback.bot, b_date, b_hour, name, fallback=callback.message
        )
    elif status == "taken":
        await callback.answer("⚡ Already taken!", show_alert=True)
        if not pending(b_date, b_hour):
            with suppress(TelegramBadRequest):
                await callback.message.edit_reply_markup(reply_markup=None)
    elif status == "blocked":
        await callback.answer(
            "You can't book right now. Send /start to check your access.",
            show_alert=True,
        )
    elif status == "limit":
        await callback.answer(
            "You've reached your weekly booking limit.", show_alert=True
        )
