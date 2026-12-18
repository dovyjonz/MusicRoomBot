from datetime import date, timedelta

from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking import Booking
from app.models.weekly_slot import WeeklySlot
from app.services.booking_limits import start_and_end_of_week
from app.services.club_service import is_weekly_reserved_for_date
from app.services.config_runtime import get_runtime_config
from app.services.date_service import get_current_week_dates
from app.services.time_service import now_tz, slot_start


async def count_user_bookings_this_week(db: AsyncSession, user_id: int) -> int:
    week_dates = get_current_week_dates()
    monday = week_dates[0]
    _, next_monday = start_and_end_of_week(monday)

    q = await db.execute(
        select(func.count(Booking.id))
        .where(Booking.user_id == user_id)
        .where(Booking.date >= monday)
        .where(Booking.date < next_monday)
    )
    return int(q.scalar() or 0)


async def get_bookings_for_day(
    db: AsyncSession,
    target_date: date,
) -> list[Booking]:
    q = await db.execute(select(Booking).where(Booking.date == target_date))
    return list(q.scalars().all())


async def get_user_bookings(db: AsyncSession, user_id: int) -> list[Booking]:
    week_dates = get_current_week_dates()
    return await _bookings_between(db, user_id, week_dates[0], week_dates[-1])


async def _bookings_between(
    db: AsyncSession, user_id: int, monday: date, sunday: date
) -> list[Booking]:

    rows = await db.execute(
        select(Booking)
        .where(Booking.user_id == user_id)
        .where(Booking.date >= monday)
        .where(Booking.date <= sunday)
        .order_by(Booking.date, Booking.hour)
    )
    return list(rows.scalars().all())


async def is_slot_free(db: AsyncSession, target_date: date, hour: int) -> bool:
    q = await db.execute(
        select(Booking.id).where(
            and_(Booking.date == target_date, Booking.hour == hour)
        )
    )
    return q.scalar_one_or_none() is None


async def is_weekly_reserved(db: AsyncSession, weekday: int, hour: int) -> bool:
    q = await db.execute(
        select(WeeklySlot.id).where(
            and_(WeeklySlot.weekday == weekday, WeeklySlot.hour == hour)
        )
    )
    return q.scalar_one_or_none() is not None


async def is_weekly_reserved_on_date(
    db: AsyncSession,
    target_date: date,
    hour: int,
) -> bool:
    if not await is_weekly_reserved(db, target_date.weekday(), hour):
        return False

    return await is_weekly_reserved_for_date(db, target_date, hour)


async def get_visible_user_bookings(db: AsyncSession, user_id: int) -> list[Booking]:
    dates = get_current_week_dates()
    now = now_tz()
    if now.date() in dates:
        return await _bookings_between(db, user_id, dates[0], dates[-1])
    duration = timedelta(minutes=int(await get_runtime_config("slot_length") or 60))
    rows = await _bookings_between(db, user_id, now.date(), dates[-1])
    return [
        b
        for b in rows
        if b.date in dates
        or (b.date == now.date() and slot_start(b.date, b.hour) + duration > now)
    ]
