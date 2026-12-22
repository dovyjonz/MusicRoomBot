# 02: Check-in, geo attendance & reminders

Status: ready-for-agent
Blocked by: 04
Complexity: subtle
Touches: `app/bot/handlers/location.py`, `app/services/geo_service.py`, `app/services/attendance_service.py`, `app/services/reminder_service.py`, `tests/test_location_handler.py`, `tests/test_attendance_service.py`, `tests/test_geo_service.py`, `tests/test_reminder_service.py`
Milestone: M2b

## Work

Fix check-in session scope reuse, dead permission filter, bot-block absence immunity, verification-vs-expiry and late-checkin-vs-expiry races, overdue scan bounds, chained-slot gaps, and `reminder_hours == 0`.

1. **Atomic attendance state transitions (`app/services/attendance_service.py`, `app/services/geo_service.py`):**
   - **Shared conditional transition for BOTH verification and expiry:**
     - Lock the booking row(s) in the user's consecutive chain (`Booking.id ASC`, `FOR UPDATE`) and verify `booking.user_id == user.id` and `booking.absence_reported == False` inside the lock before writing.
     - **Verification (`mark_attendance_chain_verified`):** Only mark `attendance_verified = True, absence_reported = True, location_prompted = True` on rows where `user_id == user.id AND absence_reported == False`. Return whether verification actually succeeded vs. lost a race (in which case the caller rereads the booking's persisted outcome—verified or marked absent—and renders the true status).
     - **Absence + warning in ONE transaction (`mark_chain_absent_and_warn`):** Lock the unprocessed booking chain `FOR UPDATE`, verify `absence_reported == False` and `attendance_verified == False`, update all chain rows (`absence_reported = True, location_prompted = True, attendance_verified = False, attendance_recorded_at = now`), and call Ticket `04`'s `record_warning_in_tx(db, user_id=..., reason=...)` **before the single `await db.commit()`** (so if warning recording fails, absence rolls back cleanly and no warning is ever lost or duplicated). Send Telegram notifications post-commit via `notify_warning_outcome`.
2. **Fix `app/bot/handlers/location.py`:**
   - **Session scope (line 127):** Compute `reply_markup = await get_main_menu_kb(db, tg_id)` **inside** `async with AsyncSessionLocal() as db:` before exiting the context manager.
   - **Dead permission handler (line 157):** Replace `F.text.is_("📍 Send Location")` with `F.text == "📍 Send Location"`.
   - **Malformed geo config guard:** If `geo_config` center coordinates are missing/unconfigured (from Ticket `01`'s finite check), reply with a clean admin-configuration notice instead of accepting/crashing on invalid distances.
   - **Inline prompt edge cases (lines 132-154):** Handle `user is None` (prompt `/start`), handle `booking.absence_reported` already `True` (show checked-in or absent status instead of instructing the user to tap a hidden button), and use `edit_or_answer` instead of raw `callback.message.edit_text`.
   - **Late check-in (lines 89-103):** Delegate to the shared atomic `mark_chain_absent_and_warn(...)` helper; if it lost a race with `geo_job` (or concurrent check-in), reread the booking and reply with the actual persisted outcome without issuing a second warning.
3. **Fix `app/services/geo_service.py`:**
   - **Supported `late_minutes` & bounded overdue scan (Decision #10):**
     - Clamp runtime `late_minutes` to `[1, 59]` (default `10` if missing/invalid), matching the tightened admin config bounds in Ticket `06`.
     - In Phase B (expiration), instead of scanning only `(today, cur_hour)` and `(prev_date, prev_hour)`, query all bookings where `Booking.date >= today - timedelta(days=1)`, `Booking.date <= today`, `Booking.absence_reported == False`, `Booking.attendance_verified == False`, and filter in Python/SQL to those where `slot_start(b.date, b.hour) + timedelta(minutes=late_minutes) <= now`. This recovers cleanly across midnight and brief bot downtime without letting overdue slots escape permanently.
   - **Eliminate bot-block / missed-tick absence immunity:**
     - In Phase A (prompting), treat permanent Telegram delivery errors (`TelegramForbiddenError`, `TelegramBadRequest`) as handled by setting `location_prompted = True` so Phase A stops retrying every minute.
     - In Phase B (expiration), do **not** require `Booking.location_prompted == True` (only `absence_reported == False` and `attendance_verified == False`), so users who blocked the bot or slots whose prompt window overlapped a restart are still marked absent after `late_minutes`.
   - **Fix mid-session consecutive booking gap:**
     - A booking at `(date, hour)` with `absence_reported == False` starts a check-in chain whenever the user has **no** booking at `(date, hour - 1)` with `absence_reported == False`. Thus, a `15:00` slot booked *after* `14:00` was already verified or marked absent is still prompted and checked at `15:00`, while a pre-booked `[14:00, 15:00]` chain is still handled together starting at `14:00`.
   - **Restore main menu keyboard on expiry (lines 380-401):** Pass `reply_markup=await get_main_menu_kb(db, tg_user_id)` on the `"Check-in Expired"` message so `request_location_kb()` is replaced cleanly.
4. **Fix `app/services/reminder_service.py`:**
   - Skip the hourly `_send_due_reminders` call when `reminder_hours_i <= 0` so `reminder_hours = 0` disables the early reminder instead of firing at `HH:00`.

## Done when

- Unit tests verify:
  - Successful check-in in `location.py` computes `reply_markup` before `AsyncSessionLocal` exits (no post-exit DB calls).
  - `location_permission_error` filter resolves `True` against a valid aiogram `Message(message_id=1, date=..., chat=Chat(id=1, type="private"), text="📍 Send Location")` (and `False` when `location` is present).
  - A booking whose Phase A prompt fails with `TelegramForbiddenError` (or was skipped during downtime within 24h) is still marked absent and warned in Phase B once `now >= deadline`.
  - A `15:00` booking created after `14:00` already has `absence_reported=True` is prompted and checked at `15:00`.
  - Expiry notification passes a non-`None` main-menu `reply_markup`.
  - `process_reminders` with `reminder_hours = 0` sends only the 15-minute reminder.
- Postgres concurrency tests (independent sessions, coordinated start, final state assertions) verify:
  - Successful `handle_location` racing with `process_geo_checks` expiry yields exactly ONE consistent outcome (either verified with 0 warnings, or absent with 1 warning), and the losing caller sees the persisted outcome.
  - Late `handle_location` racing with `process_geo_checks` on a 2-hour chain `[14:00, 15:00]` marks both absent and issues exactly 1 warning.
  - A failure during `record_warning_in_tx` rolls back the absence update (no silent lost warning).
- `uv run ruff check app tests && uv run mypy app && uv run python -m unittest discover -s tests` pass.

## Comments

- 2026-12-18: Created from audit.
- 2026-12-18: Updated after Astra review: blocked by `04` for transactional warning helper; unified conditional transition for BOTH verification and expiry + single transaction for absence+warning + outcome reread; replaced 2-hour scan with 24h bounded overdue scan and `late_minutes` clamped to `1..59`; added valid aiogram `Message` fixture details and `tests/test_geo_service.py` to Touches.
