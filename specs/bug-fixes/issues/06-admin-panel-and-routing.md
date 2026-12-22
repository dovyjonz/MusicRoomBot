# 06: Admin panel auth, FSM hygiene & routing

Status: ready-for-agent
Blocked by: 02, 03, 05
Complexity: subtle
Touches: `app/bot/main.py` (hot), `app/bot/ui.py` (hot), `app/bot/error_handler.py`, `app/bot/handlers/admin.py`, `app/bot/handlers/admin_dashboard.py`, `app/bot/handlers/admin_shared.py`, `app/bot/handlers/admin_users.py`, `app/bot/handlers/admin_bookings.py` (remove-booking & weekly input FSM), `app/bot/handlers/admin_warnings.py`, `app/bot/handlers/admin_config_flow.py`, `app/bot/handlers/admin_inputs.py` (hot), `app/bot/handlers/admin_bulk.py`, `app/bot/handlers/admin_commands_users.py` (validation/chunking), `app/bot/handlers/admin_commands_warnings.py`, `app/bot/handlers/admin_commands_config.py` (bounds alignment), `app/bot/keyboards/admin_inline_kb.py`, and corresponding tests.
Milestone: M3

## Work

Close admin auth holes, migrate admin user callbacks to `user.id` with legacy-button handling, fix router ordering and confirmation-safe FSM transitions, validate inline config bounds, fix admin booking UI bugs, and harden shared UI/error helpers.

1. **Admin authorization & ID-based user callbacks (`admin_users.py`, `admin_shared.py`, `admin_inline_kb.py`, `admin_warnings.py`, `admin_commands_users.py`, `admin_commands_warnings.py`):**
   - Add `if not await check_admin_callback(callback): return` to `userlist_prev`, `userlist_next`, and `userlist_close` (`admin_users.py:210-228`).
   - Guard `if message.from_user is None: return False` in `check_admin_and_reply` (`admin_shared.py:51-53`).
   - Add self-delete protection to `admin_users_confirm_delete` matching `/delete_user`.
   - **Key admin user panel callbacks by integer `user.id` using distinct new prefixes:**
     - Emit new prefixes (e.g., `admin_u_view_{id}`, `admin_u_act_{action}_{id}`, `admin_u_confirm_{action}_{id}`, `admin_u_warn_{action}_{id}`) calling Ticket `04`'s ID-based mutations (`allow_user_by_id`, `revoke_user_access_by_id`, `ban_user_by_id`, `unban_user_by_id`, `delete_user_by_id`, and ID-keyed warning confirmation state).
     - Keep explicit fallback handlers for legacy username-based prefixes (`admin_users_view_*`, `admin_users_*_direct_*`, `admin_users_confirm_*`, `admin_warn_*_direct_*`) that verify admin auth and reply `"This menu is outdated. Please reopen Users."` (never parsing a legacy username as an integer ID).
   - Fix `canon_username("@")` (`admin_shared.py:83-89`) to return `None` when stripping `@` leaves an empty string; reject empty/ambiguous usernames in `/ban_user`, `/add_warning`, and `user_find`; delegate `get_user_by_username` to Ticket `04`'s `find_user_by_username`.
2. **Router ordering & confirmation-safe FSM hygiene (`main.py`, `admin.py`, `admin_dashboard.py`, `admin_users.py`, `admin_bookings.py`, `admin_config_flow.py`, `admin_inputs.py`):**
   - In `app/bot/main.py`: include `location_router` **before** `equipment_request_router` and `my_bookings_router`, and include `admin_router` (or ensure member text wizards filter `~F.text.startswith("/")` from Tickets `03`/`05`) so both `F.location` check-ins and admin slash commands bypass member wizards.
   - In `app/bot/handlers/admin.py`: include `admin_commands_router` **before** FSM text-input routers (`admin_inputs_router`, `admin_clubs_router`, `admin_bookings_router`, `admin_bulk_router`) so admin slash commands are never swallowed as form input.
   - **Abandonment / Back navigation:** Call `await state.clear()` on all Back/menu callbacks in `admin_dashboard.py`, `admin_users.py` (`admin_admins_menu`, `admin_users_view`, `admin_users_list_menu`), `admin_bookings.py` (`admin_weekly_menu`, `admin_weekly_add`), and `admin_config_flow.py` (`admin_cfg_chat_ids`, `admin_cfg`).
   - **Confirmation steps (preserve draft payloads!):** When transitioning from text input to inline Confirm/Back buttons in `admin_inputs.py` (`waiting_reason` → `admin_warnings.py:191`, `waiting_rules` → `admin_config_flow.py:251`, `waiting_working_hours` → `admin_inputs.py:394`) and `admin_bookings.py` (`waiting_weekly_group` → `admin_bookings.py:863`), call `await state.set_state(None)` (or a dedicated confirmation state) **WITHOUT** `state.clear()`, so saved `state` payloads remain intact until the confirmation button completes or Back/Cancel clears them.
