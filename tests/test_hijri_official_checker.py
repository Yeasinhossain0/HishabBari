import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "hijri_official_checker.py"
SPEC = importlib.util.spec_from_file_location("hijri_checker_test", SCRIPT)
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)

class OfficialNoticeParserTests(unittest.TestCase):
    def test_parses_clear_official_month_start(self):
        text = """ইসলামিক ফাউন্ডেশন
জনসংযোগ শাখা
প্রেস বিজ্ঞপ্তি
জাতীয় চাঁদ দেখা কমিটির সভার সিদ্ধান্ত-
১৪৪৭ হিজরি সনের পবিত্র শাবান মাসের চাঁদ দেখা যায়নি।
ঢাকা, সোমবার, ১৯ জানুয়ারি ২০২৬।
আগামী ২১ জানুয়ারি বুধবার থেকে পবিত্র শাবান মাস গণনা শুরু হবে।
স্বাক্ষর
জনসংযোগ কর্মকর্তা
"""
        result = checker.parse_decision(text, "https://objectstorage.ap-dcc-gazipur-1.oraclecloud15.com/n/axvjbnqprylg/b/V2Ministry/o/office-islamicfoundation/2026/0/sample.pdf", "sha")
        self.assertIsNotNone(result)
        self.assertEqual(result["hijriYear"], 1447)
        self.assertEqual(result["monthNumber"], 8)
        self.assertEqual(result["gregorianStartDate"], "2026-01-21")

    def test_rejects_meeting_announcement_without_decision(self):
        text = """ইসলামিক ফাউন্ডেশন
জাতীয় চাঁদ দেখা কমিটির সভা আগামীকাল অনুষ্ঠিত হবে।
১৪৪৮ হিজরি সনের রজব মাসের চাঁদ দেখার বিষয়ে সভা হবে।
"""
        result = checker.parse_decision(text, "https://example.invalid/meeting.pdf", "sha")
        self.assertIsNone(result)

    def test_adjacent_months_must_be_29_or_30_days_apart(self):
        existing = [{"hijriYear":1447,"monthNumber":8,"gregorianStartDate":"2026-01-21"}]
        candidate = {"hijriYear":1447,"monthNumber":9,"gregorianStartDate":"2026-02-19"}
        self.assertTrue(checker.adjacent_dates_are_valid(existing, candidate))
        candidate["gregorianStartDate"] = "2026-02-25"
        self.assertFalse(checker.adjacent_dates_are_valid(existing, candidate))

    def test_only_official_foundation_pdf_sources_are_allowed(self):
        self.assertTrue(checker.allowed_pdf("https://objectstorage.ap-dcc-gazipur-1.oraclecloud15.com/n/axvjbnqprylg/b/V2Ministry/o/office-islamicfoundation/2026/0/example.pdf"))
        self.assertFalse(checker.allowed_pdf("https://example.com/press-release.pdf"))
        self.assertFalse(checker.allowed_pdf("http://objectstorage.ap-dcc-gazipur-1.oraclecloud15.com/n/axvjbnqprylg/b/V2Ministry/o/office-islamicfoundation/2026/0/example.pdf"))

if __name__ == "__main__":
    unittest.main()
