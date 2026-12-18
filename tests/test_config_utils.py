from unittest import TestCase

from app.services.config_utils import parse_float, parse_int


class ConfigUtilsTests(TestCase):
    def test_parse_int_validates_bounds(self) -> None:
        self.assertEqual(parse_int("42", minimum=0, maximum=100), (42, None))
        self.assertEqual(parse_int("-1", minimum=0), (None, "must be >= 0"))
        self.assertEqual(parse_int("101", maximum=100), (None, "must be <= 100"))

    def test_parse_float_validates_input(self) -> None:
        self.assertEqual(parse_float("1.5", minimum=0.0), (1.5, None))
        self.assertEqual(parse_float("bad"), (None, "not a number"))
        for raw in ("nan", "inf", "-inf"):
            self.assertEqual(
                parse_float(raw, minimum=10, maximum=10000),
                (None, "must be a finite number"),
            )


class FormUrlTests(TestCase):
    def test_is_valid_form_url(self) -> None:
        from app.services.config_utils import is_valid_form_url

        self.assertTrue(is_valid_form_url("https://forms.gle/abc"))
        self.assertTrue(is_valid_form_url("http://example.com/form?x=1"))
        for bad in (
            "",
            "forms.gle/abc",
            "ftp://x.y/z",
            "https://",
            "https://a.b/c d",
            "javascript:alert(1)",
        ):
            self.assertFalse(is_valid_form_url(bad), bad)
