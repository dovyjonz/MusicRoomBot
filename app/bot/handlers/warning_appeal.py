# app/bot/handlers/warning_appeal.py
import logging

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy import select

from app.bot.keyboards.admin_inline_kb import warning_appeal_review_kb
from app.bot.keyboards.inline_kb import warning_appeal_cancel_kb
from app.bot.ui import safe_answer_callback
from app.core.database import AsyncSessionLocal
from app.models.user import User
from app.models.warning_event import WarningEvent
from app.services.admin_service import is_admin
from app.services.config_runtime import get_runtime_config
from app.services.warning_service import (
    MAX_WARNINGS,
    approve_warning_appeal,
    decline_warning_appeal,
    revert_warning_event,
)

log = logging.getLogger(__name__)

router = Router()


class WarningAppealStates(StatesGroup):
    waiting_photo = State()


EXPIRED = "This warning button is expired; manage warnings from the Admin panel."


async def _expired(callback: types.CallbackQuery) -> None:
    await callback.answer(EXPIRED, show_alert=True)
    if callback.message:
        await callback.message.edit_reply_markup(reply_markup=None)


def _event_id(callback: types.CallbackQuery, prefix: str) -> int | None:
    data = callback.data or ""
    raw = data.removeprefix(prefix)
    if (
        data.startswith(prefix)
        and raw.isascii()
        and raw.isdecimal()
        and 0 < int(raw) <= 2147483647
    ):
        return int(raw)
    return None


async def _owner(event_id: int, tg_user_id: int) -> User | None:
    async with AsyncSessionLocal() as db:
        return await db.scalar(
            select(User)
            .join(WarningEvent, WarningEvent.user_id == User.id)
            .where(
                WarningEvent.id == event_id,
                WarningEvent.reverted_at.is_(None),
                User.tg_user_id == tg_user_id,
            )
        )


@router.callback_query(F.data.startswith("warn_appeal_start_"))
@router.callback_query(F.data.startswith("warn_appeal_ev_"))
async def warn_appeal_start(callback: types.CallbackQuery, state: FSMContext) -> None:
    event_id = _event_id(callback, "warn_appeal_ev_")
    if not event_id or not await _owner(event_id, callback.from_user.id):
        await _expired(callback)
        return
    await safe_answer_callback(callback)
    await state.set_state(WarningAppealStates.waiting_photo)
    await state.update_data(appeal_event_id=event_id)

    assert callback.message is not None
    await callback.message.answer(
        "Send evidence for your appeal.\n"
        "For attendance warnings, send a photo from the attendance journal.",
        reply_markup=warning_appeal_cancel_kb(),
    )


@router.callback_query(F.data == "warn_appeal_cancel")
async def warn_appeal_cancel(callback: types.CallbackQuery, state: FSMContext) -> None:
    await safe_answer_callback(callback)
    await state.clear()
    assert callback.message is not None
    await callback.message.edit_text("❌ Appeal cancelled.", reply_markup=None)


@router.message(WarningAppealStates.waiting_photo, F.photo)
async def warn_appeal_photo_received(message: types.Message, state: FSMContext) -> None:
    data = await state.get_data()
    event_id: int | None = data.get("appeal_event_id")
    if event_id is None:
        await state.clear()
        return

    await state.clear()

    admin_chat_id = await get_runtime_config("admin_chat_id")
    if not admin_chat_id:
        await message.answer(
            "The appeal system is not configured yet. Please contact an admin directly."
        )
        return

    user = await _owner(event_id, message.from_user.id)
    if not user:
        await message.answer(EXPIRED)
        return
    user_db_id = user.id
    display = user.full_name or (
        f"@{user.tg_username}" if user.tg_username else f"id={user_db_id}"
    )
    status = (
        "BANNED" if user.banned else f"{user.warnings or 0}/{MAX_WARNINGS} warnings"
    )
    caption = f"⚠️ Warning Appeal\nUser: {display}\nStatus: {status}"

    photo = message.photo[-1]  # largest size
    assert message.bot is not None
    try:
        await message.bot.send_photo(
            chat_id=admin_chat_id,
            photo=photo.file_id,
            caption=caption,
            reply_markup=warning_appeal_review_kb(event_id),
        )
    except Exception:
        log.exception(
            "Failed to forward appeal photo to admin chat",
            extra={"user_db_id": user_db_id},
        )
        await message.answer(
            "Failed to send your appeal. Please contact an admin directly."
        )
        return

    await message.answer(
        "✅ *Appeal submitted.*\n\nAn admin will review it shortly.",
        parse_mode="Markdown",
    )


