# Bug Fixes & Hardening: spec

Status: done (2026-12-18). Tickets 01-06 plus S2 landed on `fix/bug-fixes-and-history`; not pushed.
Source: Full codebase audit of `MusicRoomBot` (2026-12-18).
Checked: git `27e5e8a` (baseline: `unittest` 260 OK / 9 Postgres-only skipped, `ruff check` clean, `mypy app` clean).

## 1. Goal & current state

Eliminate verified production bugs across check-in/attendance, booking/swap/gift concurrency, warnings/bans/invites, user identity resolution, equipment requests, club slots, admin authorization/FSM handling, and schema consistency—without adding unrelated product features (tracked separately in [docs/feature-proposals.md](../../docs/feature-proposals.md)).

Verified against `27e5e8a`:

| Area | Key Verified Defects | Ticket |
| --- | --- | --- |
| Schema & core utils | `club_leaders.club_id` nullable; `club_slot_cancellations.cancelled_by_user_id` blocks user deletion; model/migration drift (`ix_users_banned_until`, `clubs.name`); no durable warning-event token or DB uniqueness on pending gifts/swaps; `parse_float` accepts `NaN`/`inf` and `normalize_geo_config` accepts stored non-finite values; `distance_meters` crashes on antipodal coords; working-hours parser unvalidated; `OPTIONAL_INT_CONFIG_KEYS` incomplete; config cache invalidation race; `TIMEZONE` blank in system status; DST bug in calendar link | [01-schema-and-core-utils.md](issues/01-schema-and-core-utils.md) |
| Warnings, bans, invites & users | `is_user_in_member_chat` always returns `None` (`ChatMemberStatus` str on Py3.11+); raw `invite_link` breaks under legacy Markdown; unbanning leaves `warnings=3` (instant re-ban); gap between `banned` check and atomic increment in `add_warning` + `remove_warning` negative underflow; appeal IDOR & replay (`user_db_id`-only buttons); manual ban via `/ban_user` bypasses `ban_user`, neither kicks nor cancels future bookings nor guards re-ban; `effective_unban_at` UTC bug; duplicate/ambiguous `tg_username` crashes (`MultipleResultsFound`); placeholder deletion loses admin grants/crashes FK; `/start` doesn't clear FSM or show ban status | [04-warnings-bans-invites-users.md](issues/04-warnings-bans-invites-users.md) |
| Check-in, geo & reminders | `location.py:127` reuses `AsyncSession` outside its managed `async with` scope; `F.text.is_()` dead handler (`location.py:157`); blocking bot grants absence immunity (`geo_service.py:313`); check-in success & expiry lack shared conditional transition and commit absence before adding warning; `geo_service` scans only 2 hours while config allows `late_minutes=1440`; expired check-in leaves location keyboard stuck; `reminder_hours == 0` fires at slot start | [02-checkin-attendance-reminders.md](issues/02-checkin-attendance-reminders.md) |
| Bookings, swaps, gifts & schedule | Missing reset-gate/week/working-hours checks on booking callbacks; `flash_book` lacks semaphore, breaks after restart, races on text edit; Sunday 22:00 hides active Sunday bookings in `My bookings`; `accept_swap_offer` AB-BA deadlocks, bypasses weekly limit cross-week, leaks attendance flags, orphans `GiftOffer`s, crashes with `KeyError`; `accept_gift_offer` lacks row locks on offer & booking (already has weekly advisory lock); `delete_booking` deletes by ID alone after ownership check; `schedule` unauthenticated and lacks 4096-char chunking | [03-bookings-swaps-gifts.md](issues/03-bookings-swaps-gifts.md) |
| Equipment requests & club slots | `replace_equipment_request_ranges` crashes with `InvalidRequestError`; equipment timestamps render in UTC; approve/decline TOCTOU race; concurrent double-submit duplicates; edit-ranges Back wipes draft; equipment/club missing auth; weekly-slot assignment & conflict cancellation are non-atomic; `set_admin_weekly_slot` leaks `club_id`; `assign_weekly_slot_to_club` skips conflict cancellation & leaves mismatched `ClubSlotCancellation`; raw `club.name` Markdown crash; relative `"this"`/`"next"` cancels wrong week at Sunday 22:00 | [05-equipment-and-club-slots.md](issues/05-equipment-and-club-slots.md) |
| Admin panel & routing | Missing admin auth on `userlist_prev`/`next`/`close`; admin user actions keyed by username break/mis-target users without username; admin Back buttons never clear FSM + router order swallows commands & GPS check-ins; inline config lacks bounds; `admin_bulk` uncaught `UnicodeDecodeError`; `render_user_summary` shows past booking as "Next"; `weekly_conflict_dates` & `/add_weekly` cancel past bookings; `edit_or_answer` tries `edit_text` on user messages & duplicates on not-modified; `error_handler` ignores forum topics | [06-admin-panel-and-routing.md](issues/06-admin-panel-and-routing.md) |

