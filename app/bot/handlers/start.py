# app/bot/handlers/start.py
from html import escape

from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext

from app.bot.keyboards.inline_kb import access_form_kb
from app.bot.markdown import markdown_display
from app.bot.start_messages import (
    build_approved_start_text,
    build_new_user_start_text,
    build_pending_access_start_text,
)
from app.bot.ui import get_main_menu_kb
from app.core.database import AsyncSessionLocal
from app.services.admin_service import is_admin
from app.services.booking_status import build_status_summary
from app.services.user_service import resolve_start_user
from app.services.warning_service import format_effective_unban_at

router = Router()


@router.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext) -> types.Message:
    await state.clear()
    tg_id = message.from_user.id
    username = message.from_user.username
    telegram_fullname = f"{message.from_user.first_name or ''} {message.from_user.last_name or ''}".strip()

    async with AsyncSessionLocal() as db:
        start_user = await resolve_start_user(
            db,
            tg_user_id=tg_id,
            tg_username=username,
            telegram_full_name=telegram_fullname,
        )
        user = start_user.user

        if user.banned:
            until = (
                format_effective_unban_at(user.banned_until)
                if user.banned_until
                else "Permanent"
            )
            return await message.answer(
                f"⛔ Access suspended\nUntil: {until}",
                reply_markup=types.ReplyKeyboardRemove(),
            )
        if start_user.created:
            return await message.answer(
                build_new_user_start_text(),
                reply_markup=await access_form_kb(),
                parse_mode="Markdown",
            )

        is_admin_user = await is_admin(db, tg_id)
        if not user.allowed and not is_admin_user:
            return await message.answer(
                build_pending_access_start_text(),
                reply_markup=await access_form_kb(),
                parse_mode="Markdown",
            )

        summary = await build_status_summary(db, user)
        # Booking service emits Markdown until ticket 03.
        if summary.startswith("🎵 *Music Room*"):
            summary = summary.replace(
                "🎵 *Music Room*", "🎵 <b>Music Room</b>", 1
            ).replace("📅 *Bookings:*", "📅 <b>Bookings:</b>", 1)
            summary = summary.replace(
                f"👤 *{markdown_display(user.full_name, fallback='Member')}*",
                f"👤 <b>{escape((user.full_name or '').strip() or 'Member')}</b>",
                1,
            )
        return await message.answer(
            build_approved_start_text(summary, is_admin_user=is_admin_user),
            reply_markup=await get_main_menu_kb(db, tg_id),
            parse_mode="HTML",
        )
