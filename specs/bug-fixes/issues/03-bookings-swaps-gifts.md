# 03: Bookings, flash book, swaps, gifts & schedule

Status: ready-for-agent
Blocked by: 04
Complexity: subtle
Touches: `app/services/booking_service.py`, `app/services/booking_queries.py`, `app/services/swap_service.py`, `app/services/schedule_service.py`, `app/bot/handlers/booking.py`, `app/bot/handlers/booking_flow.py`, `app/bot/handlers/booking_guards.py`, `app/bot/handlers/flash_book.py`, `app/bot/flash_book_store.py`, `app/bot/handlers/my_bookings.py`, `app/bot/handlers/swap.py`, `app/bot/handlers/schedule.py`, `app/bot/keyboards/inline_kb.py` (booking/gift/swap builders only), and corresponding tests including `tests/test_booking_concurrency_postgres.py`.
Milestone: M2b

## Work

Enforce shared lock ordering and auth/reset/working-hours invariants across booking creation, cancellation, flash book, swaps, gifts, and schedule rendering.

1. **Booking guards, flow, creation & cancellation (`booking_guards.py`, `booking_flow.py`, `booking_service.py`, `booking.py`, `flash_book.py`, `flash_book_store.py`):**
   - `booking_guards.py`: In `require_allowed_user`, check `user.banned` *before* `not user.allowed` and display a suspension notice (with `format_effective_unban_at(user.banned_until)` or `"Permanent"`) without the access form link.
   - `booking_service.py`:
     - In `_safe_create_booking`, acquire `lock_slot(db, target_date=b_date, hour=b_hour)` (from Ticket `01`) before checking `is_weekly_reserved_on_date` and acquiring `lock_user_week_booking_limit`, following the spec's shared lock order so concurrent weekly-slot assignment in Ticket `05` cannot overlap a new booking.
     - In `delete_booking` / `_do_delete_booking`, make non-admin deletion owner-qualified: `DELETE FROM bookings WHERE id = :id AND user_id = :user_id` (and lock `Booking` `FOR UPDATE` before checking ownership/late-warning), preventing a former owner from deleting a booking right after transferring it via swap or gift.
     - In `build_status_summary`, render with HTML escaping (`html.escape` for `user.full_name`, coordinated with Ticket `04`'s `start.py` `parse_mode="HTML"`, Decision #6) so `*` or `\` in names never crashes `/start`.
   - `booking.py`:
     - Use `require_allowed_user` in `handle_booking_back_days` and `handle_booking_recover_days`.
     - Check `is_reset_in_progress()` in `handle_pick_day`, `handle_pick_hour`, and `handle_book_consecutive`.
     - Validate callback arguments (`ValueError`/`IndexError`, `0 <= weekday_idx <= 6`, `0 <= hour <= 23`, `target_date in get_current_week_dates()`, `target_date.weekday() == weekday_idx`, and `hour` within `get_working_hours`).
     - Pass `parse_mode="Markdown"` wherever `BUSY_TEXT` is sent (lines 71, 246).
     - In `handle_book_consecutive`, verify the `prev_date`/`prev_hour` booking still belongs to `user.id` before rendering the two-slot summary, and use `edit_or_answer` after commit instead of raw `callback.message.edit_text`.
   - `booking_flow.py`: Snapshot `week_dates = get_current_week_dates()` once per call (use `week_dates[weekday_idx]` instead of calling `get_current_week_date` in the loop) and batch-query `WeeklySlot` + `ClubSlotCancellation` instead of up to 91 sequential queries under `BOOKING_SEM`.
   - `flash_book.py` & `flash_book_store.py`:
     - Enforce `is_reset_in_progress()`, `acquire_booking_slot()` / `release_booking_slot()`, `0 <= b_hour <= 23`, bookable-week membership, and working hours.
     - Check `if user.banned:` *before* `if not user.allowed:`.
     - Fix restart & winner/loser race: on `status == "success"`, edit the stored flash message or fall back to editing `callback.message` when `pop_flash_message` returns `None`; on `status == "taken"`, do **not** pop the store entry out from under the winner—only strip `callback.message`'s reply markup if no pending entry exists in the store. Prune past entries in `flash_book_store`.
2. **Sunday 22:00 rollover without inflating weekly count (`booking_queries.py`, `my_bookings.py`):**
   - Keep `get_user_bookings` / `count_user_bookings_this_week` strictly scoped to the current bookable week (so `build_status_summary`'s `X / weekly_limit` is never inflated by Sunday carryover).
   - Add a dedicated `get_visible_user_bookings(db, user_id)` in `booking_queries.py` used by `my_bookings.py` (`_render_bookings_hub`) that returns the current bookable week's bookings **plus** any remaining active/upcoming bookings on `today_tz()` (`slot_start + slot_length > now_tz()`), deduplicated and ordered by `(date, hour)`.
3. **Swaps (`swap_service.py`, `swap.py`):**
   - Enforce `allowed and not banned` for both giver and receiver in `create_swap_offer` and `accept_swap_offer` (and `require_allowed_user` in `swap.py`).
   - **Forbid cross-week swaps (Decision #2):** Reject in both `create_swap_offer` and `accept_swap_offer` when `start_and_end_of_week(give_date) != start_and_end_of_week(want_date)`.
   - **Duplicate swap serialization:** Rely on Ticket `01`'s `uq_swap_offers_pending_pair` partial unique index (catching `IntegrityError` cleanly as `"already_exists"` / `"pending_offer_exists"`).
   - **Shared deadlock-free lock order in `accept_swap_offer`:**
     1. Read the offer's slot coordinates (`give_date, give_hour`, `want_date, want_hour`) unlocked first (or look up the two `Booking` IDs).
     2. Lock both `Booking` rows in deterministic **`Booking.id ASC` order** (`SELECT ... WHERE ... ORDER BY Booking.id ASC FOR UPDATE`).
     3. Lock any pending `GiftOffer` rows on those two bookings (`ORDER BY GiftOffer.id ASC FOR UPDATE`).
     4. Lock the target `SwapOffer` and all competing pending `SwapOffer` rows touching either slot (`ORDER BY SwapOffer.id ASC FOR UPDATE`), then re-verify `offer.status == "pending"`, `giver_b.user_id == offer.giver_user_id`, `receiver_b.user_id == offer.receiver_user_id`, and both slots are still future.
     5. Swap `user_id`s, reset all attendance/reminder/assigned fields (`_reset_booking_attendance_for_gift`-equivalent, setting `booking_source="swapped"`), cancel competing `SwapOffer`s AND cancel pending `GiftOffer`s on both bookings, then commit once.
   - **Fix `swap.py` handler defects:** Guard `data.get("swap_target_date")` (no `KeyError`), clear `offer_booking_id` in `/swap`, validate `offer_b.user_id == user.id` and future slot on `myb_swap_*`, replace `.scalar_one()` (line 239) with `.scalar_one_or_none()`, fallback giver display name (`"A member"`) so receiver is always notified, call `safe_answer_callback` on all paths in `handle_swap_accept`/`handle_swap_decline`, and add a `⬅️ Back` button on empty swap days.
4. **Gifts (`booking_service.py`, `my_bookings.py`):**
   - `gift_booking_to_username`: use Ticket `04`'s `find_user_by_username` (rejecting `"ambiguous"` cleanly), verify giver is `allowed and not banned`, verify `recipient.tg_user_id is not None`, lock `Booking` `FOR UPDATE`, and handle `uq_gift_offers_pending_booking` `IntegrityError` cleanly as `"pending_offer_exists"`.
   - `accept_gift_offer` & `decline_gift_offer`: follow the **exact same lock order** as swaps—acquire `lock_user_week_booking_limit` first (in `accept_gift_offer`), then lock `Booking` `FOR UPDATE`, then lock `GiftOffer` `FOR UPDATE`, and re-verify `offer.status == "pending"` and `booking.user_id == offer.giver_user_id` **after** locking before transferring/declining.
   - `my_bookings.py`: pass `parse_mode="Markdown"` on giver accept/decline DMs (lines 379, 426); use `_display_user(giver)` instead of `_display_username(giver)` when giver has `full_name` but no username; clear state (or show Cancel button) on `pending_offer_exists`; restrict `GiftBookingStates.waiting_username` to `F.text & ~F.text.startswith("/")` so `F.location` and slash commands are never swallowed; remove dead `@router.message(F.text == "🎵 Book a slot")` decorator (line 91); guard callback parsing.
5. **Schedule (`schedule.py`, `schedule_service.py`):**
   - Gate `schedule_handler` on registered + `(user.allowed and not user.banned)` or `is_admin` (Decision #7).
   - Include any active bookings or weekly slots outside narrowed working hours (sorted by hour).
   - Split rendered schedule text into chunks `<= 4096` chars (splitting on day boundaries where possible) before sending.

## Done when

- Unit tests verify:
  - Banned users receive a suspension notice (not `"Access: Pending"`) across booking, flash book, swap, gift, and schedule flows.
  - `handle_pick_hour`, `handle_book_consecutive`, and `handle_flash_book` reject during reset, outside working hours, and outside the bookable week.
  - `flash_book` edits `callback.message` when `flash_book_store` is empty and preserves winner edit on winner/loser race.
  - Sunday 22:05 `get_visible_user_bookings` shows an upcoming Sunday 23:00 booking while `build_status_summary` still counts only next week's bookings against `weekly_limit`.
  - Cross-week swap is rejected; swap resets attendance fields and cancels pending `GiftOffer`s; stale `swap_hour_*` does not raise `KeyError`; `/swap` clears stale `offer_booking_id`.
  - Gift to placeholder (`tg_user_id=None`) or ambiguous username is rejected; giver notifications include `parse_mode="Markdown"`.
  - Schedule output >4096 chars splits cleanly and includes bookings outside narrowed working hours.
- Postgres concurrency tests (independent sessions, coordinated start, bounded timeout, final persisted-state assertions) verify:
  - Concurrent opposite & competing `accept_swap_offer` calls complete with zero deadlocks.
  - Concurrent `accept_gift_offer` vs `accept_gift_offer`, `accept_gift_offer` vs `decline_gift_offer`, `accept_gift_offer` vs `accept_swap_offer`, and `delete_booking` vs `accept_gift_offer`/`accept_swap_offer` never deadlock, never produce double winners, and never let a former owner delete a transferred booking.
  - Concurrent duplicate `create_swap_offer` and `gift_booking_to_username` produce at most one pending row.
- `uv run ruff check app tests && uv run mypy app && uv run python -m unittest discover -s tests` pass.

## Comments

- 2026-12-18: Created from audit.
- 2026-12-18: Updated after Astra review: blocked by `04`; unified Booking→GiftOffer→SwapOffer lock ordering; added owner-qualified `delete_booking`, `lock_slot` in `_safe_create_booking`, separate `get_visible_user_bookings` for Sunday rollover, `~F.text.startswith("/")` guard, `inline_kb.py` in Touches, and gift-vs-swap / cancel-vs-transfer Postgres concurrency tests.
