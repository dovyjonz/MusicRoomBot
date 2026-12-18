# app/bot/flash_book_store.py
from datetime import date

from app.services.time_service import now_tz, slot_start

# Maps (date, hour) -> (chat_id, message_id, thread_id | None)
_pending: dict[tuple[date, int], tuple[int, int, int | None]] = {}


def register(
    b_date: date, hour: int, chat_id: int, message_id: int, thread_id: int | None = None
) -> None:
    _pending[(b_date, hour)] = (chat_id, message_id, thread_id)
    _prune()


def _prune() -> None:
    now = now_tz()
    for key in list(_pending):
        if slot_start(*key) <= now:
            del _pending[key]


def pending(b_date: date, hour: int) -> bool:
    _prune()
    return (b_date, hour) in _pending


def pop(b_date: date, hour: int) -> tuple[int, int, int | None] | None:
    return _pending.pop((b_date, hour), None)
