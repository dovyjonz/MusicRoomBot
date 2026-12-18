# app/bot/handlers/admin_shared.py
from secrets import token_hex

from aiogram import types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from sqlalchemy import func, select

from app.bot.constants.dates import WEEKDAYS
from app.bot.keyboards.admin_inline_kb import (
    admin_bookings_kb,
    admin_bulk_kb,
    admin_clubs_kb,
    admin_config_kb,
    admin_home_kb,
    admin_system_kb,
    admin_user_actions_kb,
    admin_users_kb,
    admin_weekly_kb,
)
from app.bot.markdown import MARKDOWN_PARSE_MODE
from app.bot.ui import edit_or_answer, safe_answer_callback
from app.core.database import AsyncSessionLocal
from app.models.booking import Booking
from app.models.user import User
from app.services.admin_service import is_admin
from app.services.time_service import now_tz, slot_start, today_tz
from app.services.user_service import find_user_by_username, list_users
from app.services.warning_service import format_effective_unban_at

USERS_PER_PAGE = 30
LEGACY_MENU_TEXT = "This menu is outdated. Please reopen Users."

CONFIG_INT_BOUNDS = {
    "late_minutes": (1, 59),
    "slot_length": (15, 240),
    "weekly_limit": (1, 50),
    "reminder_hours": (0, 24),
}
CONFIG_FLOAT_BOUNDS = {
    "geo_radius": (10.0, 10000.0),
    "geo_center_lat": (-90.0, 90.0),
    "geo_center_lon": (-180.0, 180.0),
}


class BulkStates(StatesGroup):
    waiting_csv = State()


class AdminInputStates(StatesGroup):
    waiting_username = State()
    waiting_reason = State()
    waiting_full_name = State()
    waiting_custom_value = State()
    waiting_equipment_request_value = State()
    waiting_rules = State()
    waiting_geocenter = State()
    waiting_working_hours = State()
    waiting_weekly_group = State()
    waiting_booking_username = State()
    waiting_club_name = State()
    waiting_club_leader_username = State()


def parse_user_id(value: str) -> int | None:
    try:
        user_id = int(value)
    except ValueError:
        return None
    return user_id if 1 <= user_id <= 2_147_483_647 else None


async def save_admin_preview(state: FSMContext, prefix: str, **draft) -> str:
    confirm_data = f"{prefix}_{token_hex(8)}"
    await state.set_data({"admin_confirm_data": confirm_data, **draft})
    await state.set_state(None)
    return confirm_data


async def consume_admin_preview(callback: types.CallbackQuery, state: FSMContext):
    draft = await state.get_data()
    if (
        not callback.data
        or draft.get("admin_confirm_data") != callback.data
        or await state.get_state() is not None
    ):
        await callback.answer(
            "This preview is outdated. Please start again.", show_alert=True
        )
        return None
    await state.clear()
    await safe_answer_callback(callback)
    return draft


async def check_admin_and_reply(message: types.Message) -> bool:
    if message.from_user is None:
        return False
    async with AsyncSessionLocal() as db:
        is_admin_user = await is_admin(db, message.from_user.id)

    if not is_admin_user:
        await message.answer("You do not have permission to use this command.")
        return False

    return True


async def check_admin_callback(callback: types.CallbackQuery) -> bool:
    async with AsyncSessionLocal() as db:
        allowed = await is_admin(db, callback.from_user.id)
    if not allowed:
        await callback.answer("Admin only.", show_alert=True)
        return False
    return True


async def is_admin_by_tg_id(tg_user_id: int) -> bool:
    async with AsyncSessionLocal() as db:
        return await is_admin(db, tg_user_id)


def extract_username(text: str) -> str | None:
    parts = text.split()
    if len(parts) < 2:
        return None
    return parts[1].lstrip("@").lower()


def canon_username(raw: str | None) -> str | None:
    if raw is None:
        return None
    value = raw.strip().lstrip("@").strip()
    return value.lower() or None


def parse_username_and_optional_name(text: str) -> tuple[str | None, str | None]:
    parts = (text or "").split(maxsplit=2)
    if len(parts) < 2:
        return (None, None)

    username = canon_username(parts[1])
    if not username:
        return (None, None)

    full_name = None
    if len(parts) >= 3:
        value = parts[2].strip()
        if value:
            full_name = value

    return (username, full_name)


def parse_username_input_and_optional_name(text: str) -> tuple[str | None, str | None]:
    parts = (text or "").strip().split(maxsplit=1)
    if not parts:
        return (None, None)

    username = canon_username(parts[0])
    if not username:
        return (None, None)

    full_name = None
    if len(parts) == 2:
        value = parts[1].strip()
        if value:
            full_name = value

    return (username, full_name)


async def get_user_by_username(db, username: str) -> User | None:
    from app.services.admin_user_commands import AmbiguousUsernameError

    lookup = await find_user_by_username(db, username)
    if lookup.status == "ambiguous":
        raise AmbiguousUsernameError("ambiguous_username")
    return lookup.user


def user_display_name(user: User | None, fallback: str = "user") -> str:
    if user is None:
        return fallback
    if user.tg_username:
        return f"@{user.tg_username}"
    return user.full_name or f"id={user.id}"


async def find_users_by_full_name(db, query: str) -> list[User]:
    value = (query or "").strip()
    if not value:
        return []

    return list(
        (
            await db.execute(
                select(User)
                .where(User.full_name.is_not(None))
                .where(func.lower(User.full_name).contains(value.lower()))
                .order_by(
                    func.lower(func.coalesce(User.full_name, "")),
                    func.lower(func.coalesce(User.tg_username, "")),
                    User.id,
                )
            )
        ).scalars()
    )


