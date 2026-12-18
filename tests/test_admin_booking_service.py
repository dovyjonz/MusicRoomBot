from datetime import date, datetime, timedelta
from unittest import TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from app.services.admin_booking_service import (
    admin_bookable_dates,
    weekly_conflict_dates,
)

TZ = ZoneInfo("Asia/Almaty")


class AdminBookingServiceTests(TestCase):
    def test_admin_bookable_dates_include_current_and_next_week_from_today(
        self,
    ) -> None:
        current_week = [date(2026, 3, 23 + offset) for offset in range(7)]

        dates = admin_bookable_dates(current_week, today=date(2026, 3, 25))

        self.assertNotIn(date(2026, 3, 23), dates)
        self.assertNotIn(date(2026, 3, 24), dates)
        self.assertIn(date(2026, 3, 25), dates)
        self.assertIn(date(2026, 3, 30), dates)
        self.assertIn(date(2026, 4, 5), dates)

    def test_admin_bookable_dates_include_today_after_sunday_rollover(self) -> None:
        next_week = [
            (date(2026, 3, 30) + timedelta(days=offset)) for offset in range(7)
        ]

        dates = admin_bookable_dates(next_week, today=date(2026, 3, 29))

        self.assertIn(date(2026, 3, 29), dates)
        self.assertEqual(dates, sorted(dates))

    def test_weekly_conflict_dates_cover_current_and_next_bookable_weekday(
        self,
    ) -> None:
        current_week = [date(2026, 3, 23 + offset) for offset in range(7)]

        with patch(
            "app.services.admin_booking_service.now_tz",
            return_value=datetime(2026, 3, 24, 10, 0, tzinfo=TZ),
        ):
            dates = weekly_conflict_dates(
                weekday_idx=2,
                current_week_dates=current_week,
                today=date(2026, 3, 24),
                hour=18,
            )

        self.assertEqual(dates, [date(2026, 3, 25), date(2026, 4, 1)])

    def test_weekly_conflict_dates_skip_past_current_weekday(self) -> None:
        current_week = [date(2026, 3, 23 + offset) for offset in range(7)]

        with patch(
            "app.services.admin_booking_service.now_tz",
            return_value=datetime(2026, 3, 24, 10, 0, tzinfo=TZ),
        ):
            dates = weekly_conflict_dates(
                weekday_idx=0,
                current_week_dates=current_week,
                today=date(2026, 3, 24),
                hour=18,
            )

        self.assertEqual(dates, [date(2026, 3, 30)])

    def test_weekly_conflict_dates_exclude_already_started_today_slot(self) -> None:
        current_week = [date(2026, 3, 23 + offset) for offset in range(7)]

        with patch(
            "app.services.admin_booking_service.now_tz",
            return_value=datetime(2026, 3, 24, 18, 30, tzinfo=TZ),
        ):
            dates = weekly_conflict_dates(
                weekday_idx=1,
                current_week_dates=current_week,
                today=date(2026, 3, 24),
                hour=18,
            )

        self.assertEqual(dates, [date(2026, 3, 31)])

    def test_weekly_conflict_dates_include_today_future_slot_after_rollover(
        self,
    ) -> None:
        next_week = [
            (date(2026, 3, 30) + timedelta(days=offset)) for offset in range(7)
        ]

        with patch(
            "app.services.admin_booking_service.now_tz",
            return_value=datetime(2026, 3, 29, 22, 5, tzinfo=TZ),
        ):
            dates = weekly_conflict_dates(
                weekday_idx=6,
                current_week_dates=next_week,
                today=date(2026, 3, 29),
                hour=23,
            )

        self.assertEqual(
            dates,
            [date(2026, 3, 29), date(2026, 4, 5), date(2026, 4, 12)],
        )
