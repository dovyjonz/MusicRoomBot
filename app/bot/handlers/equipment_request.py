# app/bot/handlers/equipment_request.py
from __future__ import annotations

import asyncio
import logging
import weakref
from datetime import datetime
from typing import Any

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

from app.bot.handlers.equipment_request_messages import (
    EQUIPMENT_REQUEST_RULES_TEXT,
    MISSING_FULL_NAME_TEXT,
    approved_requests_hub_text,
    build_confirmation_text,
    cleared_ranges_text,
    edit_ranges_text,
)
from app.bot.handlers.equipment_request_ranges import (
    equipment_picker_hours,
    parse_state_range,
    parsed_state_ranges,
    range_summary_from_state,
    ranges_needed_at_text,
    render_range_end_day_picker,
    render_range_end_hour_picker,
    render_range_start_day_picker,
    render_range_start_hour_picker,
    render_range_step,
    render_range_summary,
    serialize_range,
    state_ranges,
)
from app.bot.keyboards.inline_kb import (
    equipment_request_admin_review_kb,
    equipment_request_cancel_kb,
    equipment_request_confirmation_kb,
    equipment_request_detail_kb,
    equipment_request_edit_fields_kb,
    equipment_request_hub_kb,
    equipment_request_rules_agreement_kb,
)
from app.bot.ui import (
    edit_or_answer,
    get_main_menu_kb,
    safe_answer_callback,
)
from app.core.database import AsyncSessionLocal
from app.services.admin_service import is_admin
from app.services.config_runtime import get_runtime_config
from app.services.equipment_request_service import (
    EquipmentRequestReloadError,
    check_equipment_ranges_overlap,
    create_equipment_request,
    get_future_approved_equipment_requests,
    get_future_approved_request,
    record_equipment_request_review_message,
    render_admin_equipment_request_detail,
    render_equipment_request_review,
    render_requester_equipment_request_detail,
)
from app.services.time_service import now_tz
from app.services.user_service import get_user_by_tg_id

log = logging.getLogger(__name__)
router = Router()
EDIT_FIELD_CALLBACK_PREFIX = "equip_edit_field_"
EQUIPMENT_ACCESS_DENIED_TEXT = "⛔ You do not have access to equipment requests."
EQUIPMENT_PAST_RANGE_TEXT = (
    "⚠️ One or more requested time ranges are in the past. Please edit the time ranges."
)
EQUIPMENT_SAVE_FAILED_TEXT = (
    "⚠️ Could not save your request. Your draft was kept. Please try again."
)
EQUIPMENT_EXPIRED_TEXT = "This menu expired. Please reopen Equipment requests."

_SUBMIT_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[int, asyncio.Lock]
] = weakref.WeakKeyDictionary()

FIELD_PROMPTS = {
    "club_name": {
        "label": "Club name",
        "prompt": "Send the club name.",
    },
    "event_name": {
        "label": "Event name",
        "prompt": "Send the event name.",
    },
    "venue": {
        "label": "Venue",
        "prompt": "Send the venue.",
    },
    "equipment_text": {
        "label": "Equipment list",
        "prompt": "Send the equipment list.",
    },
    "needed_at_text": {
        "label": "Time ranges",
        "prompt": "Add one or more start/end time ranges.",
    },
    "reason_text": {
        "label": "Why exactly this time and equipment?",
        "prompt": "Explain why exactly this time and equipment are needed.",
    },
    "comments": {
        "label": "Comments",
        "prompt": "Send any comments, or - to skip.",
    },
}


class EquipmentRequestStates(StatesGroup):
    waiting_club_name = State()
    waiting_event_name = State()
    waiting_venue = State()
    waiting_equipment_text = State()
    waiting_needed_at_text = State()
    waiting_reason_text = State()
    waiting_comments = State()
    waiting_edit_value = State()


STATE_BY_FIELD = {
    "club_name": EquipmentRequestStates.waiting_club_name,
    "event_name": EquipmentRequestStates.waiting_event_name,
    "venue": EquipmentRequestStates.waiting_venue,
    "equipment_text": EquipmentRequestStates.waiting_equipment_text,
    "needed_at_text": EquipmentRequestStates.waiting_needed_at_text,
    "reason_text": EquipmentRequestStates.waiting_reason_text,
    "comments": EquipmentRequestStates.waiting_comments,
}

