from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from html import escape

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot.constants.dates import WEEKDAYS
from app.models.booking import Booking
from app.models.club import Club, ClubSlotCancellation
from app.models.weekly_slot import WeeklySlot
from app.services.config_service import (
    DEFAULT_WORKING_HOURS,
    get_working_hours_bulk,
)
from app.services.time_service import TZ, now_tz, slot_start

UNLINKED_WEEKLY_LABEL = "Weekly / unlinked"
MAX_CLUBS_IN_MESSAGE = 30
MAX_CLUB_NAME_CHARS = 40


@dataclass(frozen=True)
class BookingUsage:
    date: date
    hour: int
    attendance_verified: bool = False
    absence_reported: bool = False


@dataclass(frozen=True)
class WeeklySlotUsage:
    id: int
    weekday: int
    hour: int
    club_name: str | None = None


@dataclass(frozen=True)
class AttendanceStats:
    verified: int
    no_show: int
    not_tracked: int

    @property
    def total(self) -> int:
        return self.verified + self.no_show + self.not_tracked


@dataclass(frozen=True)
class WeekdayOccupancy:
    weekday: int
    capacity: int
    occupied: int


@dataclass(frozen=True)
class HourOccupancy:
    hour: int
    capacity: int
    occupied: int


@dataclass(frozen=True)
class RoomStats:
    days: int
    start_date: date
    end_date: date
    capacity_hours: int
    member_hours: int
    club_hours: int
    weekday_occupancy: tuple[WeekdayOccupancy, ...]
    hour_occupancy: tuple[HourOccupancy, ...]
    club_breakdown: tuple[tuple[str, int], ...]
    attendance: AttendanceStats

    @property
    def occupied_hours(self) -> int:
        return self.member_hours + self.club_hours

    @property
    def occupied_open_hours(self) -> int:
        """Occupied hours inside working hours, so occupancy never exceeds 100%."""
        return sum(item.occupied for item in self.weekday_occupancy)


