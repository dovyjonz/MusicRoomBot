from datetime import date
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from app.bot.handlers.admin_clubs import (
    _render_club_detail,
    admin_club_leader_username_input,
    admin_club_slot_confirm,
    admin_club_slot_hour,
    admin_club_view,
    admin_clubs_list,
)
from app.models.weekly_slot import WeeklySlot
from app.services.club_service import WeeklySlotReservation


class AdminClubsHandlerTests(IsolatedAsyncioTestCase):
    def _session_cm(self):
        session_cm = AsyncMock()
        session_cm.__aenter__.return_value = AsyncMock()
        session_cm.__aexit__.return_value = False
        return session_cm

    async def test_admin_club_detail_escapes_html_in_club_and_leader_names(
        self,
    ) -> None:
        club = SimpleNamespace(name="Jazz_*[Club] <&>")
        leader = SimpleNamespace(full_name="Taylor & <Friends>")
        with (
            patch(
                "app.bot.handlers.admin_clubs.AsyncSessionLocal",
                return_value=self._session_cm(),
            ),
            patch(
                "app.bot.handlers.admin_clubs.get_club",
                new=AsyncMock(return_value=club),
            ),
            patch(
                "app.bot.handlers.admin_clubs.get_club_leaders",
                new=AsyncMock(return_value=[leader]),
            ),
            patch(
                "app.bot.handlers.admin_clubs.get_club_slots",
                new=AsyncMock(return_value=[]),
            ),
            patch(
                "app.bot.handlers.admin_clubs.edit_or_answer", new=AsyncMock()
            ) as render,
        ):
            await _render_club_detail(SimpleNamespace(), 5)

        self.assertEqual(render.await_args.kwargs["parse_mode"], "HTML")
        self.assertIn("<b>Jazz_*[Club] &lt;&amp;&gt;</b>", render.await_args.args[1])
        self.assertIn("Taylor &amp; &lt;Friends&gt;", render.await_args.args[1])

    async def test_admin_clubs_list_and_view_clear_fsm_state(self) -> None:
        callback = SimpleNamespace(
            data="admin_clubs_list",
            from_user=SimpleNamespace(id=1),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        )
        state = AsyncMock()
        session_cm = self._session_cm()
        with (
            patch(
                "app.bot.handlers.admin_clubs.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_clubs.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_clubs.AsyncSessionLocal",
                return_value=session_cm,
            ),
            patch(
                "app.bot.handlers.admin_clubs.list_clubs",
                new=AsyncMock(return_value=[]),
            ),
            patch("app.bot.handlers.admin_clubs.edit_or_answer", new=AsyncMock()),
        ):
            await admin_clubs_list(callback, state)

        state.clear.assert_awaited_once()

        view_state = AsyncMock()
        view_callback = SimpleNamespace(
            data="admin_club_view_5",
            from_user=SimpleNamespace(id=1),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        )
        with (
            patch(
                "app.bot.handlers.admin_clubs.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_clubs.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_clubs.AsyncSessionLocal",
                return_value=session_cm,
            ),
            patch(
                "app.bot.handlers.admin_clubs.get_club",
                new=AsyncMock(return_value=None),
            ),
            patch("app.bot.handlers.admin_clubs.edit_or_answer", new=AsyncMock()),
        ):
            await admin_club_view(view_callback, view_state)

        view_state.clear.assert_awaited_once()

    async def test_slot_hour_missing_fsm_data_shows_friendly_expiry(self) -> None:
        callback = SimpleNamespace(
            data="admin_club_slot_hour_18",
            from_user=SimpleNamespace(id=1),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        )
        state = AsyncMock()
        state.get_data.return_value = {"admin_club_id": 5}
        with (
            patch(
                "app.bot.handlers.admin_clubs.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_clubs.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_clubs.edit_or_answer", new=AsyncMock()
            ) as edit_or_answer,
        ):
            await admin_club_slot_hour(callback, state)

        state.clear.assert_awaited_once()
        self.assertEqual(
            edit_or_answer.await_args.args[1],
            "Club selection expired. Please reopen Clubs.",
        )

    async def test_leader_username_input_rejects_ambiguous_username(self) -> None:
        message = SimpleNamespace(
            text="@john",
            from_user=SimpleNamespace(id=1),
            answer=AsyncMock(),
        )
        state = AsyncMock()
        state.get_data.return_value = {"admin_club_id": 5}
        session_cm = self._session_cm()
        with (
            patch(
                "app.bot.handlers.admin_clubs.check_admin_and_reply",
                new=AsyncMock(return_value=True),
            ),
            patch(
                "app.bot.handlers.admin_clubs.AsyncSessionLocal",
                return_value=session_cm,
            ),
            patch(
                "app.bot.handlers.admin_clubs.add_leader_by_username",
                new=AsyncMock(return_value=("ambiguous", None)),
            ),
        ):
            await admin_club_leader_username_input(message, state)

        state.clear.assert_awaited_once()
        self.assertEqual(
            message.answer.await_args.args[0],
            "Multiple accounts have this username. Use user search and select the account by ID.",
        )

    async def test_slot_confirm_uses_shared_reservation_and_notifies_cancelled(
        self,
    ) -> None:
        callback = SimpleNamespace(
            data="admin_club_slot_confirm_5_0_18",
            from_user=SimpleNamespace(id=1),
            bot=SimpleNamespace(),
            message=SimpleNamespace(edit_text=AsyncMock(), answer=AsyncMock()),
        )
        state = AsyncMock()
        session_cm = self._session_cm()
        cancelled = ((1001, date(2026, 3, 30), 18),)
        result = WeeklySlotReservation(
            status="assigned",
            slot=WeeklySlot(
                id=11,
                weekday=0,
                hour=18,
                group_name="Jazz Club",
                club_id=5,
            ),
            cancelled_bookings=cancelled,
        )
        with (
            patch(
                "app.bot.handlers.admin_clubs.check_admin_callback",
                new=AsyncMock(return_value=True),
            ),
            patch("app.bot.handlers.admin_clubs.safe_answer_callback", new=AsyncMock()),
            patch(
                "app.bot.handlers.admin_clubs.AsyncSessionLocal",
                return_value=session_cm,
            ),
            patch(
                "app.bot.handlers.admin_clubs.reserve_weekly_slot",
                new=AsyncMock(return_value=result),
            ) as reserve,
            patch(
                "app.bot.handlers.admin_clubs.notify_weekly_slot_bookings_cancelled",
                new=AsyncMock(),
            ) as notify,
            patch(
                "app.bot.handlers.admin_clubs._render_club_detail",
                new=AsyncMock(),
            ) as render_detail,
        ):
            await admin_club_slot_confirm(callback, state)

        reserve.assert_awaited_once()
        self.assertEqual(reserve.await_args.kwargs["weekday"], 0)
        self.assertEqual(reserve.await_args.kwargs["hour"], 18)
        self.assertEqual(reserve.await_args.kwargs["club_id"], 5)
        notify.assert_awaited_once_with(callback.bot, cancelled)
        state.clear.assert_awaited_once()
        render_detail.assert_awaited_once_with(callback, 5)
