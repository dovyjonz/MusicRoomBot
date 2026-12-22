# Music Room booking experience and first release

**Status** — ready-for-agent for implementation when requested. No application changes or deployment in this handoff.  
**Source** — [Feature decisions, S3 and small improvements](../../docs/feature-proposals.md), owner decisions on 21 December 2026 and the supplied web:ux-writing rules for interface text.  
**Checked** — local checkout ed5ad1d, including the working tree. Code and existing test fixtures reviewed. No live Telegram verification.  
**Builds on** — [Bug fixes](../bug-fixes/spec.md), especially existing access checks, booking locks and weekly history. The [copy and fixtures](evidence/copy.md) are part of this spec.

## 1. Goal

A member should recognize the same booking from the schedule, reminder, confirmation and chat announcement. They should know exactly which hour an action affects and whether cancelling it has a consequence. A club releasing a reservation should make that hour discoverable without identifying anyone.

Today the keyboard doubles as a set of literal message filters. Reminders list start times and have no actions. Cancellation asks for confirmation before revealing any penalty. Club cancellations are silent. Member cancellation announcements name the original holder, and [the claim handler](../../app/bot/handlers/flash_book.py) names the next holder. Fix these together so a slot has the same meaning wherever it appears.

## 2. Interface contract

Follow the [Telegram interface and writing guide](../../docs/telegram-ux.md) across batches. The fixtures here define the exact copy for this release.

| Member task | Home | Where a new action belongs |
| --- | --- | --- |
| Find a time | Book a slot or Schedule | The date or hour it affects. Public availability buttons use the same booking checks. |
| Change a reservation | My bookings | One booking detail. A reminder is a shortcut to the same controls. |
| Check in | Send location | Only in the existing attendance context. Opening a reminder never checks someone in. |
| Manage a club | Club slots | Leaders act on a dated occurrence. Admins keep their existing removal flow. |
| Manage room operations | Admin | Keep configuration and operational decisions private. |

Keep the permanent menu for destinations. Use inline buttons for contextual actions. Keep reminders intact by opening management in a new message. Within management, edit the current private message as the member navigates, with the existing new-message fallback. A shared message shows only shared state. Give personal results in the callback response. Never put a personal management screen in the group.

**Telegram conventions.** Design the first line for someone scanning a notification and the full message for someone finding it days later. Use absolute dates and deadlines. A new notification needs a reason to interrupt the member. Use edits for selection, confirmation and updates to public availability. Keep replies to group buttons private. Acknowledge each tap once. Keep brief status feedback in the callback response and use an alert for a decision or recovery step that needs attention. Do not send duplicate success messages or invisible keyboard-only messages.

**Emoji.** Use the icons in the copy fixtures as consistent landmarks. 🎵 marks booking entry and availability, 📅 the schedule, 📍 location, 🔔 reminders, ✅ confirmed outcomes, ⚠️ a warning or missed check-in, and ⚡ an immediate booking action in chat. Use at most one per heading or button. Leave ordinary navigation, booking rows and dates unmarked. Reserve 🔧 for future maintenance and 🚫 for access restrictions. Each message must remain accurate with all icons removed. A cancellation that succeeded is a success, even if the member separately receives a warning.

**Future placement, outside this build.** S4 belongs in My bookings, including incoming offers when the list is empty. F3 and S7 belong at check-in or on the current booking, with S7 also reachable outside a session. S6 belongs in the date picker. S5 and S8 belong under admin system controls. Reuse the public release presentation for S1 and F3 when built. Do not add placeholders or routes for these features now.

**Writing rules.** Use “slot” for time available to book, “booking” for a reservation, “session” for consecutive time used together and “warning” for the actual disciplinary consequence. Keep Flash Book as an internal name. Use sentence case, short active sentences, short nouns for destinations and verbs for actions. Label selectable bookings with their date and time range. Keep one consistent name per action. Lead with the outcome or decision. Explain how to recover. No decorative emoji, filler, internal status codes, promotional text or colour-only distinctions. Use at most one middle dot per line. Use compact durations such as 15m or 1h. Prefer en dashes for ranges. Use em dashes sparingly when they improve readability. Use native Telegram controls and escape dynamic text for the selected parse mode. Use absolute dates and times for messages that may be read later.

