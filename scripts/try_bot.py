"""Talk to the bot offline: real dispatcher, handlers and database, fake Telegram.

    ./dev bot STEP...

Each run starts from the same synthetic data, so give the whole conversation at once:

    as:NAME       Switch person: member (default), leader, admin, newcomer, pending, banned.
    tap:LABEL     Press the newest inline button whose label contains LABEL.
    loc:in        Share a location inside the check-in area. loc:out is far away.
    job:NAME      Run a scheduled job now: reminders, geo, weekly_reset or expired_bans.
    anything else Send it as a message, e.g. /start or "🎵 Book a slot".

Example: ./dev bot /start "🎸 My bookings" as:admin /start "🛠 Admin"

The member has a booking right now (check-in stays open all hour) and a pending gift from
the leader, who leads Test Choir. Exits 1 if anything logs an error or a button is missing.
"""

import asyncio
import logging
import sys
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.client.session.base import BaseSession
from aiogram.methods import AnswerCallbackQuery, EditMessageReplyMarkup, TelegramMethod
from aiogram.types import (
    CallbackQuery,
    Chat,
    ChatInviteLink,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Location,
    Message,
    ReplyKeyboardMarkup,
    Update,
)
from aiogram.types import User as TgUser

from app.bootstrap import seed_runtime_config
from app.bot.constants.dates import WEEKDAYS
from app.bot.error_handler import track_callback_answer
from app.bot.main import build_dispatcher
from app.core.database import AsyncSessionLocal, dispose_engine
from app.models.admin import Admin
from app.models.booking import Booking
from app.models.club import Club, ClubLeader
from app.models.config_model import Config
from app.models.equipment_request import EquipmentRequest
from app.models.gift_offer import GiftOffer
from app.models.swap_offer import SwapOffer
from app.models.user import User
from app.models.weekly_slot import WeeklySlot
from app.services import scheduler_service
from app.services.time_service import now_tz

PEOPLE = {
    "member": TgUser(id=101, is_bot=False, first_name="Mia", username="mia_member"),
    "leader": TgUser(id=102, is_bot=False, first_name="Leo", username="leo_leader"),
    "admin": TgUser(id=103, is_bot=False, first_name="Ada", username="ada_admin"),
    "newcomer": TgUser(id=104, is_bot=False, first_name="Nik", username="nik_new"),
    "pending": TgUser(id=105, is_bot=False, first_name="Pat", username="pat_pending"),
    "banned": TgUser(id=106, is_bot=False, first_name="Bo", username="bo_banned"),
}
GROUPS = {-1001: "members group", -1002: "admin group", -1003: "access group"}
ROOM = (10.0, 20.0)
JOBS = {
    "reminders": scheduler_service.reminder_job,
    "geo": scheduler_service.geo_job,
    "weekly_reset": scheduler_service.weekly_reset_job,
    "expired_bans": scheduler_service.expired_bans_job,
}
SMOKE = [
    *[step for name in PEOPLE for step in (f"as:{name}", "/start")],
    *["as:member", "🎵 Book a slot", "🎸 My bookings", "📅 Schedule", "loc:in"],
    *["as:leader", "🎼 Club slots", "as:admin", "🛠 Admin", "/system_status"],
    *[f"job:{name}" for name in JOBS],
]


