# app/services/warning_service.py
import logging
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking import Booking
from app.models.gift_offer import GiftOffer
from app.models.swap_offer import SwapOffer
from app.models.user import User
from app.models.warning_event import WarningEvent
from app.services.config_runtime import RuntimeConfigValue, get_many
from app.services.invite_service import send_access_granted_dm
from app.services.kick_service import kick_from_members_chat
from app.services.time_service import TZ, now_tz

log = logging.getLogger(__name__)

MAX_WARNINGS = 3
BAN_DURATIONS_MONTHS = (1, 3, 6)


@dataclass(frozen=True)
class BanResult:
    ban_count: int
    duration_months: int
    banned_until: datetime


@dataclass(frozen=True)
class WarningRevertResult:
    warnings: int
    was_banned: bool
    ban_count: int


async def _get_warning_notification_chat_id() -> RuntimeConfigValue:
    config = await get_many(["warning_chat_id", "admin_chat_id"])
    return config["warning_chat_id"] or config["admin_chat_id"]


def _add_months(value: datetime, months: int) -> datetime:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def _ban_duration_months(ban_count: int) -> int:
    index = min(max(ban_count, 1), len(BAN_DURATIONS_MONTHS)) - 1
    return BAN_DURATIONS_MONTHS[index]


def effective_unban_at(banned_until: datetime) -> datetime:
    """Return the next scheduler run that can actually lift this ban."""
    if banned_until.tzinfo is not None:
        banned_until = banned_until.astimezone(TZ)
    midnight = datetime.combine(
        banned_until.date(),
        time.min,
        tzinfo=banned_until.tzinfo,
    )
    if banned_until <= midnight:
        return midnight
    return midnight + timedelta(days=1)


def format_effective_unban_at(banned_until: datetime) -> str:
    return effective_unban_at(banned_until).strftime("%Y-%m-%d 00:00")


def apply_progressive_ban(*, user: User, reason: str | None) -> BanResult:
    ban_count = (user.ban_count or 0) + 1
    duration_months = _ban_duration_months(ban_count)
    banned_until = _add_months(now_tz(), duration_months)

    user.allowed = False
    user.banned = True
    user.ban_reason = reason
    user.ban_count = ban_count
    user.banned_until = banned_until
    return BanResult(
        ban_count=ban_count,
        duration_months=duration_months,
        banned_until=banned_until,
    )


async def notify_manual_ban(
    *,
    bot,
    user: User,
    ban_result: BanResult,
    reason: str | None,
) -> None:
    if user.tg_user_id is None:
        return
    message = (
        "⛔ Access suspended\n\n"
        f"Reason: {reason or 'Manual admin ban'}\n"
        f"Ban duration: {ban_result.duration_months} month(s)\n"
        f"Until: {format_effective_unban_at(ban_result.banned_until)}"
    )
    try:
        await bot.send_message(user.tg_user_id, message)
    except Exception:
        log.exception(
            "Failed to notify user about manual ban",
            extra={"user_id": user.id, "tg_user_id": user.tg_user_id},
        )


