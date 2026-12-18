from types import SimpleNamespace
from unittest import TestCase

from app.bot.handlers.admin_config import is_admin_config_callback


class AdminConfigRoutingTests(TestCase):
    def test_working_hours_confirmations_route_to_config_handler(self) -> None:
        for data in (
            "admin_cfg_hours_confirm_state",
            "admin_cfg_hours_confirm_state_0123456789abcdef",
            "admin_cfg_hoursconfirm_0123456789abcdef",
        ):
            with self.subTest(data=data):
                self.assertTrue(is_admin_config_callback(SimpleNamespace(data=data)))

    def test_regular_admin_cfg_callbacks_are_matched(self) -> None:
        callback = SimpleNamespace(data="admin_cfg_working_hours")

        self.assertTrue(is_admin_config_callback(callback))
