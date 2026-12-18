# app/bot/handlers/swap.py
import logging
from datetime import datetime

from aiogram import F, Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from sqlalchemy import select

from app.bot.constants.dates import WEEKDAYS
from app.bot.handlers.booking_guards import require_allowed_user
from app.bot.keyboards.swap_kb import (
    swap_hour_kb,
    swap_offer_kb,
    swap_pick_day_kb,
)
from app.bot.markdown import markdown_display
from app.bot.ui import (
    edit_or_answer,
    safe_answer_callback,
)
from app.core.database import AsyncSessionLocal
from app.models.booking import Booking
from app.models.user import User
from app.services.date_service import get_current_week_date, get_current_week_dates
from app.services.swap_service import (
    DeclinedSwapOffer,
    accept_swap_offer,
    create_swap_offer,
    decline_swap_offer,
)
from app.services.time_service import now_tz, slot_start

log = logging.getLogger(__name__)
router = Router()


class SwapStates(StatesGroup):
    waiting_day = State()
    waiting_hour = State()


def _slot_line(d, hour: int) -> str:
    return f"{WEEKDAYS[d.weekday()]} {d} · {hour:02d}:00"


def _my_bookings_text(my_bookings: list) -> str:
    if not my_bookings:
        return "📭 No upcoming bookings."
    lines = "\n".join(f"• {_slot_line(b.date, b.hour)}" for b in my_bookings)
    return f"*Your bookings:*\n{lines}"


@router.message(Command("swap"))
async def handle_swap_command(message: types.Message, state: FSMContext):
    now = now_tz()
    async with AsyncSessionLocal() as db:
        user = await require_allowed_user(
            message, db, message.from_user.id, use_edit=False
        )
        if not user:
            return
        my_bookings = await _load_upcoming_bookings(db, user.id, now)

    await state.update_data(offer_booking_id=None, swap_target_date=None)
    await state.set_state(SwapStates.waiting_day)
    today = now.date()
    week_dates = [d for d in get_current_week_dates() if d >= today]

    await message.answer(
        f"🔄 *Slot Swap*\n\n{_my_bookings_text(my_bookings)}\n\nPick a day you want to swap into.",
        reply_markup=swap_pick_day_kb(week_dates),
        parse_mode="Markdown",
    )


