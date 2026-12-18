# app/bot/handlers/admin_bulk.py
import csv
import io
import logging

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext

from app.bot.handlers.admin_shared import (
    BulkStates,
    canon_username,
    check_admin_and_reply,
    check_admin_callback,
)
from app.bot.keyboards.admin_inline_kb import admin_back_kb, admin_next_actions_kb
from app.bot.ui import edit_or_answer, safe_answer_callback
from app.core.database import AsyncSessionLocal
from app.services.admin_service import is_admin
from app.services.admin_user_commands import sync_members_from_csv
from app.services.config_runtime import get_runtime_config

router = Router()
log = logging.getLogger(__name__)


def _bulk_next_kb():
    return admin_next_actions_kb(
        [("Upload another CSV", "admin_bulk_upload")],
        back_data="admin_bulk",
        back_text="⬅️ Back to bulk sync",
    )


async def cmd_bulk_update_members(message: types.Message, state: FSMContext):
    if not await check_admin_and_reply(message):
        return
    await state.set_state(BulkStates.waiting_csv)
    await message.answer(
        "Please send the CSV file exported from Google Sheets.\nExpected columns: full_name,username",
        reply_markup=admin_back_kb("admin_bulk"),
    )


@router.callback_query(F.data == "admin_bulk_upload")
async def admin_bulk_upload(callback: types.CallbackQuery, state: FSMContext):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    await state.set_state(BulkStates.waiting_csv)
    await edit_or_answer(
        callback,
        "Bulk sync\n\nSend the CSV file exported from Google Sheets.\nExpected columns: full_name,username",
        reply_markup=admin_back_kb("admin_bulk"),
    )


_USERNAME_COLUMNS = ("username", "tg_username", "telegram")
_NAME_COLUMNS = ("full_name", "full name", "name", "фио")


class CsvParseError(ValueError):
    pass


def _decode_csv(raw: bytes) -> str:
    # Excel often saves CSV in the Windows Cyrillic code page instead of UTF-8.
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            return raw.decode("cp1251")
        except UnicodeDecodeError as exc:
            raise CsvParseError(
                "Could not read the CSV file. Save it as UTF-8 or Windows Cyrillic (cp1251) and try again."
            ) from exc


def _read_rows(text: str) -> list[list[str]]:
    # Excel in Russian locales separates columns with ";".
    try:
        dialect: type[csv.Dialect] | csv.Dialect = csv.Sniffer().sniff(
            text[:4096], delimiters=",;\t"
        )
    except csv.Error:
        dialect = csv.excel
    rows = csv.reader(io.StringIO(text), dialect)
    return [row for row in rows if any(cell.strip() for cell in row)]


def _find_column(header: list[str], keys: tuple[str, ...]) -> int | None:
    return next((header.index(key) for key in keys if key in header), None)


def _cell(row: list[str], col: int | None) -> str:
    return row[col].strip() if col is not None and col < len(row) else ""


def _find_header(rows: list[list[str]]) -> tuple[int, int, int | None] | None:
    """Return (header row, username column, name column) within the first 10 rows."""
    for row_idx, row in enumerate(rows[:10]):
        header = [cell.lstrip("﻿").strip().lower() for cell in row]
        username_col = _find_column(header, _USERNAME_COLUMNS)
        if username_col is not None:
            return row_idx, username_col, _find_column(header, _NAME_COLUMNS)
    return None


def parse_members_csv(raw: bytes) -> dict[str, str | None]:
    """
    Map canonical usernames to the display name from the CSV (None when the
    file has no name or the cell is blank). Raises CsvParseError.
    """
    rows = _read_rows(_decode_csv(raw))
    if not rows:
        raise CsvParseError("CSV file is empty or invalid.")

    found = _find_header(rows)
    if found is None:
        raise CsvParseError(
            "Could not detect username column.\nExpected a header named username, tg_username or telegram."
        )

    header_idx, username_col, name_col = found
    members: dict[str, str | None] = {}
    for row in rows[header_idx + 1 :]:
        username = canon_username(_cell(row, username_col))
        if username:
            members[username] = _cell(row, name_col) or None
    if not members:
        raise CsvParseError("CSV contains no usernames.")
    return members


