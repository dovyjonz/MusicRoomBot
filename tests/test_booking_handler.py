from datetime import date, timedelta
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, skipIf
from unittest.mock import AsyncMock, Mock, patch

from app.bot import flash_book_store
from app.bot.handlers import booking, flash_book, my_bookings, schedule, swap
from app.bot.handlers.booking import (
    _render_booking_success,
    handle_pick_hour,
)
from app.services.schedule_service import render_schedule_text

try:
    from app.bot.handlers.swap import handle_swap_decline
except ModuleNotFoundError as exc:
    if exc.name != "aiogram":
        raise
    handle_swap_decline = None

try:
    from app.bot.handlers.my_bookings import _notify_gift_recipient, my_booking_detail
except ModuleNotFoundError as exc:
    if exc.name != "aiogram":
        raise
    _notify_gift_recipient = None
    my_booking_detail = None


class BookingHandlerTests(IsolatedAsyncioTestCase):
    async def test_render_booking_success_sends_new_message(self) -> None:
        callback = SimpleNamespace(message=SimpleNamespace(answer=AsyncMock()))
        db = object()

        with (
            patch(
                "app.bot.handlers.booking_renderers.get_slot_length_value",
                new=AsyncMock(return_value=60),
            ),
            patch(
                "app.bot.handlers.booking_renderers.get_google_calendar_link",
                return_value="https://calendar.test",
            ),
            patch(
                "app.bot.handlers.booking_renderers.get_consecutive_slot_option",
                new=AsyncMock(return_value=(date(2026, 3, 27), 19)),
            ),
        ):
            await _render_booking_success(
                callback,
                db=db,
                booking_date=date(2026, 3, 27),
                booking_hour=18,
                user_id=5,
            )

        callback.message.answer.assert_awaited_once()
        self.assertIn(
            "✅ *Booking confirmed*", callback.message.answer.await_args.args[0]
        )
        reply_markup = callback.message.answer.await_args.kwargs["reply_markup"]
        texts = [button.text for row in reply_markup.inline_keyboard for button in row]
        self.assertIn("Book next hour", texts)
        self.assertIn("Add to calendar", texts)

    async def test_render_booking_success_hides_consecutive_when_none(self) -> None:
        callback = SimpleNamespace(message=SimpleNamespace(answer=AsyncMock()))
        db = object()

        with (
            patch(
                "app.bot.handlers.booking_renderers.get_slot_length_value",
                new=AsyncMock(return_value=60),
            ),
            patch(
                "app.bot.handlers.booking_renderers.get_google_calendar_link",
                return_value="https://calendar.test",
            ),
            patch(
                "app.bot.handlers.booking_renderers.get_consecutive_slot_option",
                new=AsyncMock(return_value=None),
            ),
        ):
            await _render_booking_success(
                callback,
                db=db,
                booking_date=date(2026, 3, 27),
                booking_hour=18,
                user_id=5,
            )

        reply_markup = callback.message.answer.await_args.kwargs["reply_markup"]
        texts = [button.text for row in reply_markup.inline_keyboard for button in row]
        self.assertNotIn("Book next hour", texts)
        self.assertIn("Add to calendar", texts)

    async def test_taken_slot_shows_unavailable_message(self) -> None:
        callback = SimpleNamespace(
            data="book_hour_4_2026-03-27_18",
            from_user=SimpleNamespace(id=10),
            message=SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock()),
        )
        user = SimpleNamespace(id=7)
        session = AsyncMock()
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = session
        session_cm.__aexit__.return_value = False

        with (
            patch("app.bot.handlers.booking.safe_answer_callback", new=AsyncMock()),
            patch("app.bot.handlers.booking.acquire_booking_slot", new=AsyncMock()),
            patch("app.bot.handlers.booking.release_booking_slot"),
            patch(
                "app.bot.handlers.booking.AsyncSessionLocal", return_value=session_cm
            ),
            patch(
                "app.bot.handlers.booking.require_allowed_user",
                new=AsyncMock(return_value=user),
            ),
            patch(
                "app.bot.handlers.booking.is_weekly_reserved",
                new=AsyncMock(return_value=False),
            ),
            patch(
                "app.bot.handlers.booking.safe_create_booking",
                new=AsyncMock(return_value=("taken", None)),
            ),
            patch(
                "app.bot.handlers.booking.get_free_hours_for_day",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "app.bot.handlers.booking.get_current_week_dates",
                return_value=[date(2026, 3, 27)],
            ),
            patch("app.bot.handlers.booking.within_working_hours", return_value=True),
            patch("app.bot.handlers.booking.now_tz") as now_tz,
            patch(
                "app.bot.handlers.booking.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            now_tz.return_value = __import__("datetime").datetime(
                2026,
                3,
                27,
                12,
                0,
                tzinfo=__import__("zoneinfo").ZoneInfo("Asia/Almaty"),
            )
            await handle_pick_hour(callback)

        edit_or_answer.assert_awaited_once()
        rendered = edit_or_answer.await_args.args[1]
        self.assertIn("Slot unavailable", rendered)

    @skipIf(my_booking_detail is None, "aiogram is not installed")
    async def test_missing_booking_returns_to_bookings_with_note(self) -> None:
        callback = SimpleNamespace(
            data="myb_booking_999",
            from_user=SimpleNamespace(id=10),
            message=SimpleNamespace(answer=AsyncMock(), edit_text=AsyncMock()),
        )
        state = AsyncMock()
        user = SimpleNamespace(id=7)
        session = AsyncMock()
        session.get.return_value = None
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = session
        session_cm.__aexit__.return_value = False

        with (
            patch("app.bot.handlers.my_bookings.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.my_bookings.AsyncSessionLocal",
                return_value=session_cm,
            ),
            patch(
                "app.bot.handlers.my_bookings._current_user",
                new=AsyncMock(return_value=user),
            ),
            patch(
                "app.bot.handlers.my_bookings.get_visible_user_bookings",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "app.bot.handlers.my_bookings.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await my_booking_detail(callback, state)

        rendered = edit_or_answer.await_args.args[1]
        self.assertIn("That booking is no longer available.", rendered)
        self.assertIn("My bookings", rendered)

    @skipIf(_notify_gift_recipient is None, "aiogram is not installed")
    async def test_gift_notification_from_field_uses_username(self) -> None:
        bot = SimpleNamespace(send_message=AsyncMock())
        recipient = SimpleNamespace(id=9, tg_user_id=1009)
        giver = SimpleNamespace(id=7, tg_username="giver_name", full_name="True Name")
        booking = SimpleNamespace(id=11, date=date(2026, 3, 24), hour=18)

        await _notify_gift_recipient(
            bot=bot,
            recipient=recipient,
            giver=giver,
            booking=booking,
            offer_id=21,
        )

        text = bot.send_message.await_args.args[1]
        self.assertIn("👤 From: @giver\\_name", text)
        self.assertNotIn("True Name", text)

    @skipIf(handle_swap_decline is None, "aiogram is not installed")
    async def test_swap_decline_handles_missing_offer_without_slot_fields(self) -> None:
        callback = SimpleNamespace(
            data="swap_decline_42",
            from_user=SimpleNamespace(id=80),
            message=SimpleNamespace(),
        )
        user = SimpleNamespace(id=8, allowed=True, banned=False)
        session = AsyncMock()
        session.execute.side_effect = [
            Mock(scalar_one_or_none=Mock(return_value=user)),
            Mock(scalar_one_or_none=Mock(return_value=None)),
        ]
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = session
        session_cm.__aexit__.return_value = False

        with (
            patch("app.bot.handlers.swap.AsyncSessionLocal", return_value=session_cm),
            patch(
                "app.bot.handlers.swap.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await handle_swap_decline(callback)

        self.assertEqual(session.execute.await_count, 2)
        edit_or_answer.assert_awaited_once()
        rendered = edit_or_answer.await_args.args[1]
        self.assertIn("*Swap offer unavailable*", rendered)
        self.assertIn("Your bookings are unchanged.", rendered)
        self.assertEqual(edit_or_answer.await_args.kwargs["parse_mode"], "Markdown")


class BookingGuardTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.day = date(2099, 1, 5)
        self.user = SimpleNamespace(
            id=7, allowed=True, banned=False, banned_until=None, full_name="Giver"
        )
        self.cb = SimpleNamespace(
            from_user=SimpleNamespace(id=7),
            answer=AsyncMock(),
            message=AsyncMock(),
            bot=AsyncMock(),
        )
        session = AsyncMock()
        session.__aenter__.return_value.execute.return_value = Mock(
            scalar_one_or_none=Mock(return_value=self.user)
        )
        for module in (booking, flash_book, my_bookings, schedule, swap):
            self.enterContext(
                patch.object(module, "AsyncSessionLocal", return_value=session)
            )
        for module in (booking, flash_book):
            self.enterContext(
                patch.object(module, "get_current_week_dates", return_value=[self.day])
            )
        self.enterContext(patch.object(schedule, "is_admin", return_value=False))
        self.edit = self.enterContext(patch.object(booking, "edit_or_answer"))
        self.enterContext(patch.object(my_bookings, "edit_or_answer"))
        self.enterContext(patch.object(swap, "edit_or_answer"))

    async def test_banned_flows(self):
        self.user.banned = True
        self.user.allowed = False
        for action in (booking.handle_booking_back_days, my_bookings.gift_slot):
            self.cb.data = "myb_gift_1"
            with patch("app.bot.handlers.booking_guards.edit_or_answer") as response:
                if action == my_bookings.gift_slot:
                    await action(self.cb, AsyncMock())
                else:
                    await action(self.cb)
                self.assertIn("suspended", response.await_args.args[1])
                self.assertIn("Permanent", response.await_args.args[1])
                self.assertNotIn("reply_markup", response.await_args.kwargs)
        await swap.handle_swap_command(self.cb, AsyncMock())
        self.assertIn("suspended", self.cb.answer.await_args.args[0])
        await schedule.schedule_handler(self.cb)
        self.assertIn("suspended", self.cb.answer.await_args.args[0])
        self.cb.data = f"flash_book_{self.day}_18"
        await flash_book.handle_flash_book(self.cb)
        self.assertIn("suspended", self.cb.answer.await_args.args[0])

    async def test_booking_callback_gates(self):
        for module, action, prefix in [
            (booking, booking.handle_pick_hour, f"book_hour_{self.day.weekday()}"),
            (booking, booking.handle_book_consecutive, "book_next"),
            (flash_book, flash_book.handle_flash_book, "flash_book"),
        ]:
            for reset, day, hour, expected in [
                (True, self.day, 18, "reset"),
                (False, date(2099, 1, 12), 18, "Invalid"),
                (False, self.day, 24, "Invalid"),
                (False, self.day, 18, "working hours"),
            ]:
                self.cb.data = f"{prefix}_{day}_{hour}"
                with (
                    patch.object(module, "is_reset_in_progress", return_value=reset),
                    patch(
                        "app.bot.handlers.booking_flow.get_working_hours",
                        return_value=(9, 17),
                    ),
                    patch.object(module, "safe_create_booking") as create,
                ):
                    await action(self.cb)
                    create.assert_not_awaited()
                    text = (
                        self.cb.answer.await_args.args[0]
                        if module == flash_book
                        else self.edit.await_args.args[1]
                    )
                    self.assertIn(expected, text)

    async def test_flash_restart_and_loser_first(self):
        self.cb.data = f"flash_book_{self.day}_18"
        with (
            patch.object(flash_book_store, "_pending", {}),
            patch.object(flash_book, "within_working_hours", return_value=True),
            patch.object(
                flash_book,
                "safe_create_booking",
                side_effect=[("success", None), ("taken", None), ("success", None)],
            ),
        ):
            await flash_book.handle_flash_book(self.cb)
            self.assertIn(
                "Booked by Giver", self.cb.message.edit_text.await_args.args[0]
            )
            flash_book_store.register(self.day, 18, 100, 200)
            flash_book_store.register(date(2000, 1, 1), 12, 100, 201)
            self.assertFalse(flash_book_store.pending(date(2000, 1, 1), 12))
            await flash_book.handle_flash_book(self.cb)
            self.cb.message.edit_reply_markup.assert_not_awaited()
            await flash_book.handle_flash_book(self.cb)
            self.assertEqual(
                self.cb.bot.edit_message_text.await_args.kwargs["message_id"], 200
            )

    async def test_swap_stale_hour_and_command(self):
        state = AsyncMock()
        state.get_data.return_value = {}
        self.cb.data = "swap_hour_12"
        with patch.object(swap, "edit_or_answer") as edit:
            await swap.handle_swap_hour_pick(self.cb, state)
            self.assertIn("expired", edit.await_args.args[1])
        with patch.object(swap, "_load_upcoming_bookings", return_value=[]):
            await swap.handle_swap_command(self.cb, state)
        self.assertIsNone(state.update_data.await_args.kwargs["offer_booking_id"])

    async def test_giver_notifications(self):
        result = SimpleNamespace(
            status="success",
            giver=SimpleNamespace(tg_user_id=77),
            booking=SimpleNamespace(date=self.day, hour=12),
        )
        for decision in ("accept", "decline"):
            self.cb.data = f"gift_{decision}_1"
            with patch.object(
                my_bookings, f"{decision}_gift_offer", return_value=result
            ):
                await getattr(my_bookings, f"handle_gift_{decision}")(self.cb)
            self.assertEqual(
                self.cb.bot.send_message.await_args.kwargs["parse_mode"], "Markdown"
            )
        self.assertEqual(self.cb.bot.send_message.await_count, 2)

    async def test_schedule_long_days_and_narrow_hours(self):
        dates = [self.day + timedelta(days=i) for i in range(7)]
        text = render_schedule_text(
            dates,
            weekly_map={(self.day.weekday(), 1): "Early"},
            booking_map={
                (day, h): "Member" * 15 for day in dates for h in range(2, 24)
            },
            hours_by_weekday={d.weekday(): [12] for d in dates},
        )
        self.assertGreater(len(text), 4096)
        with patch.object(schedule, "build_schedule_text", return_value=text):
            await schedule.schedule_handler(self.cb)
        chunks = [call.args[0] for call in self.cb.answer.await_args_list]
        self.assertTrue(
            all(len(c) <= 4096 and c.strip().startswith("📅") for c in chunks)
        )
        self.assertEqual("".join(chunks).count("Member" * 15), 154)
        self.assertLess(chunks[0].index("Early"), chunks[0].index("02:00"))

    async def test_day_picker_respects_cancellations_and_usage(self):
        from app.bot.handlers import booking_flow

        dates = [self.day + timedelta(days=i) for i in range(7)]
        self.assertEqual(self.day.weekday(), 0)
        slot = SimpleNamespace(id=8, weekday=0, hour=10, group_name="Club")
        reserved = SimpleNamespace(id=9, weekday=1, hour=10, group_name="Admin")
        db = AsyncMock()
        db.execute.side_effect = [
            Mock(all=Mock(return_value=rows))
            for rows in (
                [(dates[2], 10, 7), (dates[3], 10, 8)],
                [(slot, None), (reserved, None)],
                [(8, dates[0])],
            )
        ]
        with (
            patch.object(booking_flow, "get_current_week_dates", return_value=dates),
            patch.object(booking_flow, "get_weekly_limit_value", return_value=3),
            patch.object(
                booking_flow,
                "get_working_hours_bulk",
                return_value=dict.fromkeys(booking_flow.WEEKDAYS, (10, 11)),
            ),
        ):
            self.assertEqual(
                await booking_flow.get_available_days_and_usage(db, 7),
                ([0, 4, 5, 6], 1, 3),
            )

    async def test_consecutive_stale_owner_shows_only_new_slot(self):
        self.cb.data = f"book_next_{self.day}_18_{self.day}_17"
        with (
            patch.object(booking, "within_working_hours", return_value=True),
            patch.object(booking, "is_weekly_reserved", return_value=False),
            patch.object(
                booking, "safe_create_booking", return_value=("success", object())
            ),
            patch.object(booking, "has_user_booking_for_slot", return_value=False),
            patch.object(booking, "_render_booking_success") as render,
        ):
            await booking.handle_book_consecutive(self.cb)
        self.assertEqual(render.await_args.kwargs["booking_hour"], 18)
        self.edit.assert_not_awaited()

    async def test_schedule_admin_and_pending(self):
        self.user.allowed = False
        with (
            patch.object(
                schedule, "build_schedule_text", return_value="Schedule"
            ) as build,
            patch("app.bot.handlers.booking_guards.access_form_kb", return_value=None),
        ):
            await schedule.schedule_handler(self.cb)
            build.assert_not_awaited()
            self.assertIn("Pending", self.cb.answer.await_args.args[0])
            with patch.object(schedule, "is_admin", return_value=True):
                await schedule.schedule_handler(self.cb)
            self.assertEqual(self.cb.answer.await_args.args[0], "Schedule")

    async def test_gift_full_name_and_duplicate(self):
        self.user.tg_username = None
        await my_bookings._notify_gift_recipient(
            bot=self.cb.bot,
            recipient=SimpleNamespace(tg_user_id=10),
            giver=self.user,
            booking=SimpleNamespace(date=self.day, hour=12),
            offer_id=1,
        )
        self.assertIn("From: Giver", self.cb.bot.send_message.await_args.args[1])
        state = AsyncMock()
        state.get_data.return_value = {"gift_booking_id": 1}
        self.cb.text = "@receiver"
        with patch.object(
            my_bookings,
            "gift_booking_to_username",
            return_value=SimpleNamespace(status="pending_offer_exists"),
        ):
            await my_bookings.handle_gift_username(self.cb, state)
        state.clear.assert_awaited_once()
