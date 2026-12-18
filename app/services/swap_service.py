from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from typing import Literal

from sqlalchemy import or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking import Booking
from app.models.gift_offer import GiftOffer
from app.models.swap_offer import SwapOffer
from app.models.user import User
from app.services.booking_limits import start_and_end_of_week
from app.services.booking_service import reset_booking_attendance
from app.services.time_service import now_tz, slot_start


@dataclass(frozen=True)
class CreatedSwapOffer:
    status: Literal["created"]
    offer_id: int
    receiver_tg_user_id: int | None
    giver_display_name: str | None
    give_date: date
    give_hour: int
    want_date: date
    want_hour: int


@dataclass(frozen=True)
class MissingSwapBooking:
    status: Literal["missing_booking"]


@dataclass(frozen=True)
class RejectedSwapOffer:
    status: Literal["already_exists", "cross_week", "not_allowed"]


CreateSwapOfferResult = CreatedSwapOffer | MissingSwapBooking | RejectedSwapOffer


@dataclass(frozen=True)
class AcceptedSwapOffer:
    status: Literal["accepted"]
    giver_user_id: int
    receiver_user_id: int
    giver_tg_user_id: int | None
    giver_new_date: date
    giver_new_hour: int
    receiver_new_date: date
    receiver_new_hour: int


@dataclass(frozen=True)
class UnavailableSwapOffer:
    status: Literal["unavailable"]


AcceptSwapOfferResult = AcceptedSwapOffer | MissingSwapBooking | UnavailableSwapOffer


@dataclass(frozen=True)
class DeclinedSwapOffer:
    status: Literal["declined"]
    giver_user_id: int
    giver_tg_user_id: int | None
    give_date: date
    give_hour: int
    want_date: date
    want_hour: int


DeclineSwapOfferResult = DeclinedSwapOffer | UnavailableSwapOffer


