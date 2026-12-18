# app/bot/handlers/location.py
from datetime import timedelta

from aiogram import F, Router, types
from sqlalchemy import select

from app.bot.markdown import MARKDOWN_PARSE_MODE
from app.bot.ui import edit_or_answer, get_main_menu_kb
from app.core.database import AsyncSessionLocal
from app.models.booking import Booking
from app.models.user import User
from app.services.admin_service import is_admin
from app.services.attendance_service import (
    get_check_in_start_hour,
    get_current_booking,
    get_late_minutes,
    mark_attendance_chain_verified,
    mark_chain_absent_and_warn,
)
from app.services.geo_service import get_geo_config
from app.services.time_service import now_tz, slot_start
from app.services.warning_service import notify_warning_outcome
from app.utils.geo import distance_meters

router = Router()


def _finalized_status(booking: Booking) -> str:
    if booking.attendance_verified:
        return "✅ *Already checked in*\n\nHave a great session!"
    return (
        "⏰ *Check-in closed*\n\n"
        "*Status:* Marked absent\n\n"
        "Contact an admin if this is a mistake."
    )


@router.message(F.location)
async def handle_location(message: types.Message) -> None:
    if message.location is None or message.from_user is None:
        return
    lat = message.location.latitude
    lon = message.location.longitude
    tg_id = message.from_user.id
    now = now_tz()

    geo_config = await get_geo_config()
    if geo_config.center_lat is None or geo_config.center_lon is None:
        await message.answer(
            "Check-in location is unconfigured. Please contact an admin."
        )
        return
    distance = distance_meters(lat, lon, geo_config.center_lat, geo_config.center_lon)
    outcome = None

    async with AsyncSessionLocal() as db:
        user = (
            await db.execute(select(User).where(User.tg_user_id == tg_id))
        ).scalar_one_or_none()
        booking = await get_current_booking(db, user.id) if user else None

        if not booking and await is_admin(db, tg_id):
            status = "✅ inside" if distance <= geo_config.radius else "⚠️ outside"
            return await message.answer(
                f"🛰 *Admin distance check*\n\n📏 {int(distance)} m ({status} geofence)",
                parse_mode=MARKDOWN_PARSE_MODE,
            )

        if not user:
            return await message.answer("⚠️ You're not registered.")
        if not booking:
            return await message.answer("📭 No booking right now.")

        if booking.absence_reported:
            text = _finalized_status(booking)
        else:
            start_hour = await get_check_in_start_hour(db, booking)
            deadline = slot_start(booking.date, start_hour) + timedelta(
                minutes=await get_late_minutes()
            )
            if now >= deadline:
                changed, outcome = await mark_chain_absent_and_warn(
                    db, user.id, booking
                )
                text = _finalized_status(booking)
            elif distance > geo_config.radius:
                await message.answer(
                    "📍 *Too far from the Music Room*\n\n"
                    f"📏 *Distance:* {int(distance)} m\n\n"
                    "Move closer and send your location again.",
                    parse_mode="Markdown",
                )
                return await message.answer(
                    "\u200b",
                    reply_markup=await get_main_menu_kb(db, tg_id),
                )
            else:
                changed = await mark_attendance_chain_verified(
                    db, user.id, booking, lat, lon
                )
                text = (
                    f"✅ *Check-in confirmed*\n\n📏 *Distance:* {int(distance)} m\n\n"
                    "Have a great session!"
                )

            if not changed:
                latest = await db.get(Booking, booking.id, populate_existing=True)
                text = (
                    _finalized_status(latest)
                    if latest and latest.user_id == user.id and latest.absence_reported
                    else "📭 No booking right now."
                )

        reply_markup = await get_main_menu_kb(db, tg_id)

    if outcome is not None:
        await notify_warning_outcome(message.bot, outcome)
    await message.answer(
        text, reply_markup=reply_markup, parse_mode=MARKDOWN_PARSE_MODE
    )


@router.callback_query(F.data == "loc_send")
async def prompt_inline_location(callback: types.CallbackQuery) -> None:
    await callback.answer()
    message = callback.message
    if not isinstance(message, types.Message):
        return

    async with AsyncSessionLocal() as db:
        user = (
            await db.execute(
                select(User).where(User.tg_user_id == callback.from_user.id)
            )
        ).scalar_one_or_none()
        booking = await get_current_booking(db, user.id) if user else None
        reply_markup = None
        if user is None:
            text = "Use /start to register before checking in."
        elif booking is None:
            text = "📭 No booking right now."
        elif booking.absence_reported:
            text = _finalized_status(booking)
        else:
            text = (
                "📍 *Send your location*\n\n"
                "Tap the Send Location button at the top of the keyboard."
            )
            reply_markup = await get_main_menu_kb(db, callback.from_user.id)

    await edit_or_answer(message, text, parse_mode=MARKDOWN_PARSE_MODE)
    if reply_markup is not None:
        await message.answer("\u200b", reply_markup=reply_markup)


@router.message(F.location.is_(None) & (F.text == "📍 Send Location"))
async def location_permission_error(message: types.Message) -> None:
    tg_id = message.from_user.id
    async with AsyncSessionLocal() as db:
        user = (
            await db.execute(select(User).where(User.tg_user_id == tg_id))
        ).scalar_one_or_none()
        if user:
            booking = await get_current_booking(db, user.id)
            if not booking:
                return await message.answer(
                    "📭 No active booking.\n\n"
                    "You can only use this button during your reserved session.",
                    reply_markup=await get_main_menu_kb(db, tg_id),
                )

        await message.answer(
            "📍 *Location access is blocked*\n\n"
            "Go to Settings → Apps → Telegram → Permissions → enable Location, "
            "then send your location again.",
            parse_mode="Markdown",
            reply_markup=await get_main_menu_kb(db, tg_id),
        )
