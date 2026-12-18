# app/bot/handlers/admin_users.py
from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext

from app.bot.handlers.admin_shared import (
    LEGACY_MENU_TEXT,
    USERS_PER_PAGE,
    AdminInputStates,
    check_admin_and_reply,
    check_admin_callback,
    format_user_page,
    parse_user_id,
    prompt_for_text,
    render_user_page,
    render_user_summary,
    user_display_name,
    user_list_kb,
)
from app.bot.handlers.admin_user_messages import (
    add_admin_prompt_text,
    admins_list_text,
    admins_menu_text,
    find_user_prompt_text,
    user_list_empty_text,
)
from app.bot.keyboards.admin_inline_kb import (
    admin_admins_kb,
    admin_back_kb,
    admin_confirm_kb,
    admin_next_actions_kb,
)
from app.bot.markdown import MARKDOWN_PARSE_MODE, markdown_display
from app.bot.ui import edit_or_answer, safe_answer_callback
from app.core.database import AsyncSessionLocal
from app.models.user import User
from app.services.admin_service import list_admins
from app.services.admin_user_commands import (
    ALREADY_BANNED,
    AMBIGUOUS_USERNAME,
    BANNED_ADMIN,
    AddAdminResult,
    add_admin_by_id,
    allow_user_by_id,
    ban_user_by_id,
    delete_user_by_id,
    revoke_user_access_by_id,
    unban_user_by_id,
)
from app.services.invite_service import send_access_granted_dm
from app.services.kick_service import kick_from_members_chat
from app.services.user_service import list_users
from app.services.warning_service import (
    format_effective_unban_at,
    unban_all_users,
)

router = Router()


def _users_next_kb():
    return admin_next_actions_kb(
        [
            ("Find user", "admin_users_find"),
            ("List users", "admin_users_list"),
        ],
        back_data="admin_users",
        back_text="⬅️ Back to users",
    )


def _admins_next_kb():
    return admin_next_actions_kb(
        [
            ("Add another admin", "admin_users_admins_add"),
            ("List admins", "admin_users_admins_list"),
        ],
        back_data="admin_users_admins",
        back_text="⬅️ Back to admins",
    )


def _confirm_text(action: str, user: User) -> str:
    display = markdown_display(user_display_name(user), fallback="user")
    if action == "delete":
        return (
            f"⚠️ *Delete {display}?*\n\n"
            "This removes their bookings, swap offers, and user record.\n\n"
            "This cannot be undone."
        )
    if action == "unallow":
        return (
            f"⚠️ *Revoke access for {display}?*\n\n"
            "They will be removed from the members chat."
        )
    return (
        f"🔴 *Ban {display}?*\n\n"
        "This revokes access and removes them from the members chat."
    )


async def cmd_unban_all_users(message: types.Message):
    if not await check_admin_and_reply(message):
        return
    await message.answer(
        "Unban all banned users?\n\nAccess is not restored automatically.",
        reply_markup=admin_confirm_kb("admin_users_unban_all_confirm", "admin_users"),
    )


