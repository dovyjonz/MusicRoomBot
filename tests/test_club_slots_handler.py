from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from app.bot.handlers import club_slots
from app.bot.handlers.club_slots import (
    CLUB_ACCESS_DENIED_TEXT,
    CLUB_MENU_EXPIRED_TEXT,
    _render_club,
    _render_club_week_picker,
    club_back,
    club_cancel_d,
    club_cancel_legacy,
    club_slots_home,
    club_view,
)


class ClubSlotsHandlerTests(IsolatedAsyncioTestCase):
    def _session_cm(self):
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = AsyncMock()
        session_cm.__aexit__.return_value = False
        return session_cm

    async def test_club_name_uses_escaped_html_in_headings(self) -> None:
        club = SimpleNamespace(id=5, name="Jazz_*[Club] <&>")
        user = SimpleNamespace(id=7, allowed=True, banned=False)
        callback = SimpleNamespace(
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock())
        )
        session_cm = self._session_cm()

        with (
            patch.object(club_slots, "AsyncSessionLocal", return_value=session_cm),
            patch.object(
                club_slots, "get_user_clubs", new=AsyncMock(return_value=[club])
            ),
            patch.object(club_slots, "get_club", new=AsyncMock(return_value=club)),
            patch.object(
                club_slots, "edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await _render_club_week_picker(callback, 5, user)

        rendered = edit_or_answer.await_args.args[1]
        self.assertIn("<b>Jazz_*[Club] &lt;&amp;&gt;</b>", rendered)
        self.assertEqual(edit_or_answer.await_args.kwargs["parse_mode"], "HTML")
        reply_markup = edit_or_answer.await_args.kwargs["reply_markup"]
        button_texts = [
            button.text for row in reply_markup.inline_keyboard for button in row
        ]
        self.assertNotIn("⬅️ Back", button_texts)

        with (
            patch.object(club_slots, "AsyncSessionLocal", return_value=session_cm),
            patch.object(
                club_slots, "get_user_clubs", new=AsyncMock(return_value=[club])
            ),
            patch.object(club_slots, "get_club", new=AsyncMock(return_value=club)),
            patch.object(
                club_slots,
                "get_club_slot_occurrences",
                new=AsyncMock(return_value=[]),
            ),
            patch.object(
                club_slots, "edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await _render_club(callback, 5, user, "this")

        rendered = edit_or_answer.await_args.args[1]
        self.assertIn("<b>Jazz_*[Club] &lt;&amp;&gt;</b>", rendered)
        self.assertEqual(edit_or_answer.await_args.kwargs["parse_mode"], "HTML")

    async def test_slot_list_date_survives_rollover_through_detail_and_cancel(
        self,
    ) -> None:
        selected_date = date(2026, 12, 27)
        club = SimpleNamespace(id=5, name="Jazz_*[Club] <&>")
        user = SimpleNamespace(id=7, allowed=True, banned=False)
        occurrence = SimpleNamespace(
            target_date=selected_date,
            slot=SimpleNamespace(id=9, weekday=6, hour=23),
            is_cancelled=False,
            has_booking=False,
        )
        callback = SimpleNamespace(from_user=SimpleNamespace(id=101))
        current_week = [date(2026, 12, 21) + timedelta(days=i) for i in range(7)]
        with (
            patch.object(club_slots, "safe_answer_callback", new=AsyncMock()),
            patch.object(
                club_slots, "AsyncSessionLocal", return_value=self._session_cm()
            ),
            patch.object(
                club_slots, "_authorized_user", new=AsyncMock(return_value=(user, None))
            ),
            patch.object(
                club_slots, "get_user_clubs", new=AsyncMock(return_value=[club])
            ),
            patch.object(club_slots, "get_club", new=AsyncMock(return_value=club)),
            patch.object(
                club_slots,
                "get_club_slot_occurrences",
                new=AsyncMock(return_value=[occurrence]),
            ) as get_occurrences,
            patch.object(
                club_slots,
                "cancel_club_slot_occurrence",
                new=AsyncMock(return_value="cancelled"),
            ) as cancel,
            patch.object(club_slots, "edit_or_answer", new=AsyncMock()) as render,
            patch.object(
                club_slots, "get_current_week_dates", return_value=current_week
            ) as week_dates,
            patch.object(
                club_slots,
                "now_tz",
                return_value=datetime(
                    2026, 12, 27, 22, 1, tzinfo=ZoneInfo("Asia/Almaty")
                ),
            ),
        ):
            await _render_club(callback, club.id, user, "this")
            callback.data = (
                render.await_args.kwargs["reply_markup"]
                .inline_keyboard[0][0]
                .callback_data
            )
            week_dates.return_value = [day + timedelta(days=7) for day in current_week]
            await club_slots.club_slot_detail(callback)
            self.assertEqual(get_occurrences.await_args.args[2], [selected_date])
            self.assertIn("2026-12-27", render.await_args.args[1])
            self.assertIn(
                "<b>Jazz_*[Club] &lt;&amp;&gt;</b>", render.await_args.args[1]
            )
            self.assertEqual(render.await_args.kwargs["parse_mode"], "HTML")
            callback.data = (
                render.await_args.kwargs["reply_markup"]
                .inline_keyboard[0][0]
                .callback_data
            )
            await club_cancel_d(callback)

        cancel.assert_awaited_once()
        self.assertEqual(cancel.await_args.kwargs["weekly_slot_id"], 9)
        self.assertEqual(cancel.await_args.kwargs["club_id"], club.id)
        self.assertEqual(cancel.await_args.kwargs["target_date"], selected_date)
        self.assertEqual(cancel.await_args.kwargs["cancelled_by_user_id"], user.id)
        self.assertEqual(
            render.await_args.args[1], "✅ Club slot cancelled for 2026-12-27."
        )

    async def test_legacy_cancel_callback_returns_refresh_prompt(self) -> None:
        callback = SimpleNamespace(
            data="club_cancel_5_this_9",
            from_user=SimpleNamespace(id=101),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        )
        with (
            patch.object(club_slots, "safe_answer_callback", new=AsyncMock()),
            patch.object(
                club_slots,
                "cancel_club_slot_occurrence",
                new=AsyncMock(),
            ) as cancel,
            patch.object(
                club_slots, "edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await club_cancel_legacy(callback)

        cancel.assert_not_awaited()
        self.assertEqual(edit_or_answer.await_args.args[1], CLUB_MENU_EXPIRED_TEXT)
        self.assertEqual(
            CLUB_MENU_EXPIRED_TEXT,
            "This menu expired. Please reopen Club slots.",
        )

    async def test_unapproved_and_banned_users_are_blocked_from_club_slots(
        self,
    ) -> None:
        for user in [
            SimpleNamespace(id=7, allowed=False, banned=False),
            SimpleNamespace(id=7, allowed=True, banned=True),
        ]:
            session_cm = self._session_cm()
            message = SimpleNamespace(
                from_user=SimpleNamespace(id=101),
                answer=AsyncMock(),
            )
            with (
                patch.object(club_slots, "AsyncSessionLocal", return_value=session_cm),
                patch.object(
                    club_slots, "_current_user", new=AsyncMock(return_value=user)
                ),
                patch.object(
                    club_slots, "get_user_clubs", new=AsyncMock()
                ) as get_clubs,
            ):
                await club_slots_home(message)

            get_clubs.assert_not_awaited()
            message.answer.assert_awaited_once_with(CLUB_ACCESS_DENIED_TEXT)

            callback = SimpleNamespace(
                data="club_view_5",
                from_user=SimpleNamespace(id=101),
                message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
            )
            with (
                patch.object(club_slots, "safe_answer_callback", new=AsyncMock()),
                patch.object(club_slots, "AsyncSessionLocal", return_value=session_cm),
                patch.object(
                    club_slots, "_current_user", new=AsyncMock(return_value=user)
                ),
                patch.object(
                    club_slots, "_render_club_week_picker", new=AsyncMock()
                ) as render,
                patch.object(
                    club_slots, "edit_or_answer", new=AsyncMock()
                ) as edit_or_answer,
            ):
                await club_view(callback)

            render.assert_not_awaited()
            self.assertEqual(edit_or_answer.await_args.args[1], CLUB_ACCESS_DENIED_TEXT)

    async def test_club_back_with_no_clubs_shows_leader_message(self) -> None:
        user = SimpleNamespace(id=7, allowed=True, banned=False)
        callback = SimpleNamespace(
            from_user=SimpleNamespace(id=101),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        )
        session_cm = self._session_cm()
        with (
            patch.object(club_slots, "safe_answer_callback", new=AsyncMock()),
            patch.object(club_slots, "AsyncSessionLocal", return_value=session_cm),
            patch.object(club_slots, "_current_user", new=AsyncMock(return_value=user)),
            patch.object(club_slots, "get_user_clubs", new=AsyncMock(return_value=[])),
            patch.object(
                club_slots, "edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await club_back(callback)

        edit_or_answer.assert_awaited_once()
        self.assertEqual(
            edit_or_answer.await_args.args[1],
            "You are not assigned as a club leader.",
        )

    async def test_malformed_club_callback_shows_expired_prompt(self) -> None:
        callback = SimpleNamespace(
            data="club_week_not_an_int",
            from_user=SimpleNamespace(id=101),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        )
        with (
            patch.object(club_slots, "safe_answer_callback", new=AsyncMock()),
            patch.object(
                club_slots, "edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await club_slots.club_week(callback)

        self.assertEqual(edit_or_answer.await_args.args[1], CLUB_MENU_EXPIRED_TEXT)

    async def test_cancel_d_with_malformed_data_shows_expired_prompt(self) -> None:
        callback = SimpleNamespace(
            data="club_cancel_d_bad",
            from_user=SimpleNamespace(id=101),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        )
        with (
            patch.object(club_slots, "safe_answer_callback", new=AsyncMock()),
            patch.object(
                club_slots, "cancel_club_slot_occurrence", new=AsyncMock()
            ) as cancel,
            patch.object(
                club_slots, "edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await club_cancel_d(callback)

        cancel.assert_not_awaited()
        self.assertEqual(edit_or_answer.await_args.args[1], CLUB_MENU_EXPIRED_TEXT)
