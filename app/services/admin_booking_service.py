from datetime import date, timedelta

from app.services.time_service import now_tz, slot_start


def admin_bookable_dates(current_week_dates: list[date], today: date) -> list[date]:
    current_week = list(current_week_dates)
    next_week = [week_date + timedelta(days=7) for week_date in current_week]
    bookable = set(current_week) | set(next_week) | {today}
    return sorted(target_date for target_date in bookable if target_date >= today)


def weekly_conflict_dates(
    *,
    weekday_idx: int,
    current_week_dates: list[date],
    today: date,
    hour: int,
) -> list[date]:
    now = now_tz()
    return [
        target_date
        for target_date in admin_bookable_dates(current_week_dates, today)
        if target_date.weekday() == weekday_idx and slot_start(target_date, hour) > now
    ]