async def seed() -> None:
    now = now_tz()
    today, tomorrow = now.date(), now.date() + timedelta(days=1)
    async with AsyncSessionLocal() as db:
        await seed_runtime_config(db)
        await db.flush()
        for key, value in {
            "late_minutes": "60",  # Usually 11. An hour keeps check-in open.
            "weekly_limit": "6",
            "geo_radius": "70",
            **{f"working_hours_{day}": "9-22" for day in WEEKDAYS[:5]},
            **{f"working_hours_{day}": "9-23" for day in WEEKDAYS[5:]},
            "member_chat_id": "-1001",
            "member_topic_id": "7",
            "admin_chat_id": "-1002",
            "access_chat_id": "-1003",
            "geo_center_lat": str(ROOM[0]),
            "geo_center_lon": str(ROOM[1]),
        }.items():
            await db.merge(Config(key=key, value=value))

        users = {
            name: User(
                tg_user_id=person.id,
                tg_username=person.username,
                full_name=person.first_name,
                allowed=name in ("member", "leader", "admin"),
            )
            for name, person in PEOPLE.items()
            if name != "newcomer"
        }
        users["leader"].warnings = 2
        users["banned"].banned = True
        users["banned"].ban_reason = "Synthetic ban"
        users["banned"].banned_until = now + timedelta(days=7)
        # Added by an admin or the CSV sync, has not sent /start yet.
        users["placeholder"] = User(tg_username="pia_placeholder", full_name="Pia")
        club = Club(name="Test Choir")
        gift = Booking(user=users["leader"], date=tomorrow, hour=12)
        db.add_all([*users.values(), club, gift])
        await db.flush()
        db.add_all(
            [
                Admin(tg_user_id=103, tg_username="ada_admin"),
                ClubLeader(club_id=club.id, user_id=users["leader"].id),
                WeeklySlot(
                    weekday=tomorrow.weekday(),
                    hour=18,
                    group_name=club.name,
                    club_id=club.id,
                ),
                Booking(user_id=users["member"].id, date=today, hour=now.hour),
                Booking(
                    user_id=users["member"].id,
                    date=today - timedelta(days=7),
                    hour=15,
                    attendance_verified=True,
                    absence_reported=True,  # Attendance is settled.
                ),
                Booking(
                    user_id=users["leader"].id,
                    date=today - timedelta(days=7),
                    hour=16,
                    absence_reported=True,
                ),
                GiftOffer(
                    booking_id=gift.id,
                    giver_user_id=users["leader"].id,
                    recipient_user_id=users["member"].id,
                ),
                SwapOffer(
                    giver_user_id=users["leader"].id,
                    receiver_user_id=users["member"].id,
                    give_date=today - timedelta(days=7),
                    give_hour=16,
                    want_date=today - timedelta(days=7),
                    want_hour=15,
                ),
                EquipmentRequest(
                    requester_tg_user_id=102,
                    requester_username="leo_leader",
                    full_name="Leo",
                    club_name=club.name,
                    event_name="Spring concert",
                    venue="Atrium",
                    equipment_text="2 microphones",
                    needed_at_text="Tomorrow 18:00-20:00",
                    reason_text="Concert",
                ),
            ]
        )
        await db.commit()


class FakeTelegram(BaseSession):
    """Prints what the bot sends and answers the way Telegram would."""

    def __init__(self) -> None:
        super().__init__()
        self.ids = count(1)
        self.messages: list[Message] = []  # Newest last.

    async def close(self) -> None:
        pass

    async def stream_content(self, *args: Any, **kwargs: Any) -> AsyncGenerator[bytes]:
        raise NotImplementedError("File downloads are not simulated")
        yield b""

    async def make_request(
        self, bot: Bot, method: TelegramMethod[Any], timeout: int | None = None
    ) -> Any:
        name = type(method).__name__
        if isinstance(method, AnswerCallbackQuery):
            if method.text:
                print(f"  popup: {method.text}")
            return True

        chat_id: Any = getattr(method, "chat_id", None)
        where = GROUPS.get(chat_id) or next(
            (key for key, person in PEOPLE.items() if person.id == chat_id), chat_id
        )
        if name.startswith("Send") and method.__returning__ is Message:
            text = getattr(method, "text", None) or getattr(method, "caption", None)
            message = self.message(bot, chat_id, text or f"<{name}>", method)
            self.messages.append(message)
            self.show(f"bot to {where}", message, getattr(method, "reply_markup", None))
            return message
        if name in ("EditMessageText", "EditMessageReplyMarkup"):
            old = next(
                m
                for m in self.messages
                if (m.chat.id, m.message_id)
                == (chat_id, getattr(method, "message_id", None))
            )
            text = (
                old.text
                if isinstance(method, EditMessageReplyMarkup)
                else getattr(method, "text", None)
            )
            message = self.message(bot, chat_id, text or "", method, old.message_id)
            self.messages.remove(old)
            self.messages.append(message)
            self.show(f"bot edits for {where}", message, message.reply_markup)
            return message
        if name == "CreateChatInviteLink":
            print(f"  {name} for {where}")
            return ChatInviteLink(
                invite_link="https://t.me/+offline",
                creator=TgUser(id=bot.id, is_bot=True, first_name="Bot"),
                creates_join_request=False,
                is_primary=False,
                is_revoked=False,
            )
        if method.__returning__ is bool:
            print(f"  {name} for {where}")
            return True
        raise NotImplementedError(f"Add {name} to scripts/try_bot.py")

    def message(
        self, bot: Bot, chat_id: Any, text: str, method: Any, id: int | None = None
    ) -> Message:
        markup = getattr(method, "reply_markup", None)
        return Message(
            message_id=id or next(self.ids),
            date=datetime.now(UTC),
            chat=Chat(id=chat_id, type="supergroup" if chat_id < 0 else "private"),
            from_user=TgUser(id=bot.id, is_bot=True, first_name="Bot"),
            text=text,
            reply_markup=markup if isinstance(markup, InlineKeyboardMarkup) else None,
        ).as_(bot)

    def show(self, title: str, message: Message, markup: Any) -> None:
        print(f"  {title}:")
        for line in (message.text or "").splitlines():
            print(f"    {line}")
        rows: list[list[Any]] = []
        if isinstance(markup, InlineKeyboardMarkup):
            rows = [*markup.inline_keyboard]
        elif isinstance(markup, ReplyKeyboardMarkup):
            rows = [*markup.keyboard]
        for row in rows:
            print("    " + " ".join(f"[{button.text}]" for button in row))

    def find_button(
        self, person: TgUser, label: str
    ) -> tuple[Message, InlineKeyboardButton]:
        for message in reversed(self.messages):
            if message.chat.id not in (person.id, *GROUPS) or not message.reply_markup:
                continue
            for row in message.reply_markup.inline_keyboard:
                for button in row:
                    if label.lower() in button.text.lower():
                        return message, button
        raise SystemExit(f"No inline button contains {label!r}. See the output above.")


