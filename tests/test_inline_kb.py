from datetime import date
from types import SimpleNamespace
from unittest import TestCase

from app.bot.keyboards.inline_kb import (
    booking_detail_kb,
    booking_success_kb,
    bookings_hub_kb,
    club_slot_detail_kb,
    club_week_kb,
    equipment_request_hub_kb,
    gift_offer_response_kb,
)


class InlineKeyboardTests(TestCase):
    def test_booking_success_keyboard_hides_consecutive_button_when_missing(
        self,
    ) -> None:
        keyboard = booking_success_kb(
            calendar_link="https://example.com",
            consecutive_callback=None,
        )

        texts = [button.text for row in keyboard.inline_keyboard for button in row]
        self.assertEqual(
            texts,
            [
                "Add to calendar",
            ],
        )

    def test_booking_success_keyboard_shows_consecutive_button_when_provided(
        self,
    ) -> None:
        keyboard = booking_success_kb(
            calendar_link="https://example.com",
            consecutive_callback="book_next_2026-03-27_19",
        )

        texts = [button.text for row in keyboard.inline_keyboard for button in row]
        self.assertEqual(
            texts,
            [
                "Book next hour",
                "Add to calendar",
            ],
        )

    def test_bookings_hub_keyboard_lists_confirmed_bookings(self) -> None:
        confirmed = [SimpleNamespace(id=1, date=date(2026, 3, 24), hour=18)]

        keyboard = bookings_hub_kb(confirmed=confirmed)
        texts = [button.text for row in keyboard.inline_keyboard for button in row]

        self.assertEqual(texts, ["Tue 18:00"])

    def test_booking_detail_keyboard_includes_gift_for_future_booking(self) -> None:
        keyboard = booking_detail_kb(
            5,
            calendar_link="https://example.com",
            can_swap=True,
            can_cancel=True,
            can_gift=True,
        )

        buttons = [button for row in keyboard.inline_keyboard for button in row]
        texts = [button.text for button in buttons]
        callbacks = [button.callback_data for button in buttons]

        self.assertEqual(
            texts,
            [
                "Cancel booking",
                "Swap booking",
                "Gift booking",
                "Add to calendar",
                "⬅️ Back",
            ],
        )
        self.assertIn("myb_gift_5", callbacks)

    def test_gift_offer_response_keyboard_includes_accept_and_decline(self) -> None:
        keyboard = gift_offer_response_kb(21)

        buttons = [button for row in keyboard.inline_keyboard for button in row]
        self.assertEqual(
            [button.text for button in buttons],
            ["Accept booking", "Decline"],
        )
        self.assertEqual(
            [button.callback_data for button in buttons],
            ["gift_accept_21", "gift_decline_21"],
        )


class EquipmentAndClubKeyboardTests(TestCase):
    def test_equipment_hub_handles_empty_needed_at_text(self) -> None:
        requests = [
            SimpleNamespace(id=1, event_name="Spring Jam", needed_at_text=""),
            SimpleNamespace(id=2, event_name="Summer Jam", needed_at_text="   "),
            SimpleNamespace(
                id=3,
                event_name="Fall Jam",
                needed_at_text="- 2030-03-30 10:00 -> 2030-03-30 12:00\n- other",
            ),
        ]

        keyboard = equipment_request_hub_kb(requests)
        buttons = [button for row in keyboard.inline_keyboard for button in row]

        self.assertEqual(
            [button.text for button in buttons],
            [
                "Spring Jam · No time range",
                "Summer Jam · No time range",
                "Fall Jam · 2030-03-30 10:00 -> 2030-03-30 12:00",
                "Submit new request",
            ],
        )

    def test_club_slot_detail_cancel_carries_explicit_iso_date(self) -> None:
        keyboard = club_slot_detail_kb(
            5,
            "next",
            9,
            can_cancel=True,
            target_date=date(2026, 12, 27),
        )
        buttons = [button for row in keyboard.inline_keyboard for button in row]

        self.assertEqual(
            buttons[0].callback_data,
            "club_cancel_d_5_2026-12-27_9",
        )

    def test_club_week_keyboard_can_omit_back_for_single_club_leader(self) -> None:
        with_back = club_week_kb(5)
        without_back = club_week_kb(5, show_back=False)

        with_texts = [
            [button.text for button in row] for row in with_back.inline_keyboard
        ]
        without_texts = [
            [button.text for button in row] for row in without_back.inline_keyboard
        ]

        self.assertIn(["⬅️ Back"], with_texts)
        self.assertNotIn(["⬅️ Back"], without_texts)
