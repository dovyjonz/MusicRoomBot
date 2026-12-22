from datetime import date, datetime
from unittest import skipUnless
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.models.booking import Booking
from app.models.user import User
from app.services.booking_service import cancel_booking_by_admin, delete_booking
from app.services.time_service import TZ
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase


@skipUnless(POSTGRES_TEST_DATABASE_URL, "requires disposable Postgres")
class LateCancellationTests(PostgresSchemaTestCase):
    async def warnings_after_cancel(self, now: datetime, *, by_admin: bool) -> int:
        """Cancel a 14:00 booking at `now` and return the member's warning count."""
        async with self.sessionmaker() as db:
            user = User(tg_user_id=now.second + 1, full_name="Member", allowed=True)
            booking = Booking(user=user, date=date(2026, 3, 24), hour=14)
            db.add_all([user, booking])
            await db.commit()
            with (
                patch("app.services.booking_service.now_tz", return_value=now),
                patch(
                    "app.services.booking_service.get_runtime_config",
                    AsyncMock(return_value=None),
                ),
            ):
                if by_admin:
                    deleted = await cancel_booking_by_admin(db, booking.id, AsyncMock())
                else:
                    deleted = await delete_booking(db, booking.id, user.id, AsyncMock())
            self.assertTrue(deleted)
        async with self.sessionmaker() as db:
            return (
                await db.execute(select(User.warnings).where(User.id == user.id))
            ).scalar_one()

    async def test_member_is_warned_from_exactly_one_hour_before(self) -> None:
        for now, by_admin, expected in (
            (datetime(2026, 3, 24, 12, 59, 59, tzinfo=TZ), False, 0),
            (datetime(2026, 3, 24, 13, 0, 0, tzinfo=TZ), False, 1),
            (datetime(2026, 3, 24, 13, 0, 1, tzinfo=TZ), True, 0),
        ):
            with self.subTest(now=now, by_admin=by_admin):
                self.assertEqual(
                    await self.warnings_after_cancel(now, by_admin=by_admin), expected
                )