class ErrorCounter(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.count = 0

    def emit(self, record: logging.LogRecord) -> None:
        self.count += 1


async def play(
    step: str, person: TgUser, bot: Bot, dp: Dispatcher, telegram: FakeTelegram
) -> None:
    kind, _, value = step.partition(":")
    if kind == "job":
        await JOBS[value](bot)
        return
    if kind == "tap":
        message, button = telegram.find_button(person, value)
        query = CallbackQuery(
            id=str(next(telegram.ids)),
            from_user=person,
            chat_instance="offline",
            message=message,
            data=button.callback_data,
        )
        update = Update(update_id=next(telegram.ids), callback_query=query)
    else:
        location = None
        if kind == "loc":
            latitude = ROOM[0] if value == "in" else ROOM[0] + 1
            location = Location(latitude=latitude, longitude=ROOM[1])
        message = Message(
            message_id=next(telegram.ids),
            date=datetime.now(UTC),
            chat=Chat(id=person.id, type="private"),
            from_user=person,
            text=None if location else step,
            location=location,
        )
        update = Update(update_id=next(telegram.ids), message=message)
    await dp.feed_update(bot, update)


async def run(steps: list[str]) -> int:
    errors = ErrorCounter()
    logging.getLogger().addHandler(errors)
    logging.getLogger().setLevel(logging.WARNING)
    telegram = FakeTelegram()
    bot = Bot("42:offline", session=telegram)
    bot.session.middleware.register(track_callback_answer)
    dp = build_dispatcher()
    name = "member"
    try:
        await seed()
        for step in steps:
            if step.startswith("as:"):
                name = step.removeprefix("as:")
                continue
            print(f"\n{name}> {step}")
            await play(step, PEOPLE[name], bot, dp, telegram)
    finally:
        await dispose_engine()
    if errors.count:
        print(f"\n{errors.count} error(s) logged, see above.", file=sys.stderr)
    return 1 if errors.count else 0


def main() -> int:
    steps = sys.argv[1:]
    if not steps or steps == ["--help"]:
        print(__doc__)
        return 0
    if steps == ["--smoke"]:
        steps = SMOKE
    for step in steps:
        kind, _, value = step.partition(":")
        options = {"as": PEOPLE, "job": JOBS, "loc": ("in", "out")}.get(kind)
        if options is not None and value not in options:
            print(f"{step}: choose from {', '.join(options)}", file=sys.stderr)
            return 2
    return asyncio.run(run(steps))


if __name__ == "__main__":
    sys.exit(main())
