import asyncio
from datetime import date
from unittest import skipUnless
from unittest.mock import AsyncMock, patch

from sqlalchemy import func, select

from app.models.booking import Booking
from app.models.gift_offer import GiftOffer
from app.models.swap_offer import SwapOffer
from app.models.user import User
from app.services.booking_service import (
    accept_gift_offer,
    decline_gift_offer,
    delete_booking,
    gift_booking_to_username,
    safe_create_booking,
)
from app.services.swap_service import accept_swap_offer, create_swap_offer
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase


@skipUnless(
    POSTGRES_TEST_DATABASE_URL,
    "set MUSICROOM_POSTGRES_TEST_DATABASE_URL to run Postgres concurrency tests",
)
class BookingConcurrencyPostgresTests(PostgresSchemaTestCase):
    async def test_weekly_limit_is_enforced_under_concurrent_creates(self) -> None:
        async with self.sessionmaker() as db:
            user = User(
                tg_user_id=1001,
                tg_username="concurrent",
                full_name="Concurrent User",
                allowed=True,
            )
            db.add(user)
            await db.commit()
            user_id = user.id

        async def attempt(hour: int) -> str:
            async with self.sessionmaker() as db:
                status, _ = await safe_create_booking(
                    db,
                    user_id=user_id,
                    b_date=date(2026, 3, 24),
                    b_hour=hour,
                )
                return status

        with patch(
            "app.services.booking_service._weekly_limit_value",
            new=AsyncMock(return_value=1),
        ):
            statuses = await asyncio.gather(attempt(18), attempt(19))

        self.assertCountEqual(statuses, ["success", "limit"])

        async with self.sessionmaker() as db:
            count = (
                await db.execute(
                    select(func.count(Booking.id)).where(Booking.user_id == user_id)
                )
            ).scalar_one()

        self.assertEqual(count, 1)

    async def test_same_slot_is_booked_once_under_concurrent_creates(self) -> None:
        async with self.sessionmaker() as db:
            users = [
                User(
                    tg_user_id=2000 + i,
                    tg_username=f"racer{i}",
                    full_name=f"Racer {i}",
                    allowed=True,
                )
                for i in range(5)
            ]
            db.add_all(users)
            await db.commit()
            user_ids = [u.id for u in users]

        async def attempt(user_id: int) -> str:
            async with self.sessionmaker() as db:
                status, _ = await safe_create_booking(
                    db,
                    user_id=user_id,
                    b_date=date(2026, 3, 24),
                    b_hour=18,
                )
                return status

        with patch(
            "app.services.booking_service._weekly_limit_value",
            new=AsyncMock(return_value=5),
        ):
            statuses = await asyncio.gather(*(attempt(uid) for uid in user_ids))

        self.assertEqual(sorted(statuses), ["success"] + ["taken"] * 4)

        async with self.sessionmaker() as db:
            count = (
                await db.execute(
                    select(func.count(Booking.id)).where(
                        Booking.date == date(2026, 3, 24),
                        Booking.hour == 18,
                    )
                )
            ).scalar_one()

        self.assertEqual(count, 1)


