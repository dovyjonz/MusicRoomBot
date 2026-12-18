from __future__ import annotations

import inspect
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.constants.dates import WEEKDAYS
from app.models.booking import Booking
from app.models.club import Club, ClubLeader, ClubSlotCancellation
from app.models.user import User
from app.models.weekly_slot import WeeklySlot
from app.services.admin_booking_service import weekly_conflict_dates
from app.services.booking_limits import lock_slot
from app.services.date_service import get_current_week_dates
from app.services.time_service import now_tz, slot_start, today_tz
from app.services.user_service import find_user_by_username

log = logging.getLogger(__name__)

CancelledBooking = tuple[int | None, date, int]


@dataclass(frozen=True)
class ClubSlotOccurrence:
    slot: WeeklySlot
    target_date: date
    club_name: str
    is_cancelled: bool
    has_booking: bool


@dataclass(frozen=True)
class WeeklySlotReservation:
    status: str
    slot: WeeklySlot | None
    cancelled_bookings: tuple[CancelledBooking, ...] = ()


async def _maybe_await(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


def _dialect_name(db: Any) -> str | None:
    get_bind = getattr(db, "get_bind", None)
    if get_bind is None:
        return None
    try:
        bind = get_bind()
    except Exception:
        return None
    dialect = getattr(bind, "dialect", None)
    return getattr(dialect, "name", None)


def normalize_club_name(name: str) -> str:
    return " ".join(name.strip().split())


def normalize_username(username: str) -> str:
    return username.strip().removeprefix("@").lower()


async def list_clubs(db: AsyncSession) -> list[Club]:
    return list(
        (
            await _maybe_await(
                db.execute(select(Club).order_by(func.lower(Club.name), Club.id))
            )
        ).scalars()
    )


async def create_club(db: AsyncSession, name: str) -> tuple[str, Club | None]:
    club_name = normalize_club_name(name)
    if not club_name or len(club_name) > 128:
        return ("invalid", None)

    club = Club(name=club_name)
    db.add(club)
    try:
        await _maybe_await(db.commit())
    except IntegrityError:
        await _maybe_await(db.rollback())
        existing = (
            (
                await _maybe_await(
                    db.execute(
                        select(Club)
                        .where(func.lower(Club.name) == club_name.lower())
                        .order_by(Club.id)
                    )
                )
            )
            .scalars()
            .first()
        )
        return ("exists", existing)
    await _maybe_await(db.refresh(club))
    return ("created", club)


async def get_club(db: AsyncSession, club_id: int) -> Club | None:
    return await _maybe_await(db.get(Club, club_id))


async def get_user_clubs(db: AsyncSession, user_id: int) -> list[Club]:
    return list(
        (
            await _maybe_await(
                db.execute(
                    select(Club)
                    .join(ClubLeader, ClubLeader.club_id == Club.id)
                    .where(ClubLeader.user_id == user_id)
                    .order_by(func.lower(Club.name), Club.id)
                )
            )
        ).scalars()
    )


async def user_has_clubs(db: AsyncSession, tg_user_id: int) -> bool:
    row = (
        await _maybe_await(
            db.execute(
                select(ClubLeader.id)
                .join(User, User.id == ClubLeader.user_id)
                .where(User.tg_user_id == tg_user_id)
                .limit(1)
            )
        )
    ).scalar_one_or_none()
    return row is not None


async def is_club_leader(db: AsyncSession, club_id: int, user_id: int) -> bool:
    row = (
        await _maybe_await(
            db.execute(
                select(ClubLeader.id).where(
                    ClubLeader.club_id == club_id,
                    ClubLeader.user_id == user_id,
                )
            )
        )
    ).scalar_one_or_none()
    return row is not None


async def add_leader_by_username(
    db: AsyncSession,
    club_id: int,
    username: str,
) -> tuple[str, User | None]:
    club = await _maybe_await(db.get(Club, club_id))
    if club is None:
        return ("club_not_found", None)

    normalized = normalize_username(username)
    if not normalized:
        return ("invalid_username", None)

    lookup = await find_user_by_username(db, normalized)
    if lookup.status == "ambiguous":
        return ("ambiguous", None)
    if lookup.status != "found" or lookup.user is None:
        return ("user_not_found", None)
    user = lookup.user

    leader = ClubLeader(club_id=club_id, user_id=user.id)
    db.add(leader)
    try:
        await _maybe_await(db.commit())
    except IntegrityError:
        await _maybe_await(db.rollback())
        return ("already_leader", user)
    return ("added", user)


async def get_club_leaders(db: AsyncSession, club_id: int) -> list[User]:
    return list(
        (
            await _maybe_await(
                db.execute(
                    select(User)
                    .join(ClubLeader, ClubLeader.user_id == User.id)
                    .where(ClubLeader.club_id == club_id)
                    .order_by(
                        func.lower(func.coalesce(User.full_name, "")),
                        func.lower(func.coalesce(User.tg_username, "")),
                        User.id,
                    )
                )
            )
        ).scalars()
    )


async def _lock_weekly_slot_scope(
    db: AsyncSession,
    *,
    dates: Sequence[date],
    hour: int,
) -> None:
    if _dialect_name(db) != "sqlite":
        for target_date in sorted(dates):
            await lock_slot(db, target_date=target_date, hour=hour)


async def reserve_weekly_slot(
    db: AsyncSession,
    *,
    weekday: int,
    hour: int,
    group_name: str | None = None,
    club_id: int | None = None,
) -> WeeklySlotReservation:
    club: Club | None = None
    if club_id is not None:
        club = await _maybe_await(db.get(Club, club_id))
        if club is None:
            return WeeklySlotReservation(status="club_not_found", slot=None)
        resolved_group_name = club.name
    else:
        if group_name is None or not group_name.strip():
            return WeeklySlotReservation(status="invalid", slot=None)
        resolved_group_name = group_name

    conflict_dates = weekly_conflict_dates(
        weekday_idx=weekday,
        current_week_dates=list(get_current_week_dates()),
        today=today_tz(),
        hour=hour,
    )
    await _lock_weekly_slot_scope(db, dates=conflict_dates, hour=hour)

    slot = (
        await _maybe_await(
            db.execute(
                select(WeeklySlot)
                .where(
                    WeeklySlot.weekday == weekday,
                    WeeklySlot.hour == hour,
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
    ).scalar_one_or_none()
    new_club_id = club.id if club is not None else None
    ownership_changed = slot is not None and slot.club_id != new_club_id
    if slot is None:
        slot = WeeklySlot(
            weekday=weekday,
            hour=hour,
            group_name=resolved_group_name,
            club_id=new_club_id,
        )
        db.add(slot)
        await _maybe_await(db.flush())
    else:
        slot.club_id = new_club_id
        slot.group_name = resolved_group_name
        await _maybe_await(db.flush())

    if ownership_changed:
        now = now_tz()
        first_future_date = now.date()
        if slot_start(first_future_date, hour) <= now:
            first_future_date += timedelta(days=1)
        await _maybe_await(
            db.execute(
                delete(ClubSlotCancellation)
                .where(ClubSlotCancellation.weekly_slot_id == slot.id)
                .where(ClubSlotCancellation.date >= first_future_date)
                .execution_options(synchronize_session=False)
            )
        )

    if slot.id is not None and not ownership_changed and conflict_dates:
        # Dates the same owner already cancelled stay free for members.
        cancelled = set(
            (
                await _maybe_await(
                    db.execute(
                        select(ClubSlotCancellation.date)
                        .where(ClubSlotCancellation.weekly_slot_id == slot.id)
                        .where(ClubSlotCancellation.date.in_(conflict_dates))
                    )
                )
            ).scalars()
        )
        conflict_dates = [d for d in conflict_dates if d not in cancelled]

    booking_rows: list[Any] = []
    if conflict_dates:
        booking_rows = list(
            (
                await _maybe_await(
                    db.execute(
                        select(
                            Booking.id,
                            User.tg_user_id,
                            Booking.date,
                            Booking.hour,
                        )
                        .join(User, User.id == Booking.user_id)
                        .where(Booking.date.in_(conflict_dates))
                        .where(Booking.hour == hour)
                        .order_by(Booking.id.asc())
                        .with_for_update(of=Booking)
                    )
                )
            ).all()
        )
    booking_ids = [row[0] for row in booking_rows]
    if booking_ids:
        await _maybe_await(
            db.execute(
                delete(Booking)
                .where(Booking.id.in_(booking_ids))
                .execution_options(synchronize_session=False)
            )
        )
    cancelled_bookings = tuple((row[1], row[2], row[3]) for row in booking_rows)
    await _maybe_await(db.commit())
    await _maybe_await(db.refresh(slot))
    log.info(
        "Weekly slot reserved",
        extra={
            "weekly_slot_id": slot.id,
            "weekday": weekday,
            "hour": hour,
            "club_id": new_club_id,
            "cancelled_bookings": len(cancelled_bookings),
        },
    )
    return WeeklySlotReservation(
        status="assigned",
        slot=slot,
        cancelled_bookings=cancelled_bookings,
    )


async def assign_weekly_slot_to_club(
    db: AsyncSession,
    *,
    club_id: int,
    weekday: int,
    hour: int,
) -> tuple[str, WeeklySlot | None]:
    result = await reserve_weekly_slot(
        db,
        weekday=weekday,
        hour=hour,
        club_id=club_id,
    )
    if result.slot is None:
        return (result.status, None)
    return ("assigned", result.slot)


async def set_admin_weekly_slot(
    db: AsyncSession,
    *,
    weekday: int,
    hour: int,
    group_name: str,
) -> WeeklySlot:
    result = await reserve_weekly_slot(
        db,
        weekday=weekday,
        hour=hour,
        group_name=group_name,
        club_id=None,
    )
    if result.slot is None:
        raise RuntimeError("Failed to reserve admin weekly slot")
    return result.slot


async def notify_weekly_slot_bookings_cancelled(
    bot: Any,
    cancelled_bookings: Sequence[CancelledBooking],
) -> None:
    if bot is None:
        return
    for tg_user_id, target_date, hour in cancelled_bookings:
        if not tg_user_id:
            continue
        weekday = WEEKDAYS[target_date.weekday()]
        try:
            await bot.send_message(
                tg_user_id,
                (
                    f"⚠️ Your booking on {weekday} at {hour:02d}:00 was cancelled "
                    "by admin because the slot became weekly reserved."
                ),
            )
        except Exception:
            log.warning(
                "Failed to notify user about weekly slot booking cancellation",
                extra={
                    "tg_user_id": tg_user_id,
                    "date": target_date.isoformat(),
                    "hour": hour,
                },
            )


async def delete_admin_weekly_slot(
    db: AsyncSession,
    *,
    weekly_slot_id: int,
) -> tuple[str, WeeklySlot | None]:
    slot = await _maybe_await(db.get(WeeklySlot, weekly_slot_id))
    if slot is None:
        return ("not_found", None)
    if slot.weekday is None:
        return ("invalid", slot)

    await _maybe_await(db.delete(slot))
    await _maybe_await(db.commit())
    return ("deleted", slot)


async def get_club_slots(db: AsyncSession, club_id: int) -> list[WeeklySlot]:
    return list(
        (
            await _maybe_await(
                db.execute(
                    select(WeeklySlot)
                    .where(WeeklySlot.club_id == club_id)
                    .order_by(WeeklySlot.weekday, WeeklySlot.hour)
                )
            )
        ).scalars()
    )


async def is_weekly_slot_cancelled(
    db: AsyncSession,
    weekly_slot_id: int,
    target_date: date,
) -> bool:
    row = (
        await _maybe_await(
            db.execute(
                select(ClubSlotCancellation.id).where(
                    ClubSlotCancellation.weekly_slot_id == weekly_slot_id,
                    ClubSlotCancellation.date == target_date,
                )
            )
        )
    ).scalar_one_or_none()
    return row is not None


async def is_weekly_reserved_for_date(
    db: AsyncSession,
    target_date: date,
    hour: int,
) -> bool:
    slot = (
        await _maybe_await(
            db.execute(
                select(WeeklySlot).where(
                    WeeklySlot.weekday == target_date.weekday(),
                    WeeklySlot.hour == hour,
                )
            )
        )
    ).scalar_one_or_none()
    if slot is None:
        return False
    return not await is_weekly_slot_cancelled(db, slot.id, target_date)


async def get_club_slot_occurrences(
    db: AsyncSession,
    club_id: int,
    week_dates: Sequence[date],
) -> list[ClubSlotOccurrence]:
    club = await _maybe_await(db.get(Club, club_id))
    if club is None:
        return []

    slots = await get_club_slots(db, club_id)
    slot_ids = [slot.id for slot in slots]
    booking_rows = (
        await _maybe_await(
            db.execute(
                select(Booking.date, Booking.hour).where(Booking.date.in_(week_dates))
            )
        )
    ).all()
    booking_set = set(booking_rows)

    if slot_ids:
        cancellation_rows = (
            await _maybe_await(
                db.execute(
                    select(
                        ClubSlotCancellation.weekly_slot_id,
                        ClubSlotCancellation.date,
                    )
                    .where(ClubSlotCancellation.weekly_slot_id.in_(slot_ids))
                    .where(ClubSlotCancellation.date.in_(week_dates))
                )
            )
        ).all()
    else:
        cancellation_rows = []
    cancellation_set = set(cancellation_rows)

    dates_by_weekday = {week_date.weekday(): week_date for week_date in week_dates}
    occurrences: list[ClubSlotOccurrence] = []
    for slot in slots:
        target_date = dates_by_weekday.get(slot.weekday)
        if target_date is None:
            continue
        occurrences.append(
            ClubSlotOccurrence(
                slot=slot,
                target_date=target_date,
                club_name=club.name,
                is_cancelled=(slot.id, target_date) in cancellation_set,
                has_booking=(target_date, slot.hour) in booking_set,
            )
        )
    return occurrences


async def cancel_club_slot_occurrence(
    db: AsyncSession,
    *,
    club_id: int,
    weekly_slot_id: int,
    target_date: date,
    cancelled_by_user_id: int,
    require_leader: bool = True,
) -> str:
    slot = await _maybe_await(
        db.get(WeeklySlot, weekly_slot_id, populate_existing=True, with_for_update=True)
    )
    if slot is None:
        return "slot_not_found"
    if require_leader and slot.club_id != club_id:
        return "slot_not_found"

    if slot.weekday != target_date.weekday():
        return "invalid_date"

    if require_leader and not await is_club_leader(db, club_id, cancelled_by_user_id):
        return "not_allowed"

    booking_dt = slot_start(target_date, slot.hour)
    if booking_dt <= now_tz():
        return "past_slot"

    existing_booking = (
        await _maybe_await(
            db.execute(
                select(Booking.id).where(
                    Booking.date == target_date,
                    Booking.hour == slot.hour,
                )
            )
        )
    ).scalar_one_or_none()
    if existing_booking is not None:
        return "booking_exists"

    db.add(
        ClubSlotCancellation(
            club_id=slot.club_id,
            weekly_slot_id=weekly_slot_id,
            date=target_date,
            cancelled_by_user_id=cancelled_by_user_id,
        )
    )
    try:
        await _maybe_await(db.commit())
    except IntegrityError:
        await _maybe_await(db.rollback())
        return "already_cancelled"
    return "cancelled"