def percentage(part: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return part / total * 100.0


def _has_started(target_date: date, hour: int, now: datetime) -> bool:
    return slot_start(target_date, hour) <= now


def compute_room_stats(
    *,
    days: int,
    today: date,
    now: datetime,
    working_hours: Mapping[int, tuple[int, int]],
    bookings: Iterable[BookingUsage],
    weekly_slots: Iterable[WeeklySlotUsage],
    cancellations: Iterable[tuple[int, date]] = (),
) -> RoomStats:
    if days < 1:
        raise ValueError("days must be positive")

    start_date = today - timedelta(days=days - 1)
    period_dates = [start_date + timedelta(days=offset) for offset in range(days)]
    period_set = set(period_dates)

    weekday_capacity = [0] * 7
    weekday_occupied = [0] * 7
    hour_capacity: dict[int, int] = {}
    hour_occupied: dict[int, int] = {}
    capacity_hours = 0
    open_slots: set[tuple[date, int]] = set()

    for day in period_dates:
        start_hour, end_hour = working_hours.get(day.weekday(), DEFAULT_WORKING_HOURS)
        for hour in range(start_hour, end_hour):
            if not _has_started(day, hour, now):
                continue
            capacity_hours += 1
            open_slots.add((day, hour))
            weekday_capacity[day.weekday()] += 1
            hour_capacity[hour] = hour_capacity.get(hour, 0) + 1

    member_hours = 0
    member_slots: set[tuple[date, int]] = set()
    verified = 0
    no_show = 0
    not_tracked = 0
    for booking in bookings:
        if booking.date not in period_set:
            continue
        if not _has_started(booking.date, booking.hour, now):
            continue
        member_hours += 1
        member_slots.add((booking.date, booking.hour))
        if (booking.date, booking.hour) in open_slots:
            weekday_occupied[booking.date.weekday()] += 1
            hour_occupied[booking.hour] = hour_occupied.get(booking.hour, 0) + 1
        if booking.attendance_verified:
            verified += 1
        elif booking.absence_reported:
            no_show += 1
        else:
            not_tracked += 1

    cancelled = set(cancellations)
    slots_by_weekday: dict[int, list[WeeklySlotUsage]] = {}
    for slot in weekly_slots:
        slots_by_weekday.setdefault(slot.weekday, []).append(slot)

    club_hours = 0
    club_totals: dict[str, int] = {}
    for day in period_dates:
        for slot in slots_by_weekday.get(day.weekday(), ()):
            if not _has_started(day, slot.hour, now):
                continue
            if (slot.id, day) in cancelled:
                continue
            if (day, slot.hour) in member_slots:
                continue
            club_hours += 1
            label = slot.club_name or UNLINKED_WEEKLY_LABEL
            club_totals[label] = club_totals.get(label, 0) + 1
            if (day, slot.hour) in open_slots:
                weekday_occupied[day.weekday()] += 1
                hour_occupied[slot.hour] = hour_occupied.get(slot.hour, 0) + 1

    weekday_occupancy = tuple(
        WeekdayOccupancy(
            weekday=weekday,
            capacity=weekday_capacity[weekday],
            occupied=weekday_occupied[weekday],
        )
        for weekday in range(7)
    )
    hour_occupancy = tuple(
        HourOccupancy(
            hour=hour,
            capacity=hour_capacity[hour],
            occupied=hour_occupied.get(hour, 0),
        )
        for hour in sorted(hour_capacity)
    )
    club_breakdown = tuple(
        sorted(club_totals.items(), key=lambda item: (-item[1], item[0].casefold()))
    )

    return RoomStats(
        days=days,
        start_date=start_date,
        end_date=today,
        capacity_hours=capacity_hours,
        member_hours=member_hours,
        club_hours=club_hours,
        weekday_occupancy=weekday_occupancy,
        hour_occupancy=hour_occupancy,
        club_breakdown=club_breakdown,
        attendance=AttendanceStats(
            verified=verified,
            no_show=no_show,
            not_tracked=not_tracked,
        ),
    )


async def get_room_stats(
    db: AsyncSession,
    days: int,
    *,
    now: datetime | None = None,
) -> RoomStats:
    """Query service: reads stats rows and never commits."""
    if days < 1:
        raise ValueError("days must be positive")

    current = (now or now_tz()).astimezone(TZ)
    today = current.date()
    start_date = today - timedelta(days=days - 1)

    hours_by_name = await get_working_hours_bulk(db, list(WEEKDAYS))
    working_hours = {
        weekday_idx: hours_by_name[weekday_name]
        for weekday_idx, weekday_name in enumerate(WEEKDAYS)
    }

    booking_rows = (
        await db.execute(
            select(
                Booking.date,
                Booking.hour,
                Booking.attendance_verified,
                Booking.absence_reported,
            )
            .where(Booking.date >= start_date, Booking.date <= today)
            .order_by(Booking.date, Booking.hour)
        )
    ).all()
    bookings = [
        BookingUsage(
            date=row[0],
            hour=row[1],
            attendance_verified=bool(row[2]),
            absence_reported=bool(row[3]),
        )
        for row in booking_rows
    ]

    slot_rows = (
        await db.execute(
            select(
                WeeklySlot.id,
                WeeklySlot.weekday,
                WeeklySlot.hour,
                Club.name,
            )
            .outerjoin(Club, Club.id == WeeklySlot.club_id)
            .order_by(WeeklySlot.weekday, WeeklySlot.hour, WeeklySlot.id)
        )
    ).all()
    weekly_slots = [
        WeeklySlotUsage(
            id=row[0],
            weekday=row[1],
            hour=row[2],
            club_name=row[3],
        )
        for row in slot_rows
    ]

    cancellation_rows = (
        await db.execute(
            select(
                ClubSlotCancellation.weekly_slot_id,
                ClubSlotCancellation.date,
            ).where(
                ClubSlotCancellation.date >= start_date,
                ClubSlotCancellation.date <= today,
            )
        )
    ).all()
    cancellations = [(row[0], row[1]) for row in cancellation_rows]

    return compute_room_stats(
        days=days,
        today=today,
        now=current,
        working_hours=working_hours,
        bookings=bookings,
        weekly_slots=weekly_slots,
        cancellations=cancellations,
    )


def _truncate_club_name(name: str) -> str:
    if len(name) <= MAX_CLUB_NAME_CHARS:
        return name
    return name[: MAX_CLUB_NAME_CHARS - 1] + "…"


def format_room_stats(stats: RoomStats) -> str:
    occupied = stats.occupied_hours
    open_occupied = stats.occupied_open_hours
    attendance = stats.attendance
    lines = [
        f"📊 <b>Room stats (last {stats.days} days)</b>",
        f"{stats.start_date.isoformat()} to {stats.end_date.isoformat()}",
        "",
        "<b>Occupancy</b>",
        (
            f"Overall: {percentage(open_occupied, stats.capacity_hours):.1f}% "
            f"({open_occupied} / {stats.capacity_hours} h)"
        ),
        "By weekday:",
    ]

    weekday_parts = [
        f"{WEEKDAYS[item.weekday][:3]} {percentage(item.occupied, item.capacity):.0f}%"
        for item in stats.weekday_occupancy
    ]
    weekday_rows = [
        "  ".join(weekday_parts[index : index + 4])
        for index in range(0, len(weekday_parts), 4)
    ]
    lines.append("<code>" + "\n".join(weekday_rows) + "</code>")

    if stats.hour_occupancy:
        hour_parts = [
            f"{item.hour:02d} {percentage(item.occupied, item.capacity):3.0f}%"
            for item in stats.hour_occupancy
        ]
        hour_rows = [
            "  ".join(hour_parts[index : index + 4])
            for index in range(0, len(hour_parts), 4)
        ]
        lines.append("By hour:")
        lines.append("<code>" + "\n".join(hour_rows) + "</code>")
    else:
        lines.append("By hour: no elapsed working hours.")

    lines.extend(
        [
            "",
            "<b>Attendance</b>",
            f"Elapsed member bookings: {attendance.total}",
            (
                f"Verified: {attendance.verified} "
                f"({percentage(attendance.verified, attendance.total):.1f}%)"
            ),
            (
                f"No-show: {attendance.no_show} "
                f"({percentage(attendance.no_show, attendance.total):.1f}%)"
            ),
            (
                f"Not tracked: {attendance.not_tracked} "
                f"({percentage(attendance.not_tracked, attendance.total):.1f}%)"
            ),
            "",
            "<b>Usage</b>",
            (
                f"Member bookings: {stats.member_hours} h "
                f"({percentage(stats.member_hours, occupied):.1f}%)"
            ),
            (
                f"Club slots: {stats.club_hours} h "
                f"({percentage(stats.club_hours, occupied):.1f}%)"
            ),
        ]
    )

    shown = stats.club_breakdown[:MAX_CLUBS_IN_MESSAGE]
    for name, hours in shown:
        lines.append(f"• {escape(_truncate_club_name(name))}: {hours} h")
    remaining_clubs = len(stats.club_breakdown) - len(shown)
    if remaining_clubs > 0:
        lines.append(f"• and {remaining_clubs} more clubs")

    return "\n".join(lines)