## 3. Build order and boundaries

| Order | End-to-end change | Evidence |
| --- | --- | --- |
| 1 | Main keyboard, routing and consistent entry points | M1–M5 |
| 2 | Manage a booking from a reminder, see its duration and make an informed cancellation | R1–R2, B1–B3, C1–C3 |
| 3 | Publish and claim anonymous released slots, including S3 | P1–P3 |

Each slice includes its tests. Keep the current aiogram handlers, keyboards, service transactions and scheduler. Use existing dependencies. Keep presentation in shared booking formatters and keyboard builders. Services determine eligibility and consequences. No schema, dependency or deployment changes are expected.

### 1. Navigation and copy

- Change [main_menu.py](../../app/bot/keyboards/main_menu.py), the separate [location keyboard](../../app/bot/keyboards/location_kb.py) and their matching routes together. Use one shared set of exact labels. Map the M1 actions to the existing booking, my_bookings, schedule, club_slots, equipment_request, rules, admin_dashboard and location handlers. Keep slash commands and callback payloads independent of translated or revised wording.
- Preserve role-based rows, request_location, resize and selective behaviour. Check actual location messages separately from typed text. Labels are never authorization. Rebuild the current keyboard through /start. Do not keep a second permanent set of old text triggers.
- Check [dispatcher order](../../app/bot/main.py). A menu choice must not be saved as an equipment field, gift username or admin input. Route exact menu selections before free text. On deliberate navigation clear abandoned transient input without submitting it or bypassing protected confirmation steps. Preserve unrelated slash commands and existing submitted data.
- Update entry headings, prompts that refer to renamed buttons and the allowed /start summary. Check the HTML summary in booking_service, the old Markdown conversion in start.py and the wrapper in start_messages.py together. Remove obsolete copy conversion when the single HTML format is in place. Keep deeper equipment, rules content and admin workflows intact. Introduce the shared date presentation here and reuse it in slice 2.

Apply M2–M5 to the existing member journey. These are targeted presentation changes. Keep permissions, attendance windows, distance checks and booking policy unchanged.

- In [booking_renderers.py](../../app/bot/handlers/booking_renderers.py) and the inline keyboard, bind displayed dates to the actual bookable week. The current weekday-only callback can resolve to a different date after rollover. Use `book_day_YYYY-MM-DD` for the member picker and revalidate the date when tapped. Offer a fresh picker for stale or weekday-only callbacks. Preserve the existing dated hour check. Keep this separate from admin removal controls.
- In [schedule_service.py](../../app/services/schedule_service.py), preserve chronological order and visibility. Split long messages at day boundaries without relying on a repeated calendar icon as a delimiter. Repeat the date if a single day spans messages. Preserve escaping and the existing message size limit.
- Use [geo_service.py](../../app/services/geo_service.py) and [location.py](../../app/bot/handlers/location.py) for the check-in request and result. When replacing an inline prompt with a reply keyboard, send a meaningful instruction carrying that keyboard and retire the old inline action. Keep retries in one message. Preserve the distinction between requesting location and receiving it.

### 2. Reminder to cancellation

