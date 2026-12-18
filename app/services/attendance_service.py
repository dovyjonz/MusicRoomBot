from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.constants.dates import WEEKDAYS
from app.models.booking import Booking
from app.services.config_runtime import get_runtime_config
from app.services.time_service import now_tz, slot_start, today_tz
from app.services.warning_service import WarningOutcome, record_warning_in_tx


async def get_late_minutes() -> int:
    raw = await get_runtime_config("late_minutes")
    try:
        return max(1, min(59, int(raw)))
    except (TypeError, ValueError, OverflowError):
        return 10


def _chain_start_hour(hour: int, pending_hours: set[int]) -> int:
    while hour - 1 in pending_hours:
        hour -= 1
    return hour


async def get_check_in_start_hour(db: AsyncSession, booking: Booking) -> int:
    earlier = await db.scalars(
        select(Booking.hour).where(
            Booking.user_id == booking.user_id,
            Booking.date == booking.date,
            Booking.hour < booking.hour,
            Booking.absence_reported.is_(False),
            Booking.attendance_verified.is_(False),
        )
    )
    return _chain_start_hour(booking.hour, set(earlier))


async def _lock_pending_chain(
    db: AsyncSession, user_id: int, booking: Booking, *, may_ban: bool
) -> list[Booking]:
    # A warning may trigger a ban, so lock the user's future bookings in the
    # same ID order as the chain before acquiring any offer or user locks.
    # Past history is never touched by a ban, so it stays unlocked.
    query = select(Booking).where(Booking.user_id == user_id)
    if may_ban:
        query = query.where(Booking.date >= min(booking.date, today_tz()))
    else:
        query = query.where(Booking.date == booking.date, Booking.hour >= booking.hour)
    rows = (
        await db.scalars(
            query.order_by(Booking.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    pending = {
        row.hour: row
        for row in rows
        if row.user_id == user_id
        and row.date == booking.date
        and not row.absence_reported
        and not row.attendance_verified
    }
    anchor = pending.get(booking.hour)
    if anchor is None or anchor.id != booking.id:
        return []

    hour = _chain_start_hour(booking.hour, set(pending))
    chain = []
    while hour in pending:
        chain.append(pending[hour])
        hour += 1
    return chain


def _record_chain(
    chain: list[Booking], *, verified: bool, lat: float | None, lon: float | None
) -> None:
    now = now_tz()
    for booking in chain:
        booking.attendance_verified = verified
        booking.attendance_lat = lat
        booking.attendance_lon = lon
        booking.attendance_recorded_at = now
        booking.absence_reported = True
        booking.location_prompted = True


async def mark_attendance_chain_verified(
    db: AsyncSession, user_id: int, booking: Booking, lat: float, lon: float
) -> bool:
    chain = await _lock_pending_chain(db, user_id, booking, may_ban=False)
    _record_chain(chain, verified=True, lat=lat, lon=lon)
    await db.commit()
    return bool(chain)


async def mark_chain_absent_and_warn(
    db: AsyncSession, user_id: int, booking: Booking
) -> tuple[bool, WarningOutcome | None]:
    try:
        chain = await _lock_pending_chain(db, user_id, booking, may_ban=True)
        outcome = None
        if chain:
            _record_chain(chain, verified=False, lat=None, lon=None)
            first = chain[0]
            outcome = await record_warning_in_tx(
                db,
                user_id=user_id,
                reason=f"Absent for {WEEKDAYS[first.date.weekday()]} at {first.hour:02d}:00",
            )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return bool(chain), outcome


async def get_current_booking(db: AsyncSession, user_id: int) -> Booking | None:
    """
    Returns today's booking that contains current time:
    booking.start <= now < booking.start + slot_length minutes.
    """
    now = now_tz()

    # slot_length minutes
    slot_length = await get_runtime_config("slot_length")
    try:
        slot_length = int(slot_length)
    except Exception:
        slot_length = 60

    # fetch today's bookings for user
    q = await db.execute(
        select(Booking)
        .where(Booking.user_id == user_id)
        .where(Booking.date == now.date())
    )
    rows = q.scalars().all()

    active_bookings: list[Booking] = []
    for b in rows:
        booking_dt = slot_start(b.date, b.hour)
        if booking_dt <= now < booking_dt + timedelta(minutes=slot_length):
            active_bookings.append(b)

    if active_bookings:
        return max(active_bookings, key=lambda booking: booking.hour)

    return None