async def render_admin_home(target: types.Message | types.CallbackQuery):
    return await edit_or_answer(
        target,
        "Admin\n\nChoose an area.",
        reply_markup=admin_home_kb(),
    )


async def render_users_menu(target: types.Message | types.CallbackQuery):
    return await edit_or_answer(
        target,
        "Users\n\nChoose an action.",
        reply_markup=admin_users_kb(),
    )


async def render_bookings_menu(target: types.Message | types.CallbackQuery):
    return await edit_or_answer(
        target,
        "Bookings\n\nChoose an action.",
        reply_markup=admin_bookings_kb(),
    )


async def render_clubs_menu(target: types.Message | types.CallbackQuery):
    return await edit_or_answer(
        target,
        "Clubs\n\nCreate clubs, assign leaders, and attach weekly slots.",
        reply_markup=admin_clubs_kb(),
    )


async def render_weekly_menu(target: types.Message | types.CallbackQuery):
    return await edit_or_answer(
        target,
        "Weekly slots\n\nChoose an action.",
        reply_markup=admin_weekly_kb(),
    )


async def render_config_menu(target: types.Message | types.CallbackQuery):
    return await edit_or_answer(
        target,
        "Config\n\nChoose a setting.",
        reply_markup=admin_config_kb(),
    )


async def render_system_menu(target: types.Message | types.CallbackQuery):
    return await edit_or_answer(
        target,
        "System\n\nChoose an action.",
        reply_markup=admin_system_kb(),
    )


async def render_bulk_menu(target: types.Message | types.CallbackQuery):
    return await edit_or_answer(
        target,
        "Bulk sync\n\nUpload the latest members CSV to update access.",
        reply_markup=admin_bulk_kb(),
    )


async def render_user_summary(target: types.Message | types.CallbackQuery, user: User):
    today = today_tz()
    now = now_tz()
    async with AsyncSessionLocal() as db:
        upcoming = (
            (
                await db.execute(
                    select(Booking)
                    .where(Booking.user_id == user.id, Booking.date >= today)
                    .order_by(Booking.date, Booking.hour)
                )
            )
            .scalars()
            .all()
        )
    next_booking = next(
        (
            booking
            for booking in upcoming
            if slot_start(booking.date, booking.hour) > now
        ),
        None,
    )

    next_text = (
        f"{WEEKDAYS[next_booking.date.weekday()]}, {next_booking.date} at {next_booking.hour:02d}:00"
        if next_booking
        else "None"
    )

    return await edit_or_answer(
        target,
        (
            "User\n\n"
            f"Username: @{user.tg_username or '-'}\n"
            f"Full name: {user.full_name or '-'}\n"
            f"Access: {'allowed' if user.allowed else 'not allowed'}\n"
            f"Banned: {'yes' if user.banned else 'no'}\n"
            f"Ban count: {user.ban_count or 0}\n"
            f"Banned until: {format_effective_unban_at(user.banned_until) if user.banned_until else '-'}\n"
            f"Warnings: {user.warnings or 0}/3\n"
            f"Next booking: {next_text}"
        ),
        reply_markup=admin_user_actions_kb(
            user.id,
            banned=bool(user.banned),
            allowed=bool(user.allowed),
        ),
    )


async def prompt_for_text(
    callback: types.CallbackQuery,
    state: FSMContext,
    *,
    action: str,
    prompt: str,
    next_state: State,
    reply_markup,
    extra: dict | None = None,
):
    await state.set_state(next_state)
    payload = {"admin_action": action}
    if extra:
        payload.update(extra)
    await state.update_data(**payload)
    return await edit_or_answer(
        callback,
        prompt,
        reply_markup=reply_markup,
        parse_mode=MARKDOWN_PARSE_MODE,
    )


def user_list_kb(page: int, total_pages: int):
    kb = InlineKeyboardBuilder()
    if page > 1:
        kb.button(text="« Prev", callback_data=f"userlist_prev_{page - 1}")
    if page < total_pages:
        kb.button(text="Next »", callback_data=f"userlist_next_{page + 1}")
    kb.button(text="Close", callback_data="userlist_close")
    kb.adjust(3)
    return kb.as_markup()


def format_user_page(users, page: int):
    start = (page - 1) * USERS_PER_PAGE
    end = start + USERS_PER_PAGE
    chunk = users[start:end]
    lines = [f"Users (page {page}/{(len(users) - 1) // USERS_PER_PAGE + 1}):\n"]
    for user in chunk:
        uname = (
            f"@{str(user.tg_username)[:32]}" if user.tg_username else "(no username)"
        )
        fname = str(user.full_name or "(no name)")[:48]
        lines.append(f"- {fname} {uname} - allowed={user.allowed}")
    return "\n".join(lines)


def split_message_chunks(text: str, limit: int = 4000) -> list[str]:
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        if len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            for start in range(0, len(line), limit):
                chunks.append(line[start : start + limit])
            continue
        if len(current) + len(line) > limit:
            chunks.append(current)
            current = ""
        current += line
    if current:
        chunks.append(current)
    return chunks or [text[:limit]]


async def render_user_page(target: types.CallbackQuery, page: int) -> None:
    async with AsyncSessionLocal() as db:
        users = await list_users(db)
    total_pages = (len(users) - 1) // USERS_PER_PAGE + 1 if users else 1
    page = max(1, min(page, total_pages))
    await target.message.edit_text(
        format_user_page(users, page) if users else "Users\n\nNo users found.",
        reply_markup=user_list_kb(page, total_pages),
    )