- Follow [reminder_service.py](../../app/services/reminder_service.py) for delivery windows, chain detection, retry markers and deduplication. Keep both reminders and the existing disabled-hourly setting. Add one Manage booking button. For a single slot use `myb_manage_ID` to render the existing detail in a new private message after checking ownership. A chain uses `myb_back_new` to open the live list in a new message so each hour can be chosen. Never cancel an entire chain from a reminder.
- Group consecutive start-hour indexes on the same date for reminders and public posts, even with a non-default slot length. Grouping does not change interval display. Merge displayed ranges only for touching intervals. P2 always keeps individual buttons.
- Share displayed times across the summary, reminder, list, detail, confirmation, cancellation result and booking success. Use the configured length as in [booking_flow.py](../../app/bot/handlers/booking_flow.py). A transfer or cancellation between reminder delivery and tap must not expose the new holder. Recheck ownership via [my_bookings.py](../../app/bot/handlers/my_bookings.py). Keep calendar, swap and gift actions intact.
- The [booking service](../../app/services/booking_service.py) currently issues a warning for a future member cancellation **at or inside 60 minutes**. Its comment and warning reason incorrectly say less than an hour. Align both with the actual rule. Share the cutoff calculation between reminder, prompt and mutation. Keep the admin exemption and existing warning, appeal and suspension mechanisms.
- Use `myb_confirm_cancel_<id>_<class>` with class `early` or `late`, within 64 bytes. Update parsing and routes together. A missing class on a legacy button only opens a fresh confirmation. Reject malformed IDs. Recheck ownership, start and time class under the existing booking lock immediately before deletion. Recompute the class server-side. Any mismatch returns a fresh prompt with no mutation or notice. A replay cannot cancel twice. A changed warning count alone needs no reconfirmation because C2 describes the policy, never an individual prediction.
- Replace the member cancellation boolean with explicit outcomes. Map `committed` to C3 success, `gone` to missing, transferred or already removed, `started` to a nonfuture booking, `reconfirm` to C1 or C2, and `failed` to a confirmed rollback. Update boolean callers and race tests. Keep the separate admin contract. Use C3 uncertain or P3 unknown only when a commit may have succeeded and the resulting state cannot be verified, such as a connection loss during commit. Do not retry a write blindly.
- Preserve the existing post-commit warning attempt for late member cancellations with a bot. It is best effort. If it fails, log the failure, keep the cancellation committed and continue the release notice. Do not claim the warning was recorded or retry the deletion. Keep Telegram calls outside database locks.
- Keep booking returns to details. Successful cancellation shows C3 and an explicit route back. Recover from stale buttons using current data. Do not claim failure if only a later notification failed.

### 3. Anonymous availability and S3

- Both [leader](../../app/bot/handlers/club_slots.py) and [admin](../../app/bot/handlers/admin_bookings.py) dated cancellations call [cancel_club_slot_occurrence](../../app/services/club_service.py). Publish only after a newly committed cancelled result. The admin path also treats already_cancelled as UI success. That result never sends a second announcement. Preserve leader and admin authorization. Recurring template deletion, bulk schedule changes and future dates outside the bookable week stay silent.
- Before publication check the current bookable dates including the Sunday 22:00 switch, working hours, future start, personal bookings and effective weekly reservations after occurrence cancellations. Match get_free_hours_for_day. An empty personal bookings query alone is insufficient. Only offer the released hours, never unrelated free neighbours.
- Use one anonymous public format for club cancellations by leaders or admins, personal cancellations by members and the existing ban releases in warning_service. Preserve the existing silence for an admin removing a personal booking. Reuse the configured member chat and optional topic. Keep private audit and warning messages private. Missing destination, failed delivery or edit cannot revert a committed change. Log a diagnosable failure without personal message text.
- Extend [flash_book_store.py](../../app/bot/flash_book_store.py) to track the pending hours belonging to each chat, topic and message. For a new adjacent release on the same date, edit a live post in place in chronological order. Never delay the first release to wait for another. If two existing groups flank the new hour, extend the earlier post only. Do not duplicate hours or move existing buttons between posts. If editing is impossible, send only the newly released hour separately.
- Keep one flash_book_DATE_HOUR action per hour. On success via Flash Book, ordinary booking, consecutive booking or admin addition, refresh only the affected post. Recompute remaining live hours. No names in the initial post, edit, final state or restart fallback. Personal ineligibility must never remove a slot from other members.
- Serialize competing edits of the same group in the running bot and recheck availability before rendering. Keep database uniqueness and [safe_create_booking](../../app/services/booking_service.py) authoritative. Never hold a database lock over Telegram I/O. After restart, use the callback message’s remaining date/hour buttons as candidates and revalidate them. Never clear an entire multi-hour keyboard on a stale tap. Do not edit a newer post using an older message’s buttons. Ordinary bookings after loss of the in-memory index may leave outdated posts until interaction. No durable notification queue in this batch.

## 4. Decisions