async def unban_expired_users(*, db, bot) -> int:
    now = now_tz()
    await close_warning_events(
        db, select(User.id).where(User.banned.is_(True), User.banned_until <= now)
    )
    users = list(
        (
            await db.execute(
                select(User)
                .where(User.banned.is_(True))
                .where(User.banned_until.is_not(None))
                .where(User.banned_until <= now)
                .order_by(User.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    for user in users:
        user.warnings = 0
        user.banned = False
        user.ban_reason = None
        user.banned_until = None
        db.add(user)
    await db.commit()

    for user in users:
        if user.tg_user_id is None:
            continue
        try:
            await bot.send_message(
                user.tg_user_id,
                "✅ Your ban has expired and has been lifted automatically.\n\n"
                "Access is not restored automatically; contact an admin if you need access restored.",
            )
        except Exception:
            log.exception(
                "Failed to notify user about automatic unban",
                extra={"user_id": user.id, "tg_user_id": user.tg_user_id},
            )

    return len(users)


async def close_warning_events(db: AsyncSession, user_ids) -> None:
    """Consume old buttons before clearing a ban or resetting counters."""
    await db.execute(
        update(WarningEvent)
        .where(WarningEvent.user_id.in_(user_ids), WarningEvent.reverted_at.is_(None))
        .values(reverted_at=now_tz())
    )


@dataclass(frozen=True)
class BanTarget:
    user: User
    bookings: list[Booking]
    swaps: list[SwapOffer]


async def lock_ban_target(db: AsyncSession, user_id: int) -> BanTarget | None:
    """Lock future bookings, their offers and finally the account in canonical order."""
    now = now_tz()
    bookings = list(
        (
            await db.scalars(
                select(Booking)
                .where(
                    Booking.user_id == user_id,
                    or_(
                        Booking.date > now.date(),
                        (Booking.date == now.date()) & (Booking.hour > now.hour),
                    ),
                )
                .order_by(Booking.id)
                .with_for_update()
            )
        ).all()
    )
    if bookings:
        await db.execute(
            select(GiftOffer.id)
            .where(GiftOffer.booking_id.in_([b.id for b in bookings]))
            .order_by(GiftOffer.id)
            .with_for_update()
        )
    swaps = list(
        (
            await db.scalars(
                select(SwapOffer)
                .where(
                    SwapOffer.status == "pending",
                    or_(
                        SwapOffer.giver_user_id == user_id,
                        SwapOffer.receiver_user_id == user_id,
                    ),
                )
                .order_by(SwapOffer.id)
                .with_for_update()
            )
        ).all()
    )
    user = await db.get(User, user_id, with_for_update=True, populate_existing=True)
    if user is None:
        return None
    # A booking committed between the first select and the user lock (it held a
    # share lock on the user) is swept here so a ban never leaves it behind.
    bookings += (
        await db.scalars(
            select(Booking)
            .where(
                Booking.user_id == user_id,
                Booking.id.not_in([b.id for b in bookings]),
                or_(
                    Booking.date > now.date(),
                    (Booking.date == now.date()) & (Booking.hour > now.hour),
                ),
            )
            .order_by(Booking.id)
            .with_for_update()
        )
    ).all()
    return BanTarget(user, bookings, swaps)


async def ban_in_tx(
    db: AsyncSession, target: BanTarget, reason: str | None
) -> BanResult:
    """Apply a progressive ban to a locked, unbanned account without committing."""
    for booking in target.bookings:
        await db.delete(booking)
    for swap in target.swaps:
        swap.status = "cancelled"
    return apply_progressive_ban(user=target.user, reason=reason)


async def notify_ban_effects(
    bot, tg_user_id: int | None, slots: list[tuple[date, int]]
) -> None:
    if tg_user_id:
        await kick_from_members_chat(bot, tg_user_id)
    if not slots:
        return
    from app.bot.flash_book_store import register
    from app.bot.keyboards.inline_kb import flash_book_kb

    config = await get_many(["member_chat_id", "member_topic_id"])
    chat = config["member_chat_id"]
    topic = config["member_topic_id"]
    if not chat:
        return
    for day, hour in slots:
        try:
            sent = await bot.send_message(
                chat,
                f"🎵 Slot available: {day}, {hour:02d}:00",
                message_thread_id=topic or None,
                reply_markup=flash_book_kb(day, hour),
            )
            register(
                day, hour, int(chat), sent.message_id, int(topic) if topic else None
            )
        except Exception:
            log.exception("Failed to announce freed slot")


@dataclass(frozen=True)
class WarningOutcome:
    event_id: int
    user_id: int
    tg_user_id: int | None
    tg_username: str | None
    full_name: str | None
    warnings: int
    reason: str
    appeal_allowed: bool
    ban_result: BanResult | None
    slots: list[tuple[date, int]]


async def record_warning_in_tx(
    db: AsyncSession, *, user_id: int, reason: str, appeal_allowed: bool = True
) -> WarningOutcome | None:
    """Flush one warning and possible ban. Caller commits, then notifies. None means no change."""
    target = await lock_ban_target(db, user_id)
    if not target or target.user.banned:
        return None
    user = target.user
    user.warnings = (user.warnings or 0) + 1
    ban = None
    if user.warnings >= MAX_WARNINGS:
        ban = await ban_in_tx(db, target, f"Reached {MAX_WARNINGS} warnings")
    event = WarningEvent(
        user_id=user.id, reason=reason, triggered_auto_ban=ban is not None
    )
    db.add(event)
    await db.flush()
    return WarningOutcome(
        event.id,
        user.id,
        user.tg_user_id,
        user.tg_username,
        user.full_name,
        user.warnings,
        reason,
        appeal_allowed,
        ban,
        [(b.date, b.hour) for b in target.bookings] if ban else [],
    )


async def add_warning(
    *, db, bot, user_id: int, reason: str, appeal_allowed: bool = True
) -> int | None:
    """Commit a warning and return its count, or None for a missing or banned user."""
    outcome = await record_warning_in_tx(
        db, user_id=user_id, reason=reason, appeal_allowed=appeal_allowed
    )
    await db.commit()
    await notify_warning_outcome(bot, outcome)
    return outcome.warnings if outcome else None


async def notify_warning_outcome(bot, outcome: WarningOutcome | None) -> None:
    """Deliver the immutable warning details after the caller commits."""
    if outcome is None:
        return
    user_id = outcome.user_id
    tg_user_id = outcome.tg_user_id
    tg_username = outcome.tg_username
    full_name = outcome.full_name
    new_warnings = outcome.warnings
    reason = outcome.reason
    appeal_allowed = outcome.appeal_allowed
    ban_result = outcome.ban_result
    if ban_result:
        await notify_ban_effects(bot, tg_user_id, outcome.slots)
        log.warning(
            "User auto-banned after warnings limit",
            extra={
                "user_id": user_id,
                "tg_user_id": tg_user_id,
                "warnings": new_warnings,
                "ban_count": ban_result.ban_count,
                "banned_until": ban_result.banned_until.isoformat(),
                "reason": reason,
            },
        )

        warning_chat_id = await _get_warning_notification_chat_id()

        # Notify user (best-effort)
        try:
            if tg_user_id:
                reply_markup = None
                if appeal_allowed:
                    from app.bot.keyboards.inline_kb import warning_appeal_kb

                    reply_markup = warning_appeal_kb(
                        outcome.event_id, text="Appeal ban"
                    )

                await bot.send_message(
                    tg_user_id,
                    "⛔ Access suspended\n\n"
                    f"Reason: {reason}\n"
                    f"Warnings: {new_warnings}/{MAX_WARNINGS}\n"
                    f"Ban duration: {ban_result.duration_months} month(s)\n"
                    f"Until: {format_effective_unban_at(ban_result.banned_until)}",
                    reply_markup=reply_markup,
                )
        except Exception:
            log.exception(
                "Failed to notify user about auto-ban",
                extra={"user_id": user_id},
            )

        # Notify warning chat
        if warning_chat_id:
            try:
                from app.bot.keyboards.admin_inline_kb import warning_revert_kb

                display = full_name or (
                    f"@{tg_username}" if tg_username else f"id={user_id}"
                )
                await bot.send_message(
                    warning_chat_id,
                    "⛔ USER AUTO-BANNED\n"
                    f"User: {display}\n"
                    f"Reason: Reached {MAX_WARNINGS} warnings\n"
                    f"Ban: #{ban_result.ban_count}, {ban_result.duration_months} month(s)\n"
                    f"Until: {format_effective_unban_at(ban_result.banned_until)}",
                    reply_markup=warning_revert_kb(outcome.event_id),
                )
            except Exception:
                log.exception(
                    "Failed to notify warning chat about auto-ban",
                    extra={"user_id": user_id},
                )

        return
    log.info(
        "Warning issued",
        extra={
            "user_id": user_id,
            "tg_user_id": tg_user_id,
            "warnings": new_warnings,
            "reason": reason,
        },
    )

    warning_chat_id = await _get_warning_notification_chat_id()

    # Notify user (best-effort)
    try:
        if tg_user_id:
            reply_markup = None
            appeal_text = ""
            if appeal_allowed:
                from app.bot.keyboards.inline_kb import warning_appeal_kb

                reply_markup = warning_appeal_kb(outcome.event_id)
                appeal_text = "\nIf this is a mistake, tap Appeal warning."

            await bot.send_message(
                tg_user_id,
                f"⚠️ Warning {new_warnings}/{MAX_WARNINGS}\n\n"
                f"Reason: {reason}\n\n"
                f"At {MAX_WARNINGS} warnings, room access is temporarily suspended."
                f"{appeal_text}",
                reply_markup=reply_markup,
            )
    except Exception:
        log.exception("Failed to notify user about warning", extra={"user_id": user_id})

    # Warning chat notification
    if warning_chat_id:
        try:
            from app.bot.keyboards.admin_inline_kb import warning_revert_kb

            display = full_name or (
                f"@{tg_username}" if tg_username else f"id={user_id}"
            )
            await bot.send_message(
                warning_chat_id,
                "⚠️ Warning issued\n"
                f"User: {display}\n"
                f"Warnings: {new_warnings}/{MAX_WARNINGS}\n"
                f"Reason: {reason}",
                reply_markup=warning_revert_kb(outcome.event_id),
            )
        except Exception:
            log.exception(
                "Failed to notify warning chat about warning",
                extra={"user_id": user_id},
            )


async def approve_warning_appeal(db, bot, event_id: int) -> bool:
    return (
        await revert_warning_event(db, bot, event_id, user_notice="appeal") is not None
    )


async def revert_latest_warning(
    *,
    db,
    bot,
    user_db_id: int,
    decrement_ban_count: bool = True,
    user_notice: str = "revert",
) -> WarningRevertResult | None:
    """Admin panel operation on the latest open event."""
    event_id = await db.scalar(
        select(WarningEvent.id)
        .where(WarningEvent.user_id == user_db_id, WarningEvent.reverted_at.is_(None))
        .order_by(WarningEvent.id.desc())
        .limit(1)
    )
    if event_id is None:
        return None
    return await revert_warning_event(db, bot, event_id, user_notice=user_notice)


async def _open_event(db: AsyncSession, event_id: int) -> WarningEvent | None:
    return await db.scalar(
        select(WarningEvent)
        .where(WarningEvent.id == event_id, WarningEvent.reverted_at.is_(None))
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def decline_warning_appeal(db: AsyncSession, event_id: int) -> User | None:
    """Consume the decision token without changing the warning or ban."""
    event = await _open_event(db, event_id)
    if not event:
        return None
    user = await db.get(User, event.user_id)
    event.reverted_at = now_tz()
    await db.commit()
    return user


async def revert_warning_event(
    db: AsyncSession, bot, event_id: int, *, user_notice: str = "revert"
) -> WarningRevertResult | None:
    """Consume one event and undo only the ban caused by that warning."""
    event = await _open_event(db, event_id)
    if not event:
        return None
    user_db_id = event.user_id
    user = await db.get(
        User, event.user_id, with_for_update=True, populate_existing=True
    )
    if not user:
        return None
    event.reverted_at = now_tz()
    was_banned = event.triggered_auto_ban and user.banned
    new_warnings = max(0, (user.warnings or 0) - 1)
    new_ban_count = user.ban_count or 0

    user.warnings = new_warnings
    if was_banned:
        user.banned = False
        user.allowed = True
        user.ban_reason = None
        user.banned_until = None
        new_ban_count = max(0, new_ban_count - 1)
        user.ban_count = new_ban_count

    db.add(user)
    await db.commit()
    log.info(
        "Warning reverted",
        extra={
            "user_id": user_db_id,
            "warnings": new_warnings,
            "was_banned": was_banned,
            "ban_count": new_ban_count,
        },
    )

    tg_user_id = user.tg_user_id
    if not tg_user_id:
        return WarningRevertResult(
            warnings=new_warnings,
            was_banned=was_banned,
            ban_count=new_ban_count,
        )

    if was_banned:
        if user_notice == "appeal":
            intro = "✅ Your warning appeal was approved and your ban has been lifted."
        else:
            intro = "✅ Your warning was reverted and your ban has been lifted."
        await send_access_granted_dm(bot, tg_user_id, intro=intro)
    else:
        try:
            notice_text = (
                "✅ Your warning appeal was approved."
                if user_notice == "appeal"
                else "✅ Your warning was reverted."
            )
            await bot.send_message(
                tg_user_id,
                f"{notice_text} Warnings: {new_warnings}/{MAX_WARNINGS}.",
            )
        except Exception:
            log.exception(
                "Failed to notify user of warning revert",
                extra={"user_db_id": user_db_id},
            )

    return WarningRevertResult(
        warnings=new_warnings,
        was_banned=was_banned,
        ban_count=new_ban_count,
    )


async def remove_warning(*, db, user_id: int) -> int | None:
    """
    Removes exactly ONE warning from a user (min = 0).
    Returns new warning count or None if user not found.
    """

    user = (
        await db.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()

    if not user:
        return None

    if not user.warnings or user.warnings <= 0:
        return 0

    event = await db.scalar(
        select(WarningEvent)
        .where(WarningEvent.user_id == user_id, WarningEvent.reverted_at.is_(None))
        .order_by(WarningEvent.id.desc())
        .limit(1)
        .with_for_update()
    )
    res = await db.execute(
        update(User)
        .where(User.id == user_id)
        .where(User.warnings > 0)
        .values(warnings=User.warnings - 1)
        .returning(User.warnings)
    )

    row = res.first()
    if row and event:
        event.reverted_at = now_tz()
    await db.commit()

    return row[0] if row else 0


async def reset_user_warnings(*, db, user_id: int) -> int | None:
    """Reset warnings for one user. Returns previous warning count."""
    user = (
        await db.execute(select(User).where(User.id == user_id))
    ).scalar_one_or_none()
    if not user:
        return None

    await close_warning_events(db, [user_id])
    old_warnings = user.warnings or 0
    user.warnings = 0
    db.add(user)
    await db.commit()
    return old_warnings


async def reset_all_warnings(*, db) -> int:
    """Reset warning counts for all users that currently have warnings."""
    await close_warning_events(db, select(User.id).where(User.warnings > 0))
    res = await db.execute(
        update(User).where(User.warnings > 0).values(warnings=0).returning(User.id)
    )
    count = len(res.fetchall())
    await db.commit()
    return count


async def unban_all_users(*, db) -> int:
    """Clear bans for all banned users without restoring access."""
    await close_warning_events(db, select(User.id).where(User.banned.is_(True)))
    res = await db.execute(
        update(User)
        .where(User.banned.is_(True))
        .values(warnings=0, banned=False, ban_reason=None, banned_until=None)
        .returning(User.id)
    )
    count = len(res.fetchall())
    await db.commit()
    return count
