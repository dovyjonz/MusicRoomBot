# Planned Bug Fixes

This document summarizes the verified defects in MusicRoomBot (revision `27e5e8a`) and the fixes planned before new features are built. For implementation tickets, lock ordering, and test gates, see [specs/bug-fixes/spec.md](../specs/bug-fixes/spec.md).

## Overview

A full codebase audit identified reliability, security, concurrency, and data-integrity defects across six areas:

| Area | Primary Risk | Planned Fix |
| --- | --- | --- |
| Attendance & reminders | Missed check-ins, double warnings, connection leaks | Atomic transitions, bounded expiry scans, fixed filters |
| Bookings, swaps & gifts | Deadlocks, limit bypasses, lost slots | Shared lock order, reset/hours validation, restart-safe flash book |
| Warnings, bans & invites | Broken invite links, instant re-bans, appeal replay | HTML invite DMs, warning resets, single-use warning events |
| User identity & access | Crashes on duplicate or missing usernames, auth bypasses | ID-based admin actions, safe placeholder merges, ban guards |
| Equipment & club slots | Deterministic crashes, UTC timestamps, wrong-week cancels | Clean ORM range updates, local timezone formatting, ISO-date callbacks |
| Admin panel, UI & schema | Unauthorized user-list access, swallowed commands, drift | Auth checks, router/FSM hygiene, forward Alembic migration |

---

## 1. Attendance Check-In and Reminders

- **Session reuse after check-in:** `location.py` builds the reply keyboard after exiting its `async with AsyncSessionLocal()` block, reusing a closed session on every successful check-in. *Fix:* Build the keyboard inside the session scope.
- **Dead location-permission handler:** The fallback handler for blocked GPS permissions uses identity comparison (`F.text.is_(...)`) instead of equality (`==`), so it never runs. *Fix:* Use `==` and test filter resolution directly.
- **Absence immunity when the bot is blocked:** The expiry job only marks bookings absent if `location_prompted` is `True`. If a user blocks the bot (or a restart overlaps the check-in window), they are never marked absent or warned. *Fix:* Decouple expiry from `location_prompted` and scan a bounded 24-hour lookback for overdue unverified slots.
- **Check-in vs. expiry race conditions:** Concurrent check-in and expiry jobs write attendance flags without row locks, and expiry commits absence before recording the warning. A user can receive two warnings for one absence, or lose a warning on failure. *Fix:* Lock the booking chain, update absence and warning in one transaction, and make verification and expiry mutually exclusive.
- **Consecutive-slot and UI gaps:** Booking a second consecutive hour after the first hour already started skips check-in for the new hour; expired check-ins leave the "Send Location" keyboard stuck; `reminder_hours = 0` fires a reminder at slot start instead of disabling it; `late_minutes` allows values up to `1440` despite a 2-hour scan window. *Fix:* Treat unprocessed slots after finalized predecessors as new chains, restore the main menu on expiry, skip hourly reminders when `reminder_hours <= 0`, and restrict `late_minutes` to `1..59`.

## 2. Bookings, Swaps, Gifts, and Schedule

- **Bypassed booking guards:** Booking callbacks and flash book do not check `is_reset_in_progress()`, bookable-week membership, or working hours, and flash book bypasses the in-process concurrency semaphore during burst traffic. *Fix:* Enforce all four guards across every booking entry point.
- **Flash-book restart and race bugs:** After a bot restart, the in-memory flash-book registry is empty, leaving the "Book" button active on claimed group posts. A losing tap can also pop the registry entry before the winner updates the message. *Fix:* Fall back to editing `callback.message`, preserve the entry for the winner, and prune stale entries.
- **Sunday 22:00 visibility gap:** After the Sunday 22:00 week rollover, upcoming Sunday 22:00–23:00 bookings disappear from **My bookings**. *Fix:* Add a dedicated visibility query for **My bookings** that includes remaining active/upcoming slots for today without inflating next week's quota count.
- **Swap deadlocks and invariant leaks:** `accept_swap_offer` locks bookings and offers in conflicting orders (causing PostgreSQL AB-BA deadlocks), allows cross-week swaps that bypass `weekly_limit`, leaves prior check-in/absence flags attached to swapped slots, leaves orphaned `GiftOffer` rows that block future gifting, and crashes with `KeyError` on stale buttons. *Fix:* Forbid cross-week swaps, enforce a single `Booking -> GiftOffer -> SwapOffer` lock order, reset attendance fields and cancel pending gifts on swap, and guard missing state keys.
- **Gift races and unsafe deletion:** Gift acceptance lacks row locks on the offer and booking, allows gifting to unstarted placeholder accounts, and sends raw Markdown asterisks to the giver. Booking deletion checks ownership before deleting by ID alone, letting a former owner delete a transferred booking. *Fix:* Lock bookings before offers, reject placeholder recipients, add `parse_mode="Markdown"`, and require `WHERE id = :id AND user_id = :user_id` on user deletion.
- **Unauthenticated and unbounded schedule:** `📅 Schedule` has no access check (exposing member names to unregistered or banned users), omits bookings outside narrowed working hours, and crashes when a busy week exceeds Telegram's 4,096-character limit. *Fix:* Require allowed member or admin access, include out-of-hours bookings, and split output across messages.

## 3. Warnings, Bans, and Invites

