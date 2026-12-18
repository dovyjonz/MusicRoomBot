import asyncio
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from sqlalchemy import func, select

from app.bot.handlers import admin_commands_config, equipment_request
from app.core import metrics
from app.models.booking import Booking
from app.models.club import Club, ClubLeader, ClubSlotCancellation
from app.models.equipment_request import EquipmentRequest
from app.models.equipment_request_range import EquipmentRequestRange
from app.models.user import User
from app.models.weekly_slot import WeeklySlot
from app.services import club_service, equipment_request_service
from app.services.booking_service import is_weekly_reserved_on_date, safe_create_booking
from app.services.club_service import (
    assign_weekly_slot_to_club,
    create_club,
    set_admin_weekly_slot,
)
from app.services.equipment_request_service import (
    approve_equipment_request,
    decline_equipment_request,
    get_equipment_request_with_ranges,
    replace_equipment_request_ranges,
)
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase

TZ = ZoneInfo("Asia/Almaty")


class _FakeState:
    def __init__(self, data=None) -> None:
        self.data = dict(data or {})
        self.current_state = None

    async def clear(self) -> None:
        self.data.clear()
        self.current_state = None

    async def update_data(self, *args, **kwargs) -> None:
        if args:
            self.data.update(args[0])
        self.data.update(kwargs)

    async def get_data(self):
        return dict(self.data)

    async def set_state(self, state) -> None:
        self.current_state = state


def _draft() -> dict:
    return {
        "requester_tg_user_id": 555,
        "requester_username": "submitter",
        "full_name": "Submitter",
        "club_name": "Jazz Club",
        "event_name": "Spring Jam",
        "venue": "Main Hall",
        "equipment_text": "- 2 microphones",
        "needed_at_text": "2030-03-30 10:00 -> 2030-03-30 12:00",
        "reason_text": "Soundcheck",
        "comments": None,
        "ranges": [
            {
                "start_at": "2030-03-30T10:00:00+05:00",
                "end_at": "2030-03-30T12:00:00+05:00",
            }
        ],
    }


