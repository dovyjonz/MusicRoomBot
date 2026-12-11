from types import SimpleNamespace
from unittest import TestCase

from app.bot.handlers.admin_bulk import (
    CsvParseError,
    _is_csv_document,
    parse_member_usernames,
)


class ParseMemberUsernamesTests(TestCase):
    def test_google_sheets_export(self) -> None:
        raw = b"full_name,username\nAlice A,@Alice\nBob B,bob\n"

        self.assertEqual(parse_member_usernames(raw), {"alice", "bob"})

    def test_excel_semicolon_cp1251_with_bom_free_cyrillic(self) -> None:
        raw = "full_name;username\nАлия Нурланова;@aliya\nБерик Сапаров;berik\n".encode("cp1251")

        self.assertEqual(parse_member_usernames(raw), {"aliya", "berik"})

    def test_utf8_bom_and_title_rows_before_header(self) -> None:
        raw = "Members list\n\nФИО,Telegram\nАлия,@aliya\n".encode("utf-8-sig")

        self.assertEqual(parse_member_usernames(raw), {"aliya"})

    def test_single_username_column(self) -> None:
        self.assertEqual(parse_member_usernames(b"username\nalice\nbob\n"), {"alice", "bob"})

    def test_missing_username_column_is_rejected(self) -> None:
        with self.assertRaisesRegex(CsvParseError, "username column"):
            parse_member_usernames(b"full_name,email\nAlice,a@example.com\n")

    def test_header_without_usernames_is_rejected(self) -> None:
        with self.assertRaisesRegex(CsvParseError, "no usernames"):
            parse_member_usernames(b"full_name,username\nAlice,\n")

    def test_empty_file_is_rejected(self) -> None:
        with self.assertRaisesRegex(CsvParseError, "empty"):
            parse_member_usernames(b"\n\n")


class IsCsvDocumentTests(TestCase):
    def test_csv_name_with_excel_mime_type_is_accepted(self) -> None:
        document = SimpleNamespace(file_name="Members.CSV", mime_type="application/vnd.ms-excel")

        self.assertTrue(_is_csv_document(document))

    def test_spreadsheet_file_is_rejected(self) -> None:
        document = SimpleNamespace(
            file_name="members.xlsx",
            mime_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

        self.assertFalse(_is_csv_document(document))