def _is_csv_document(document: types.Document) -> bool:
    name = (document.file_name or "").lower()
    return name.endswith(".csv") or document.mime_type == "text/csv"


@router.message(BulkStates.waiting_csv, F.document)
async def handle_bulk_csv(message: types.Message, state: FSMContext):
    if not await check_admin_and_reply(message):
        await state.clear()
        return

    if not _is_csv_document(message.document):
        return await message.answer(
            "Please send a .csv file (in Google Sheets: File → Download → CSV).",
            reply_markup=admin_back_kb("admin_bulk"),
        )

    try:
        file = await message.bot.get_file(message.document.file_id)
        content = await message.bot.download_file(file.file_path)
        raw = content.read()
    except Exception:
        log.exception("Failed to download bulk CSV")
        await state.clear()
        return await message.answer(
            "Failed to download CSV file.",
            reply_markup=_bulk_next_kb(),
        )

    try:
        members = parse_members_csv(raw)
    except CsvParseError as exc:
        await state.clear()
        return await message.answer(str(exc), reply_markup=_bulk_next_kb())

    async with AsyncSessionLocal() as db:
        sync_result = await sync_members_from_csv(db, members)

    kicked = 0
    notified = 0
    notify_failed = 0
    kick_skipped_no_user_id = 0
    kick_skipped_admin = 0
    kick_failed = 0
    member_chat_id = await get_runtime_config("member_chat_id")
    form_url = await get_runtime_config("access_form_url")

    if member_chat_id:
        async with AsyncSessionLocal() as db:
            for user in sync_result.revoked_users:
                if not user.tg_user_id:
                    kick_skipped_no_user_id += 1
                    continue
                if await is_admin(db, user.tg_user_id):
                    kick_skipped_admin += 1
                    continue
                try:
                    await message.bot.ban_chat_member(
                        chat_id=member_chat_id, user_id=user.tg_user_id
                    )
                    await message.bot.unban_chat_member(
                        chat_id=member_chat_id, user_id=user.tg_user_id
                    )
                    kicked += 1
                except Exception:
                    kick_failed += 1
                    log.exception(
                        "Failed to kick revoked user",
                        extra={"username": user.tg_username},
                    )

    for user in sync_result.revoked_users:
        if not user.tg_user_id:
            continue
        try:
            await message.bot.send_message(
                user.tg_user_id,
                "Your access was removed because your information was not found in the current members sheet.\n\n"
                "To regain access, please follow the standard procedure and complete the Google Form:\n"
                f"{form_url}",
            )
            notified += 1
        except Exception:
            notify_failed += 1
            log.exception(
                "Failed to notify revoked user",
                extra={"username": user.tg_username},
            )

    await state.clear()
    await message.answer(
        "✅ Bulk update complete.\n\n"
        f"Names updated: {sync_result.names_updated}\n"
        f"Revoked: {sync_result.updated_revoked}"
        + (
            f" (admins skipped: {sync_result.revoked_admins_skipped})"
            if sync_result.revoked_admins_skipped
            else ""
        )
        + (
            f"\nSkipped (no username): {sync_result.skipped_no_username}"
            if sync_result.skipped_no_username
            else ""
        )
        + "\n"
        f"Kicked from members chat: {kicked}"
        + (
            f" (skipped no tg_user_id: {kick_skipped_no_user_id}, skipped admin: {kick_skipped_admin}, failed: {kick_failed})"
            if (kick_skipped_no_user_id or kick_skipped_admin or kick_failed)
            else ""
        )
        + (
            f"\nNotified revoked users (DM): {notified}"
            + (f" (failed: {notify_failed})" if notify_failed else "")
            if (notified or notify_failed)
            else ""
        ),
        reply_markup=_bulk_next_kb(),
    )