@router.callback_query(F.data == "swap_start")
@router.callback_query(F.data.startswith("myb_swap_"))
async def handle_swap_start_callback(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    now = now_tz()

    async with AsyncSessionLocal() as db:
        user = await require_allowed_user(
            callback, db, callback.from_user.id, use_edit=True
        )
        if not user:
            return

        if callback.data.startswith("myb_swap_"):
            try:
                offer_booking_id = int(callback.data.split("_")[2])
                if not 0 < offer_booking_id <= 2147483647:
                    raise ValueError
            except (ValueError, IndexError):
                return await edit_or_answer(callback, "Invalid or expired swap.")
            offer_b = await db.get(Booking, offer_booking_id)
            if (
                offer_b
                and offer_b.user_id == user.id
                and slot_start(offer_b.date, offer_b.hour) > now
            ):
                await state.update_data(
                    offer_booking_id=offer_booking_id, swap_target_date=None
                )
                offer_line = f"• {_slot_line(offer_b.date, offer_b.hour)}"
                text = (
                    f"🔄 *Slot Swap*\n\n"
                    f"*Offering:* {offer_line}\n\n"
                    "Pick a day you want to swap into."
                )
            else:
                return await edit_or_answer(
                    callback, "This booking is no longer available."
                )
        else:
            await state.update_data(offer_booking_id=None, swap_target_date=None)
            my_bookings = await _load_upcoming_bookings(db, user.id, now)
            text = (
                f"🔄 *Slot Swap*\n\n{_my_bookings_text(my_bookings)}\n\n"
                "Pick a day you want to swap into."
            )

    await state.set_state(SwapStates.waiting_day)
    today = now.date()
    week_dates = [d for d in get_current_week_dates() if d >= today]

    await edit_or_answer(
        callback,
        text,
        reply_markup=swap_pick_day_kb(week_dates),
        parse_mode="Markdown",
    )


@router.callback_query(F.data.startswith("swap_day_"))
async def handle_swap_day_pick(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    try:
        weekday_idx = int(callback.data.split("_")[2])
        if not 0 <= weekday_idx <= 6:
            raise ValueError
    except (ValueError, IndexError):
        return await edit_or_answer(callback, "Invalid or expired swap.")
    target_date = get_current_week_date(weekday_idx)

    await state.update_data(swap_target_date=target_date.isoformat())
    await state.set_state(SwapStates.waiting_hour)

    now = now_tz()
    data = await state.get_data()
    offer_booking_id = data.get("offer_booking_id")

    async with AsyncSessionLocal() as db:
        user = await require_allowed_user(
            callback, db, callback.from_user.id, use_edit=True
        )
        if not user:
            return
        q = select(Booking.hour).where(
            Booking.date == target_date, Booking.user_id != user.id
        )
        all_hours = (await db.execute(q)).scalars().all()
        taken_hours = [h for h in all_hours if slot_start(target_date, h) > now]

        offer_b = await db.get(Booking, offer_booking_id) if offer_booking_id else None

    offer_context = (
        f"\n*Offering:* {_slot_line(offer_b.date, offer_b.hour)}" if offer_b else ""
    )

    if not taken_hours:
        return await edit_or_answer(
            callback,
            f"🔄 *Slot Swap*\n\n"
            f"📭 No upcoming bookings on *{WEEKDAYS[weekday_idx]}* to swap with.{offer_context}",
            reply_markup=swap_hour_kb([]),
            parse_mode="Markdown",
        )

    await edit_or_answer(
        callback,
        f"🔄 *Slot Swap*\n\n"
        f"📅 *{WEEKDAYS[weekday_idx]}* — pick a slot to request:{offer_context}",
        reply_markup=swap_hour_kb(taken_hours),
        parse_mode="Markdown",
    )


@router.callback_query(F.data.startswith("swap_hour_"))
async def handle_swap_hour_pick(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    try:
        hour = int(callback.data.split("_")[2])
        if not 0 <= hour <= 23:
            raise ValueError
    except (ValueError, IndexError):
        return await edit_or_answer(callback, "Invalid or expired swap.")
    data = await state.get_data()
    target_date_str = data.get("swap_target_date")
    if not target_date_str:
        return await edit_or_answer(
            callback, "Swap session expired. Send /swap to start again."
        )
    target_date = datetime.fromisoformat(target_date_str).date()

    async with AsyncSessionLocal() as db:
        me = await require_allowed_user(
            callback, db, callback.from_user.id, use_edit=True
        )
        if not me:
            return
        # Find the booking we want to swap with
        q = (
            select(Booking, User)
            .join(User, User.id == Booking.user_id)
            .where(Booking.date == target_date, Booking.hour == hour)
        )
        res = (await db.execute(q)).first()
        if not res:
            return await edit_or_answer(
                callback,
                "🔄 *Slot Swap*\n\n"
                "That slot is no longer available for swap.\n\n"
                "Your bookings are unchanged.",
                reply_markup=None,
                parse_mode="Markdown",
            )

        target_booking, target_user = res

    offer_booking_id = data.get("offer_booking_id")
    if offer_booking_id is not None:
        return await _do_create_swap_offer(
            callback,
            state,
            target_booking.id,
            offer_booking_id,
            giver_user_id=me.id,
        )

    async with AsyncSessionLocal() as db:
        now = now_tz()
        my_bookings = await _load_upcoming_bookings(db, me.id, now)

    if not my_bookings:
        return await edit_or_answer(
            callback,
            f"🔄 *Slot Swap*\n\n"
            f"*You want:* {_slot_line(target_date, hour)}\n\n"
            "📭 No upcoming bookings to offer in exchange.",
            reply_markup=None,
            parse_mode="Markdown",
        )

    builder = types.InlineKeyboardMarkup(inline_keyboard=[])
    for b in my_bookings:
        builder.inline_keyboard.append(
            [
                types.InlineKeyboardButton(
                    text=f"{WEEKDAYS[b.date.weekday()][:3]} {b.date} · {b.hour:02d}:00",
                    callback_data=f"swap_offer_{target_booking.id}_{b.id}",
                )
            ]
        )
    builder.inline_keyboard.append(
        [types.InlineKeyboardButton(text="⬅️ Back", callback_data="swap_start")]
    )

    await edit_or_answer(
        callback,
        f"🔄 *Slot Swap*\n\n"
        f"*You want:* {_slot_line(target_date, hour)}\n\n"
        "Which of your bookings do you offer in exchange?",
        reply_markup=builder,
        parse_mode="Markdown",
    )


async def _load_upcoming_bookings(db, user_id: int, now) -> list:
    all_b = (
        (
            await db.execute(
                select(Booking)
                .where(Booking.user_id == user_id)
                .where(Booking.date >= now.date())
                .order_by(Booking.date, Booking.hour)
            )
        )
        .scalars()
        .all()
    )
    return [b for b in all_b if slot_start(b.date, b.hour) > now]


async def _do_create_swap_offer(
    callback: types.CallbackQuery,
    state: FSMContext,
    target_booking_id: int,
    my_booking_id: int,
    *,
    giver_user_id: int,
) -> None:
    async with AsyncSessionLocal() as db:
        result = await create_swap_offer(
            db,
            target_booking_id,
            my_booking_id,
            giver_user_id=giver_user_id,
        )

        if result.status == "missing_booking":
            return await edit_or_answer(
                callback,
                "🔄 *Slot Swap*\n\n"
                "One of the bookings was cancelled before the request could be sent.\n\n"
                "Your bookings are unchanged.",
                reply_markup=None,
                parse_mode="Markdown",
            )

        if result.status != "created":
            errors = {
                "already_exists": "This swap request is already pending.",
                "cross_week": "Both bookings must be in the same week.",
                "not_allowed": "Both members need room access to swap.",
            }
            return await edit_or_answer(callback, errors[result.status])
        if result.receiver_tg_user_id:
            try:
                await callback.bot.send_message(
                    result.receiver_tg_user_id,
                    "🔄 *Swap request*\n\n"
                    f"👤 *From:* {markdown_display(result.giver_display_name or 'A member')}\n\n"
                    f"*They want:* {_slot_line(result.want_date, result.want_hour)}\n"
                    f"*They offer:* {_slot_line(result.give_date, result.give_hour)}\n\n"
                    "Accept to swap bookings instantly.",
                    reply_markup=swap_offer_kb(result.offer_id),
                    parse_mode="Markdown",
                )
            except Exception:
                log.exception("Failed to send swap offer notification")

    await state.clear()
    await edit_or_answer(
        callback,
        "✅ *Swap request sent*\n\n"
        f"*Offering:* {_slot_line(result.give_date, result.give_hour)}\n"
        f"*Requesting:* {_slot_line(result.want_date, result.want_hour)}\n\n"
        "You'll get a message when they respond.",
        reply_markup=None,
        parse_mode="Markdown",
    )


@router.callback_query(F.data.startswith("swap_offer_"))
async def handle_swap_offer(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    parts = callback.data.split("_")
    try:
        target_booking_id = int(parts[2])
        if not 0 < target_booking_id <= 2147483647:
            raise ValueError
    except (ValueError, IndexError):
        return await edit_or_answer(callback, "Invalid or expired swap.")
    try:
        my_booking_id = int(parts[3])
        if not 0 < my_booking_id <= 2147483647:
            raise ValueError
    except (ValueError, IndexError):
        return await edit_or_answer(callback, "Invalid or expired swap.")
    async with AsyncSessionLocal() as db:
        me = await require_allowed_user(
            callback, db, callback.from_user.id, use_edit=True
        )
    if not me:
        return
    await _do_create_swap_offer(
        callback,
        state,
        target_booking_id,
        my_booking_id,
        giver_user_id=me.id,
    )


@router.callback_query(F.data.startswith("swap_accept_"))
async def handle_swap_accept(callback: types.CallbackQuery):
    await safe_answer_callback(callback)
    try:
        offer_id = int(callback.data.split("_")[2])
        if not 0 < offer_id <= 2147483647:
            raise ValueError
    except (ValueError, IndexError):
        return await edit_or_answer(callback, "Invalid or expired swap.")

    async with AsyncSessionLocal() as db:
        user = await require_allowed_user(
            callback, db, callback.from_user.id, use_edit=True
        )
        if not user:
            return

        result = await accept_swap_offer(
            db,
            offer_id,
            receiver_user_id=user.id,
        )
        if result.status == "unavailable":
            return await edit_or_answer(
                callback,
                "🔄 *Swap offer unavailable*\n\n"
                "This offer is no longer active. It may have expired, been cancelled, or already been handled.\n\n"
                "Your bookings are unchanged.",
                reply_markup=None,
                parse_mode="Markdown",
            )

        if result.status == "missing_booking":
            return await edit_or_answer(
                callback,
                "🔄 *Swap offer unavailable*\n\n"
                "One of the bookings was cancelled before the swap could be completed.\n\n"
                "Your bookings are unchanged.",
                reply_markup=None,
                parse_mode="Markdown",
            )

        log.info(
            "Swap accepted",
            extra={
                "swap_offer_id": offer_id,
                "giver_user_id": result.giver_user_id,
                "receiver_user_id": result.receiver_user_id,
                "giver_new_date": result.giver_new_date.isoformat(),
                "giver_new_hour": result.giver_new_hour,
                "receiver_new_date": result.receiver_new_date.isoformat(),
                "receiver_new_hour": result.receiver_new_hour,
            },
        )

        if result.giver_tg_user_id:
            try:
                await callback.bot.send_message(
                    result.giver_tg_user_id,
                    "✅ *Swap accepted*\n\n"
                    f"*New booking:* {_slot_line(result.giver_new_date, result.giver_new_hour)}\n\n"
                    "Check My bookings to confirm.",
                    reply_markup=None,
                    parse_mode="Markdown",
                )
            except Exception:
                log.exception(
                    "Failed to notify swap giver about acceptance",
                    extra={
                        "swap_offer_id": offer_id,
                        "giver_user_id": result.giver_user_id,
                        "tg_user_id": result.giver_tg_user_id,
                    },
                )

    await edit_or_answer(
        callback,
        "✅ *Swap completed*\n\n"
        f"*New booking:* {_slot_line(result.receiver_new_date, result.receiver_new_hour)}",
        reply_markup=None,
        parse_mode="Markdown",
    )


@router.callback_query(F.data.startswith("swap_decline_"))
async def handle_swap_decline(callback: types.CallbackQuery):
    await safe_answer_callback(callback)
    try:
        offer_id = int(callback.data.split("_")[2])
        if not 0 < offer_id <= 2147483647:
            raise ValueError
    except (ValueError, IndexError):
        return await edit_or_answer(callback, "Invalid or expired swap.")

    async with AsyncSessionLocal() as db:
        user = await require_allowed_user(
            callback, db, callback.from_user.id, use_edit=True
        )
        if not user:
            return

        async def notify_giver_after_commit(result: DeclinedSwapOffer) -> None:
            if not result.giver_tg_user_id:
                return
            try:
                await callback.bot.send_message(
                    result.giver_tg_user_id,
                    "❌ *Swap declined*\n\n"
                    f"*Your booking:* {_slot_line(result.give_date, result.give_hour)} — still active.",
                    reply_markup=None,
                    parse_mode="Markdown",
                )
            except Exception:
                log.exception(
                    "Failed to notify swap giver about decline",
                    extra={
                        "swap_offer_id": offer_id,
                        "giver_user_id": result.giver_user_id,
                        "tg_user_id": result.giver_tg_user_id,
                    },
                )

        result = await decline_swap_offer(
            db,
            offer_id,
            receiver_user_id=user.id,
            after_commit=notify_giver_after_commit,
        )
        if result.status == "declined":
            log.info(
                "Swap declined",
                extra={
                    "swap_offer_id": offer_id,
                    "giver_user_id": result.giver_user_id,
                },
            )

    if result.status == "declined":
        declined_text = (
            "❌ *Swap declined*\n\n"
            f"*Your booking:* {_slot_line(result.want_date, result.want_hour)} — unchanged.\n\n"
            "You can request a new swap anytime."
        )
    else:
        declined_text = (
            "🔄 *Swap offer unavailable*\n\n"
            "This offer is no longer active. It may have expired, been cancelled, or already been handled.\n\n"
            "Your bookings are unchanged."
        )

    await edit_or_answer(
        callback,
        declined_text,
        reply_markup=None,
        parse_mode="Markdown",
    )