## 2. Rules

- **Hot files & strict file ownership:**
  - `alembic/versions/` & `app/models/` — single new forward migration + model updates in Ticket `01` only (do **not** edit historical applied migrations; see Decision #1).
  - `app/services/booking_limits.py` — `lock_slot(db, target_date, hour)` added in Ticket `01` so `03` and `05` share slot-level serialization without cross-ticket edits.
  - `app/services/user_service.py` & `app/services/warning_service.py` — owned by Ticket `04` (completed in M2a before M2b starts, so `02`, `03`, and `05` consume settled contracts).
  - `app/services/booking_service.py` — owned by Ticket `03` only (`build_status_summary` HTML/Markdown fix lives in `03`, not `04`).
  - `app/bot/keyboards/inline_kb.py` — touched by `03` (booking/gift/swap builders), `04` (`warning_appeal_kb`), and `05` (equipment/club builders). Because `04` lands in M2a before `03`/`05`, only `03` and `05` touch distinct functions in M2b (land sequentially if sharing a checkout).
  - `app/bot/main.py`, `app/bot/ui.py`, `app/bot/handlers/admin_inputs.py` — owned by Ticket `06` only (M3).
- **Shared lock order (mandatory across `02`, `03`, `04`, `05`):**
  1. Advisory locks first (canonical order): per-slot `lock_slot(db, date, hour)` ordered by `(date, hour)` ascending, then per-user-week `lock_user_week_booking_limit(db, user_id, week_start)` ordered by `(user_id, week_start)` ascending.
  2. Row locks (`SELECT ... FOR UPDATE`) next: `Booking` rows ordered by `Booking.id ASC`, then `GiftOffer` ordered by `GiftOffer.id ASC`, then `SwapOffer` ordered by `SwapOffer.id ASC`, then `User` ordered by `User.id ASC`.
  - Never lock `GiftOffer` or `SwapOffer` before locking the underlying `Booking` row(s).
- **Transaction conventions:** Follow [docs/transaction-conventions.md](../../docs/transaction-conventions.md)—command services own one commit per business operation, query services never commit, and handlers never use sessions outside their managed `async with` scope.
- **User-facing copy rule (Decision #13)** — Prefer en dashes for ranges. Use em dashes sparingly when they help readability. Present new or modified Telegram strings to the owner for review before committing.
- **Database testing:** Never point tests at a production DB. Concurrency and migration tests use disposable PostgreSQL databases (`MUSICROOM_POSTGRES_TEST_DATABASE_URL` and a separate Alembic-migrated DB).
- **Pattern files:**
  - Advisory locks: [app/services/booking_limits.py](../../app/services/booking_limits.py)
  - Postgres concurrency tests: [tests/test_booking_concurrency_postgres.py](../../tests/test_booking_concurrency_postgres.py)
  - Reminder Postgres tests: [tests/test_reminder_postgres.py](../../tests/test_reminder_postgres.py)

## 3. Scope & tickets

Six vertical slices under `specs/bug-fixes/issues/`:

1. [01: Schema, migrations & core utilities](issues/01-schema-and-core-utils.md)
2. [04: Warnings, bans, invites & user identity](issues/04-warnings-bans-invites-users.md)
3. [02: Check-in, geo attendance & reminders](issues/02-checkin-attendance-reminders.md)
4. [03: Bookings, flash book, swaps, gifts & schedule](issues/03-bookings-swaps-gifts.md)
5. [05: Equipment requests & club slots](issues/05-equipment-and-club-slots.md)
6. [06: Admin panel auth, FSM hygiene & routing](issues/06-admin-panel-and-routing.md)

## 4. Build order

| Milestone | Tickets | Leaves working |
| --- | --- | --- |
| M1 — Foundation | `01` | Clean Alembic head verified via `alembic check` against migrated Postgres; `warning_events` table & partial unique indexes; `lock_slot` helper; safe numeric/working-hours/geo/config-cache/calendar/status utilities |
| M2a — Identity, warnings & invites | `04` | Durable `warning_events`-backed appeal/revert; unified ban/kick/cancel-future-bookings command; ID-based user mutations & ambiguity-safe lookup; fixed `is_user_in_member_chat` & HTML invite DM; `/start` FSM clear & ban screen |
| M2b — Domain flows (parallelizable) | `02`, `03`, `05` | Check-in/reminders atomic & race-safe; bookings/swaps/gifts/schedule deadlock-free & validated; equipment requests & club weekly reservations atomic & timezone-correct |
| M3 — Admin & routing integration | `06` | Admin auth closed, ID-based callbacks with legacy-button refresh prompts, router ordering & `set_state(None)` confirmation-safe FSM hygiene, shared UI/error handling fixed |

## 5. Decisions

| # | Question | Choice |
| --- | --- | --- |
| 1 | Fix historical Alembic `downgrade()` bugs in place or only add a new forward migration? | *Assumed* — Add **one new forward migration** in `01` (do not rewrite already-applied historical revisions). In its `downgrade()`, raise a clear `RuntimeError` if any `club_slot_cancellations.cancelled_by_user_id IS NULL` rows exist rather than crashing opaquely or silently deleting cancellation history. |
| 2 | Allow cross-week swaps or forbid them? | *Assumed* — **Forbid cross-week swaps** (`start_and_end_of_week(give_date) != start_and_end_of_week(want_date)` rejected in `create_swap_offer` and `accept_swap_offer`). Guarantees swaps are net-zero on weekly limits without multi-week lock ordering. |
| 3 | How to distinguish auto-bans from manual bans and prevent appeal/revert replay? | *Assumed* — Add a lightweight `warning_events` table in `01` (`id`, `user_id`, `reason`, `triggered_auto_ban`, `reverted_at`, `created_at`). Appeal and revert buttons carry `event_id` (not just `user_db_id`), making every decision single-use (`WHERE reverted_at IS NULL`) and tracking `triggered_auto_ban` explicitly rather than matching `ban_reason` strings. Legacy `user_db_id`-only buttons return a friendly expired notice. |
| 4 | Should `approve_warning_appeal` decrement `ban_count` if the appeal overturned an auto-ban? | *Assumed* — **Yes** (`decrement_ban_count=True` when `event.triggered_auto_ban` is `True`), matching `revert_latest_warning`. |
| 5 | Should `unban_expired_users`, `unban_all_users`, and inline `allow_user` reset `user.warnings = 0`? | **Owner, 2026-12-18** — Yes: warnings reset to `0` whenever a ban expires or is cleared. |
| 6 | How to fix legacy Telegram `"Markdown"` escaping failures on `invite_link` and `*full_name*`? | *Assumed* — Use `parse_mode="HTML"` with `html.escape` in `send_access_granted_dm` (`04`) and `build_status_summary` / `start.py` (`03`/`04`), so `_` in `https://t.me/+...` and `*` / `\` in user names never break or corrupt messages. |
| 7 | How should `schedule_handler` (`📅 Schedule`) gate access? | *Assumed* — Require registered user with `(user.allowed and not user.banned)` or `is_admin`. |
| 8 | How should `sync_members_from_csv` treat allowed users without a Telegram username? | *Assumed* — Keep non-admin username-less users unrevoked (since CSV is keyed by username) and report `skipped_no_username` in the sync summary for manual admin review. |
| 9 | Should banning a user (auto or manual) kick them from members chat and cancel their future bookings? | *Assumed* — **Yes**: both manual and auto bans kick via `kick_from_members_chat` and cancel upcoming future bookings (notifying member chat with Flash Book). |
| 10 | What range should `late_minutes` support? | *Assumed* — Enforce **`1 <= late_minutes <= 59`** in both slash commands and inline config (must be `< 60` so check-in windows don't span multiple slots, and `>= 1` so prompts can open), while also expanding `geo_service.py` Phase B to scan a bounded lookback of overdue unfinalized bookings from the last 24h (recovering from bot downtime cleanly). |
| 11 | When converting a club weekly slot to an admin weekly slot (`set_admin_weekly_slot`), do existing future `ClubSlotCancellation` rows survive? | *Assumed* — **Delete future `ClubSlotCancellation` rows** for that `weekly_slot_id` when reassigning ownership (club→club or club→admin) so the new owner's reservation is active as expected, while preserving past cancellation rows for history. |
| 12 | How should username-based lookups behave when multiple started `User` rows share the same lowercased `tg_username`? | *Assumed* — For destructive/admin mutations (`ban`, `unallow`, `delete`, `add_warning`, `add_admin`, `gift`), return an explicit `"ambiguous_username"` error (instructing the admin to use the user search / ID panel) rather than silently acting on the highest ID. Placeholder-only duplicates are merged/cleaned safely; remove the fragile full-name-only username reassignment fallback when placeholder `full_name` doesn't match. |
| 13 | Style and review gate for user-facing Telegram strings? | **Owner, updated 2026-12-21** — Use en dashes for ranges and em dashes sparingly. Present all new or edited user-facing strings to the owner for review before committing. |

## 6. Out of scope

New product features (documented for discussion in [docs/feature-proposals.md](../../docs/feature-proposals.md)):
- Club booking attendance tracking / club member rosters / wall QR check-in
- Time-staged or same-day dynamic weekly booking limits
- Early check-out button & notifications
- Semester-based ban dates and 1-year / permanent ban duration picker (beyond resetting warnings on ban expiry, fixed in Ticket `04`)
- Preserving historical bookings past `weekly_reset` / admin analytics dashboard
- Redis FSM/rate-limit/flash-book storage (single-replica deployment stays as documented)

## 7. Acceptance criteria

1. `uv run ruff check app tests` exits `0`.
2. `uv run mypy app` exits `0`.
3. `uv run python -m unittest discover -s tests` exits `0` with regression tests for every ticket.
4. On a **separate disposable PostgreSQL database** upgraded from empty via `uv run alembic upgrade head` (not `Base.metadata.create_all()`), `uv run alembic heads` reports one head AND `uv run alembic check` exits `0` (zero schema drift between migrations and ORM metadata). Upgrading from previous head `a3f9c1e7b2d4` seeded with an orphan `club_leaders(club_id=NULL)` row and existing `club_slot_cancellations` rows succeeds cleanly.
5. With `MUSICROOM_POSTGRES_TEST_DATABASE_URL` set against a disposable PostgreSQL database, independent-session coordinated-start concurrency tests (with bounded timeouts and final persisted-state assertions) pass for:
   - `set_config_value` concurrent first insert for a new key
   - `create_club` concurrent case-insensitive duplicate creation
   - `handle_location` (both verified check-in AND late check-in) racing with `process_geo_checks` expiry (mutually exclusive outcome, atomic absence + warning, at most 1 warning)
   - `accept_swap_offer` concurrent opposite & competing swaps (zero deadlocks, competing offers cancelled)
   - `accept_gift_offer` vs `accept_gift_offer`, `accept_gift_offer` vs `decline_gift_offer`, `accept_gift_offer` vs `accept_swap_offer`, and `delete_booking` vs transfer (single winner, no former-owner deletion)
   - `safe_create_booking` racing with `assign_weekly_slot_to_club` / `set_admin_weekly_slot` on the same slot (no overlapping booking + active weekly slot)
   - `add_warning` concurrent warnings at `2/3` and `approve_warning_appeal` / `revert_warning_event` concurrent replay (at most 1 ban, single-use event revert)
   - `replace_equipment_request_ranges` on a real session with preloaded `ranges`, and concurrent `approve_equipment_request` vs `decline_equipment_request`
   - `delete_user_by_id` / `delete_user_by_username` on a user who previously cancelled a club/weekly slot.
6. Every ticket's `Done when` checklist in `issues/01` through `issues/06` passes.
7. Review punctuation in context, including time ranges. All new and edited user-facing strings have been presented to the owner and approved before committing.

## 8. Verification

```bash
# Static & unit checks
uv run ruff check app tests
uv run mypy app
uv run python -m unittest discover -s tests
uv run alembic heads

# Disposable Postgres integration & concurrency suite
MUSICROOM_POSTGRES_TEST_DATABASE_URL="postgresql+asyncpg://musicroom:musicroom@localhost:5432/musicroom_test" \
  uv run python -m unittest discover -s tests

# Separate fresh Postgres database for Alembic upgrade + drift check
DATABASE_URL="postgresql+asyncpg://musicroom:musicroom@localhost:5432/musicroom_alembic_check" \
  uv run alembic upgrade head
DATABASE_URL="postgresql+asyncpg://musicroom:musicroom@localhost:5432/musicroom_alembic_check" \
  uv run alembic check
```

## Comments

- 2026-12-18: Initial spec drafted from full codebase audit (`27e5e8a`).
- 2026-12-18: Revised after cross-family review (`gpt-6.3-astra` medium): re-sequenced M2 into M2a (`04`) → M2b (`02`, `03`, `05`); added `warning_events` table and partial unique indexes to `01`; fixed FSM confirmation payload preservation (`set_state(None)` in `06`); specified unified lock ordering, atomic attendance+warning transactions, bounded overdue scan + `late_minutes` bounds, `alembic check` migration gate, ID-based mutations with legacy callback refresh prompts, and auto-cancel on ban.
- 2026-12-18: Added Owner copy rule (Decision #13): no long dashes (`—`/`–`) in user-facing Telegram text, and present all new/edited strings for owner review before committing.
- 2026-12-18: Implemented. Commits f7c741d (01), 2a15df8 (04), fe01877 (03), 93a05fb (02), 1e6253a (05), add3bbe (review fixes), 9516b4d (06), e3f41df (ban vs booking race), 0e51199 (S2 history + stats), 059e8dc (final-review fixes). verify.sh PASS at 059e8dc: ruff, mypy, 449 unittests incl. Postgres concurrency and migration-from-a3f9c1e7b2d4 tests, single alembic head, fresh-DB upgrade + `alembic check`, diff-check. Final cross-family reviews: Opus (04/03/02/05), Gemini Neon (01/06/S2), all PASS. Known non-blocking items: preset config callbacks (`admin_config_flow._handle_numeric_config`) trust the preset value without re-checking bounds (admin-only); bulk revoke summary label "Notified kicked users (DM):" also counts DM-only revokes (copy change needs owner approval); some admin_users Telegram I/O runs inside an already-committed DB session; no Postgres test for the booking-commits-first order in 05.
- 2026-12-21. Owner softened Decision 13. The earlier blanket dash restriction is superseded. Historical task briefs and completion records describe the earlier release.
