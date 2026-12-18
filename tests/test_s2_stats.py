from datetime import date, datetime
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import AsyncMock, patch

from sqlalchemy import select

from app.bot.handlers import admin_system
from app.bot.keyboards.admin_inline_kb import admin_stats_kb, admin_system_kb
from app.models.booking import Booking
from app.models.club import Club, ClubSlotCancellation
from app.models.config_model import Config
from app.models.user import User
from app.models.weekly_slot import WeeklySlot
from app.services.stats_service import (
    UNLINKED_WEEKLY_LABEL,
    AttendanceStats,
    BookingUsage,
    HourOccupancy,
    RoomStats,
    WeekdayOccupancy,
    WeeklySlotUsage,
    compute_room_stats,
    format_room_stats,
    get_room_stats,
)
from app.services.time_service import TZ
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase

NOW = datetime(2026, 12, 18, 12, 30, tzinfo=TZ)
TODAY = date(2026, 12, 18)
ALL_DAY_HOURS = {weekday: (9, 22) for weekday in range(7)}


class StatsMathTests(TestCase):
    def _stats_7_days(self) -> RoomStats:
        return compute_room_stats(
            days=7,
            today=TODAY,
            now=NOW,
            working_hours=ALL_DAY_HOURS,
            bookings=[
                BookingUsage(date(2026, 12, 18), 12, attendance_verified=True),
                BookingUsage(date(2026, 12, 18), 13, attendance_verified=True),
                BookingUsage(date(2026, 12, 15), 10, absence_reported=True),
                BookingUsage(date(2026, 12, 14), 9),
                BookingUsage(date(2026, 12, 11), 10, attendance_verified=True),
            ],
            weekly_slots=[
                WeeklySlotUsage(10, 6, 18, None),
                WeeklySlotUsage(11, 0, 9, "Band Club"),
                WeeklySlotUsage(12, 1, 20, "Band Club"),
                WeeklySlotUsage(13, 2, 11, "Choir"),
            ],
            cancellations=[(13, date(2026, 12, 16))],
        )

    def test_capacity_uses_working_hours_and_only_elapsed_slots(self) -> None:
        stats = self._stats_7_days()

        self.assertEqual(stats.start_date, date(2026, 12, 12))
        self.assertEqual(stats.end_date, TODAY)
        self.assertEqual(stats.capacity_hours, 82)

        custom = compute_room_stats(
            days=1,
            today=TODAY,
            now=NOW,
            working_hours={4: (10, 12)},
            bookings=[],
            weekly_slots=[],
        )
        self.assertEqual(custom.capacity_hours, 2)
        self.assertEqual(custom.weekday_occupancy[4].capacity, 2)
        self.assertEqual([item.hour for item in custom.hour_occupancy], [10, 11])

    def test_out_of_hours_usage_does_not_push_occupancy_over_100(self) -> None:
        stats = compute_room_stats(
            days=1,
            today=TODAY,
            now=NOW,
            working_hours={4: (10, 12)},
            bookings=[BookingUsage(date(2026, 12, 18), 9)],
            weekly_slots=[
                WeeklySlotUsage(1, 4, 10, "Band Club"),
                WeeklySlotUsage(2, 4, 11, "Band Club"),
                WeeklySlotUsage(3, 4, 12, None),
            ],
        )

        self.assertEqual(stats.occupied_hours, 4)
        self.assertEqual(stats.occupied_open_hours, 2)
        self.assertEqual(stats.weekday_occupancy[4].occupied, 2)
        self.assertIn("Overall: 100.0% (2 / 2 h)", format_room_stats(stats))

    def test_member_club_and_unlinked_hours(self) -> None:
        stats = self._stats_7_days()

        self.assertEqual(stats.member_hours, 3)
        self.assertEqual(stats.club_hours, 2)
        self.assertEqual(stats.occupied_hours, 5)
        self.assertEqual(
            stats.club_breakdown,
            (("Band Club", 1), (UNLINKED_WEEKLY_LABEL, 1)),
        )
        self.assertEqual(
            [item.occupied for item in stats.weekday_occupancy],
            [1, 2, 0, 0, 1, 0, 1],
        )
        hour_occupancy = {item.hour: item for item in stats.hour_occupancy}
        self.assertEqual(hour_occupancy[18].capacity, 6)
        self.assertEqual(hour_occupancy[18].occupied, 1)
        self.assertEqual(hour_occupancy[20].occupied, 1)
        self.assertEqual(hour_occupancy[11].occupied, 0)
        self.assertEqual(hour_occupancy[13].capacity, 6)
        self.assertEqual(hour_occupancy[13].occupied, 0)

    def test_booking_wins_over_weekly_slot_and_cancelled_occurrence_is_free(
        self,
    ) -> None:
        stats = self._stats_7_days()

        # Monday 09:00 weekly slot overlaps a member booking, so it is not
        # counted as club time. Wednesday 11:00 Choir is cancelled.
        self.assertNotIn("Choir", dict(stats.club_breakdown))
        self.assertEqual(dict(stats.club_breakdown)["Band Club"], 1)

    def test_attendance_counts_verified_no_show_and_not_tracked(self) -> None:
        attendance = self._stats_7_days().attendance

        self.assertEqual(attendance.verified, 1)
        self.assertEqual(attendance.no_show, 1)
        self.assertEqual(attendance.not_tracked, 1)
        self.assertEqual(attendance.total, 3)

    def test_window_boundaries_7_vs_30_days(self) -> None:
        stats_7 = self._stats_7_days()
        stats_30 = compute_room_stats(
            days=30,
            today=TODAY,
            now=NOW,
            working_hours=ALL_DAY_HOURS,
            bookings=[
                BookingUsage(date(2026, 12, 18), 12, attendance_verified=True),
                BookingUsage(date(2026, 12, 18), 13, attendance_verified=True),
                BookingUsage(date(2026, 12, 15), 10, absence_reported=True),
                BookingUsage(date(2026, 12, 14), 9),
                BookingUsage(date(2026, 12, 11), 10, attendance_verified=True),
            ],
            weekly_slots=[
                WeeklySlotUsage(10, 6, 18, None),
                WeeklySlotUsage(11, 0, 9, "Band Club"),
                WeeklySlotUsage(12, 1, 20, "Band Club"),
                WeeklySlotUsage(13, 2, 11, "Choir"),
            ],
            cancellations=[(13, date(2026, 12, 16))],
        )

        self.assertEqual(stats_7.member_hours, 3)
        self.assertEqual(stats_30.member_hours, 4)
        self.assertEqual(stats_30.attendance.verified, 2)
        self.assertEqual(stats_30.attendance.no_show, 1)
        self.assertEqual(stats_30.attendance.not_tracked, 1)
        self.assertEqual(stats_30.capacity_hours, 381)
        self.assertEqual(stats_30.start_date, date(2026, 11, 19))
        self.assertEqual(
            stats_30.club_breakdown,
            (("Band Club", 7), (UNLINKED_WEEKLY_LABEL, 4), ("Choir", 3)),
        )