async def create_swap_offer(
    db: AsyncSession,
    target_booking_id: int,
    my_booking_id: int,
    *,
    giver_user_id: int,
) -> CreateSwapOfferResult:
    bookings = {
        b.id: b
        for b in (
            await db.scalars(
                select(Booking)
                .where(Booking.id.in_([target_booking_id, my_booking_id]))
                .order_by(Booking.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
    }
    target_b = bookings.get(target_booking_id)
    my_b = bookings.get(my_booking_id)

    if not target_b or not my_b:
        return MissingSwapBooking(status="missing_booking")
    if my_b.user_id != giver_user_id or target_b.user_id == giver_user_id:
        return MissingSwapBooking(status="missing_booking")
    if not _is_future_slot(my_b.date, my_b.hour) or not _is_future_slot(
        target_b.date,
        target_b.hour,
    ):
        return MissingSwapBooking(status="missing_booking")

    give_date = my_b.date
    give_hour = my_b.hour
    want_date = target_b.date
    want_hour = target_b.hour

    if start_and_end_of_week(give_date) != start_and_end_of_week(want_date):
        return RejectedSwapOffer("cross_week")
    receiver_user = await db.get(User, target_b.user_id, populate_existing=True)
    giver_user = await db.get(User, my_b.user_id, populate_existing=True)
    if (
        not receiver_user
        or not giver_user
        or receiver_user.banned
        or giver_user.banned
        or not receiver_user.allowed
        or not giver_user.allowed
    ):
        return RejectedSwapOffer("not_allowed")
    offer = SwapOffer(
        giver_user_id=my_b.user_id,
        receiver_user_id=target_b.user_id,
        give_date=give_date,
        give_hour=give_hour,
        want_date=want_date,
        want_hour=want_hour,
        status="pending",
    )
    db.add(offer)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        if "uq_swap_offers_pending_pair" not in str(exc.orig):
            raise
        return RejectedSwapOffer("already_exists")
    await db.refresh(offer)
    giver_display_name = (
        (giver_user.full_name or giver_user.tg_username) if giver_user else None
    )

    return CreatedSwapOffer(
        status="created",
        offer_id=offer.id,
        receiver_tg_user_id=receiver_user.tg_user_id if receiver_user else None,
        giver_display_name=giver_display_name,
        give_date=give_date,
        give_hour=give_hour,
        want_date=want_date,
        want_hour=want_hour,
    )


async def _lock_swap_bookings(
    db: AsyncSession, slots: list[tuple[date, int]]
) -> dict[tuple[date, int], Booking]:
    return {
        (b.date, b.hour): b
        for b in (
            await db.scalars(
                select(Booking)
                .where(tuple_(Booking.date, Booking.hour).in_(slots))
                .order_by(Booking.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).all()
    }


async def accept_swap_offer(
    db: AsyncSession,
    offer_id: int,
    *,
    receiver_user_id: int,
) -> AcceptSwapOfferResult:
    offer = (
        await db.execute(
            select(SwapOffer)
            .where(SwapOffer.id == offer_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if not offer or offer.status != "pending":
        return UnavailableSwapOffer(status="unavailable")
    if offer.receiver_user_id != receiver_user_id:
        return UnavailableSwapOffer(status="unavailable")

    slots = [(offer.give_date, offer.give_hour), (offer.want_date, offer.want_hour)]
    bookings = await _lock_swap_bookings(db, slots)
    gifts = (
        await db.scalars(
            select(GiftOffer)
            .where(
                GiftOffer.booking_id.in_([b.id for b in bookings.values()]),
                GiftOffer.status == "pending",
            )
            .order_by(GiftOffer.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    swaps = (
        await db.scalars(
            select(SwapOffer)
            .where(
                SwapOffer.status == "pending",
                or_(
                    tuple_(SwapOffer.give_date, SwapOffer.give_hour).in_(slots),
                    tuple_(SwapOffer.want_date, SwapOffer.want_hour).in_(slots),
                ),
            )
            .order_by(SwapOffer.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).all()
    target = next((s for s in swaps if s.id == offer_id), None)
    if (
        target is None
        or target.status != "pending"
        or target.receiver_user_id != receiver_user_id
    ):
        return UnavailableSwapOffer("unavailable")
    offer = target
    giver_b, receiver_b = bookings.get(slots[0]), bookings.get(slots[1])
    if (
        not giver_b
        or not receiver_b
        or giver_b.user_id != offer.giver_user_id
        or receiver_b.user_id != receiver_user_id
        or not _is_future_slot(*slots[0])
        or not _is_future_slot(*slots[1])
    ):
        offer.status = "cancelled"
        await db.commit()
        return MissingSwapBooking("missing_booking")
    giver_user = await db.get(User, giver_b.user_id, populate_existing=True)
    receiver_user = await db.get(User, receiver_user_id, populate_existing=True)
    if (
        start_and_end_of_week(giver_b.date) != start_and_end_of_week(receiver_b.date)
        or not giver_user
        or not receiver_user
        or giver_user.banned
        or receiver_user.banned
        or not giver_user.allowed
        or not receiver_user.allowed
    ):
        offer.status = "cancelled"
        await db.commit()
        return UnavailableSwapOffer("unavailable")

    giver_new_date = receiver_b.date
    giver_new_hour = receiver_b.hour
    receiver_new_date = giver_b.date
    receiver_new_hour = giver_b.hour
    giver_uid = giver_b.user_id
    receiver_uid = receiver_b.user_id

    giver_b.user_id = receiver_uid
    receiver_b.user_id = giver_uid
    for swapped in (giver_b, receiver_b):
        reset_booking_attendance(swapped, "swapped")
    for gift in gifts:
        gift.status = "cancelled"
        gift.responded_at = now_tz()
    for swap in swaps:
        swap.status = "accepted" if swap.id == offer_id else "cancelled"
    await db.commit()

    return AcceptedSwapOffer(
        status="accepted",
        giver_user_id=giver_uid,
        receiver_user_id=receiver_uid,
        giver_tg_user_id=giver_user.tg_user_id if giver_user else None,
        giver_new_date=giver_new_date,
        giver_new_hour=giver_new_hour,
        receiver_new_date=receiver_new_date,
        receiver_new_hour=receiver_new_hour,
    )


def _is_future_slot(slot_date: date, slot_hour: int) -> bool:
    slot_dt = slot_start(slot_date, slot_hour)
    return slot_dt > now_tz()


async def decline_swap_offer(
    db: AsyncSession,
    offer_id: int,
    *,
    receiver_user_id: int,
    after_commit: Callable[[DeclinedSwapOffer], Awaitable[None]] | None = None,
) -> DeclineSwapOfferResult:
    offer = (
        await db.execute(
            select(SwapOffer)
            .where(SwapOffer.id == offer_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if not offer or offer.status != "pending":
        return UnavailableSwapOffer(status="unavailable")
    if offer.receiver_user_id != receiver_user_id:
        return UnavailableSwapOffer(status="unavailable")

    await _lock_swap_bookings(
        db, [(offer.give_date, offer.give_hour), (offer.want_date, offer.want_hour)]
    )
    offer = (
        await db.execute(
            select(SwapOffer)
            .where(SwapOffer.id == offer_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if (
        not offer
        or offer.status != "pending"
        or offer.receiver_user_id != receiver_user_id
    ):
        return UnavailableSwapOffer("unavailable")
    offer.status = "declined"
    give_date = offer.give_date
    give_hour = offer.give_hour
    want_date = offer.want_date
    want_hour = offer.want_hour
    giver_user_id = offer.giver_user_id

    giver_user = await db.get(User, giver_user_id)

    result = DeclinedSwapOffer(
        status="declined",
        giver_user_id=giver_user_id,
        giver_tg_user_id=giver_user.tg_user_id if giver_user else None,
        give_date=give_date,
        give_hour=give_hour,
        want_date=want_date,
        want_hour=want_hour,
    )

    await db.commit()

    if after_commit is not None:
        await after_commit(result)

    return result
