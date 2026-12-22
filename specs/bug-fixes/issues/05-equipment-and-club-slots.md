# 05: Equipment requests & club slots

Status: ready-for-agent
Blocked by: 04
Complexity: subtle
Touches: `app/services/equipment_request_service.py`, `app/bot/handlers/equipment_request.py`, `app/bot/handlers/equipment_request_ranges.py`, `app/bot/handlers/admin_equipment_requests.py`, `app/services/club_service.py`, `app/services/admin_booking_service.py`, `app/bot/handlers/club_slots.py`, `app/bot/handlers/admin_clubs.py`, `app/bot/handlers/admin_bookings.py` (weekly confirmation caller only), `app/bot/handlers/admin_commands_config.py` (`/add_weekly` caller only), `app/bot/keyboards/inline_kb.py` (equipment & club builders only), and corresponding tests.
Milestone: M2b

## Work

Fix equipment request range crashes, UTC display, approval/submit races, draft destruction, and unify atomic weekly/club slot reservations and safe club cancellation flows.

1. **Equipment request service (`app/services/equipment_request_service.py`):**
   - **Fix `replace_equipment_request_ranges` crash (lines 321-354):** Replace ranges cleanly on the ORM relationship (or delete with `synchronize_session=False`, expire `request.ranges`, insert new rows, commit, and reload with `populate_existing=True`) so preloaded `request.ranges` never causes `InvalidRequestError`.
   - **Fix UTC timestamp display (lines 44-45):** Convert timezone-aware `dt` in `format_equipment_datetime(dt)` to `TZ` (`dt.astimezone(TZ)`) before `strftime("%Y-%m-%d %H:%M")`.
   - **Fix Approve/Decline TOCTOU race (lines 411-456):** Lock `EquipmentRequest` with `SELECT ... FOR UPDATE` (or conditional `UPDATE equipment_requests SET ... WHERE id = :id AND status = 'submitted' RETURNING id`) before committing so concurrent Approve+Approve or Approve+Decline allows at most one decision.
2. **Equipment request handlers (`app/bot/handlers/equipment_request.py`, `equipment_request_ranges.py`, `admin_equipment_requests.py`, `inline_kb.py`):**
   - **Access control:** Require registered + `(user.allowed and not user.banned)` or `is_admin` on `equipment_request_home`, `equipment_request_view`, `start_equipment_request`, `equipment_request_rules_agree`, and `equipment_request_submit`.
   - **Do not swallow `F.location` or slash commands:** Restrict all `EquipmentRequestStates.*` text handlers to `F.text & ~F.text.startswith("/")`.
   - **Preserve draft when cancelling range edit (lines 402-408, 578-581):** Save existing `ranges`/`needed_at_text` in backup keys (`previous_ranges`, `previous_needed_at_text`) when entering edit-ranges, and restore them if the user taps Back (`equip_rngback_prev`) without replacing them.
   - **Serialized double-submit prevention (lines 636-694):**
     - Guard `equipment_request_submit` with an in-process per-user `asyncio.Lock` (keyed by `tg_user_id`, valid for this single-replica deployment).
     - Inside the lock: read and validate the draft (including verifying ranges are still in the future), clear FSM state **before** running network I/O, and strip the Submit inline keyboard from `callback.message` before/after commit.
     - Failure semantics: if DB creation fails pre-commit, restore the draft so the user can retry; once DB creation commits, keep FSM state cleared even if `bot.send_message(access_chat_id, ...)` fails (reporting `"Request #<id> saved, but admin notification failed. Contact an admin."` so retrying cannot create duplicate DB rows).
   - **Range picker fixes (`equipment_request_ranges.py`, `equipment_request.py`, `inline_kb.py`):**
     - Add `parse_mode="Markdown"` to `render_range_step`, `render_range_start_hour_picker`, and `render_range_end_hour_picker`.
     - Allow `render_range_end_day_picker` to include `start_date + 1` when `start_date` is day 29 at `23:00`.
     - Guard all `equip_rng*` / `equip_ranges_*` callbacks against missing draft/state; verify valid end hours exist before popping `ranges[-1]` in `equip_rngback_summary`.
     - Guard empty/whitespace `needed_at_text` in `equipment_request_hub_kb` (`inline_kb.py:361`).
   - **Resilient review-message refresh (`admin_equipment_requests.py:99-106`):** Catch `TelegramBadRequest` cleanly on `edit_message_text` (`"message is not modified"` / missing message) and clear FSM state on `equipment_request_refresh` / `equipment_request_edit`.
