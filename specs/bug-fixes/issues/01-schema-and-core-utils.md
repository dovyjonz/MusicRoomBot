# 01: Schema, migrations & core utilities

Status: ready-for-agent
Blocked by: none
Complexity: standard
Touches: `app/models/club.py`, `app/models/user.py`, `app/models/warning_event.py` (new), `app/models/__init__.py`, `app/models/gift_offer.py`, `app/models/swap_offer.py`, `alembic/versions/<new_rev>.py`, `app/services/booking_limits.py`, `app/services/config_utils.py`, `app/services/config_service.py`, `app/services/config_runtime.py`, `app/services/geo_service.py` (`normalize_geo_config` only), `app/utils/geo.py`, `app/services/calendar_service.py`, `app/services/system_status.py`, `app/bot/handlers/admin_system.py`, `app/bot/handlers/admin_commands.py`, and their unit/migration tests.
Milestone: M1

## Work

Establish clean schema invariants, shared slot-locking primitives, and safe core utilities before domain tickets run.

1. **Models & single forward Alembic migration (Decision #1 — do not edit historical applied migrations):**
   - `app/models/club.py`:
     - Change `ClubLeader.club_id` to `Mapped[int]`, `nullable=False` (matching `club: Mapped["Club"]`). In the migration, delete any orphaned `club_leaders` rows where `club_id IS NULL` before altering to `NOT NULL`.
     - Change `ClubSlotCancellation.cancelled_by_user_id` to `Mapped[int | None]`, `nullable=True`, with `ForeignKey("users.id", ondelete="SET NULL")`, and update `cancelled_by: Mapped["User | None"]` (`club.py:101`). In `downgrade()`, raise a clear `RuntimeError` if any rows have `cancelled_by_user_id IS NULL` before restoring `NOT NULL`.
     - Align `Club.name` uniqueness: replace duplicate `clubs_name_key` + non-unique `ix_clubs_name` with a single unique index (plus a case-insensitive functional unique index `uq_clubs_name_lower` on `lower(name)` so concurrent `"Jazz Club"` / `"jazz club"` inserts are enforced at the DB level).
   - `app/models/user.py`:
     - Add `Index("ix_users_banned_until", "banned_until")` (or `index=True` on `banned_until`) to match migration `b8f3a2d7c901`.
   - `app/models/warning_event.py` (new, exported in `app/models/__init__.py`, Decision #3):
     - Table `warning_events`: `id` PK, `user_id` `ForeignKey("users.id", ondelete="CASCADE")` `NOT NULL` indexed, `reason` `Text` `NOT NULL`, `triggered_auto_ban` `Boolean` `NOT NULL` `server_default=FALSE`, `reverted_at` `DateTime(timezone=True)` `NULL`, `created_at` `DateTime(timezone=True)` `NOT NULL` `server_default=func.now()`.
   - Partial unique indexes on `gift_offers` and `swap_offers` (model `__table_args__` + migration):
     - `uq_gift_offers_pending_booking`: unique on `(booking_id)` `WHERE status = 'pending'`.
     - `uq_swap_offers_pending_pair`: unique on `(giver_user_id, receiver_user_id, give_date, give_hour, want_date, want_hour)` `WHERE status = 'pending'`.
     - In the migration, cancel any pre-existing duplicate pending rows (keeping the newest `id`) before creating these partial unique indexes so live upgrades succeed cleanly.
   - Verify `alembic check` passes against a fresh Postgres DB upgraded via `alembic upgrade head`.
2. **Shared slot advisory lock (`app/services/booking_limits.py`):**
   - Add `slot_lock_key(target_date: date, hour: int) -> int` and `lock_slot(db: AsyncSession, *, target_date: date, hour: int) -> None` using `pg_advisory_xact_lock` under namespace `"musicroom:slot"` (same pattern as `lock_user_week_booking_limit`), so Tickets `03` and `05` serialize member booking creation against weekly-slot reservations on the same `(date, hour)`.
3. **`app/services/config_utils.py` & `app/services/geo_service.py` (`normalize_geo_config`):**
   - In `parse_float`, reject non-finite floats (`not math.isfinite(v)`) with error `"must be a finite number"` before range checks.
   - In `normalize_geo_config` (`geo_service.py:35-62`), also validate `math.isfinite` on persisted lat/lon/radius at read time (and `radius > 0`), falling back cleanly (radius `50.0`; invalid/unconfigured center lat/lon explicitly detectable so `location.py` rejects check-in with an admin-config error rather than accepting invalid `NaN` distances).
4. **`app/services/config_service.py`:**
   - In `parse_working_hours`, validate `0 <= start < end <= 24`; fall back to `DEFAULT_WORKING_HOURS` otherwise.
   - Make `set_config_value` concurrency-safe on first insert using PostgreSQL `insert(Config).values(...).on_conflict_do_update(...)` (or `IntegrityError` fallback for non-Postgres test doubles), preserving `invalidate_runtime_config_cache(key)` after commit.
5. **`app/services/config_runtime.py`:**
   - Expand `OPTIONAL_INT_CONFIG_KEYS` to all 6 nullable chat/topic ID keys: `{"admin_chat_id", "warning_chat_id", "access_chat_id", "member_chat_id", "member_topic_id", "equipment_topic_id"}`.
   - Fix `_CACHE` invalidation race using a monotonic cache generation counter incremented on `invalidate_runtime_config_cache` so a `get_many` DB read started before invalidation never writes stale data back into `_CACHE`.
6. **`app/utils/geo.py`:**
   - Clamp `a = min(1.0, max(0.0, a))` before `math.sqrt(1 - a)` to prevent `ValueError: math domain error` on antipodal coordinates.
7. **`app/services/calendar_service.py`:**
   - Convert `start_dt` to UTC before adding `timedelta(minutes=slot_length_minutes)` so DST transitions produce the exact intended duration.
8. **System status timezone (`app/services/system_status.py`, `app/bot/handlers/admin_system.py`, `app/bot/handlers/admin_commands.py`):**
   - Expose `"timezone": TIMEZONE` in `collect_system_status()` and render it in both handlers instead of `config.get("TIMEZONE", "")`.

## Done when

- On a separate disposable PostgreSQL DB:
  - `uv run alembic upgrade head` from empty succeeds AND `uv run alembic check` exits `0` (zero schema drift).
  - Upgrading from `a3f9c1e7b2d4` seeded with an orphan `club_leaders(club_id=NULL)` row, existing `club_slot_cancellations`, and duplicate pending `swap_offers`/`gift_offers` succeeds cleanly.
  - `downgrade -1` raises a clear `RuntimeError` when a `club_slot_cancellations` row has `cancelled_by_user_id IS NULL`, and succeeds cleanly when none are NULL.
- Postgres concurrency test verifies two independent sessions calling `set_config_value` concurrently for a brand-new key both succeed without `IntegrityError`.
- Unit tests verify:
  - `parse_float("nan", minimum=10, maximum=10000)`, `"inf"`, `"-inf"` fail; `normalize_geo_config("nan", "nan", "nan")` never returns `NaN`.
  - `parse_working_hours("25-30")` and `"22-9"` fall back to default.
  - All 6 nullable chat/topic keys are in `OPTIONAL_INT_CONFIG_KEYS`, and overlapping `get_many` + `invalidate_runtime_config_cache` never caches a stale value.
  - `distance_meters(2.5, 0.0, -2.5, 180.0)` returns a finite float without raising `ValueError`.
  - `get_google_calendar_link` produces a 60-minute UTC span across a DST transition.
  - System status output displays the configured `TIMEZONE`.
- `uv run ruff check app tests && uv run mypy app && uv run python -m unittest discover -s tests` pass.

## Comments

- 2026-12-18: Created from audit.
- 2026-12-18: Updated after Astra review: added `warning_events` model/table, partial unique indexes for pending offers, case-insensitive `clubs.name` unique index, `lock_slot` helper, read-time `normalize_geo_config` finite check, `cancelled_by` nullable type annotation, downgrade NULL guard, and `alembic check` gate.