@skipUnless(
    POSTGRES_TEST_DATABASE_URL,
    "set MUSICROOM_POSTGRES_TEST_DATABASE_URL to run Postgres concurrency tests",
)
class EquipmentClubConcurrencyPostgresTests(PostgresSchemaTestCase):
    async def asyncTearDown(self) -> None:
        await super().asyncTearDown()
        metrics.reset()

    async def _seed_request(self) -> int:
        async with self.sessionmaker() as db:
            request = EquipmentRequest(
                requester_tg_user_id=555,
                requester_username="submitter",
                full_name="Submitter",
                club_name="Jazz Club",
                event_name="Spring Jam",
                venue="Main Hall",
                equipment_text="- 2 microphones",
                needed_at_text="2030-03-30 10:00 -> 2030-03-30 12:00",
                reason_text="Soundcheck",
            )
            db.add(request)
            await db.commit()
            return request.id

    async def _race_decisions(self, request_id: int, decisions: list[tuple[str, int]]):
        gate = asyncio.Barrier(len(decisions))

        async def run(kind: str, admin_id: int):
            async with self.sessionmaker() as db:
                request = await db.get(EquipmentRequest, request_id)
                await db.connection()
                await gate.wait()
                try:
                    if kind == "approve":
                        result = await approve_equipment_request(
                            db,
                            request,
                            admin_tg_user_id=admin_id,
                        )
                    else:
                        result = await decline_equipment_request(
                            db,
                            request,
                            admin_tg_user_id=admin_id,
                        )
                    return ("ok", result.status, admin_id)
                except ValueError:
                    return ("rejected", None, admin_id)

        return await asyncio.wait_for(
            asyncio.gather(*(run(kind, admin_id) for kind, admin_id in decisions)),
            timeout=15,
        )

    async def test_concurrent_approve_vs_decline_allows_one_decision(self) -> None:
        request_id = await self._seed_request()

        results = await self._race_decisions(
            request_id,
            [("approve", 901), ("decline", 902)],
        )

        accepted = [item for item in results if item[0] == "ok"]
        rejected = [item for item in results if item[0] == "rejected"]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(len(rejected), 1)
        async with self.sessionmaker() as db:
            request = await db.get(EquipmentRequest, request_id)
            self.assertIn(request.status, {"approved", "declined"})
            self.assertEqual(request.status, accepted[0][1])
            self.assertEqual(request.admin_tg_user_id, accepted[0][2])
            self.assertIsNotNone(request.decided_at)

    async def test_concurrent_double_approve_allows_one_decision(self) -> None:
        request_id = await self._seed_request()

        results = await self._race_decisions(
            request_id,
            [("approve", 901), ("approve", 902)],
        )

        accepted = [item for item in results if item[0] == "ok"]
        self.assertEqual(len(accepted), 1)
        async with self.sessionmaker() as db:
            request = await db.get(EquipmentRequest, request_id)
            self.assertEqual(request.status, "approved")
            self.assertEqual(request.admin_tg_user_id, accepted[0][2])

    async def test_concurrent_create_club_case_insensitive_duplicate_creates_one(
        self,
    ) -> None:
        gate = asyncio.Barrier(2)

        async def create(name: str):
            async with self.sessionmaker() as db:
                await db.connection()
                await gate.wait()
                return await create_club(db, name)

        results = await asyncio.wait_for(
            asyncio.gather(create("Jazz Club"), create("jazz club")),
            timeout=15,
        )

        self.assertEqual(sorted(item[0] for item in results), ["created", "exists"])
        async with self.sessionmaker() as db:
            count = (await db.execute(select(func.count(Club.id)))).scalar_one()
        self.assertEqual(count, 1)

    async def test_replace_ranges_with_preloaded_ranges_on_postgres(self) -> None:
        async with self.sessionmaker() as db:
            request = EquipmentRequest(
                requester_tg_user_id=555,
                requester_username="submitter",
                full_name="Submitter",
                club_name="Jazz Club",
                event_name="Spring Jam",
                venue="Main Hall",
                equipment_text="- 2 microphones",
                needed_at_text="old",
                reason_text="Soundcheck",
            )
            db.add(request)
            await db.flush()
            db.add(
                EquipmentRequestRange(
                    equipment_request_id=request.id,
                    sort_order=0,
                    start_at=datetime(2030, 3, 29, 10, 0, tzinfo=TZ),
                    end_at=datetime(2030, 3, 29, 12, 0, tzinfo=TZ),
                )
            )
            await db.commit()
            request_id = request.id

        async with self.sessionmaker() as db:
            preloaded = await get_equipment_request_with_ranges(db, request_id)
            self.assertEqual(len(preloaded.ranges), 1)
            updated = await replace_equipment_request_ranges(
                db,
                preloaded,
                ranges=[
                    {
                        "start_at": datetime(2030, 3, 30, 10, 0, tzinfo=TZ),
                        "end_at": datetime(2030, 3, 30, 12, 0, tzinfo=TZ),
                    },
                    {
                        "start_at": datetime(2030, 3, 31, 14, 0, tzinfo=TZ),
                        "end_at": datetime(2030, 3, 31, 16, 0, tzinfo=TZ),
                    },
                ],
            )
            self.assertEqual(len(updated.ranges), 2)

        async with self.sessionmaker() as db:
            reloaded = await get_equipment_request_with_ranges(db, request_id)
            self.assertEqual(len(reloaded.ranges), 2)
            self.assertEqual(
                reloaded.needed_at_text,
                "- 2030-03-30 10:00 -> 2030-03-30 12:00\n"
                "- 2030-03-31 14:00 -> 2030-03-31 16:00",
            )

    def _submit_callback(self, *, send_message) -> SimpleNamespace:
        return SimpleNamespace(
            from_user=SimpleNamespace(id=555),
            message=SimpleNamespace(
                answer=AsyncMock(),
                edit_reply_markup=AsyncMock(),
            ),
            answer=AsyncMock(),
            bot=SimpleNamespace(send_message=send_message),
        )

    async def test_concurrent_submit_creates_exactly_one_request(self) -> None:
        async with self.sessionmaker() as db:
            db.add(
                User(
                    tg_user_id=555,
                    tg_username="submitter",
                    full_name="Submitter",
                    allowed=True,
                )
            )
            await db.commit()

        async def slow_send(*args, **kwargs):
            await asyncio.sleep(0.05)
            return SimpleNamespace(chat=SimpleNamespace(id=-100100), message_id=9)

        state = _FakeState(_draft())
        callback = self._submit_callback(send_message=AsyncMock(side_effect=slow_send))
        gate = asyncio.Barrier(2)

        async def submit_once():
            await gate.wait()
            return await equipment_request.equipment_request_submit(callback, state)

        with (
            patch.object(equipment_request, "AsyncSessionLocal", self.sessionmaker),
            patch.object(
                equipment_request,
                "get_runtime_config",
                new=AsyncMock(return_value=-100100),
            ),
        ):
            await asyncio.wait_for(
                asyncio.gather(submit_once(), submit_once()),
                timeout=15,
            )

        async with self.sessionmaker() as db:
            count = (
                await db.execute(select(func.count(EquipmentRequest.id)))
            ).scalar_one()
        self.assertEqual(count, 1)
        answered = [call.args[0] for call in callback.message.answer.await_args_list]
        self.assertEqual(answered.count("✅ Request submitted."), 1)
        self.assertEqual(answered.count("⚠️ Equipment request draft not found."), 1)
        self.assertEqual(state.data, {})

    async def test_notification_failure_keeps_state_cleared_and_retry_does_not_duplicate(
        self,
    ) -> None:
        async with self.sessionmaker() as db:
            db.add(
                User(
                    tg_user_id=555,
                    tg_username="submitter",
                    full_name="Submitter",
                    allowed=True,
                )
            )
            await db.commit()

        state = _FakeState(_draft())
        callback = self._submit_callback(
            send_message=AsyncMock(side_effect=RuntimeError("chat unavailable"))
        )
        with (
            patch.object(equipment_request, "AsyncSessionLocal", self.sessionmaker),
            patch.object(
                equipment_request,
                "get_runtime_config",
                new=AsyncMock(return_value=-100100),
            ),
            patch.object(equipment_request.log, "exception"),
        ):
            await equipment_request.equipment_request_submit(callback, state)

        async with self.sessionmaker() as db:
            request = (await db.execute(select(EquipmentRequest))).scalar_one()
            request_id = request.id
            count = (
                await db.execute(select(func.count(EquipmentRequest.id)))
            ).scalar_one()

        self.assertEqual(count, 1)
        self.assertEqual(state.data, {})
        self.assertEqual(
            callback.message.answer.await_args.args[0],
            f"Request #{request_id} saved, but admin notification failed. Contact an admin.",
        )
        callback.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)

        callback.bot.send_message.reset_mock()
        with (
            patch.object(equipment_request, "AsyncSessionLocal", self.sessionmaker),
            patch.object(
                equipment_request,
                "get_runtime_config",
                new=AsyncMock(return_value=-100100),
            ),
        ):
            await equipment_request.equipment_request_submit(callback, state)

        callback.bot.send_message.assert_not_awaited()
        async with self.sessionmaker() as db:
            count = (
                await db.execute(select(func.count(EquipmentRequest.id)))
            ).scalar_one()
        self.assertEqual(count, 1)

    async def test_post_commit_reload_and_failure_reply_errors_do_not_restore_draft(
        self,
    ) -> None:
        async with self.sessionmaker() as db:
            db.add(User(tg_user_id=555, full_name="Submitter", allowed=True))
            await db.commit()

        state = _FakeState(_draft())
        callback = self._submit_callback(send_message=AsyncMock())
        callback.message.answer.side_effect = [RuntimeError("reply unavailable"), None]
        with (
            patch.object(equipment_request, "AsyncSessionLocal", self.sessionmaker),
            patch.object(
                equipment_request,
                "get_runtime_config",
                new=AsyncMock(return_value=-100100),
            ),
            patch.object(
                equipment_request_service,
                "get_equipment_request_with_ranges",
                new=AsyncMock(side_effect=RuntimeError("reload unavailable")),
            ) as reload,
            patch.object(equipment_request.log, "exception"),
        ):
            with self.assertRaisesRegex(RuntimeError, "reply unavailable"):
                await equipment_request.equipment_request_submit(callback, state)
            self.assertEqual(state.data, {})
            await equipment_request.equipment_request_submit(callback, state)

        reload.assert_awaited_once()
        callback.bot.send_message.assert_not_awaited()
        callback.message.edit_reply_markup.assert_awaited_once_with(reply_markup=None)
        async with self.sessionmaker() as db:
            request = (await db.execute(select(EquipmentRequest))).scalar_one()
            self.assertEqual(request.requester_tg_user_id, 555)
            self.assertEqual(
                callback.message.answer.await_args_list[0].args[0],
                f"Request #{request.id} saved, but admin notification failed. Contact an admin.",
            )

    async def _seed_booking_race(self, date_value: date, hour: int):
        async with self.sessionmaker() as db:
            user = User(
                tg_user_id=7001,
                tg_username="racer",
                full_name="Racer",
                allowed=True,
            )
            club = Club(name="Jazz Club")
            db.add_all([user, club])
            await db.commit()
            return user.id, club.id

    async def _race_booking_and_weekly_slot(
        self, date_value: date, hour: int, kind: str
    ):
        user_id, club_id = await self._seed_booking_race(date_value, hour)
        reservation_locked = asyncio.Event()
        booking_pre_read = asyncio.Event()
        lock_slot = club_service.lock_slot

        async def reserve_lock(db, *, target_date, hour):
            await lock_slot(db, target_date=target_date, hour=hour)
            reservation_locked.set()
            await booking_pre_read.wait()

        async def book():
            async with self.sessionmaker() as db:
                await reservation_locked.wait()
                # The handler holds its weekly_slots read in this transaction.
                self.assertFalse(await is_weekly_reserved_on_date(db, date_value, hour))
                booking_pre_read.set()
                return await safe_create_booking(
                    db,
                    user_id=user_id,
                    b_date=date_value,
                    b_hour=hour,
                )

        async def reserve():
            async with self.sessionmaker() as db:
                if kind == "club":
                    return await assign_weekly_slot_to_club(
                        db,
                        club_id=club_id,
                        weekday=date_value.weekday(),
                        hour=hour,
                    )
                return await set_admin_weekly_slot(
                    db,
                    weekday=date_value.weekday(),
                    hour=hour,
                    group_name="Admin Band",
                )

        with (
            patch.object(club_service, "lock_slot", new=reserve_lock),
            patch(
                "app.services.club_service.weekly_conflict_dates",
                return_value=[date_value],
            ),
            patch(
                "app.services.booking_service._weekly_limit_value",
                new=AsyncMock(return_value=5),
            ),
        ):
            (booking_status, _), _ = await asyncio.wait_for(
                asyncio.gather(book(), reserve()),
                timeout=15,
            )

        async with self.sessionmaker() as db:
            slot = (
                await db.execute(
                    select(WeeklySlot).where(
                        WeeklySlot.weekday == date_value.weekday(),
                        WeeklySlot.hour == hour,
                    )
                )
            ).scalar_one_or_none()
            bookings = (
                (
                    await db.execute(
                        select(Booking).where(
                            Booking.date == date_value,
                            Booking.hour == hour,
                        )
                    )
                )
                .scalars()
                .all()
            )
            cancellations = (
                (await db.execute(select(ClubSlotCancellation))).scalars().all()
            )

        self.assertEqual(booking_status, "taken")
        self.assertIsNotNone(slot)
        self.assertEqual(bookings, [])
        self.assertEqual(cancellations, [])

    async def test_booking_races_with_club_weekly_slot_assignment(self) -> None:
        await self._race_booking_and_weekly_slot(date(2026, 3, 30), 18, "club")

    async def test_booking_races_with_admin_weekly_slot(self) -> None:
        await self._race_booking_and_weekly_slot(date(2026, 3, 30), 19, "admin")

    async def test_old_leader_cannot_cancel_while_slot_is_reassigned(self) -> None:
        target_date = date(2030, 4, 1)
        hour = 18
        async with self.sessionmaker() as db:
            old_club = Club(name="Old Club")
            leader = User(tg_user_id=711, full_name="Leader", allowed=True)
            db.add_all([old_club, leader])
            await db.flush()
            slot = WeeklySlot(
                weekday=target_date.weekday(),
                hour=hour,
                group_name=old_club.name,
                club_id=old_club.id,
            )
            db.add_all([slot, ClubLeader(club_id=old_club.id, user_id=leader.id)])
            await db.commit()
            slot_id, old_club_id, leader_id = slot.id, old_club.id, leader.id

        cached_old_owner = asyncio.Event()
        ready_to_commit = asyncio.Event()
        cancellation_started = asyncio.Event()

        async def reassign():
            async with self.sessionmaker() as db:
                await cached_old_owner.wait()
                commit = db.commit

                async def pause_before_commit():
                    ready_to_commit.set()
                    await cancellation_started.wait()
                    await commit()

                with patch.object(db, "commit", new=pause_before_commit):
                    return await set_admin_weekly_slot(
                        db,
                        weekday=target_date.weekday(),
                        hour=hour,
                        group_name="Admin Band",
                    )

        async def cancel():
            async with self.sessionmaker() as db:
                cached_slot = await db.get(WeeklySlot, slot_id)
                self.assertEqual(cached_slot.club_id, old_club_id)
                cached_old_owner.set()
                await ready_to_commit.wait()
                cancellation_started.set()
                return await club_service.cancel_club_slot_occurrence(
                    db,
                    club_id=old_club_id,
                    weekly_slot_id=slot_id,
                    target_date=target_date,
                    cancelled_by_user_id=leader_id,
                )

        with (
            patch.object(
                club_service, "weekly_conflict_dates", return_value=[target_date]
            ),
            patch.object(
                club_service, "now_tz", return_value=datetime(2030, 4, 1, 10, tzinfo=TZ)
            ),
        ):
            _, result = await asyncio.wait_for(
                asyncio.gather(reassign(), cancel()), timeout=15
            )

        self.assertEqual(result, "slot_not_found")
        async with self.sessionmaker() as db:
            slot = await db.get(WeeklySlot, slot_id)
            self.assertIsNone(slot.club_id)
            self.assertEqual(slot.group_name, "Admin Band")
            self.assertEqual(
                await db.scalar(select(func.count(ClubSlotCancellation.id))), 0
            )

    async def test_add_weekly_only_cancels_future_conflicts(self) -> None:
        async with self.sessionmaker() as db:
            user = User(
                tg_user_id=777,
                tg_username="member",
                full_name="Member",
                allowed=True,
            )
            db.add(user)
            await db.flush()
            past_booking = Booking(
                user_id=user.id,
                date=date(2026, 3, 23),
                hour=18,
            )
            today_started = Booking(
                user_id=user.id,
                date=date(2026, 3, 30),
                hour=18,
            )
            future_conflict = Booking(
                user_id=user.id,
                date=date(2026, 4, 6),
                hour=18,
            )
            db.add_all([past_booking, today_started, future_conflict])
            await db.commit()
            past_id = past_booking.id
            today_id = today_started.id
            future_id = future_conflict.id

        message = SimpleNamespace(
            text="/add_weekly monday 18 Band",
            from_user=SimpleNamespace(id=1),
            bot=SimpleNamespace(send_message=AsyncMock()),
            answer=AsyncMock(),
        )
        with (
            patch(
                "app.bot.handlers.admin_commands_config.check_admin_and_reply",
                new=AsyncMock(return_value=True),
            ),
            patch.object(
                admin_commands_config,
                "AsyncSessionLocal",
                self.sessionmaker,
            ),
            patch(
                "app.services.club_service.get_current_week_dates",
                return_value=[
                    date(2026, 3, 30) + timedelta(days=offset) for offset in range(7)
                ],
            ),
            patch(
                "app.services.club_service.today_tz",
                return_value=date(2026, 3, 30),
            ),
            patch(
                "app.services.admin_booking_service.now_tz",
                return_value=datetime(2026, 3, 30, 18, 30, tzinfo=TZ),
            ),
        ):
            await admin_commands_config.cmd_add_weekly(message)

        self.assertIn(
            "1 conflicting booking(s) found and cancelled.",
            message.answer.await_args.args[0],
        )
        message.bot.send_message.assert_awaited_once()
        async with self.sessionmaker() as db:
            remaining = (
                (await db.execute(select(Booking.id).order_by(Booking.id)))
                .scalars()
                .all()
            )
            slot = (
                await db.execute(
                    select(WeeklySlot).where(
                        WeeklySlot.weekday == 0,
                        WeeklySlot.hour == 18,
                    )
                )
            ).scalar_one()
        self.assertCountEqual(remaining, [past_id, today_id])
        self.assertNotIn(future_id, remaining)
        self.assertEqual(slot.group_name, "Band")
        self.assertIsNone(slot.club_id)