| ID | Choice | Basis |
| --- | --- | --- |
| D1 | Update the main keyboard and its routes in this release. Keep the compact layout and use one dated button per booking without repeating it in the message. | Owner, 21 December 2026. |
| D2 | Offer adjacent released hours together where possible with independent booking buttons. | Owner, 21 December 2026. A single all-hours action would force a longer booking. |
| D3 | Anonymous full-hour releases and tracked entry only. Include all shared announcement paths. | Owner, 21 December 2026. Otherwise a later edit could identify the new holder. |
| D4 | Keep the 60-minute boundary. Require a fresh decision when crossing the cutoff. | Existing behaviour and approved penalty preview. Reconfirmation assumed to avoid surprise warnings. |
| D5 | Send reminders to existing controls. Open a new message with the full list for a chain or one detail for a single booking. | Assumed. Opening the first hour alone risks cancelling the wrong hour. |
| D6 | Use en dashes for ranges and occasional em dashes in prose. Retain owner review of changed Telegram strings before commit. | Owner, 21 December 2026. Supersedes the earlier blanket ban. |
| D7 | Group live posts within one running process. Preserve the existing restart fallback. | Assumed. Best-effort grouping avoids adding storage for chat edits. |
| D8 | Keep familiar emoji for recognition and consequences. Use the exact icons in M1–P3 and omit them from routine list rows. | Owner, 21 December 2026. Telegram-specific refinement of the writing rules. |
| D9 | Show the last accepted minute in check-in prompts and retries. Use “by” with the exclusive cutoff minus 1 minute. | Owner, 21 December 2026. Display only. Keep enforcement and cancellation deadlines unchanged. |
| D10 | Test privately before release. One admin can complete the review. A second tester is optional. Stop after testing until the owner explicitly approves production rollout. | Owner, 21 December 2026. |

## 5. Outside this release

No new booking limits, partial hours, allocation rules, attendance penalties, changes to club permissions, automatic no-show release, offers hub, maintenance or semester policy. No deep rewrite of unrelated flows. Do not change production settings or send test messages to real members.

## 6. Acceptance and verification

Use [the fixtures](evidence/copy.md) for exact copy and state comparisons. Add cases to the named suites or a focused sibling test file.

1. **Routing** — extend [test_routing_06.py](../../tests/test_routing_06.py). Dispatch every actual M1 button through the dispatcher for member, leader, admin and combined roles, with and without location. Check one destination per action. Type a restricted label as a member and assert no protected action. Tap My bookings during equipment input and verify no field saved. Verify /start refreshes the keyboard and real location messages still reach check-in.
2. **Presentation** — [test_booking_handler.py](../../tests/test_booking_handler.py) and [test_reminder_postgres.py](../../tests/test_reminder_postgres.py) reproduce R1–B3. Test one slot, two adjoining hours, a gap, non-default length, midnight rollover and a missed reminder tick. For B1 assert a heading without repeated ranges, one full-width row per booking in time order and the correct detail on tap. Assert exactly one reminder per eligible chain per window, correct target IDs, no extra messages on retries, and no details leaked after transfer.
3. **Consequences** — [test_booking_service.py](../../tests/test_booking_service.py) and [test_booking_concurrency_postgres.py](../../tests/test_booking_concurrency_postgres.py) cover 60m plus 1s, exactly 60m, 59m 59s and start time. Open C1 at 12:59:59 and confirm at 13:00. Expect C2, both bookings intact and zero side effects. Confirm twice concurrently. With a bot and successful warning delivery, expect one deletion, one recorded warning and one release for the chosen hour only. Inject a warning-write failure and verify the deletion stands and the release still runs. Test Keep booking, threshold text, admin exemption, legacy buttons, lost commit acknowledgement and owner changes.
4. **Publishing** — [leader tests](../../tests/test_club_slots_handler.py), [admin tests](../../tests/test_admin_bookings.py) and [club concurrency tests](../../tests/test_equipment_club_concurrency_postgres.py) cover both dated paths, duplicate requests, failed commit, occupied or already-started slot, wrong week, weekly template removal, missing chat, configured topic and send failure. Exactly one newly cancelled eligible occurrence produces one publication attempt. No announcement on replay.
5. **Claims** — add tests/test_flash_book.py. Release 19:00 then 18:00. Expect one P2 post with sorted buttons. Claim 18:00 through Book a slot. Expect P1 for 19:00. Claim the last hour and expect no active buttons. Repeat with consecutive and admin booking, concurrent claims, blocked and over-limit users, stale callbacks after restart, re-release, failed edits, separate dates and separate topics. Inspect all public payloads for identity leaks. Race two users for one hour in PostgreSQL and assert one owner and no lost sibling button. For 30-minute slots check two separate buttons, 18:00–18:30 and 19:00–19:30, on one post.
6. **Telegram states** — extend [start](../../tests/test_start_handler.py), [booking](../../tests/test_booking_handler.py), [schedule](../../tests/test_schedule_service.py), [geo](../../tests/test_geo_service.py) and [location](../../tests/test_location_handler.py) cases. Compare M2–M5 before and after Sunday 22:00. Tap an old Tuesday button after rollover and assert no silent change of date. Force schedule splitting and check every entry appears once under the right date. Test a location retry, an exact-deadline rejection and a successful check-in. Assert no empty keyboard-only replies.
7. **Copy review** — compare every changed message and keyboard to M1–P3. Check rendered text and action order in a private test bot and isolated test topic when available. Verify narrow and wide Telegram clients, a stale message, an empty list and a two-hour post. Confirm no clipped actions, raw markup, unapproved icons, repeated middle dots, unexplained codes or errors without recovery. Capture sanitized copy for owner review before commit. Record any unavailable live checks explicitly.

