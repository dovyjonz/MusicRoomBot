import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest import skipUnless
from unittest.mock import AsyncMock, patch

from sqlalchemy import select, text

from app.bot.handlers import admin_commands_users as slash
from app.bot.handlers import admin_users as inline
from app.bot.handlers import start
from app.bot.handlers import warning_appeal as appeal
from app.models.admin import Admin
from app.models.booking import Booking
from app.models.club import Club, ClubLeader, ClubSlotCancellation
from app.models.user import User
from app.models.warning_event import WarningEvent
from app.models.weekly_slot import WeeklySlot
from app.services import admin_user_commands as commands
from app.services import booking_service
from app.services import warning_service as warnings
from app.services.form_pass_service import grant_form_pass_access
from app.services.time_service import now_tz
from app.services.user_service import find_user_by_username, resolve_start_user
from tests.postgres_support import POSTGRES_TEST_DATABASE_URL, PostgresSchemaTestCase


@skipUnless(POSTGRES_TEST_DATABASE_URL, "requires disposable Postgres")
class WarningIdentityTests(PostgresSchemaTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bot = AsyncMock()
        self.bot.send_message.return_value = SimpleNamespace(message_id=9)
        self.enterContext(
            patch("app.services.kick_service.get_runtime_config", return_value=-100)
        )
        self.enterContext(
            patch.object(
                warnings,
                "get_many",
                return_value={
                    "admin_chat_id": None,
                    "warning_chat_id": None,
                    "member_chat_id": -100,
                    "member_topic_id": None,
                },
            )
        )
        self.enterContext(patch.object(warnings, "send_access_granted_dm"))
        self.today = now_tz().date()
        for module in [slash, inline, appeal, start]:
            self.enterContext(
                patch.object(module, "AsyncSessionLocal", self.sessionmaker)
            )

    async def race(self, *actions):
        gate = asyncio.Barrier(len(actions))

        async def run(action):
            async with self.sessionmaker() as db:
                await db.connection()
                await gate.wait()
                return await action(db)

        return await asyncio.wait_for(asyncio.gather(*(run(a) for a in actions)), 10)

    async def seed(self, **kwargs):
        async with self.sessionmaker() as db:
            user = User(tg_user_id=99, tg_username="Jane", **kwargs)
            db.add(user)
            await db.flush()
            for offset in [-1, 1]:
                db.add(
                    Booking(
                        user_id=user.id,
                        date=self.today + timedelta(days=offset),
                        hour=13,
                    )
                )
            await db.commit()
            return user.id

    async def test_concurrent_warnings(self):
        uid = await self.seed(warnings=2)

        async def warn(db):
            return await warnings.add_warning(
                db=db, bot=self.bot, user_id=uid, reason="late"
            )

        self.assertCountEqual(await self.race(warn, warn), [None, 3])
        async with self.sessionmaker() as db:
            user = await db.get(User, uid)
            self.assertEqual((user.warnings, user.ban_count, user.banned), (3, 1, True))
            event = (await db.scalars(select(WarningEvent))).one()
            self.assertTrue(event.triggered_auto_ban)
            self.assertLess((await db.scalars(select(Booking))).one().date, self.today)
            self.assertTrue(
                await warnings.approve_warning_appeal(db, self.bot, event.id)
            )
            await db.refresh(user)
            self.assertEqual(
                (user.warnings, user.ban_count, user.banned), (2, 0, False)
            )
            self.assertFalse(
                await warnings.approve_warning_appeal(db, self.bot, event.id)
            )
        self.bot.ban_chat_member.assert_awaited_once_with(-100, 99)

    async def test_appeal_races(self):
        uid = await self.seed(warnings=2)
        for other in [
            warnings.approve_warning_appeal,
            warnings.revert_warning_event,
            warnings.decline_warning_appeal,
        ]:
            async with self.sessionmaker() as db:
                user = await db.get(User, uid)
                user.warnings = 2
                event = WarningEvent(user_id=uid, reason="late")
                db.add(event)
                await db.commit()

            async def approve(db, event=event):
                return await warnings.approve_warning_appeal(db, self.bot, event.id)

            async def decide(db, event=event, other=other):
                if other is warnings.decline_warning_appeal:
                    return await other(db, event.id)
                return await other(db, self.bot, event.id)

            a, b = await self.race(approve, decide)
            self.assertNotEqual(bool(a), bool(b))
            async with self.sessionmaker() as db:
                self.assertIsNotNone((await db.get(WarningEvent, event.id)).reverted_at)
                self.assertEqual(
                    (await db.get(User, uid)).warnings,
                    2 if b and other is warnings.decline_warning_appeal else 1,
                )

    async def test_manual_ban_survives_revert_and_resets(self):
        uid = await self.seed(warnings=2)
        async with self.sessionmaker() as db:
            event = WarningEvent(user_id=uid, reason="late")
            db.add(event)
            await db.commit()
            result = await commands.ban_user_by_id(db, uid, bot=self.bot)
            self.assertEqual(result.cancelled_bookings, 1)
            self.assertEqual(
                (await commands.ban_user_by_id(db, uid, bot=self.bot)).status,
                "already_banned",
            )
            self.assertFalse(
                (await warnings.revert_warning_event(db, self.bot, event.id)).was_banned
            )
            user = await db.get(User, uid)
            self.assertTrue(user.banned)
            self.assertEqual(user.ban_count, 1)
            await warnings.unban_all_users(db=db)
            await db.refresh(user)
            self.assertEqual(user.warnings, 0)
            user.warnings = 3
            user.banned = True
            await db.commit()
            self.assertEqual((await commands.allow_user(db, "@jane")).warnings, 0)

    async def test_ban_and_admin_handlers(self):
        uid = await self.seed()
        self.enterContext(
            patch.object(slash, "check_admin_and_reply", return_value=True)
        )
        self.enterContext(
            patch.object(inline, "check_admin_callback", return_value=True)
        )
        self.enterContext(patch.object(inline, "safe_answer_callback"))
        edit = self.enterContext(patch.object(inline, "edit_or_answer"))
        message = SimpleNamespace(
            text="/ban_user @jane reason", bot=self.bot, answer=AsyncMock()
        )
        callback = SimpleNamespace(
            data=f"admin_u_confirm_ban_{uid}",
            bot=self.bot,
            from_user=SimpleNamespace(id=1, username="admin"),
        )
        state = AsyncMock()
        await slash.cmd_ban_user(message)
        await inline.admin_u_confirm(callback, state)
        self.assertEqual(edit.await_args.args[1], commands.ALREADY_BANNED)
        async with self.sessionmaker() as db:
            self.assertEqual((await db.get(User, uid)).ban_count, 1)
            self.assertLess((await db.scalars(select(Booking))).one().date, self.today)
            await commands.unban_user_by_id(db, uid)
            db.add(Booking(user_id=uid, date=self.today + timedelta(days=1), hour=14))
            await db.commit()
        await inline.admin_u_confirm(callback, state)
        await slash.cmd_ban_user(message)
        self.assertEqual(message.answer.await_args.args[0], commands.ALREADY_BANNED)
        self.assertEqual(self.bot.ban_chat_member.await_count, 2)
        self.assertEqual(self.bot.unban_chat_member.await_count, 2)
        self.assertEqual(
            sum(c.args[0] == -100 for c in self.bot.send_message.await_args_list), 2
        )
        message.text = "/add_admin @jane"
        callback.data = f"admin_u_confirm_addadmin_{uid}"
        await slash.cmd_add_admin(message)
        await inline.admin_u_confirm(callback, state)
        self.assertEqual(edit.await_args.args[1], commands.BANNED_ADMIN)
        self.assertEqual(message.answer.await_args.args[0], commands.BANNED_ADMIN)
        async with self.sessionmaker() as db:
            self.assertEqual((await db.get(User, uid)).ban_count, 2)
            self.assertLess((await db.scalars(select(Booking))).one().date, self.today)

    async def test_appeal_ownership_replay_and_legacy(self):
        uid = await self.seed(warnings=1)
        async with self.sessionmaker() as db:
            event = WarningEvent(user_id=uid, reason="late")
            db.add(event)
            await db.commit()
        callback = SimpleNamespace(
            data=f"warn_appeal_ev_{event.id}",
            from_user=SimpleNamespace(id=10),
            answer=AsyncMock(),
            message=AsyncMock(),
        )
        state = AsyncMock()
        await appeal.warn_appeal_start(callback, state)
        state.set_state.assert_not_awaited()
        callback.from_user.id = 99
        await appeal.warn_appeal_start(callback, state)
        state.update_data.assert_awaited_once_with(appeal_event_id=event.id)
        async with self.sessionmaker() as db:
            await warnings.revert_warning_event(db, self.bot, event.id)
        await appeal.warn_appeal_start(callback, state)
        state.set_state.assert_awaited_once()
        self.enterContext(patch.object(appeal, "is_admin", return_value=True))
        for prefix, handler in [
            ("warn_appeal_start", appeal.warn_appeal_start),
            ("warn_appeal_approve", appeal.warn_appeal_approve),
            ("warn_revert", appeal.warn_revert),
        ]:
            callback.data = f"{prefix}_{uid}"
            await handler(
                callback, *([state] if handler is appeal.warn_appeal_start else [])
            )
            self.assertEqual(callback.answer.await_args.args[0], appeal.EXPIRED)
        self.assertEqual(callback.message.edit_reply_markup.await_count, 5)

    async def test_merge_and_clear_username(self):
        async with self.sessionmaker() as db:
            user = User(tg_user_id=99)
            grant = User(tg_username="Jane", allowed=True, full_name="Jane")
            club = Club(name="Music")
            other = Club(name="More")
            db.add_all([user, grant, club, other])
            await db.flush()
            db.add_all(
                [
                    ClubLeader(user_id=u.id, club_id=c.id)
                    for u, c in [(user, club), (grant, club), (grant, other)]
                ]
            )
            db.add(Booking(user_id=grant.id, date=self.today, hour=13))
            await db.commit()

            async def resolve(name):
                with patch.object(db, "commit", wraps=db.commit) as commit:
                    result = await resolve_start_user(
                        db,
                        tg_user_id=99,
                        tg_username=name,
                        telegram_full_name="Telegram",
                    )
                    commit.assert_awaited_once()
                    return result.user

            self.assertTrue((await resolve("jane")).allowed)
            self.assertEqual(user.full_name, "Jane")
            self.assertEqual((await db.scalars(select(Booking.user_id))).one(), user.id)
            self.assertEqual(
                (await db.scalars(select(ClubLeader.user_id))).all(), [user.id, user.id]
            )
            db.add(
                User(tg_username="JANE", banned=True, ban_count=2, ban_reason="late")
            )
            await db.commit()
            await resolve("jane")
            self.assertEqual(
                (user.banned, user.allowed, user.ban_count, user.ban_reason),
                (True, False, 2, "late"),
            )
            self.assertIsNone((await resolve(" @ ")).tg_username)

    async def test_duplicate_names_and_grants(self):
        await self.seed(allowed=True)
        async with self.sessionmaker() as db:
            db.add_all(
                [
                    User(tg_user_id=100, tg_username="jane"),
                    User(tg_user_id=101, allowed=True),
                ]
            )
            await db.commit()
            self.assertEqual(
                (await find_user_by_username(db, "@Jane")).status, "ambiguous"
            )
            self.assertEqual(
                (
                    await commands.ban_user(
                        db, username="Jane", reason=None, bot=self.bot
                    )
                ).status,
                "ambiguous",
            )
            with self.assertRaisesRegex(
                commands.AmbiguousUsernameError, "ambiguous_username"
            ):
                await commands.delete_user_by_username(db, "jane")
            self.assertEqual(
                (
                    await commands.sync_members_from_csv(db, {" @JANE ": "Jane"})
                ).skipped_no_username,
                1,
            )
            for _ in range(2):
                await commands.allow_or_add_user(
                    db, username="other", full_name="Other"
                )
            placeholder = (
                await db.scalars(select(User).where(User.tg_username == "other"))
            ).one()
            placeholder.allowed = False
            await db.commit()
            result = await grant_form_pass_access(
                db, username="other", full_name="Jane"
            )
            self.assertIs(result.user, placeholder)
            self.assertEqual(
                (
                    await grant_form_pass_access(db, username="other", full_name="Jane")
                ).status,
                "already_allowed",
            )

    async def test_delete_with_cancellation(self):
        for by_id in [True, False]:
            uid = await self.seed()
            async with self.sessionmaker() as db:
                slot = WeeklySlot(weekday=1, hour=13 + int(by_id), group_name="Music")
                db.add_all([slot, Admin(tg_user_id=99)])
                await db.flush()
                cancel = ClubSlotCancellation(
                    weekly_slot_id=slot.id, date=self.today, cancelled_by_user_id=uid
                )
                db.add(cancel)
                await db.commit()
                self.assertTrue(
                    await commands.delete_user_by_id(db, uid)
                    if by_id
                    else await commands.delete_user_by_username(db, "jane")
                )
            async with self.sessionmaker() as db:
                self.assertIsNone(
                    (await db.get(ClubSlotCancellation, cancel.id)).cancelled_by_user_id
                )
                self.assertIsNone(await db.scalar(select(Admin)))

    async def test_start_screen(self):
        uid = await self.seed(banned=True)
        state = AsyncMock()
        message = SimpleNamespace(
            from_user=SimpleNamespace(
                id=99, username=None, first_name="A", last_name=None
            ),
            answer=AsyncMock(),
        )
        self.enterContext(patch.object(start, "is_admin", return_value=True))
        self.enterContext(patch.object(start, "get_main_menu_kb"))
        self.enterContext(
            patch("app.services.booking_service._weekly_limit_value", return_value=3)
        )
        await start.cmd_start(message, state)
        state.clear.assert_awaited_once()
        self.assertIn("Access suspended", message.answer.await_args.args[0])
        async with self.sessionmaker() as db:
            user = await db.get(User, uid)
            user.banned = False
            user.full_name = r"A*\B<&"
            await db.commit()
        await start.cmd_start(message, state)
        self.assertEqual(message.answer.await_args.kwargs["parse_mode"], "HTML")
        self.assertIn(r"A*\B&lt;&amp;", message.answer.await_args.args[0])

    async def test_concurrent_first_start_and_remove(self):
        async def start_user(db):
            return await resolve_start_user(
                db, tg_user_id=99, tg_username="@ ", telegram_full_name="Jane"
            )

        first, second = await self.race(start_user, start_user)
        self.assertEqual(first.user.id, second.user.id)
        self.assertNotEqual(first.created, second.created)
        uid = first.user.id
        async with self.sessionmaker() as db:
            user = await db.get(User, uid)
            self.assertIsNone(user.tg_username)
            user.warnings = 1
            await db.commit()

        async def remove(db):
            return await warnings.remove_warning(db=db, user_id=uid)

        self.assertEqual(await self.race(remove, remove), [0, 0])
        async with self.sessionmaker() as db:
            self.assertEqual((await db.get(User, uid)).warnings, 0)

    async def test_rollback_warning_and_stale_auto_ban(self):
        uid = await self.seed(warnings=2)
        async with self.sessionmaker() as db:
            await warnings.record_warning_in_tx(db, user_id=uid, reason="late")
            await db.rollback()
        async with self.sessionmaker() as db:
            self.assertEqual((await db.get(User, uid)).warnings, 2)
            self.assertEqual(len((await db.scalars(select(Booking))).all()), 2)
            self.assertIsNone(await db.scalar(select(WarningEvent)))
            event = await warnings.record_warning_in_tx(db, user_id=uid, reason="late")
            await db.commit()
            await commands.unban_user_by_id(db, uid)
            await commands.ban_user_by_id(db, uid, bot=self.bot)
            self.assertFalse(
                await warnings.approve_warning_appeal(db, self.bot, event.event_id)
            )
            self.assertTrue((await db.get(User, uid)).banned)


@skipUnless(POSTGRES_TEST_DATABASE_URL, "requires disposable Postgres")
class BanVersusBookingRaceTests(PostgresSchemaTestCase):
    """A ban racing the user's own booking never leaves a banned user holding a slot."""

    seed = WarningIdentityTests.seed

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.bot = AsyncMock()
        self.bot.send_message.return_value = SimpleNamespace(message_id=9)
        self.enterContext(
            patch("app.services.kick_service.get_runtime_config", return_value=-100)
        )
        self.enterContext(
            patch.object(
                warnings,
                "get_many",
                return_value={
                    "admin_chat_id": None,
                    "warning_chat_id": None,
                    "member_chat_id": None,
                    "member_topic_id": None,
                },
            )
        )
        self.enterContext(
            patch.object(booking_service, "_weekly_limit_value", return_value=10)
        )
        self.today = now_tz().date()

    async def _wait_for_lock_wait(self):
        async with self.sessionmaker() as probe:
            for _ in range(100):
                waiting = await probe.scalar(
                    text("SELECT count(*) FROM pg_locks WHERE NOT granted")
                )
                if waiting:
                    return
                await asyncio.sleep(0.05)
        self.fail("no session ever waited on a lock")

    async def _future_bookings(self, uid):
        async with self.sessionmaker() as db:
            return (
                await db.scalars(
                    select(Booking).where(
                        Booking.user_id == uid, Booking.date > self.today
                    )
                )
            ).all()

    async def test_booking_waits_for_ban_and_is_refused(self):
        uid = await self.seed(allowed=True)
        target_day = self.today + timedelta(days=2)
        async with self.sessionmaker() as ban_db:
            target = await warnings.lock_ban_target(ban_db, uid)
            create = asyncio.create_task(self._create(uid, target_day))
            await self._wait_for_lock_wait()
            await warnings.ban_in_tx(ban_db, target, "manual")
            await ban_db.commit()
        status, booking = await asyncio.wait_for(create, 10)
        self.assertEqual((status, booking), ("blocked", None))
        self.assertEqual(await self._future_bookings(uid), [])

    async def test_ban_sweeps_booking_committed_while_it_waited(self):
        uid = await self.seed(allowed=True)
        target_day = self.today + timedelta(days=2)
        release = asyncio.Event()
        async with self.sessionmaker() as create_db:
            real_commit = create_db.commit

            async def paused_commit():
                await release.wait()
                await real_commit()

            create_db.commit = paused_commit
            create = asyncio.create_task(
                booking_service.safe_create_booking(create_db, uid, target_day, 15)
            )
            for _ in range(100):
                if create.done() or await self._has_uncommitted_booking():
                    break
                await asyncio.sleep(0.05)
            self.assertFalse(create.done(), "create finished before pausing")

            async def ban():
                async with self.sessionmaker() as ban_db:
                    return await commands.ban_user_by_id(
                        ban_db, uid, bot=self.bot, reason="manual"
                    )

            ban_task = asyncio.create_task(ban())
            await self._wait_for_lock_wait()
            release.set()
            status, _ = await asyncio.wait_for(create, 10)
            result = await asyncio.wait_for(ban_task, 10)
        self.assertEqual(status, "success")
        self.assertEqual(result.status, "banned")
        self.assertEqual(result.cancelled_bookings, 2)
        self.assertEqual(await self._future_bookings(uid), [])

    async def _create(self, uid, day):
        async with self.sessionmaker() as db:
            return await booking_service.safe_create_booking(db, uid, day, 15)

    async def _has_uncommitted_booking(self):
        async with self.sessionmaker() as probe:
            return bool(
                await probe.scalar(
                    text(
                        "SELECT count(*) FROM pg_locks l JOIN pg_class c"
                        " ON c.oid = l.relation WHERE c.relname = 'users'"
                        " AND l.mode = 'RowShareLock'"
                    )
                )
            )