class StatsFormattingTests(TestCase):
    def _large_stats(self) -> RoomStats:
        clubs = [
            (f"Club {index} & <friends> with a really long name {index}", 90 - index)
            for index in range(60)
        ]
        return RoomStats(
            days=90,
            start_date=date(2026, 9, 20),
            end_date=date(2026, 12, 18),
            capacity_hours=1000,
            member_hours=300,
            club_hours=200,
            weekday_occupancy=tuple(
                WeekdayOccupancy(weekday, 100, 40 + weekday) for weekday in range(7)
            ),
            hour_occupancy=tuple(
                HourOccupancy(hour, 50, 20 + (hour % 10)) for hour in range(9, 22)
            ),
            club_breakdown=tuple(clubs),
            attendance=AttendanceStats(verified=200, no_show=50, not_tracked=50),
        )

    def test_format_escapes_names_and_stays_under_telegram_limit(self) -> None:
        text = format_room_stats(self._large_stats())

        self.assertLess(len(text), 4096)
        self.assertNotIn("—", text)
        self.assertNotIn("–", text)
        self.assertIn("&lt;friends&gt;", text)
        self.assertIn("&amp;", text)
        self.assertIn("and 30 more clubs", text)
        self.assertIn("Room stats (last 90 days)", text)
        self.assertIn("Verified: 200 (66.7%)", text)
        self.assertIn("No-show: 50 (16.7%)", text)
        self.assertIn("Not tracked: 50 (16.7%)", text)

    def test_format_handles_zero_capacity_without_dividing_by_zero(self) -> None:
        stats = RoomStats(
            days=7,
            start_date=date(2026, 12, 12),
            end_date=TODAY,
            capacity_hours=0,
            member_hours=0,
            club_hours=0,
            weekday_occupancy=tuple(
                WeekdayOccupancy(weekday, 0, 0) for weekday in range(7)
            ),
            hour_occupancy=(),
            club_breakdown=(),
            attendance=AttendanceStats(0, 0, 0),
        )
        text = format_room_stats(stats)

        self.assertIn("Overall: 0.0% (0 / 0 h)", text)
        self.assertIn("no elapsed working hours", text)
        self.assertIn("Elapsed member bookings: 0", text)