8. **Check-in boundary** — in the geo and location suites, set a 14:00 start and `late_minutes = 11`. Assert both M5 prompts say “by 14:10”. In separate cases accept an eligible location at 14:10:59 and reject it at 14:11:00. Repeat with a 10-minute window and expect “by 14:09”. Keep the cancellation cutoff in C1 unchanged.

Run from the repository root. Use the project’s existing tooling. The database suite uses [isolated schemas](../../tests/postgres_support.py). For a local run, use a disposable PostgreSQL instance bound only to loopback. The example uses local trust authentication inside an ephemeral container. Run it only on a private development machine.

```bash
uv run ruff check app tests
uv run ruff format --check app tests
uv run mypy app
# Use the installed ty CLI against the project environment. If absent use uvx ty check app tests.
ty check app tests
uv run python -m unittest tests.test_routing_06 tests.test_start_handler tests.test_schedule_service tests.test_geo_service tests.test_location_handler tests.test_booking_handler tests.test_reminder_service tests.test_club_slots_handler tests.test_admin_bookings tests.test_flash_book
docker run --rm -d --name musicroom-batch1-test -p 127.0.0.1:55439:5432 -e POSTGRES_HOST_AUTH_METHOD=trust postgres:16
docker exec musicroom-batch1-test pg_isready -U postgres
# Once ready, run the reminder integration cases explicitly, then the full suite.
MUSICROOM_POSTGRES_TEST_DATABASE_URL=postgresql+asyncpg://postgres@127.0.0.1:55439/postgres uv run python -m unittest -v tests.test_reminder_postgres
MUSICROOM_POSTGRES_TEST_DATABASE_URL=postgresql+asyncpg://postgres@127.0.0.1:55439/postgres uv run python -m unittest discover -s tests
docker stop musicroom-batch1-test
```

## 7. Private testing before rollout

Implementation ends with a tested candidate and a short report. No automatic production deployment, production configuration changes or announcements to members. Use the [separate private testing environment](../private-testing/spec.md) and its [solo rehearsal](../private-testing/evidence/solo-rehearsal.md). Set up the isolated environment before the first live Telegram check. Passing automated tests alone does not authorize rollout. If live testing is unavailable, record what remains unverified.

## Comments

- 21 December 2026. Initial handoff. Earlier proposal notes describe the product direction. This document defines the first implementation batch.
- 21 December 2026. Independent review incorporated. Confirmed the post-commit warning boundary, dated club release scope, reminder routing, non-default lengths and verification prerequisites.
- 21 December 2026. Simplified M1 and B1. Destination labels and selectable booking rows are exceptions to the verb-first action rule.
- 21 December 2026. Telegram review added the approved icon vocabulary, distinct reminder and check-in states, date-bound picker and schedule copy. The schedule still lists existing holders. Anonymity applies to release posts and their edits.