@router.callback_query(F.data == "admin_users_unban_all")
async def admin_users_unban_all_prompt(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await edit_or_answer(
        callback,
        "Unban all banned users?\n\nAccess is not restored automatically.",
        reply_markup=admin_confirm_kb("admin_users_unban_all_confirm", "admin_users"),
    )


@router.callback_query(F.data == "admin_users_unban_all_confirm")
async def admin_users_unban_all_confirm(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    async with AsyncSessionLocal() as db:
        count = await unban_all_users(db=db)
    await edit_or_answer(
        callback,
        f"All users unbanned.\nUsers updated: {count}\n\nAccess was not restored automatically.",
        reply_markup=_users_next_kb(),
    )


@router.callback_query(F.data == "admin_users_admins")
async def admin_admins_menu(callback: types.CallbackQuery, state: FSMContext):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await state.clear()
    await edit_or_answer(
        callback,
        admins_menu_text(),
        reply_markup=admin_admins_kb(),
        parse_mode=MARKDOWN_PARSE_MODE,
    )


@router.callback_query(F.data == "admin_users_admins_list")
async def admin_admins_list(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    async with AsyncSessionLocal() as db:
        admins = await list_admins(db)
    text = admins_list_text(admins)
    await edit_or_answer(
        callback,
        text,
        reply_markup=admin_back_kb("admin_users_admins"),
        parse_mode=MARKDOWN_PARSE_MODE,
    )


@router.callback_query(F.data == "admin_users_admins_add")
async def admin_admins_add(callback: types.CallbackQuery, state: FSMContext):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await prompt_for_text(
        callback,
        state,
        action="admin_add_admin",
        prompt=add_admin_prompt_text(),
        next_state=AdminInputStates.waiting_username,
        reply_markup=admin_back_kb("admin_users_admins"),
    )


@router.callback_query(F.data == "admin_users_find")
async def admin_users_find(callback: types.CallbackQuery, state: FSMContext):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await prompt_for_text(
        callback,
        state,
        action="user_find",
        prompt=find_user_prompt_text(),
        next_state=AdminInputStates.waiting_username,
        reply_markup=admin_back_kb("admin_users"),
    )


@router.callback_query(F.data.startswith("admin_u_view_"))
async def admin_u_view(callback: types.CallbackQuery, state: FSMContext):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await state.clear()
    user_id = parse_user_id(callback.data.removeprefix("admin_u_view_"))
    if user_id is None:
        return await edit_or_answer(
            callback,
            LEGACY_MENU_TEXT,
            reply_markup=admin_back_kb("admin_users"),
        )
    async with AsyncSessionLocal() as db:
        user = await db.get(User, user_id)
    if user is None:
        return await edit_or_answer(
            callback,
            "User not found.",
            reply_markup=admin_back_kb("admin_users"),
        )
    await render_user_summary(callback, user)


@router.callback_query(F.data.startswith("admin_u_act_"))
async def admin_u_act(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    payload = callback.data.removeprefix("admin_u_act_")
    action, _, id_part = payload.rpartition("_")
    user_id = parse_user_id(id_part)
    if user_id is None:
        return await edit_or_answer(
            callback,
            LEGACY_MENU_TEXT,
            reply_markup=admin_back_kb("admin_users"),
        )
    granted: User | None = None
    async with AsyncSessionLocal() as db:
        user = await db.get(User, user_id)
        if user is None:
            return await edit_or_answer(
                callback,
                "User not found.",
                reply_markup=admin_back_kb("admin_users"),
            )
        if action in {"delete", "unallow", "ban"}:
            return await edit_or_answer(
                callback,
                _confirm_text(action, user),
                reply_markup=admin_confirm_kb(
                    f"admin_u_confirm_{action}_{user_id}",
                    f"admin_u_view_{user_id}",
                ),
                parse_mode=MARKDOWN_PARSE_MODE,
            )
        if action == "allow":
            updated = await allow_user_by_id(db, user_id)
            if updated is None:
                return await edit_or_answer(
                    callback,
                    "User not found.",
                    reply_markup=admin_back_kb("admin_users"),
                )
            granted = updated
        elif action == "unban":
            updated = await unban_user_by_id(db, user_id)
            if updated is None:
                return await edit_or_answer(
                    callback,
                    "User not found.",
                    reply_markup=admin_back_kb("admin_users"),
                )
            return await render_user_summary(callback, updated)
    # Telegram I/O runs after the session is closed so it never holds a connection.
    if granted is not None:
        if granted.tg_user_id is not None:
            await send_access_granted_dm(callback.bot, granted.tg_user_id)
        return await render_user_summary(callback, granted)
    return await edit_or_answer(
        callback,
        "User not found.",
        reply_markup=admin_back_kb("admin_users"),
    )


@router.callback_query(F.data.startswith("admin_u_confirm_"))
async def admin_u_confirm(callback: types.CallbackQuery, state: FSMContext):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await state.clear()
    payload = callback.data.removeprefix("admin_u_confirm_")
    action, _, id_part = payload.rpartition("_")
    user_id = parse_user_id(id_part)
    if user_id is None:
        return await edit_or_answer(
            callback,
            LEGACY_MENU_TEXT,
            reply_markup=admin_back_kb("admin_users"),
        )

    if action == "addadmin":
        async with AsyncSessionLocal() as db:
            add_result = await add_admin_by_id(db, user_id)
            user = await db.get(User, user_id)
        display = markdown_display(user_display_name(user, fallback="user"))
        if add_result is AddAdminResult.USER_BANNED:
            return await edit_or_answer(
                callback,
                BANNED_ADMIN,
                reply_markup=admin_back_kb("admin_users_admins"),
            )
        if add_result is AddAdminResult.ADDED:
            return await edit_or_answer(
                callback,
                f"✅ *Admin added*: {display}",
                reply_markup=_admins_next_kb(),
                parse_mode=MARKDOWN_PARSE_MODE,
            )
        if add_result is AddAdminResult.ALREADY_ADMIN:
            return await edit_or_answer(
                callback,
                "This user is already an admin.",
                reply_markup=admin_back_kb("admin_users_admins"),
            )
        if add_result is AddAdminResult.USER_NOT_STARTED:
            return await edit_or_answer(
                callback,
                "User must send /start before becoming admin.",
                reply_markup=admin_back_kb("admin_users_admins"),
            )
        return await edit_or_answer(
            callback,
            "User not found in database.",
            reply_markup=admin_back_kb("admin_users_admins"),
        )

    revoked = False
    revoked_tg_user_id: int | None = None
    async with AsyncSessionLocal() as db:
        user = await db.get(User, user_id)
        if user is None:
            return await edit_or_answer(
                callback,
                "User not found.",
                reply_markup=admin_back_kb("admin_users"),
            )
        display = markdown_display(user_display_name(user, fallback="user"))

        if action == "delete":
            from_user = callback.from_user
            same_username = bool(
                getattr(from_user, "username", None)
                and user.tg_username
                and user.tg_username.lower() == from_user.username.lower()
            )
            if user.tg_user_id == from_user.id or same_username:
                return await edit_or_answer(
                    callback,
                    "You cannot delete yourself.",
                    reply_markup=admin_back_kb(f"admin_u_view_{user_id}"),
                )
            deleted = await delete_user_by_id(db, user_id)
            if not deleted:
                return await edit_or_answer(
                    callback,
                    "User not found.",
                    reply_markup=admin_back_kb("admin_users"),
                )
            return await edit_or_answer(
                callback,
                f"🗑 *Deleted*: {display} and all related data removed.",
                reply_markup=_users_next_kb(),
                parse_mode=MARKDOWN_PARSE_MODE,
            )

        if action == "unallow":
            revoke_result = await revoke_user_access_by_id(db, user_id)
            if not revoke_result.user_found:
                return await edit_or_answer(
                    callback,
                    "User not found.",
                    reply_markup=admin_back_kb("admin_users"),
                )
            revoked = True
            revoked_tg_user_id = revoke_result.tg_user_id

        elif action == "ban":
            ban_user_result = await ban_user_by_id(
                db, user_id, bot=callback.bot, reason=None
            )
            ban_result = ban_user_result.ban_result
            if ban_result is None:
                message = {
                    "already_banned": ALREADY_BANNED,
                    "ambiguous": AMBIGUOUS_USERNAME,
                }.get(ban_user_result.status, "User not found.")
                return await edit_or_answer(
                    callback,
                    message,
                    reply_markup=admin_back_kb(f"admin_u_view_{user_id}"),
                )
            return await edit_or_answer(
                callback,
                f"🔴 *Banned*: {display}\n"
                f"Ban #{ban_result.ban_count}: {ban_result.duration_months} month(s).\n"
                f"Until: {format_effective_unban_at(ban_result.banned_until)}",
                reply_markup=_users_next_kb(),
                parse_mode=MARKDOWN_PARSE_MODE,
            )

    # Telegram I/O runs after the session is closed so it never holds a connection.
    if revoked:
        if revoked_tg_user_id is not None:
            await kick_from_members_chat(callback.bot, revoked_tg_user_id)
        return await edit_or_answer(
            callback,
            f"🚫 *Access revoked*: {display}",
            reply_markup=_users_next_kb(),
            parse_mode=MARKDOWN_PARSE_MODE,
        )
    return await edit_or_answer(
        callback,
        "Unsupported admin action.",
        reply_markup=admin_back_kb("admin_users"),
    )


@router.callback_query(F.data == "admin_users_list")
async def admin_users_list_menu(callback: types.CallbackQuery, state: FSMContext):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await state.clear()
    async with AsyncSessionLocal() as db:
        users = await list_users(db)
    await edit_or_answer(
        callback,
        format_user_page(users, 1) if users else user_list_empty_text(),
        reply_markup=user_list_kb(
            1, (len(users) - 1) // USERS_PER_PAGE + 1 if users else 1
        ),
        parse_mode=MARKDOWN_PARSE_MODE if not users else None,
    )


@router.callback_query(F.data.startswith("userlist_prev_"))
async def userlist_prev(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    page = int(callback.data.split("_")[2])
    await render_user_page(callback, page)
    await safe_answer_callback(callback)


@router.callback_query(F.data.startswith("userlist_next_"))
async def userlist_next(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    page = int(callback.data.split("_")[2])
    await render_user_page(callback, page)
    await safe_answer_callback(callback)


@router.callback_query(F.data == "userlist_close")
async def userlist_close(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await callback.message.delete()


@router.callback_query(F.data.startswith("admin_users_view_"))
@router.callback_query(F.data.startswith("admin_users_allow_direct_"))
@router.callback_query(F.data.startswith("admin_users_unallow_direct_"))
@router.callback_query(F.data.startswith("admin_users_ban_direct_"))
@router.callback_query(F.data.startswith("admin_users_unban_direct_"))
@router.callback_query(F.data.startswith("admin_users_delete_direct_"))
@router.callback_query(F.data.startswith("admin_users_confirm_"))
async def admin_users_legacy_callback(callback: types.CallbackQuery, state: FSMContext):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await state.clear()
    await edit_or_answer(
        callback,
        LEGACY_MENU_TEXT,
        reply_markup=admin_back_kb("admin_users"),
    )