class StatsKeyboardAndHandlerTests(IsolatedAsyncioTestCase):
    def _callback(self, data: str):
        return SimpleNamespace(
            data=data,
            from_user=SimpleNamespace(id=1, username="admin"),
            message=SimpleNamespace(
                answer=AsyncMock(), edit_text=AsyncMock(), delete=AsyncMock()
            ),
            answer=AsyncMock(),
        )

    def _session_cm(self):
        db = AsyncMock()
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = db
        session_cm.__aexit__.return_value = False
        return session_cm

    def test_admin_system_keyboard_has_stats_and_no_manual_reset(self) -> None:
        buttons = [
            (button.text, button.callback_data)
            for row in admin_system_kb().inline_keyboard
            for button in row
        ]

        self.assertIn(("📊 Stats", "admin_sys_stats"), buttons)
        self.assertNotIn("Run weekly reset now", [text for text, _ in buttons])
        self.assertNotIn("admin_sys_reset", [data for _, data in buttons])

    def test_stats_keyboard_marks_current_window(self) -> None:
        buttons = [
            (button.text, button.callback_data)
            for row in admin_stats_kb(30).inline_keyboard
            for button in row
        ]

        self.assertEqual(
            buttons,
            [
                ("7 days", "admin_sys_stats_7"),
                ("✓ 30 days", "admin_sys_stats_30"),
                ("90 days", "admin_sys_stats_90"),
                ("⬅️ Back to system", "admin_sys"),
            ],
        )

    async def test_stats_handler_renders_90_days_under_limit_and_html(self) -> None:
        callback = self._callback("admin_sys_stats_90")
        large = StatsFormattingTests()._large_stats()

        with (
            patch.object(
                admin_system, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(admin_system, "safe_answer_callback", AsyncMock()),
            patch.object(
                admin_system, "AsyncSessionLocal", return_value=self._session_cm()
            ),
            patch.object(
                admin_system, "get_room_stats", AsyncMock(return_value=large)
            ) as get_stats,
            patch.object(admin_system, "edit_or_answer", AsyncMock()) as edit,
        ):
            await admin_system.admin_system_stats(callback)

        get_stats.assert_awaited_once()
        self.assertEqual(get_stats.await_args.kwargs["days"], 90)
        text = edit.await_args.args[1]
        self.assertLess(len(text), 4096)
        self.assertNotIn("—", text)
        self.assertNotIn("–", text)
        self.assertEqual(edit.await_args.kwargs["parse_mode"], "HTML")
        markup = edit.await_args.kwargs["reply_markup"]
        self.assertIn(
            "active admin_sys_stats_90",
            " ".join(
                f"{'active' if '✓' in button.text else ''} {button.callback_data}"
                for row in markup.inline_keyboard
                for button in row
            ),
        )

    async def test_stats_menu_callback_opens_7_days(self) -> None:
        callback = self._callback("admin_sys_stats")
        stats = StatsFormattingTests()._large_stats()
        stats = RoomStats(**{**stats.__dict__, "days": 7})

        with (
            patch.object(
                admin_system, "check_admin_callback", AsyncMock(return_value=True)
            ),
            patch.object(admin_system, "safe_answer_callback", AsyncMock()),
            patch.object(
                admin_system, "AsyncSessionLocal", return_value=self._session_cm()
            ),
            patch.object(
                admin_system, "get_room_stats", AsyncMock(return_value=stats)
            ) as get_stats,
            patch.object(admin_system, "edit_or_answer", AsyncMock()),
        ):
            await admin_system.admin_system_stats(callback)

        self.assertEqual(get_stats.await_args.kwargs["days"], 7)

    async def test_stats_handler_rejects_non_admin(self) -> None:
        callback = self._callback("admin_sys_stats_7")

        with (
            patch.object(
                admin_system, "check_admin_callback", AsyncMock(return_value=False)
            ),
            patch.object(admin_system, "AsyncSessionLocal") as session,
            patch.object(admin_system, "get_room_stats", AsyncMock()) as get_stats,
            patch.object(admin_system, "edit_or_answer", AsyncMock()) as edit,
        ):
            await admin_system.admin_system_stats(callback)

        session.assert_not_called()
        get_stats.assert_not_awaited()
        edit.assert_not_awaited()


@skipUnless(
    POSTGRES_TEST_DATABASE_URL,
    "set MUSICROOM_POSTGRES_TEST_DATABASE_URL to run Postgres stats tests",
)
class StatsPostgresTests(PostgresSchemaTestCase):
    async def test_get_room_stats_queries_seeded_database(self) -> None:
        async with self.sessionmaker() as db:
            db.add_all(
                [
                    Config(key="working_hours_Friday", value="10-22"),
                    Config(key="working_hours_Monday", value="9-22"),
                ]
            )
            db.add(
                User(
                    id=1,
                    tg_user_id=1001,
                    tg_username="member",
                    full_name="Member",
                    allowed=True,
                )
            )
            band = Club(id=1, name="Band Club")
            db.add(band)
            await db.flush()
            db.add_all(
                [
                    Booking(
                        user_id=1,
                        date=date(2026, 12, 18),
                        hour=12,
                        attendance_verified=True,
                        absence_reported=True,
                    ),
                    Booking(
                        user_id=1,
                        date=date(2026, 12, 18),
                        hour=13,
                        attendance_verified=True,
                    ),
                    Booking(
                        user_id=1,
                        date=date(2026, 12, 15),
                        hour=10,
                        absence_reported=True,
                    ),
                    Booking(user_id=1, date=date(2026, 12, 14), hour=9),
                    Booking(
                        id=99,
                        user_id=1,
                        date=date(2026, 12, 11),
                        hour=10,
                        attendance_verified=True,
                    ),
                    WeeklySlot(id=10, weekday=6, hour=18, group_name="Unlinked"),
                    WeeklySlot(
                        id=11,
                        weekday=0,
                        hour=9,
                        group_name="Band Club",
                        club_id=1,
                    ),
                    WeeklySlot(
                        id=12,
                        weekday=1,
                        hour=20,
                        group_name="Band Club",
                        club_id=1,
                    ),
                    WeeklySlot(id=13, weekday=2, hour=11, group_name="Choir"),
                    ClubSlotCancellation(
                        weekly_slot_id=13,
                        date=date(2026, 12, 16),
                        cancelled_by_user_id=None,
                    ),
                ]
            )
            await db.commit()

        async with self.sessionmaker() as db:
            stats = await get_room_stats(db, days=7, now=NOW)
            rows = (await db.execute(select(Booking.id))).scalars().all()

        self.assertEqual(len(rows), 5)
        self.assertEqual(stats.capacity_hours, 81)
        self.assertEqual(stats.member_hours, 3)
        self.assertEqual(stats.club_hours, 2)
        self.assertEqual(
            stats.club_breakdown,
            (("Band Club", 1), (UNLINKED_WEEKLY_LABEL, 1)),
        )
        self.assertEqual(stats.attendance.verified, 1)
        self.assertEqual(stats.attendance.no_show, 1)
        self.assertEqual(stats.attendance.not_tracked, 1)

        async with self.sessionmaker() as db:
            stats_30 = await get_room_stats(db, days=30, now=NOW)

        self.assertEqual(stats_30.member_hours, 4)
        self.assertEqual(stats_30.attendance.verified, 2)
        self.assertEqual(stats_30.capacity_hours, 376)
