# app/services/geo_service.py
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, SupportsFloat, SupportsIndex

from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.constants.dates import WEEKDAYS
from app.bot.keyboards.location_kb import request_location_kb
from app.bot.ui import get_main_menu_kb
from app.core.database import AsyncSessionLocal
from app.models.booking import Booking
from app.models.user import User
from app.services.attendance_service import get_late_minutes, mark_chain_absent_and_warn
from app.services.config_runtime import get_runtime_config
from app.services.time_service import now_tz, slot_start
from app.services.warning_service import notify_warning_outcome

if TYPE_CHECKING:
    from aiogram import Bot

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class GeoConfig:
    center_lat: float | None
    center_lon: float | None
    radius: float


def normalize_geo_config(
    center_lat: str | bytes | SupportsFloat | SupportsIndex | None,
    center_lon: str | bytes | SupportsFloat | SupportsIndex | None,
    radius: str | bytes | SupportsFloat | SupportsIndex | None,
) -> GeoConfig:
    parsed_lat: float | None
    parsed_lon: float | None
    try:
        parsed_lat = _to_float(center_lat)
        parsed_lon = _to_float(center_lon)
        if not (math.isfinite(parsed_lat) and math.isfinite(parsed_lon)):
            parsed_lat = None
            parsed_lon = None
    except (TypeError, ValueError):
        parsed_lat = None
        parsed_lon = None

    try:
        parsed_radius = _to_float(radius)
        if not math.isfinite(parsed_radius) or parsed_radius <= 0:
            parsed_radius = 50.0
    except (TypeError, ValueError):
        parsed_radius = 50.0

    return GeoConfig(
        center_lat=parsed_lat,
        center_lon=parsed_lon,
        radius=parsed_radius,
    )


def _to_float(value: str | bytes | SupportsFloat | SupportsIndex | None) -> float:
    if value is None:
        raise TypeError("missing numeric value")
    return float(value)


async def get_geo_config() -> GeoConfig:
    return normalize_geo_config(
        await get_runtime_config("geo_center_lat"),
        await get_runtime_config("geo_center_lon"),
        await get_runtime_config("geo_radius"),
    )


async def is_first_in_chain(
    db: AsyncSession, user_id: int, b_date: date, hour: int
) -> bool:
    previous = await db.scalar(
        select(Booking.id).where(
            Booking.user_id == user_id,
            Booking.date == b_date,
            Booking.hour == hour - 1,
            Booking.absence_reported.is_(False),
        )
    )
    return previous is None


async def process_geo_checks(bot: Bot) -> None:
    now = now_tz()
    window = timedelta(minutes=await get_late_minutes())
    today, hour = now.date(), now.hour
    deadline = slot_start(today, hour) + window
    if now < deadline:
        await _prompt_check_ins(bot, today, hour, deadline.strftime("%H:%M"))

    async with AsyncSessionLocal() as db:
        candidates = (
            await db.execute(
                select(Booking, User.tg_user_id)
                .join(User, User.id == Booking.user_id)
                .where(
                    Booking.date.between(today - timedelta(days=1), today),
                    # Placeholder users (no Telegram id) are never prompted.
                    User.tg_user_id.is_not(None),
                    Booking.absence_reported.is_(False),
                    Booking.attendance_verified.is_(False),
                )
                .order_by(Booking.date, Booking.hour)
            )
        ).all()

    for booking, tg_user_id in candidates:
        if now < slot_start(booking.date, booking.hour) + window:
            continue
        try:
            async with AsyncSessionLocal() as db:
                marked, outcome = await mark_chain_absent_and_warn(
                    db, booking.user_id, booking
                )
        except Exception:
            log.exception(
                "Failed to finalize absence", extra={"booking_id": booking.id}
            )
            continue
        if not marked:
            continue
        try:
            await notify_warning_outcome(bot, outcome)
        except Exception:
            log.exception(
                "Failed to notify absence warning", extra={"booking_id": booking.id}
            )
        if tg_user_id:
            try:
                async with AsyncSessionLocal() as db:
                    reply_markup = await get_main_menu_kb(db, tg_user_id)
                weekday = WEEKDAYS[booking.date.weekday()]
                await bot.send_message(
                    tg_user_id,
                    "⏱ *Check-in Expired*\n\n"
                    f"⏰ *Slot:* {weekday}, {booking.hour:02d}:00\n"
                    "⚠️ *Status:* Absent\n\n"
                    "Admins can help if you believe this is a mistake.",
                    parse_mode="Markdown",
                    reply_markup=reply_markup,
                )
            except Exception:
                log.exception(
                    "Failed to send check-in expired notification",
                    extra={"booking_id": booking.id, "tg_user_id": tg_user_id},
                )


async def _prompt_check_ins(bot: Bot, today: date, hour: int, deadline: str) -> None:
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Booking.id, Booking.user_id, User.tg_user_id)
                .join(User, User.id == Booking.user_id)
                .where(
                    Booking.date == today,
                    Booking.hour == hour,
                    Booking.location_prompted.is_(False),
                    Booking.absence_reported.is_(False),
                )
            )
        ).all()
        to_prompt = [
            (booking_id, tg_user_id)
            for booking_id, user_id, tg_user_id in rows
            if tg_user_id and await is_first_in_chain(db, user_id, today, hour)
        ]

    handled = []
    for booking_id, tg_user_id in to_prompt:
        try:
            await bot.send_message(
                tg_user_id,
                f"Check-in window is open now.\nDeadline: {deadline}",
                reply_markup=request_location_kb(),
            )
        except (TelegramForbiddenError, TelegramBadRequest):
            handled.append(booking_id)
        except Exception:
            log.exception(
                "Failed to send location request",
                extra={"booking_id": booking_id, "tg_user_id": tg_user_id},
            )
        else:
            handled.append(booking_id)

    if handled:
        async with AsyncSessionLocal() as db:
            await db.execute(
                update(Booking)
                .where(Booking.id.in_(handled))
                .values(location_prompted=True)
            )
            await db.commit()
