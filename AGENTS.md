# Music Room Bot

Telegram booking bot (aiogram, SQLAlchemy async, PostgreSQL), in daily use by about 200 students.

## Commands

No setup step: each command installs what it needs, in any worktree. Everything except
`check` needs Docker or OrbStack running, and starts its own disposable Postgres.

| Command | Use |
| --- | --- |
| `./dev check` | While working: lint, formatting, types, unit tests. |
| `./dev full` | Before you finish: adds the Postgres race tests, migrations, lock files and a bot smoke run. |
| `./dev test PATTERN` | Tests whose name contains PATTERN, with Postgres. |
| `./dev bot /start "🎵 Book a slot" tap:Sunday` | Talk to the real handlers offline, with synthetic data. Look at changed messages here. `./dev bot` lists the people and steps. |

Before merging, `./dev full` and the GitHub checks on the pull request must both pass. Only the
GitHub checks build the Docker image.

## Limits

- Production is live. Never connect to it, deploy, or use its data or bot token unless the owner
  asks for that in this task.
- Follow `docs/telegram-ux.md` for Telegram messages, buttons and menus.
- Show the owner every new or changed Telegram message and button, and get approval, before committing.
- This repository is public: no real names, chat IDs, coordinates, form links or server addresses.

## Decisions the code does not show

- Lock order, to avoid deadlocks: `lock_slot` by (date, hour), then `lock_user_week_booking_limit`
  by (user, week), then rows `FOR UPDATE`: Booking, GiftOffer, SwapOffer, User, each by id. One
  deliberate exception: a ban locks bookings created during the ban after locking the User.
- Past bookings are kept forever: the stats use them. Queries for active bookings must filter by
  date, and admins cannot change a booking that has started.
- Swaps across weeks are refused, so a swap never changes anyone's weekly count.
- Send Telegram messages after closing the database session.
- Do not edit migrations that are already on `main`: add a new one.

## Traps

- `Booking.absence_reported` means attendance is settled, not that the member was absent: a
  successful check-in sets it too. Absent is `absence_reported` without `attendance_verified`.
- A Postgres test that reaches `safe_create_booking` must patch
  `booking_service._weekly_limit_value`, which otherwise opens the app's global session.
- Running plain `python -m unittest` skips every Postgres test and still says OK.
