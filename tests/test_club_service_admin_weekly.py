import asyncio
from datetime import date, datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models.booking import Booking
from app.models.club import Club, ClubSlotCancellation
from app.models.user import User
from app.models.weekly_slot import WeeklySlot
from app.services.club_service import (
    add_leader_by_username,
    assign_weekly_slot_to_club,
    cancel_club_slot_occurrence,
    create_club,
    delete_admin_weekly_slot,
    get_club_slot_occurrences,
    reserve_weekly_slot,
    set_admin_weekly_slot,
)


class _Result:
    def __init__(self, value: WeeklySlot | None) -> None:
        self.value = value

    def scalar_one_or_none(self) -> WeeklySlot | None:
        return self.value


class _FakeDb:
    def __init__(self, result: WeeklySlot | None = None) -> None:
        self.result = result
        self.objects: dict[int, WeeklySlot] = {}
        self.added: list[WeeklySlot] = []
        self.deleted: list[WeeklySlot] = []
        self.commit = AsyncMock()

    async def execute(self, stmt):
        return _Result(self.result)

    async def get(self, _model, item_id: int, **kwargs) -> WeeklySlot | None:
        return self.objects.get(item_id)

    def add(self, slot: WeeklySlot) -> None:
        self.added.append(slot)

    async def delete(self, slot: WeeklySlot) -> None:
        self.deleted.append(slot)


class _SQLiteClubTests(TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine)

    def tearDown(self) -> None:
        Base.metadata.drop_all(self.engine)
        self.engine.dispose()


