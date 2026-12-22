# 04: Warnings, bans, invites & user identity

Status: ready-for-agent
Blocked by: 01
Complexity: subtle
Touches: `app/services/warning_service.py`, `app/services/invite_service.py`, `app/services/kick_service.py`, `app/services/user_service.py`, `app/services/admin_user_commands.py`, `app/services/form_pass_service.py`, `app/bot/handlers/warning_appeal.py`, `app/bot/handlers/start.py`, `app/bot/handlers/admin_commands_users.py` (ban & add-admin callers), `app/bot/handlers/admin_users.py` (ban & add-admin callers), `app/bot/keyboards/inline_kb.py` (`warning_appeal_kb`), `app/bot/keyboards/admin_inline_kb.py` (`warning_revert_kb`, `warning_appeal_review_kb`), `app/bot/markdown.py`, and corresponding tests.
Milestone: M2a

## Work

Establish the shared user-lookup/ID-mutation contract, durable single-use warning/appeal workflow, unified ban command, and fixed invite/start flows that M2b tickets depend on.

1. **Invites (`app/services/invite_service.py`):**
   - In `is_user_in_member_chat` (line 54), extract `Enum.value` when `member.status` is an `Enum` (`raw = getattr(member, "status", "")`; `status = str(raw.value if isinstance(raw, Enum) else raw).lower()`) so `ChatMemberStatus.MEMBER` resolves to `"member"` instead of `"chatmemberstatus.member"`.
   - In `send_access_granted_dm` (lines 89-98), send using `parse_mode="HTML"` (HTML-escaping `intro` and rendering `invite_link` as plain/escaped text) so `_` in `https://t.me/+...` links never breaks or corrupts delivery (Decision #6). Update callers passing `*Access granted*` to HTML-safe text.
2. **Warnings, `warning_events` & unified bans (`app/services/warning_service.py`, `app/services/kick_service.py`, `app/bot/handlers/warning_appeal.py`, `app/services/admin_user_commands.py`, `app/bot/handlers/admin_commands_users.py`, `app/bot/handlers/admin_users.py`):**
   - **Reset warnings on ban expiry/clear (Decision #5):** Set `user.warnings = 0` in `unban_expired_users`, `unban_all_users`, and `allow_user` (matching `unban_user`).
   - **Fix `effective_unban_at` UTC bug (lines 52-65):** Convert timezone-aware `banned_until` to `TZ` (`banned_until.astimezone(TZ)`) before extracting `.date()` and midnight.
   - **Atomic `add_warning` + transactional `record_warning_in_tx` contract:**
     - Split DB mutation (`record_warning_in_tx(db, *, user_id, reason, appeal_allowed=True)` — does **not** commit; flushes only) from post-commit notifications (`notify_warning_outcome(bot, outcome)`), with `add_warning(...)` wrapping them in a single commit. This lets Ticket `02` persist absence + warning inside ONE transaction.
     - Inside `record_warning_in_tx`, lock `User` via `SELECT ... FOR UPDATE`. If `user.banned` is already `True`, return a no-op outcome without incrementing warnings or triggering a ban. Otherwise increment `user.warnings`, insert a `WarningEvent(user_id=user.id, reason=reason, triggered_auto_ban=did_auto_ban)`, and if `new_warnings >= MAX_WARNINGS`, apply progressive ban fields + cancel upcoming future bookings for that user (Decision #9) in the same transaction; kick from members chat + send notifications post-commit.
   - **Guard `remove_warning` underflow (lines 439-465):** Add `.where(User.warnings > 0)` on the atomic `UPDATE`.
   - **Unified manual ban command (`ban_user_by_id` / `ban_user`):**
     - Route BOTH `admin_users.py:350` AND `admin_commands_users.py:225` (`/ban_user`) through one unified ban command (returning a typed result with `status: Literal["banned", "already_banned", "not_found", "ambiguous"]`, `ban_result: BanResult | None`, `cancelled_bookings: int`).
     - Lock `User` `FOR UPDATE`; if `user.banned` is already `True`, return `"already_banned"` without incrementing `ban_count`.
     - Cancel upcoming future bookings for the banned user (Decision #9) in the same transaction, then post-commit call `kick_from_members_chat` and `notify_manual_ban`.
     - Update `kick_from_members_chat` (`kick_service.py`) to return `bool` indicating actual delivery and log clearly if `ban_chat_member` succeeds while `unban_chat_member` fails.
   - **Single-use `WarningEvent` appeal & revert (Decisions #3, #4):**
     - Pass `warning_event.id` into `warning_appeal_kb(event_id)` (`warn_appeal_ev_{event_id}`), `warning_revert_kb(event_id)` (`warn_revert_ev_{event_id}`), and `warning_appeal_review_kb(event_id)` (`warn_appeal_approve_ev_{event_id}` / `warn_appeal_decline_ev_{event_id}`).
     - In `revert_warning_event(db, bot, event_id, *, user_notice="revert")`: lock `WarningEvent` `FOR UPDATE`, verify `event.reverted_at is None`, lock `User` `FOR UPDATE`, mark `event.reverted_at = now_tz()`, decrement `user.warnings = max(0, user.warnings - 1)`, and **only** unban + decrement `ban_count` if `event.triggered_auto_ban` is `True` and `user.banned` is `True` (never lifting an unrelated manual ban!).
     - Use `revert_warning_event` for both `approve_warning_appeal` (`user_notice="appeal"`) and `warn_revert` (`user_notice="revert"`), so approving an appeal for an auto-ban also decrements `ban_count`, and duplicate clicks (Approve+Approve, Approve+Revert, Approve+Decline) are strictly single-use.
     - In `warning_appeal.py`:
       - Verify `event.user_id == current_user.id` (no IDOR) and `event.reverted_at is None`.
       - Handle legacy `warn_appeal_start_{user_id}`, `warn_appeal_approve_{user_id}`, `warn_revert_{user_id}` callbacks gracefully with an `"This warning button is expired; manage warnings from the Admin panel."` message (stripping `reply_markup=None`).
       - Pass `reply_markup=None` on all terminal message edits (including missing user/event).
3. **User identity, ID-based mutations & placeholder resolution (`app/services/user_service.py`, `app/services/admin_user_commands.py`, `app/services/form_pass_service.py`, `app/bot/handlers/start.py`):**
   - **Canonical `None` for empty usernames:** Never store `""` in `User.tg_username`—normalize empty/whitespace/`"@"` to `None` everywhere (`start.py`, `user_service.py`, `admin_user_commands.py`, `form_pass_service.py`). When a started user runs `/start` without a Telegram username, set `user.tg_username = None`.
   - **Shared duplicate-safe lookup (`find_user_by_username` in `user_service.py`, Decision #12):**
     - Query `func.lower(User.tg_username) == normalized` (returning `status="not_found"` if `normalized` is empty).
     - Return a typed lookup result distinguishing: `found` (single started user, or single placeholder if no started user), `ambiguous` (2+ started users share the username), and `not_found`.
     - Add ID-based mutation functions in `admin_user_commands.py` (`allow_user_by_id`, `revoke_user_access_by_id`, `ban_user_by_id`, `unban_user_by_id`, `delete_user_by_id`, `add_admin_by_id`), with existing username wrappers delegating via `find_user_by_username` and refusing destructive actions when `ambiguous`.
   - **Fix `allow_or_add_user` & `grant_form_pass_access`:**
     - Reuse/update the latest existing placeholder instead of inserting duplicate placeholders on repeated calls before `/start`.
     - Never mutate or delete placeholders before checking `user.banned` or `already_allowed`.
     - Remove the fragile full-name-only username reassignment fallback when a placeholder's `full_name` does not match (only merge when `placeholder.full_name` is `None` or case-insensitively equals `full_name`, and reassign any `Booking`/`ClubLeader` rows safely before deleting placeholders).
   - **Fix `resolve_start_user`:**
     - Single commit per call (remove double commit between `_bind_latest_username_placeholder` and `resolve_start_user`).
     - When a started user already exists and 1+ placeholders match their lowercased `tg_username`, merge placeholder state into the started user before deleting them: preserve `allowed = True` (unless either row is banned—ban takes precedence over `allowed=True`), fill missing `full_name`, copy ban metadata if placeholder was banned and started user wasn't, reassign any `Booking` rows, and safely merge `ClubLeader` rows (skipping `(club_id, user_id)` pairs that already exist under `uq_club_leader_club_user` before deleting duplicates).
     - Handle concurrent first `/start` `IntegrityError` on `users.tg_user_id` by rolling back and re-fetching.
   - **Fix `delete_user_by_id` / `delete_user_by_username` & `add_admin_by_username`:**
     - Delete matching `Admin` row (`Admin.tg_user_id == user.tg_user_id`) when deleting a user; rely on Ticket `01`'s `ON DELETE SET NULL` for `ClubSlotCancellation`.
     - Reject banned users in `add_admin_by_username` / `add_admin_by_id` (`AddAdminResult.USER_BANNED`) and handle that enum value in BOTH `admin_users.py:376-395` and `admin_commands_users.py`.
   - **Fix `sync_members_from_csv` (Decision #8):**
     - Normalize usernames with `.strip().lstrip("@").lower()`.
     - Add `skipped_no_username: int` to `BulkMemberSyncResult` for allowed non-admin users lacking a username.
   - **Fix `start.py` & `markdown.py`:**
     - Accept `state: FSMContext` in `cmd_start` and call `await state.clear()`.
     - Show explicit suspension message (with `format_effective_unban_at(user.banned_until)` or `"Permanent"`) when `user.banned` is `True` (not `"Access pending"`, and no admin bypass if banned).
     - Update `start.py` to send `build_approved_start_text` cleanly with `parse_mode="HTML"` (coordinated with `markdown.py` / `start_messages.py` so `*` or `\` in `full_name` never breaks `/start`), and remove `\` doubling from legacy `escape_markdown` in `markdown.py`.

## Done when

- Unit tests verify:
  - `is_user_in_member_chat` returns `True` for `ChatMemberStatus.MEMBER`/`ADMINISTRATOR`/`CREATOR` and `False` for `LEFT`/`KICKED`.
  - `send_access_granted_dm` delivers links containing `_` (`https://t.me/+ab_cd_ef`) intact using `HTML`.
  - `unban_expired_users`, `unban_all_users`, and `allow_user` all reset `user.warnings = 0`.
  - `effective_unban_at` converts UTC DB timestamps to `Asia/Almaty` (`2026-02-14 21:30Z` → `2026-02-16 00:00`).
  - Both `/ban_user` and inline ban kick from members chat, cancel future bookings, and return `"already_banned"` without incrementing `ban_count` if already banned; both `add_admin` callers handle `USER_BANNED`.
  - `revert_warning_event` only lifts a ban when `triggered_auto_ban` is `True` (never lifting a manual ban), decrements `ban_count` on overturned auto-ban appeals, and rejects duplicate revert/approve calls.
  - `warn_appeal_start` rejects mismatched `tg_user_id` and already-reverted events; legacy `user_db_id` buttons return a clean expired notice.
  - Duplicate started usernames return `"ambiguous"` instead of mutating a random row; `resolve_start_user` merges placeholder `allowed`/`banned`/`Booking`/`ClubLeader` without violating `uq_club_leader_club_user`, clears removed usernames to `None`, and commits once; `delete_user_by_id` removes `Admin` rows and succeeds when the user previously cancelled a club slot.
  - `/start` clears FSM state, renders a ban screen for banned users, and handles `*` / `\` in `full_name`.
- Postgres concurrency tests verify:
  - Concurrent `add_warning` at `2/3` triggers at most 1 auto-ban (`warnings=3, ban_count=1`).
  - Concurrent `approve_warning_appeal` + `approve_warning_appeal` (and Approve vs. Revert) on the same `WarningEvent` decrements `warnings` exactly once.
  - Deleting a user who has `ClubSlotCancellation` rows succeeds and sets `cancelled_by_user_id = NULL`.
- `uv run ruff check app tests && uv run mypy app && uv run python -m unittest discover -s tests` pass.

## Comments

- 2026-12-18: Created from audit.
- 2026-12-18: Updated after Astra review: moved to M2a before M2b; added `WarningEvent` single-use tokens, `record_warning_in_tx` contract, unified `/ban_user` + inline ban + `USER_BANNED` caller updates, ID-based mutations + ambiguity policy, safe `ClubLeader`/placeholder merge rules, and auto-cancel future bookings on ban.