@router.message(WarningAppealStates.waiting_photo, ~F.photo)
async def warn_appeal_wrong_content(message: types.Message) -> None:
    await message.answer(
        "Please send a photo as evidence, or tap Cancel to abort.",
        reply_markup=warning_appeal_cancel_kb(),
    )


@router.callback_query(F.data.startswith("warn_appeal_approve_"))
async def warn_appeal_approve(callback: types.CallbackQuery) -> None:
    async with AsyncSessionLocal() as db:
        if not await is_admin(db, callback.from_user.id):
            await callback.answer("Admin only.", show_alert=True)
            return

        event_id = _event_id(callback, "warn_appeal_approve_ev_")
        if not event_id:
            await _expired(callback)
            return
        found = await approve_warning_appeal(db, callback.bot, event_id)
    if not found:
        await _expired(callback)
        return
    await safe_answer_callback(callback)
    assert callback.message is not None
    reviewer = callback.from_user.full_name or callback.from_user.username or "admin"

    try:
        await callback.message.edit_caption(
            caption=(callback.message.caption or "") + f"\n\n✅ Approved by {reviewer}",
            reply_markup=None,
        )
    except Exception:
        log.exception("Failed to edit appeal message after approval")


@router.callback_query(F.data.startswith("warn_revert_"))
async def warn_revert(callback: types.CallbackQuery) -> None:
    async with AsyncSessionLocal() as db:
        if not await is_admin(db, callback.from_user.id):
            await callback.answer("Admin only.", show_alert=True)
            return

        event_id = _event_id(callback, "warn_revert_ev_")
        if not event_id:
            await _expired(callback)
            return
        result = await revert_warning_event(db, callback.bot, event_id)
    if not result:
        await _expired(callback)
        return
    await safe_answer_callback(callback)
    assert callback.message is not None
    reviewer = callback.from_user.full_name or callback.from_user.username or "admin"

    action = "Warning and ban reverted" if result.was_banned else "Warning reverted"
    try:
        await callback.message.edit_text(
            (callback.message.text or "")
            + f"\n\n✅ {action} by {reviewer}."
            + f"\nWarnings: {result.warnings}/{MAX_WARNINGS}"
            + f"\nBan count: {result.ban_count}",
            reply_markup=None,
        )
    except Exception:
        log.exception("Failed to edit warning message after revert")


@router.callback_query(F.data.startswith("warn_appeal_decline_"))
async def warn_appeal_decline(callback: types.CallbackQuery) -> None:
    async with AsyncSessionLocal() as db:
        if not await is_admin(db, callback.from_user.id):
            await callback.answer("Admin only.", show_alert=True)
            return

        event_id = _event_id(callback, "warn_appeal_decline_ev_")
        if not event_id:
            await _expired(callback)
            return
        user = await decline_warning_appeal(db, event_id)
    if not user:
        await _expired(callback)
        return
    await safe_answer_callback(callback)
    assert callback.message is not None
    reviewer = callback.from_user.full_name or callback.from_user.username or "admin"

    if user and user.tg_user_id:
        try:
            assert callback.bot is not None
            await callback.bot.send_message(
                user.tg_user_id,
                "❌ Your warning appeal was declined.\n\nContact an admin if you have questions.",
            )
        except Exception:
            log.exception(
                "Failed to notify user of appeal decline",
                extra={"user_db_id": user.id},
            )

    assert callback.message is not None
    try:
        await callback.message.edit_caption(
            caption=(callback.message.caption or "") + f"\n\n❌ Declined by {reviewer}",
            reply_markup=None,
        )
    except Exception:
        log.exception("Failed to edit appeal message after decline")