class AdminWeeklySlotCommandTests(_SQLiteClubTests):
    def test_set_admin_weekly_slot_creates_and_commits(self) -> None:
        with Session(self.engine) as session:
            with patch(
                "app.services.club_service.weekly_conflict_dates",
                return_value=[],
            ):
                slot = asyncio.run(
                    set_admin_weekly_slot(
                        session,
                        weekday=1,
                        hour=19,
                        group_name="Band A",
                    )
                )

            self.assertEqual(slot.weekday, 1)
            self.assertEqual(slot.hour, 19)
            self.assertEqual(slot.group_name, "Band A")
            self.assertIsNone(slot.club_id)
            persisted = (
                session.execute(
                    select(WeeklySlot).where(
                        WeeklySlot.weekday == 1, WeeklySlot.hour == 19
                    )
                )
            ).scalar_one()
            self.assertEqual(persisted.id, slot.id)

    def test_reassignment_clears_future_cancellations_and_preserves_started_today(
        self,
    ) -> None:
        with Session(self.engine) as session:
            club = Club(name="Jazz Club")
            session.add(club)
            session.flush()
            slot = WeeklySlot(
                weekday=2,
                hour=20,
                group_name="Old Band",
                club_id=club.id,
            )
            session.add(slot)
            session.flush()
            session.add_all(
                [
                    ClubSlotCancellation(
                        club_id=club.id,
                        weekly_slot_id=slot.id,
                        date=date(2026, 4, 1),
                        cancelled_by_user_id=None,
                    ),
                    ClubSlotCancellation(
                        club_id=club.id,
                        weekly_slot_id=slot.id,
                        date=date(2026, 3, 25),
                        cancelled_by_user_id=None,
                    ),
                ]
            )
            session.commit()
            slot_id = slot.id

            with (
                patch(
                    "app.services.club_service.weekly_conflict_dates",
                    return_value=[],
                ),
                patch(
                    "app.services.club_service.now_tz",
                    return_value=datetime(
                        2026, 3, 25, 20, 0, tzinfo=ZoneInfo("Asia/Almaty")
                    ),
                ),
            ):
                updated = asyncio.run(
                    set_admin_weekly_slot(
                        session,
                        weekday=2,
                        hour=20,
                        group_name="New Band",
                    )
                )

            self.assertEqual(updated.id, slot_id)
            self.assertEqual(updated.group_name, "New Band")
            self.assertIsNone(updated.club_id)
            remaining_dates = (
                (
                    session.execute(
                        select(ClubSlotCancellation.date).where(
                            ClubSlotCancellation.weekly_slot_id == slot_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            self.assertEqual(remaining_dates, [date(2026, 3, 25)])

    def test_delete_admin_weekly_slot_deletes_and_commits(self) -> None:
        with Session(self.engine) as session:
            slot = WeeklySlot(weekday=3, hour=18, group_name="Band B")
            session.add(slot)
            session.commit()
            slot_id = slot.id

            result, deleted_slot = asyncio.run(
                delete_admin_weekly_slot(session, weekly_slot_id=slot_id)
            )

            self.assertEqual(result, "deleted")
            self.assertIsNotNone(deleted_slot)
            self.assertIsNone(session.get(WeeklySlot, slot_id))

    def test_delete_admin_weekly_slot_missing_does_not_commit(self) -> None:
        db = _FakeDb()

        result, slot = asyncio.run(delete_admin_weekly_slot(db, weekly_slot_id=404))

        self.assertEqual(result, "not_found")
        self.assertIsNone(slot)
        self.assertEqual(db.deleted, [])
        db.commit.assert_not_awaited()

    def test_delete_admin_weekly_slot_invalid_does_not_commit(self) -> None:
        slot = WeeklySlot(id=6, weekday=1, hour=18, group_name="Band C")
        slot.weekday = None
        db = _FakeDb()
        db.objects[6] = slot

        result, returned_slot = asyncio.run(
            delete_admin_weekly_slot(db, weekly_slot_id=6)
        )

        self.assertEqual(result, "invalid")
        self.assertIs(returned_slot, slot)
        self.assertEqual(db.deleted, [])
        db.commit.assert_not_awaited()


class ClubServicePersistenceTests(_SQLiteClubTests):
    def test_assign_weekly_slot_to_club_missing_club(self) -> None:
        with Session(self.engine) as session:
            status, slot = asyncio.run(
                assign_weekly_slot_to_club(
                    session,
                    club_id=404,
                    weekday=1,
                    hour=18,
                )
            )

        self.assertEqual(status, "club_not_found")
        self.assertIsNone(slot)

    def test_reserve_weekly_slot_cancels_future_conflicts_and_returns_them(
        self,
    ) -> None:
        with Session(self.engine) as session:
            user = User(
                tg_user_id=1001,
                tg_username="member",
                full_name="Member",
                allowed=True,
            )
            club = Club(name="Jazz Club")
            session.add_all([user, club])
            session.flush()
            conflict = Booking(
                user_id=user.id,
                date=date(2026, 3, 30),
                hour=18,
            )
            other_booking = Booking(
                user_id=user.id,
                date=date(2026, 4, 6),
                hour=18,
            )
            session.add_all([conflict, other_booking])
            session.commit()
            club_id = club.id
            conflict_id = conflict.id
            other_booking_id = other_booking.id

            with (
                patch(
                    "app.services.club_service.weekly_conflict_dates",
                    return_value=[date(2026, 3, 30)],
                ),
                patch(
                    "app.services.club_service.today_tz",
                    return_value=date(2026, 3, 24),
                ),
            ):
                result = asyncio.run(
                    reserve_weekly_slot(
                        session,
                        weekday=0,
                        hour=18,
                        club_id=club_id,
                    )
                )

            self.assertEqual(result.status, "assigned")
            self.assertIsNotNone(result.slot)
            assert result.slot is not None
            self.assertEqual(result.slot.club_id, club_id)
            self.assertEqual(
                result.cancelled_bookings, ((1001, date(2026, 3, 30), 18),)
            )
            self.assertIsNone(session.get(Booking, conflict_id))
            self.assertIsNotNone(session.get(Booking, other_booking_id))

    def test_same_owner_reserve_keeps_bookings_on_cancelled_dates(self) -> None:
        with Session(self.engine) as session:
            user = User(tg_user_id=1001, tg_username="member", allowed=True)
            club = Club(name="Jazz Club")
            session.add_all([user, club])
            session.flush()
            slot = WeeklySlot(
                weekday=0, hour=18, group_name="Jazz Club", club_id=club.id
            )
            session.add(slot)
            session.flush()
            session.add(
                ClubSlotCancellation(weekly_slot_id=slot.id, date=date(2026, 3, 30))
            )
            on_cancelled = Booking(user_id=user.id, date=date(2026, 3, 30), hour=18)
            on_active = Booking(user_id=user.id, date=date(2026, 4, 6), hour=18)
            session.add_all([on_cancelled, on_active])
            session.commit()
            club_id, kept_id, dropped_id = club.id, on_cancelled.id, on_active.id

            with (
                patch(
                    "app.services.club_service.weekly_conflict_dates",
                    return_value=[date(2026, 3, 30), date(2026, 4, 6)],
                ),
                patch(
                    "app.services.club_service.today_tz",
                    return_value=date(2026, 3, 24),
                ),
            ):
                result = asyncio.run(
                    reserve_weekly_slot(session, weekday=0, hour=18, club_id=club_id)
                )

            self.assertEqual(result.status, "assigned")
            self.assertEqual(result.cancelled_bookings, ((1001, date(2026, 4, 6), 18),))
            self.assertIsNotNone(session.get(Booking, kept_id))
            self.assertIsNone(session.get(Booking, dropped_id))

    def test_assign_weekly_slot_to_club_success(self) -> None:
        with Session(self.engine) as session:
            club = Club(name="Jazz Club")
            session.add(club)
            session.commit()
            club_id = club.id

            with patch(
                "app.services.club_service.weekly_conflict_dates",
                return_value=[],
            ):
                status, slot = asyncio.run(
                    assign_weekly_slot_to_club(
                        session,
                        club_id=club_id,
                        weekday=1,
                        hour=18,
                    )
                )

        self.assertEqual(status, "assigned")
        self.assertIsNotNone(slot)
        assert slot is not None
        self.assertEqual(slot.club_id, club_id)

    def test_create_club_validates_length_and_case_insensitive_duplicate(self) -> None:
        with Session(self.engine) as session:
            status, club = asyncio.run(create_club(session, "x" * 129))
            self.assertEqual(status, "invalid")
            self.assertIsNone(club)

            status, created = asyncio.run(create_club(session, "  Jazz   Club  "))
            self.assertEqual(status, "created")
            self.assertIsNotNone(created)
            assert created is not None
            self.assertEqual(created.name, "Jazz Club")

            status, existing = asyncio.run(create_club(session, "jazz club"))
            self.assertEqual(status, "exists")
            self.assertIsNotNone(existing)
            assert existing is not None
            self.assertEqual(existing.id, created.id)

    def test_add_leader_by_username_checks_club_ambiguity_and_duplicate(self) -> None:
        from sqlalchemy.exc import IntegrityError

        class _LookupResult:
            def __init__(self, users):
                self.users = users

            def scalars(self):
                return self

            def all(self):
                return self.users

        class _LeaderFakeDb:
            def __init__(self, club=None, users=None, fail_commit=False):
                self.club = club
                self.users = list(users or [])
                self.fail_commit = fail_commit
                self.added = []
                self.commits = 0
                self.rollbacks = 0

            async def get(self, _model, _item_id):
                return self.club

            async def execute(self, _stmt):
                return _LookupResult(self.users)

            def add(self, obj):
                self.added.append(obj)

            async def commit(self):
                self.commits += 1
                if self.fail_commit:
                    self.fail_commit = False
                    raise IntegrityError("stmt", "params", Exception("duplicate"))

            async def rollback(self):
                self.rollbacks += 1

        db = _LeaderFakeDb()
        status, user = asyncio.run(add_leader_by_username(db, 404, "@john"))
        self.assertEqual(status, "club_not_found")
        self.assertIsNone(user)

        club = SimpleNamespace(id=5, name="Jazz Club")
        john_one = SimpleNamespace(id=1, tg_user_id=1001, tg_username="john")
        john_two = SimpleNamespace(id=2, tg_user_id=1002, tg_username="John")
        db = _LeaderFakeDb(club=club, users=[john_one, john_two])
        status, user = asyncio.run(add_leader_by_username(db, 5, "@john"))
        self.assertEqual(status, "ambiguous")
        self.assertIsNone(user)

        db = _LeaderFakeDb(club=club, users=[john_one])
        status, user = asyncio.run(add_leader_by_username(db, 5, "@john"))
        self.assertEqual(status, "added")
        self.assertIs(user, john_one)
        self.assertEqual(db.commits, 1)
        self.assertEqual(len(db.added), 1)

        db = _LeaderFakeDb(club=club, users=[john_one], fail_commit=True)
        status, user = asyncio.run(add_leader_by_username(db, 5, "@john"))
        self.assertEqual(status, "already_leader")
        self.assertIs(user, john_one)
        self.assertEqual(db.rollbacks, 1)

    def test_get_club_slot_occurrences_matches_cancellation_by_slot_id(self) -> None:
        with Session(self.engine) as session:
            club = Club(name="Jazz Club")
            session.add(club)
            session.flush()
            slot = WeeklySlot(
                weekday=0,
                hour=18,
                group_name=club.name,
                club_id=club.id,
            )
            session.add(slot)
            session.flush()
            session.add(
                ClubSlotCancellation(
                    club_id=None,
                    weekly_slot_id=slot.id,
                    date=date(2026, 3, 30),
                    cancelled_by_user_id=None,
                )
            )
            session.commit()
            club_id = club.id

            occurrences = asyncio.run(
                get_club_slot_occurrences(
                    session,
                    club_id,
                    [date(2026, 3, 30)],
                )
            )

        self.assertEqual(len(occurrences), 1)
        self.assertTrue(occurrences[0].is_cancelled)


class AdminWeeklyCancelFakeDbTests(IsolatedAsyncioTestCase):
    async def test_cancel_admin_weekly_slot_occurrence_allows_null_club(self) -> None:
        slot = WeeklySlot(id=9, weekday=1, hour=18, group_name="Admin Band")
        slot.club_id = None
        db = _FakeDb()
        db.objects[9] = slot
        db.result = None

        with patch(
            "app.services.club_service.now_tz",
            return_value=datetime(2026, 3, 24, 10, 0, tzinfo=ZoneInfo("Asia/Almaty")),
        ):
            result = await cancel_club_slot_occurrence(
                db,
                club_id=0,
                weekly_slot_id=9,
                target_date=date(2026, 3, 24),
                cancelled_by_user_id=7,
                require_leader=False,
            )

        self.assertEqual(result, "cancelled")
        self.assertEqual(len(db.added), 1)
        self.assertIsNone(db.added[0].club_id)
        db.commit.assert_awaited_once()
