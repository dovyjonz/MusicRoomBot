# app/bot/handlers/schedule.py
from aiogram import F, Router, types

from app.bot.handlers.booking_guards import (
    require_allowed_user,
    require_registered_user,
)
from app.core.database import AsyncSessionLocal
from app.services.admin_service import is_admin
from app.services.schedule_service import build_schedule_text, schedule_chunks

router = Router()


@router.message(F.text == "📅 Schedule")
async def schedule_handler(message: types.Message) -> None:
    async with AsyncSessionLocal() as db:
        uid = message.from_user.id
        guard = (
            require_registered_user if await is_admin(db, uid) else require_allowed_user
        )
        if not await guard(message, db, uid, use_edit=False):
            return
        text = await build_schedule_text(db)

    for chunk in schedule_chunks(text):
        await message.answer(chunk, parse_mode="Markdown")