3. **Admin config, inputs & bulk CSV (`admin_inputs.py`, `admin_config_flow.py`, `admin_commands_config.py`, `admin_bulk.py`):**
   - In `admin_inputs.py:175-196` and `admin_commands_config.py:178-185`: enforce consistent bounds on both inline custom inputs and slash commands—specifically `late_minutes` in `[1, 59]` (Decision #10), `slot_length` in `[15, 240]`, `weekly_limit` in `[1, 50]`, `reminder_hours` in `[0, 24]`, `geo_radius` in `[10.0, 10000.0]`, `geo_center_lat` in `[-90.0, 90.0]`, `geo_center_lon` in `[-180.0, 180.0]`.
   - In `admin_config_flow.py:116`: derive `clear_hint` from `key in OPTIONAL_INT_CONFIG_KEYS` (matching `admin_inputs.py:209`).
   - In `admin_inputs.py:288`: wrap `edit_message_text` on the equipment review message in `try/except TelegramBadRequest` so `"message is not modified"` or deleted messages never block updating the approved topic post or clearing FSM state.
   - In `admin_bulk.py:67-73, 158-207`: catch `UnicodeDecodeError` in `_decode_csv` and raise `CsvParseError` (clearing `BulkStates.waiting_csv` cleanly on error/back), DM revoked users even if `member_chat_id` is unset or kicking fails, and display `skipped_no_username` from Ticket `04`.
4. **Admin bookings & summaries (`admin_shared.py`, `admin_bookings.py`, `admin_warnings.py`, `admin_commands_users.py`):**
   - `admin_shared.py:221-227`: Filter `render_user_summary`'s "Next booking" to upcoming slots (`Booking.date >= today_tz()`, selecting the earliest where `slot_start(b.date, b.hour) > now_tz()`).
   - `admin_bookings.py`: Exclude past weekly slots from remove-booking (only show future slots where `cancel_club_slot_occurrence` can succeed), filter out cancelled weekly slots *before* checking empty state, pass `reply_markup=admin_back_kb("admin_bookings")` on the empty-bookings screen, call `safe_answer_callback` on success in `handle_remove_booking_day` and `handle_remove_booking_confirm`, and replace unchecked `data["admin_weekly_weekday"]` / `data["admin_weekly_hour"]` with `.get()` + friendly expiry messages.
   - Chunk messages to `<= 4096` chars in `admin_warn_list` (`admin_warnings.py`), `cmd_list_banned` (`admin_commands_users.py`), and keep `format_user_page` (`admin_shared.py`) under 4096 chars (e.g. `USERS_PER_PAGE = 30` or dynamic char-budget pagination).
5. **Shared UI & error handler (`app/bot/ui.py`, `app/bot/error_handler.py`):**
   - `ui.py`: In `edit_or_answer`, only call `edit_text` when `isinstance(target, types.CallbackQuery)` (go straight to `target.answer(...)` for user `Message`s); when `edit_text` raises `TelegramBadRequest` containing `"message is not modified"`, treat as a no-op instead of sending a duplicate message. Remove unused `run_with_fallback`.
   - `error_handler.py`: Pass `message_thread_id` when sending fallback error messages in forum topics; for group-chat callbacks where `callback.answer` was already sent, log and skip posting generic error spam into public group chats.

## Done when

- Unit tests verify:
  - Non-admin calling `userlist_prev_1`, `userlist_next_2`, or `userlist_close` is rejected.
  - Admin user panel actions (`view`, `allow`, `ban`, `delete`, `warn`) work end-to-end for a user with `tg_username=None`; legacy `admin_users_confirm_delete_alice` returns a friendly refresh prompt without crashing; `canon_username("@")` returns `None`; `/ban_user @ reason` and `/add_warning @ reason` reject empty usernames.
  - End-to-end input → confirm tests pass for all 4 confirmation flows (warning reason, rules text, working hours, weekly group name), proving `state` payloads survive `set_state(None)` and are cleared on confirm/cancel.
  - Actual `aiogram.Dispatcher` routing tests (including all routers in `main.py` order) verify:
    - `F.location` while in `EquipmentRequestStates` or `GiftBookingStates` routes to `location_router`.
    - Admin slash command `/system_status` while in `EquipmentRequestStates`, `GiftBookingStates`, or after Back from `waiting_club_name` routes to `admin_commands_router` (never saved as form input or club name).
  - Inline custom config and slash commands both enforce `late_minutes` in `[1, 59]`, reject negative/zero/NaN bounds, and allow `"none"` to clear all 6 nullable chat/topic IDs.
  - `admin_bulk` handles invalid UTF-8/cp1251 bytes cleanly, clears state, and DMs revoked users even when kick fails.
  - `render_user_summary` skips elapsed bookings and shows the next future booking (or `None`).
  - `edit_or_answer(message, ...)` never calls `message.edit_text`, and `edit_or_answer(callback, ...)` does not send a duplicate message on `"message is not modified"`.
- `uv run ruff check app tests && uv run mypy app && uv run python -m unittest discover -s tests` pass.

## Comments

- 2026-12-18: Created from audit.
- 2026-12-18: Updated after Astra review: fixed confirmation-step FSM handling to `set_state(None)` (preserving confirmation payloads!) + added end-to-end confirm tests; added distinct ID-based callback prefixes with legacy refresh prompts; enforced `late_minutes` in `[1, 59]`; added real `Dispatcher` routing tests for both `F.location` and admin slash commands during member wizards.