@skipUnless(POSTGRES_TEST_DATABASE_URL, "requires disposable Postgres")
class TransferConcurrencyTests(PostgresSchemaTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.day = date(2099, 1, 5)
        async with self.sessionmaker() as db:
            db.add_all(
                [
                    User(
                        id=i,
                        tg_user_id=100 + i,
                        tg_username=f"member{i}",
                        full_name=f"Member {i}",
                        allowed=True,
                    )
                    for i in range(1, 4)
                ]
            )
            await db.flush()
            db.add_all(
                [
                    Booking(
                        id=i,
                        user_id=i,
                        date=self.day,
                        hour=10 + i,
                        attendance_verified=True,
                    )
                    for i in range(1, 4)
                ]
            )
            await db.commit()
        limit = patch(
            "app.services.booking_service._weekly_limit_value", return_value=5
        )
        limit.start()
        self.addCleanup(limit.stop)

    async def race(self, *actions):
        ready = asyncio.Barrier(len(actions))

        async def run(action):
            async with self.sessionmaker() as db:
                await db.connection()
                await ready.wait()
                result = await action(db)
                return result if isinstance(result, bool) else result.status

        return await asyncio.wait_for(
            asyncio.gather(*(run(action) for action in actions)), timeout=10
        )

    async def offers(self, *pairs, gift=False):
        async with self.sessionmaker() as db:
            for i, (a, b) in enumerate(pairs, 1):
                db.add(
                    SwapOffer(
                        id=i,
                        giver_user_id=a,
                        receiver_user_id=b,
                        give_date=self.day,
                        want_date=self.day,
                        give_hour=10 + a,
                        want_hour=10 + b,
                    )
                )
            if gift:
                db.add(
                    GiftOffer(id=1, booking_id=1, giver_user_id=1, recipient_user_id=3)
                )
            await db.commit()

    async def accept(self, db):
        return await accept_gift_offer(db, offer_id=1, recipient_user_id=3)

    async def swap(self, db):
        return await accept_swap_offer(db, 1, receiver_user_id=2)

    async def test_opposite_and_competing_swaps(self):
        await self.offers((1, 2), (2, 1), (1, 3), gift=True)
        results = await self.race(
            self.swap,
            lambda db: accept_swap_offer(db, 2, receiver_user_id=1),
            lambda db: accept_swap_offer(db, 3, receiver_user_id=3),
        )
        self.assertEqual(results.count("accepted"), 1)
        async with self.sessionmaker() as db:
            statuses = list(
                await db.scalars(select(SwapOffer.status).order_by(SwapOffer.id))
            )
            self.assertCountEqual(statuses, ["accepted", "cancelled", "cancelled"])
            self.assertEqual(
                statuses,
                ["accepted" if r == "accepted" else "cancelled" for r in results],
            )
            self.assertEqual((await db.get(GiftOffer, 1)).status, "cancelled")
            bookings = list(await db.scalars(select(Booking).order_by(Booking.id)))
            self.assertEqual(
                [b.user_id for b in bookings],
                [3, 2, 1] if results[2] == "accepted" else [2, 1, 3],
            )
            self.assertEqual(sum(b.attendance_verified for b in bookings), 1)

    async def test_double_gift_accept(self):
        await self.offers(gift=True)
        self.assertCountEqual(
            await self.race(self.accept, self.accept), ["success", "offer_not_found"]
        )
        async with self.sessionmaker() as db:
            self.assertEqual((await db.get(Booking, 1)).user_id, 3)
            self.assertEqual((await db.get(GiftOffer, 1)).status, "accepted")

    async def test_gift_accept_decline(self):
        await self.offers(gift=True)
        results = await self.race(
            self.accept,
            lambda db: decline_gift_offer(db, offer_id=1, recipient_user_id=3),
        )
        self.assertCountEqual(results, ["success", "offer_not_found"])
        async with self.sessionmaker() as db:
            accepted = results[0] == "success"
            self.assertEqual((await db.get(Booking, 1)).user_id, 3 if accepted else 1)
            self.assertEqual(
                (await db.get(GiftOffer, 1)).status,
                "accepted" if accepted else "declined",
            )

    async def test_gift_vs_swap(self):
        await self.offers((1, 2), gift=True)
        gift, swap = await self.race(self.accept, self.swap)
        self.assertNotEqual(gift == "success", swap == "accepted")
        async with self.sessionmaker() as db:
            self.assertEqual(
                (await db.get(Booking, 1)).user_id, 3 if gift == "success" else 2
            )
            self.assertEqual(
                (await db.get(Booking, 2)).user_id, 2 if gift == "success" else 1
            )
            self.assertEqual(
                (await db.get(GiftOffer, 1)).status,
                "accepted" if gift == "success" else "cancelled",
            )
            self.assertEqual(
                (await db.get(SwapOffer, 1)).status,
                "cancelled" if gift == "success" else "accepted",
            )

    async def check_delete(self, transfer, winner, owner):
        deleted, result = await self.race(lambda db: delete_booking(db, 1, 1), transfer)
        self.assertNotEqual(deleted, result == winner)
        async with self.sessionmaker() as db:
            self.assertFalse(await delete_booking(db, 1, 1))
            booking = await db.get(Booking, 1)
            if deleted:
                self.assertIsNone(booking)
            else:
                self.assertEqual(booking.user_id, owner)
            self.assertEqual(
                (await db.get(Booking, 2)).user_id,
                1 if owner == 2 and not deleted else 2,
            )

    async def test_delete_vs_gift(self):
        await self.offers(gift=True)
        await self.check_delete(self.accept, "success", 3)

    async def test_delete_vs_swap(self):
        await self.offers((1, 2))
        await self.check_delete(self.swap, "accepted", 2)

    async def test_duplicate_offers(self):
        async def gift(db):
            return await gift_booking_to_username(db, 1, 1, "member3")

        async def swap(db):
            return await create_swap_offer(db, 2, 1, giver_user_id=1)

        self.assertCountEqual(
            await self.race(gift, gift, swap, swap),
            ["pending", "pending_offer_exists", "created", "already_exists"],
        )
        async with self.sessionmaker() as db:
            for model in (GiftOffer, SwapOffer):
                self.assertEqual(
                    list(await db.scalars(select(model.status))), ["pending"]
                )