CREATE_FLOW = (
    "club_name",
    "event_name",
    "venue",
    "equipment_text",
    "needed_at_text",
    "reason_text",
    "comments",
)

REQUIRED_DRAFT_FIELDS = (
    "full_name",
    "club_name",
    "event_name",
    "venue",
    "equipment_text",
    "ranges",
    "reason_text",
)


def _field_label(field_name: str) -> str:
    return FIELD_PROMPTS[field_name]["label"]


def _field_prompt(field_name: str) -> str:
    return FIELD_PROMPTS[field_name]["prompt"]


def _creation_prompt(field_name: str) -> str:
    step_number = CREATE_FLOW.index(field_name) + 1
    return (
        f"*Step {step_number} of {len(CREATE_FLOW)}*\n\n📝 {_field_prompt(field_name)}"
    )


def _requester_editable_fields() -> list[tuple[str, str]]:
    return [(field_name, _field_label(field_name)) for field_name in CREATE_FLOW]


def _has_valid_equipment_request_draft(data: dict[str, Any]) -> bool:
    for field_name in REQUIRED_DRAFT_FIELDS:
        if field_name == "ranges":
            if not state_ranges(data):
                return False
            continue
        value = data.get(field_name)
        if value is None:
            return False
        if not str(value).strip():
            return False
    return True


def _has_range_draft_data(data: dict[str, Any]) -> bool:
    if not data:
        return False
    if data.get("full_name") or data.get("requester_tg_user_id"):
        return True
    if state_ranges(data):
        return True
    return bool(
        data.get("pending_range_start") or isinstance(data.get("previous_ranges"), list)
    )


async def _equipment_access_status(db, tg_user_id: int) -> tuple[str, Any | None]:
    user = await get_user_by_tg_id(db, tg_user_id)
    if user is None:
        return ("unregistered", None)
    if (user.allowed and not user.banned) or await is_admin(db, tg_user_id):
        return ("allowed", user)
    if user.banned:
        return ("banned", user)
    return ("pending", user)


def _equipment_access_text(status: str) -> str:
    if status == "unregistered":
        return "Send /start to register first."
    return EQUIPMENT_ACCESS_DENIED_TEXT


def _submit_lock(tg_user_id: int) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _SUBMIT_LOCKS.setdefault(loop, {})
    lock = locks.get(tg_user_id)
    if lock is None:
        lock = asyncio.Lock()
        locks[tg_user_id] = lock
    return lock


async def _guard_range_callback(
    callback: types.CallbackQuery, state: FSMContext
) -> bool:
    data = await state.get_data()
    if _has_range_draft_data(data):
        return False
    await state.clear()
    await callback.message.answer("⚠️ Equipment request draft not found.")
    return True


async def _strip_submit_keyboard(message) -> None:
    edit_reply_markup = getattr(message, "edit_reply_markup", None)
    if edit_reply_markup is None:
        return
    try:
        await edit_reply_markup(reply_markup=None)
    except Exception:
        return


def build_equipment_request_confirmation_text(data: dict[str, Any]) -> str:
    return build_confirmation_text(data, range_summary_from_state(data))


def _edit_prompt(field_name: str) -> str:
    return f"📝 {_field_prompt(field_name)}"


def _normalize_input(field_name: str, raw_text: str | None) -> str | None:
    text = (raw_text or "").strip()
    if field_name == "comments":
        if text in {"", "-"}:
            return None
        return text
    if not text:
        raise ValueError("This field cannot be empty.")
    return text


async def _render_prompt_message(
    source: Any,
    state: FSMContext,
    text: str,
    *,
    reply_markup=None,
    parse_mode: str | None = None,
):
    return await source.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)


async def _render_equipment_hub(target):
    async with AsyncSessionLocal() as db:
        requests = await get_future_approved_equipment_requests(db)
    text = approved_requests_hub_text(has_requests=bool(requests))
    return await edit_or_answer(
        target,
        text,
        reply_markup=equipment_request_hub_kb(requests),
        parse_mode="Markdown",
    )