- **Broken group-membership detection:** `is_user_in_member_chat` converts `ChatMemberStatus` with `str()`, which evaluates to `'chatmemberstatus.member'` on Python 3.11+ and never matches. As a result, the bot creates and sends a new single-use invite link even to existing group members. *Fix:* Read `.value` on `Enum` statuses.
- **Corrupted invite links:** Raw invite URLs (`https://t.me/+...`) are sent under legacy Telegram `"Markdown"`, where `_` characters fail delivery or silently corrupt the link. *Fix:* Send access-granted DMs using `HTML` with escaped text.
- **Instant re-bans after unbanning:** Automatic ban expiration (`unban_expired_users`), bulk unban, and inline **Allow access** clear `banned` without resetting `warnings` to `0`, so the next warning immediately triggers another ban. *Fix:* Reset `warnings = 0` whenever a ban expires or is cleared.
- **Warning and ban races:** `add_warning` checks `banned` before updating, allowing concurrent warnings to increment a banned user past `3/3` and double-ban; `remove_warning` can underflow below `0`; `/ban_user` bypasses the shared ban command; manual bans neither kick from the members chat nor cancel future bookings; unban dates from UTC timestamps display 24 hours early. *Fix:* Lock `User` rows during warning/ban mutations, convert `banned_until` to local timezone before formatting, unify ban commands, kick banned users, and cancel their upcoming bookings.
- **Appeal IDOR and replay:** Warning appeal and revert buttons encode only `user_db_id`, letting any user forge an appeal for another account and letting duplicate admin clicks remove multiple warnings or lift an unrelated manual ban. *Fix:* Introduce a `warning_events` table and bind appeal/revert buttons to single-use `event_id` tokens with explicit `triggered_auto_ban` tracking.

## 4. User Identity and Access Control

- **Duplicate and empty usernames:** Storing `""` instead of `None` for users without Telegram handles and inserting duplicate placeholder rows causes `MultipleResultsFound` crashes across admin, club, and gift flows. *Fix:* Store `None` for empty handles, clear removed handles on `/start`, reuse existing placeholders, and return explicit ambiguity errors instead of mutating an arbitrary duplicate.
- **Destructive placeholder cleanup:** On `/start`, stale placeholders are deleted without merging admin-granted access, bans, bookings, or club leadership (and crash with a foreign-key error if the placeholder holds a booking). *Fix:* Merge placeholder state and reassign related records in one transaction before deletion.
- **Missing ban and FSM checks:** `/start` neither clears stuck FSM states nor tells banned users they are suspended (showing "Access pending" instead). Banned or unapproved users can still access swaps, gifting, equipment requests, club slots, and the schedule. *Fix:* Clear state on `/start`, display explicit suspension notices everywhere, and enforce `allowed and not banned` across all member features.

## 5. Equipment Requests and Club Slots

- **Deterministic range-edit crash:** Editing equipment request time ranges deletes child rows while `request.ranges` is loaded and then calls `db.add(request)`, raising SQLAlchemy `InvalidRequestError`. *Fix:* Replace the collection cleanly and reload with `populate_existing=True`.
- **UTC timestamps:** Equipment request dates format PostgreSQL `TIMESTAMPTZ` values in UTC instead of `Asia/Almaty` (five hours off). *Fix:* Convert aware timestamps to the configured timezone before formatting.
- **Submit and review races:** Concurrent submit taps create duplicate requests; concurrent admin Approve/Decline taps cause duplicate posts or contradictory states; pressing **Back** while editing time ranges wipes the entire draft. *Fix:* Serialize submission per user, lock requests during decisions, and restore backed-up ranges on **Back**.
- **Club weekly-slot defects:** Converting a club slot to an admin slot leaves `club_id` attached; assigning a weekly slot to a club skips cancelling conflicting member bookings and races with new bookings; unescaped club names break Markdown; relative `"this"`/`"next"` cancel callbacks cancel the wrong week after Sunday 22:00. *Fix:* Unify club and admin weekly-slot reservations in one slot-locked transaction, escape club names, and encode explicit ISO dates in new cancel callbacks.

## 6. Admin Panel, Routing, and Database Schema

- **Unauthorized user-list callbacks:** `userlist_prev`, `userlist_next`, and `userlist_close` omit admin authorization checks, exposing the user directory to non-admins. *Fix:* Require `check_admin_callback` on all three handlers.
- **Broken admin actions for username-less users:** Admin user summary buttons pass `tg_username` (empty for users without handles), causing crashes or targeting the wrong account. *Fix:* Key admin user callbacks by integer `user.id` under new prefixes, returning a refresh prompt for legacy buttons.
- **Swallowed check-ins and commands:** Router registration order and unfiltered FSM text handlers intercept GPS check-ins (`F.location`) and admin slash commands, while admin **Back** buttons never clear FSM state. *Fix:* Register `location_router` and `admin_commands_router` ahead of text wizards, exclude slash commands from wizard text filters, clear FSM state on abandonment, and use `state.set_state(None)` on confirmation steps so confirmation payloads stay intact.
- **Config, input, and UI bugs:** `parse_float` accepts `NaN`/`inf` (breaking geofence checks); antipodal coordinates raise `math domain error`; five of six nullable chat/topic IDs cannot be cleared despite UI hints; inline config omits numeric bounds; `edit_or_answer` calls `edit_text` on incoming user messages and duplicates replies on `"message is not modified"`; `error_handler` ignores forum topic IDs; `TIMEZONE` renders blank in system status. *Fix:* Reject non-finite values, clamp Haversine inputs, align `OPTIONAL_INT_CONFIG_KEYS` and bounds, and harden `edit_or_answer` and `error_handler`.
- **Schema and migration drift:** `club_slot_cancellations.cancelled_by_user_id` blocks deleting any user who ever cancelled a club slot; `club_leaders.club_id` is nullable despite a non-optional relationship; `clubs.name` and `users.banned_until` drift between models and migrations. *Fix:* Ship one forward Alembic migration addressing all schema fixes and verify zero drift with `alembic check` on a freshly migrated PostgreSQL database.
