# app/bot/handlers/admin_system.py
from aiogram import F, Router, types

from app.bot.handlers.admin_shared import check_admin_callback
from app.bot.keyboards.admin_inline_kb import (
    admin_back_kb,
    admin_stats_kb,
)
from app.bot.ui import edit_or_answer, safe_answer_callback
from app.core.database import AsyncSessionLocal
from app.core.logging import format_recent_issues
from app.services.scheduler_service import get_scheduler_jobs
from app.services.stats_service import format_room_stats, get_room_stats
from app.services.system_status import collect_system_status
from app.services.time_service import now_tz

router = Router()


def _format_metric_labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    return " " + ",".join(f"{key}={value}" for key, value in sorted(labels.items()))


def _format_metrics(status) -> list[str]:
    metrics = status.get("metrics", {})
    counters = metrics.get("counters", [])
    timings = metrics.get("timings", [])
    lines = ["", "Metrics:"]
    if not counters and not timings:
        return lines + ["No metrics recorded yet."]

    for sample in counters[:8]:
        lines.append(
            f"{sample.name}{_format_metric_labels(sample.labels)}: {sample.value}"
        )
    for sample in timings[:8]:
        avg = sample.total_seconds / sample.count if sample.count else 0.0
        lines.append(
            f"{sample.name}{_format_metric_labels(sample.labels)}: "
            f"count={sample.count}, avg={avg:.3f}s, max={sample.max_seconds:.3f}s"
        )
    return lines


@router.callback_query(F.data == "admin_sys_status")
async def admin_system_status(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    status = await collect_system_status()
    config = status.get("config", {})
    timezone = status.get("timezone", "")
    text = (
        "System status\n\n"
        f"Time now ({timezone}): {now_tz().strftime('%Y-%m-%d %H:%M:%S')}\n"
        f"Total users: {status.get('total_users')}\n"
        f"Allowed users: {status.get('allowed_users')}\n"
        f"Week bookings: {status.get('week_bookings')}\n"
        f"Weekly limit: {config.get('weekly_limit')}\n"
        f"Reminder hours: {config.get('reminder_hours')}\n"
        f"Late minutes: {config.get('late_minutes')}\n"
        f"Slot length: {config.get('slot_length')} minutes\n"
        f"Geo radius: {config.get('geo_radius')} meters"
    )
    text = "\n".join([text, *_format_metrics(status)])
    return await edit_or_answer(
        callback,
        text,
        reply_markup=admin_back_kb("admin_sys"),
    )


@router.callback_query(F.data == "admin_sys_scheduler")
async def admin_system_scheduler(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    jobs = get_scheduler_jobs()
    lines = ["Scheduler", ""]
    for job in jobs:
        lines.append(
            f"{job['id']}: next at {job['next_run_time']}, trigger={job['trigger']}"
        )
    return await edit_or_answer(
        callback,
        "\n".join(lines),
        reply_markup=admin_back_kb("admin_sys"),
    )


@router.callback_query(F.data == "admin_sys_issues")
async def admin_system_issues(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    return await edit_or_answer(
        callback,
        f"Recent issues (newest first)\n\n{format_recent_issues()}"[:4000],
        reply_markup=admin_back_kb("admin_sys"),
    )


@router.callback_query(F.data == "admin_sys_stats")
@router.callback_query(F.data.startswith("admin_sys_stats_"))
async def admin_system_stats(callback: types.CallbackQuery):
    if not await check_admin_callback(callback):
        return
    await safe_answer_callback(callback)
    days = 7
    if callback.data and callback.data.startswith("admin_sys_stats_"):
        suffix = callback.data.rsplit("_", 1)[-1]
        try:
            parsed = int(suffix)
        except ValueError:
            parsed = 7
        if parsed in {7, 30, 90}:
            days = parsed
    async with AsyncSessionLocal() as db:
        stats = await get_room_stats(db, days=days)
    return await edit_or_answer(
        callback,
        format_room_stats(stats),
        reply_markup=admin_stats_kb(days),
        parse_mode="HTML",
    )