async def _start_equipment_request_wizard(
    callback: types.CallbackQuery, state: FSMContext
) -> Any:
    async with AsyncSessionLocal() as db:
        user = await get_user_by_tg_id(db, callback.from_user.id)
        if not user:
            return await callback.message.answer("Send /start to register first.")
        if not user.full_name or not user.full_name.strip():
            return await callback.message.answer(
                MISSING_FULL_NAME_TEXT,
                reply_markup=await get_main_menu_kb(db, callback.from_user.id),
            )

    await state.update_data(
        requester_tg_user_id=callback.from_user.id,
        requester_username=callback.from_user.username,
        full_name=user.full_name.strip(),
        club_name=None,
        event_name=None,
        venue=None,
        equipment_text=None,
        ranges=[],
        needed_at_text=None,
        reason_text=None,
        comments=None,
        pending_range_start=None,
    )
    await state.set_state(EquipmentRequestStates.waiting_club_name)
    return await callback.message.answer(
        _creation_prompt("club_name"),
        reply_markup=equipment_request_cancel_kb(),
        parse_mode="Markdown",
    )


async def _enter_range_flow(target, state: FSMContext, *, reset_existing: bool) -> None:
    data = await state.get_data()
    await state.set_state(EquipmentRequestStates.waiting_needed_at_text)
    updates: dict[str, Any] = {"pending_range_start": None}
    if reset_existing:
        existing_ranges = data.get("ranges")
        updates["previous_ranges"] = (
            list(existing_ranges) if isinstance(existing_ranges, list) else []
        )
        updates["previous_needed_at_text"] = data.get("needed_at_text")
        updates["ranges"] = []
        updates["needed_at_text"] = None
    await state.update_data(updates)
    if reset_existing and data.get("edit_field_name") == "needed_at_text":
        await render_range_step(
            target,
            edit_ranges_text(),
            reply_markup=equipment_request_cancel_kb(),
        )
    await render_range_start_day_picker(target)


async def _finalize_ranges_and_continue(target, state: FSMContext) -> None:
    data = await state.get_data()
    if data.get("edit_field_name") == "needed_at_text":
        await state.update_data(
            edit_field_name=None,
            previous_ranges=None,
            previous_needed_at_text=None,
            pending_range_start=None,
        )
        await state.set_state(None)
        updated = await state.get_data()
        await target.answer(
            build_equipment_request_confirmation_text(updated),
            reply_markup=equipment_request_confirmation_kb(),
            parse_mode="Markdown",
        )
        return
    await state.set_state(EquipmentRequestStates.waiting_reason_text)
    await target.answer(
        _creation_prompt("reason_text"),
        reply_markup=equipment_request_cancel_kb(),
        parse_mode="Markdown",
    )


async def _advance_wizard(
    message: types.Message, state: FSMContext, field_name: str
) -> None:
    try:
        value = _normalize_input(field_name, message.text)
    except ValueError as exc:
        await _render_prompt_message(
            message, state, str(exc), reply_markup=equipment_request_cancel_kb()
        )
        return
    await state.update_data({field_name: value})

    current_index = CREATE_FLOW.index(field_name)
    next_index = current_index + 1
    if next_index >= len(CREATE_FLOW):
        await state.set_state(None)
        data = await state.get_data()
        await _render_prompt_message(
            message,
            state,
            build_equipment_request_confirmation_text(data),
            reply_markup=equipment_request_confirmation_kb(),
            parse_mode="Markdown",
        )
        return

    next_field = CREATE_FLOW[next_index]
    await state.set_state(STATE_BY_FIELD[next_field])
    if next_field == "needed_at_text":
        await _enter_range_flow(message, state, reset_existing=False)
        return
    await _render_prompt_message(
        message,
        state,
        _creation_prompt(next_field),
        reply_markup=equipment_request_cancel_kb(),
        parse_mode="Markdown",
    )


@router.message(F.text == "🎤 Equipment")
async def start_equipment_request(message: types.Message, state: FSMContext):
    async with AsyncSessionLocal() as db:
        status, _user = await _equipment_access_status(db, message.from_user.id)
    if status != "allowed":
        return await message.answer(_equipment_access_text(status))
    await state.clear()
    return await _render_equipment_hub(message)


