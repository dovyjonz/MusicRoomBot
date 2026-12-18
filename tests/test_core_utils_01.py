import math
from datetime import date
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock

from app.services.booking_limits import lock_slot, slot_lock_key
from app.utils.geo import distance_meters


class DistanceMetersTests(TestCase):
    def test_antipodal_coordinates_return_finite_distance(self) -> None:
        distance = distance_meters(2.5, 0.0, -2.5, 180.0)

        self.assertIsInstance(distance, float)
        self.assertTrue(math.isfinite(distance))


class SlotLockTests(IsolatedAsyncioTestCase):
    def test_slot_lock_key_is_stable_and_slot_specific(self) -> None:
        key = slot_lock_key(date(2026, 5, 19), 18)

        self.assertEqual(key, slot_lock_key(date(2026, 5, 19), 18))
        self.assertNotEqual(key, slot_lock_key(date(2026, 5, 19), 19))
        self.assertNotEqual(key, slot_lock_key(date(2026, 5, 20), 18))
        self.assertGreaterEqual(key, 0)
        self.assertLess(key, 1 << 63)

    async def test_lock_slot_acquires_transaction_advisory_lock(self) -> None:
        db = AsyncMock()
        target_date = date(2026, 5, 19)

        await lock_slot(db, target_date=target_date, hour=18)

        db.execute.assert_awaited_once()
        statement = db.execute.await_args.args[0]
        params = statement.compile().params
        self.assertEqual(params["lock_key"], slot_lock_key(target_date, 18))