3. **Atomic weekly/club reservations & club slots (`app/services/club_service.py`, `app/services/admin_booking_service.py`, `app/bot/handlers/club_slots.py`, `app/bot/handlers/admin_clubs.py`, `app/bot/handlers/admin_bookings.py`, `app/bot/handlers/admin_commands_config.py`):**
   - **Future-only conflict helper (`admin_booking_service.py`):** Update `weekly_conflict_dates` to take `hour: int` and exclude slots where `slot_start(target_date, hour) <= now_tz()` (never cancelling already-started/completed bookings from earlier today); include Sunday (`today`) in `admin_bookable_dates` while Sunday still has future working hours.
   - **Single atomic reservation + conflict-cancellation service (`club_service.py`):**
     - Share ONE transactional command (used by `assign_weekly_slot_to_club`, `set_admin_weekly_slot`, `admin_clubs.py`, `admin_bookings.py` weekly confirm, and `/add_weekly` in `admin_commands_config.py`):
       1. Compute future conflict dates for `(weekday, hour)` across current + next bookable week.
       2. Acquire `lock_slot(db, target_date=d, hour=hour)` (from Ticket `01`) in ascending date order so concurrent `safe_create_booking` calls serialize cleanly.
       3. Upsert `WeeklySlot` (setting `club_id = club.id` for club slots, or explicitly clearing `club_id = None` for admin weekly slots).
       4. Delete future `ClubSlotCancellation` rows for that `weekly_slot_id` when ownership changes (club→club or club→admin, Decision #11), preserving past cancellation history.
       5. Delete conflicting future `Booking` rows inside the **same transaction**, returning affected `(tg_user_id, date, hour)` tuples to notify post-commit.
   - **Update `/add_weekly` (`admin_commands_config.py:22-72`):** Validate `0 <= hour <= 23`, parse weekday case-insensitively, and call the shared atomic reservation service.
   - **Other `club_service.py` fixes:**
     - `get_club_slot_occurrences` (lines 282-289): filter `ClubSlotCancellation` by `ClubSlotCancellation.weekly_slot_id.in_(slot_ids)` (matching `is_weekly_reserved_for_date`).
     - `add_leader_by_username`: verify `await db.get(Club, club_id)` exists (`"club_not_found"`) and use Ticket `04`'s `find_user_by_username` (rejecting `"ambiguous"`).
     - `create_club`: enforce `len(club_name) <= 128` (`"invalid"`) and catch `IntegrityError` from Ticket `01`'s `uq_clubs_name_lower` index cleanly as `"exists"`.
   - **Club handlers (`club_slots.py`, `admin_clubs.py`, `inline_kb.py`):**
     - `club_slots.py`: enforce `user.allowed and not user.banned`; escape `club.name` with `markdown_display`; use a **new callback prefix** `club_cancel_d_{club_id}_{YYYY-MM-DD}_{slot_id}` carrying the explicit ISO date (fixing Sunday 22:00 wrong-week cancellation) while handling legacy `club_cancel_*` callbacks with a friendly `"This menu expired. Please reopen Club slots."` prompt; guard empty `clubs` in `club_back`; omit `⬅️ Back` in `club_week_kb` for single-club leaders; guard callback parsing.
     - `admin_clubs.py`: clear FSM state on `admin_clubs_list` and `admin_club_view`, and use `.get()` with friendly expiry messages instead of `data["admin_club_id"]` / `data["admin_club_slot_weekday"]`.

## Done when

- Unit tests verify:
  - `replace_equipment_request_ranges` succeeds with preloaded `request.ranges` on a real SQLAlchemy session (SQLite and Postgres) and returns updated ranges.
  - `format_equipment_datetime` renders UTC `TIMESTAMPTZ` values in `Asia/Almaty` (`+05:00`).
  - Unapproved/banned users are blocked from equipment requests and club slots; `F.location` and `/commands` are not swallowed by `EquipmentRequestStates`.
  - Editing equipment ranges and pressing Back restores the original ranges and draft.
  - Concurrent `equipment_request_submit` calls insert exactly 1 `EquipmentRequest`; post-commit admin notification failure clears FSM state so retry cannot duplicate the row.
  - `club.name` with `_`, `*`, `[` renders safely; `club_cancel_d_` cancels the exact ISO date across Sunday 22:00 rollover; legacy `club_cancel_` returns a refresh prompt; `/add_weekly` rejects invalid hours (`99`, `-1`), accepts lowercase weekdays, and only cancels future conflicts; `weekly_conflict_dates` excludes already-started slots from today.
- Postgres concurrency tests (independent sessions, coordinated start, final state assertions) verify:
  - Concurrent `approve_equipment_request` vs `decline_equipment_request` (and double approve) allows exactly one decision.
  - Concurrent `create_club("Jazz Club")` and `create_club("jazz club")` creates exactly one club.
  - Concurrent `safe_create_booking` vs `assign_weekly_slot_to_club` / `set_admin_weekly_slot` on the same `(date, hour)` never leaves both an active weekly slot and an overlapping booking.
- `uv run ruff check app tests && uv run mypy app && uv run python -m unittest discover -s tests` pass.

## Comments

- 2026-12-18: Created from audit.
- 2026-12-18: Updated after Astra review: blocked by `04`; added per-user `asyncio.Lock` + pre/post-commit failure contract for equipment double-submit; moved `weekly_conflict_dates` + atomic weekly reservation + `/add_weekly` here using `01`'s `lock_slot`; added distinct `club_cancel_d_` prefix with legacy prompt; added Postgres concurrency tests for equipment decisions, club case-insensitive uniqueness, and booking-vs-weekly-slot races.