@router.callback_query(F.data == "equip_home")
async def equipment_request_home(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    async with AsyncSessionLocal() as db:
        status, _user = await _equipment_access_status(db, callback.from_user.id)
    if status != "allowed":
        return await edit_or_answer(callback, _equipment_access_text(status))
    await state.clear()
    return await _render_equipment_hub(callback)


@router.callback_query(F.data == "equip_new")
async def equipment_request_new(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    await state.clear()
    return await callback.message.answer(
        EQUIPMENT_REQUEST_RULES_TEXT,
        reply_markup=equipment_request_rules_agreement_kb(),
        parse_mode="Markdown",
    )


@router.callback_query(F.data == "equip_rules_agree")
async def equipment_request_rules_agree(
    callback: types.CallbackQuery, state: FSMContext
) -> Any:
    await safe_answer_callback(callback)
    async with AsyncSessionLocal() as db:
        status, _user = await _equipment_access_status(db, callback.from_user.id)
    if status != "allowed":
        return await edit_or_answer(callback, _equipment_access_text(status))
    await state.clear()
    return await _start_equipment_request_wizard(callback, state)


@router.message(
    EquipmentRequestStates.waiting_club_name, F.text, ~F.text.startswith("/")
)
async def equipment_request_club_name_input(message: types.Message, state: FSMContext):
    return await _advance_wizard(message, state, "club_name")


@router.message(
    EquipmentRequestStates.waiting_event_name, F.text, ~F.text.startswith("/")
)
async def equipment_request_event_name_input(message: types.Message, state: FSMContext):
    return await _advance_wizard(message, state, "event_name")


@router.message(EquipmentRequestStates.waiting_venue, F.text, ~F.text.startswith("/"))
async def equipment_request_venue_input(message: types.Message, state: FSMContext):
    return await _advance_wizard(message, state, "venue")


@router.message(
    EquipmentRequestStates.waiting_equipment_text, F.text, ~F.text.startswith("/")
)
async def equipment_request_equipment_input(message: types.Message, state: FSMContext):
    return await _advance_wizard(message, state, "equipment_text")


@router.message(
    EquipmentRequestStates.waiting_needed_at_text, F.text, ~F.text.startswith("/")
)
async def equipment_request_needed_at_input(message: types.Message, state: FSMContext):
    return await message.answer(
        "Use the picker buttons to choose start and end ranges."
    )


@router.message(
    EquipmentRequestStates.waiting_reason_text, F.text, ~F.text.startswith("/")
)
async def equipment_request_reason_input(message: types.Message, state: FSMContext):
    return await _advance_wizard(message, state, "reason_text")


@router.message(
    EquipmentRequestStates.waiting_comments, F.text, ~F.text.startswith("/")
)
async def equipment_request_comments_input(message: types.Message, state: FSMContext):
    return await _advance_wizard(message, state, "comments")


@router.callback_query(F.data == "equip_rngback_startdays")
async def equipment_request_range_back_start_days(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    return await render_range_start_day_picker(callback)


@router.callback_query(F.data == "equip_rngback_prev")
async def equipment_request_range_back_previous(
    callback: types.CallbackQuery, state: FSMContext
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    data = await state.get_data()
    if data.get("edit_field_name") == "needed_at_text":
        await state.update_data(
            pending_range_start=None,
            edit_field_name=None,
            ranges=data.get("previous_ranges") or [],
            needed_at_text=data.get("previous_needed_at_text"),
            previous_ranges=None,
            previous_needed_at_text=None,
        )
        await state.set_state(None)
        return await edit_or_answer(
            callback,
            "✏️ Pick a field to edit.",
            reply_markup=equipment_request_edit_fields_kb(_requester_editable_fields()),
        )

    await state.update_data(
        ranges=[],
        needed_at_text=None,
        pending_range_start=None,
    )
    await state.set_state(EquipmentRequestStates.waiting_equipment_text)
    return await edit_or_answer(
        callback,
        cleared_ranges_text(_creation_prompt("equipment_text")),
        reply_markup=equipment_request_cancel_kb(),
        parse_mode="Markdown",
    )


@router.callback_query(F.data == "equip_rngback_summary")
async def equipment_request_range_back_summary(
    callback: types.CallbackQuery, state: FSMContext
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    data = await state.get_data()
    ranges = state_ranges(data)
    if not ranges:
        return await render_range_start_day_picker(callback)

    last_range = ranges[-1]
    try:
        start_at = datetime.fromisoformat(last_range["start_at"])
        end_at = datetime.fromisoformat(last_range["end_at"])
    except (KeyError, ValueError):
        return await callback.message.answer(EQUIPMENT_EXPIRED_TEXT)
    end_date = end_at.date()
    end_hours = equipment_picker_hours(end_date)
    if end_date == start_at.date():
        end_hours = [hour for hour in end_hours if hour > start_at.hour]
    if not end_hours:
        return await callback.message.answer("⚠️ No valid end hours left for that date.")
    remaining_ranges = ranges[:-1]
    await state.update_data(
        ranges=remaining_ranges,
        needed_at_text=ranges_needed_at_text(remaining_ranges),
        pending_range_start=start_at.isoformat(),
    )
    return await render_range_end_hour_picker(callback, start_at, end_date)


@router.callback_query(F.data.startswith("equip_rngback_starthour_"))
async def equipment_request_range_back_start_hour(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    try:
        _, _, _, date_str, hour_str = callback.data.split("_")
        target_date = datetime.fromisoformat(date_str).date()
        int(hour_str)
    except (ValueError, IndexError):
        return await callback.message.answer(EQUIPMENT_EXPIRED_TEXT)
    return await render_range_start_hour_picker(callback, target_date)


@router.callback_query(F.data == "equip_rngback_enddays")
async def equipment_request_range_back_end_days(
    callback: types.CallbackQuery, state: FSMContext
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    data = await state.get_data()
    pending_start = data.get("pending_range_start")
    if not isinstance(pending_start, str):
        return await render_range_start_day_picker(callback)
    try:
        start_at = datetime.fromisoformat(pending_start)
    except ValueError:
        return await render_range_start_day_picker(callback)
    return await render_range_end_day_picker(callback, start_at)


@router.callback_query(F.data.startswith("equip_rngstartday_"))
async def equipment_request_pick_range_start_day(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    try:
        target_date = datetime.fromisoformat(
            callback.data.removeprefix("equip_rngstartday_")
        ).date()
    except ValueError:
        return await callback.message.answer(EQUIPMENT_EXPIRED_TEXT)
    return await render_range_start_hour_picker(callback, target_date)


@router.callback_query(F.data.startswith("equip_rngstarthour_"))
async def equipment_request_pick_range_start_hour(
    callback: types.CallbackQuery, state: FSMContext
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    try:
        _, _, date_str, hour_str = callback.data.split("_")
        hour = int(hour_str)
        if not 0 <= hour <= 23:
            raise ValueError("invalid hour")
        start_at = datetime.fromisoformat(f"{date_str}T{hour:02d}:00:00").replace(
            tzinfo=now_tz().tzinfo
        )
    except (ValueError, IndexError):
        return await callback.message.answer(EQUIPMENT_EXPIRED_TEXT)
    await state.update_data(pending_range_start=start_at.isoformat())
    return await render_range_end_day_picker(callback, start_at)


@router.callback_query(F.data.startswith("equip_rngendday_"))
async def equipment_request_pick_range_end_day(
    callback: types.CallbackQuery, state: FSMContext
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    data = await state.get_data()
    pending_start = data.get("pending_range_start")
    if not isinstance(pending_start, str):
        return await render_range_start_day_picker(callback)
    try:
        start_at = datetime.fromisoformat(pending_start)
        target_date = datetime.fromisoformat(
            callback.data.removeprefix("equip_rngendday_")
        ).date()
    except ValueError:
        return await render_range_start_day_picker(callback)
    return await render_range_end_hour_picker(callback, start_at, target_date)


@router.callback_query(F.data.startswith("equip_rngendhour_"))
async def equipment_request_pick_range_end_hour(
    callback: types.CallbackQuery, state: FSMContext
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    data = await state.get_data()
    pending_start = data.get("pending_range_start")
    if not isinstance(pending_start, str):
        return await render_range_start_day_picker(callback)
    try:
        start_at = datetime.fromisoformat(pending_start)
        _, _, date_str, hour_str = callback.data.split("_")
        hour = int(hour_str)
        if not 0 <= hour <= 23:
            raise ValueError("invalid hour")
        end_at = datetime.fromisoformat(f"{date_str}T{hour:02d}:00:00").replace(
            tzinfo=now_tz().tzinfo
        )
    except (ValueError, IndexError):
        return await render_range_start_day_picker(callback)
    if end_at <= start_at:
        return await callback.message.answer("⚠️ End must be after start.")

    ranges = state_ranges(data)
    new_range = serialize_range(start_at, end_at)

    # Check for overlap with existing ranges
    try:
        check_equipment_ranges_overlap(
            [parse_state_range(r) for r in ranges] + [parse_state_range(new_range)]
        )
    except ValueError as exc:
        return await callback.message.answer(f"⚠️ {str(exc)}")

    ranges.append(new_range)
    await state.update_data(
        ranges=ranges,
        needed_at_text=ranges_needed_at_text(ranges),
        pending_range_start=None,
    )
    return await render_range_summary(callback, state)


@router.callback_query(F.data == "equip_ranges_add")
async def equipment_request_add_another_range(
    callback: types.CallbackQuery, state: FSMContext
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    await _enter_range_flow(callback, state, reset_existing=False)


@router.callback_query(F.data == "equip_ranges_done")
async def equipment_request_ranges_done(
    callback: types.CallbackQuery, state: FSMContext
):
    await safe_answer_callback(callback)
    if await _guard_range_callback(callback, state):
        return None
    data = await state.get_data()
    if not state_ranges(data):
        return await callback.message.answer("⚠️ Add at least one time range.")
    return await _finalize_ranges_and_continue(callback.message, state)


@router.callback_query(F.data == "equip_edit_details")
async def equipment_request_edit_details(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    await safe_answer_callback(callback)
    data = await state.get_data()
    if not _has_valid_equipment_request_draft(data):
        await state.clear()
        await callback.message.answer("⚠️ Equipment request draft not found.")
        return None

    return await callback.message.answer(
        "✏️ Pick a field to edit.",
        reply_markup=equipment_request_edit_fields_kb(_requester_editable_fields()),
    )


@router.callback_query(F.data.startswith(EDIT_FIELD_CALLBACK_PREFIX))
async def equipment_request_pick_edit_field(
    callback: types.CallbackQuery,
    state: FSMContext,
):
    await safe_answer_callback(callback)
    data = await state.get_data()
    field_name = callback.data[len(EDIT_FIELD_CALLBACK_PREFIX) :]
    if field_name not in FIELD_PROMPTS:
        return await callback.message.answer("⚠️ Unknown field.")
    if not _has_valid_equipment_request_draft(data):
        await state.clear()
        await callback.message.answer("⚠️ Equipment request draft not found.")
        return None

    await state.update_data(edit_field_name=field_name)
    if field_name == "needed_at_text":
        await _enter_range_flow(callback, state, reset_existing=True)
        return None

    await state.set_state(EquipmentRequestStates.waiting_edit_value)
    return await callback.message.answer(
        _edit_prompt(field_name),
        reply_markup=equipment_request_cancel_kb(),
        parse_mode="Markdown",
    )


@router.callback_query(F.data.startswith("equip_view_"))
async def equipment_request_view(callback: types.CallbackQuery):
    await safe_answer_callback(callback)
    async with AsyncSessionLocal() as db:
        status, _user = await _equipment_access_status(db, callback.from_user.id)
        if status != "allowed":
            return await edit_or_answer(callback, _equipment_access_text(status))
        try:
            request_id = int(callback.data.rsplit("_", 1)[1])
        except (AttributeError, ValueError):
            return await edit_or_answer(callback, EQUIPMENT_EXPIRED_TEXT)
        request = await get_future_approved_request(db, request_id=request_id)
        if not request:
            return await edit_or_answer(callback, "Equipment request not found.")
        can_edit = await is_admin(db, callback.from_user.id)
    return await edit_or_answer(
        callback,
        render_admin_equipment_request_detail(request)
        if can_edit
        else render_requester_equipment_request_detail(request),
        reply_markup=equipment_request_detail_kb(request.id, can_edit=can_edit),
    )


@router.message(
    EquipmentRequestStates.waiting_edit_value, F.text, ~F.text.startswith("/")
)
async def equipment_request_edit_value_input(message: types.Message, state: FSMContext):
    data = await state.get_data()
    field_name = data.get("edit_field_name")
    if field_name not in FIELD_PROMPTS:
        await state.clear()
        return await message.answer("⚠️ Equipment request draft not found.")
    if not _has_valid_equipment_request_draft(data):
        await state.clear()
        return await message.answer("⚠️ Equipment request draft not found.")

    try:
        value = _normalize_input(field_name, message.text)
    except ValueError as exc:
        return await _render_prompt_message(
            message, state, str(exc), reply_markup=equipment_request_cancel_kb()
        )
    await state.update_data({field_name: value, "edit_field_name": None})
    await state.set_state(None)
    updated = await state.get_data()
    return await _render_prompt_message(
        message,
        state,
        build_equipment_request_confirmation_text(updated),
        reply_markup=equipment_request_confirmation_kb(),
        parse_mode="Markdown",
    )


@router.callback_query(F.data == "equip_submit")
async def equipment_request_submit(callback: types.CallbackQuery, state: FSMContext):
    tg_user_id = callback.from_user.id
    async with _submit_lock(tg_user_id):
        data = await state.get_data()
        if not _has_valid_equipment_request_draft(data):
            await state.clear()
            await safe_answer_callback(callback)
            return await callback.message.answer("⚠️ Equipment request draft not found.")

        try:
            ranges = parsed_state_ranges(data)
        except (KeyError, ValueError):
            await state.clear()
            await safe_answer_callback(callback)
            return await callback.message.answer("⚠️ Equipment request draft not found.")
        now = now_tz()
        if not ranges or any(item["start_at"] <= now for item in ranges):
            await safe_answer_callback(callback)
            return await callback.message.answer(EQUIPMENT_PAST_RANGE_TEXT)

        async with AsyncSessionLocal() as db:
            status, _user = await _equipment_access_status(db, tg_user_id)
        if status != "allowed":
            await safe_answer_callback(callback)
            return await edit_or_answer(callback, _equipment_access_text(status))

        access_chat_id = await get_runtime_config("access_chat_id")
        if not access_chat_id:
            await safe_answer_callback(callback)
            return await callback.message.answer(
                "⚠️ Equipment request submission is unavailable right now."
            )

        draft_backup = dict(data)
        await state.clear()
        request_id = None
        try:
            async with AsyncSessionLocal() as db:
                request = await create_equipment_request(
                    db,
                    requester_tg_user_id=data["requester_tg_user_id"],
                    requester_username=data.get("requester_username"),
                    full_name=data["full_name"],
                    club_name=data["club_name"],
                    event_name=data["event_name"],
                    venue=data["venue"],
                    equipment_text=data["equipment_text"],
                    needed_at_text=data["needed_at_text"],
                    reason_text=data["reason_text"],
                    comments=data.get("comments"),
                    ranges=ranges,
                )
                request_id = request.id
                await _strip_submit_keyboard(callback.message)
                review_message = await callback.bot.send_message(
                    int(access_chat_id),
                    render_equipment_request_review(request),
                    reply_markup=equipment_request_admin_review_kb(request_id),
                )
                await record_equipment_request_review_message(
                    db,
                    request,
                    chat_id=review_message.chat.id,
                    message_id=review_message.message_id,
                )
        except EquipmentRequestReloadError as exc:
            request_id = exc.request_id
            log.exception("Failed to reload saved equipment request")
            await _strip_submit_keyboard(callback.message)
        except Exception:
            if request_id is None:
                log.exception(
                    "Failed to save equipment request",
                    extra={"requester_tg_user_id": data["requester_tg_user_id"]},
                )
                await state.update_data(draft_backup)
                await safe_answer_callback(callback)
                return await callback.message.answer(EQUIPMENT_SAVE_FAILED_TEXT)
            log.exception(
                "Failed to send equipment request review message",
                extra={
                    "equipment_request_id": request_id,
                    "access_chat_id": access_chat_id,
                    "requester_tg_user_id": data["requester_tg_user_id"],
                },
            )
        else:
            await safe_answer_callback(callback)
            return await callback.message.answer("✅ Request submitted.")

        await safe_answer_callback(callback)
        return await callback.message.answer(
            f"Request #{request_id} saved, but admin notification failed. Contact an admin."
        )


@router.callback_query(F.data == "equip_cancel")
async def equipment_request_cancel(callback: types.CallbackQuery, state: FSMContext):
    await safe_answer_callback(callback)
    await state.clear()
    await callback.message.answer("❌ Request cancelled.")
