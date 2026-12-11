import importlib.util
import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "hijri_official_checker.py"
SPEC = importlib.util.spec_from_file_location("hijri_checker_test", SCRIPT)
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)

FIXTURE = """
<html><head><title>Islamic Date Today in Bangladesh : 1448 Hijri Date</title></head>
<body>
<h1>Islamic Date Today in Bangladesh</h1>
<p>Live Hijri date calibrated to the official National Moon Sighting Standard.</p>
<p>Friday, December 11, 2026</p>
<h2>2 Rajab 1448 AH</h2>
<p>National Moon Sighting Standard • Day 2 of Rajab</p>
<h2>Key Islamic Events &amp; Dates in Bangladesh (1448 AH)</h2>
<p>1 Ramadan 1448 AH</p>
</body></html>
"""

class BangladeshHijriPageTests(unittest.TestCase):
    URL = checker.SOURCE_URL

    def test_parses_current_date_and_derives_month_start(self):
        result = checker.parse_source_page(FIXTURE, self.URL, date(2026, 12, 11))
        self.assertEqual(result["hijriYear"], 1448)
        self.assertEqual(result["monthNumber"], 7)
        self.assertEqual(result["gregorianStartDate"], "2026-12-10")
        self.assertEqual(result["status"], "source_validated")
        self.assertEqual(result["verificationMethod"], "third_party_bangladesh_live_hijri_page")


    def test_parses_search_indexed_page_structure(self):
        page = """<html><head><title>Islamic Date Today in Bangladesh : 1448 Hijri Date</title></head><body>
        <h1>Islamic Date Today in Bangladesh</h1>
        <p>Live Hijri date calibrated to the official National Moon Sighting Standard.</p>
        <p>Official National Sighting Standard</p><p>Official Civil &amp; Religious Calibration</p>
        <p>Asia/Dhaka • Midnight Rollover (12:00 AM)</p>
        <p>Thursday, December 10, 2026</p><h2>1 Rajab 1448 AH</h2>
        <p>National Moon Sighting Standard • Day 1 of Rajab</p>
        <h2>Key Islamic Events &amp; Dates in Bangladesh (1448 AH)</h2><p>1 Ramadan 1448 AH</p>
        </body></html>"""
        result = checker.parse_source_page(page, self.URL, date(2026, 12, 10))
        self.assertEqual(result["hijriYear"], 1448)
        self.assertEqual(result["monthNumber"], 7)
        self.assertEqual(result["gregorianStartDate"], "2026-12-10")


    def test_parses_jumada_al_akhirah_transliteration(self):
        page = FIXTURE.replace("2 Rajab 1448 AH", "29 Jumādá al-ākhirah 1448 AH")
        result = checker.parse_source_page(page, self.URL, date(2026, 12, 11))
        self.assertEqual(result["monthNumber"], 6)
        self.assertEqual(result["monthNameBn"], "জমাদিউস সানি")
        self.assertEqual(result["gregorianStartDate"], "2026-11-13")

    def test_accepts_source_page_one_day_behind(self):
        page = FIXTURE.replace("Friday, December 11, 2026", "Thursday, December 10, 2026").replace("2 Rajab 1448 AH", "1 Rajab 1448 AH")
        result = checker.parse_source_page(page, self.URL, date(2026, 12, 11))
        self.assertEqual(result["gregorianStartDate"], "2026-12-10")
        self.assertEqual(result["sourceDateLagDays"], 1)

    def test_rejects_source_page_more_than_one_day_behind(self):
        with self.assertRaisesRegex(ValueError, "only same-day or one-day-lagged"):
            checker.parse_source_page(FIXTURE, self.URL, date(2026, 12, 13))

    def test_rejects_stale_gregorian_date(self):
        with self.assertRaisesRegex(ValueError, "only same-day or one-day-lagged"):
            checker.parse_source_page(FIXTURE, self.URL, date(2026, 12, 13))

    def test_rejects_missing_live_hijri_date(self):
        bad = FIXTURE.replace("2 Rajab 1448 AH", "Date unavailable")
        with self.assertRaisesRegex(ValueError, "current Hijri date"):
            checker.parse_source_page(bad, self.URL, date(2026, 12, 11))

    def test_rejects_non_bangladesh_source_url(self):
        with self.assertRaisesRegex(ValueError, "exact Bangladesh"):
            checker.parse_source_page(FIXTURE, "https://theislamicinformation.com/", date(2026, 12, 11))

    def test_rejects_http_source_url(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            checker.parse_source_page(FIXTURE, "http://theislamicinformation.com/islamic-date-today/bangladesh/", date(2026, 12, 11))

    def test_rejects_invalid_hijri_day(self):
        bad = FIXTURE.replace("2 Rajab 1448 AH", "31 Rajab 1448 AH")
        with self.assertRaisesRegex(ValueError, "Invalid Hijri day"):
            checker.parse_source_page(bad, self.URL, date(2026, 12, 11))

    def test_adjacent_months_must_be_29_or_30_days_apart(self):
        existing = [{"hijriYear":1448,"monthNumber":6,"gregorianStartDate":"2026-11-11"}]
        candidate = {"hijriYear":1448,"monthNumber":7,"gregorianStartDate":"2026-12-10"}
        self.assertTrue(checker.adjacent_dates_are_valid(existing, candidate))
        candidate["gregorianStartDate"] = "2026-12-15"
        self.assertFalse(checker.adjacent_dates_are_valid(existing, candidate))

    def test_adjacent_month_validation_crosses_hijri_year(self):
        existing = [{"hijriYear":1448,"monthNumber":12,"gregorianStartDate":"2027-05-08"}]
        candidate = {"hijriYear":1449,"monthNumber":1,"gregorianStartDate":"2027-06-06"}
        self.assertTrue(checker.adjacent_dates_are_valid(existing, candidate))
        candidate["gregorianStartDate"] = "2027-06-10"
        self.assertFalse(checker.adjacent_dates_are_valid(existing, candidate))

    def test_rejects_duplicate_existing_months(self):
        entries = [
            {"hijriYear":1448,"monthNumber":6,"gregorianStartDate":"2026-11-11"},
            {"hijriYear":1448,"monthNumber":6,"gregorianStartDate":"2026-11-11"},
        ]
        candidate = {"hijriYear":1448,"monthNumber":7,"gregorianStartDate":"2026-12-10"}
        with self.assertRaisesRegex(ValueError, "duplicate"):
            checker.adjacent_dates_are_valid(entries, candidate)


    def test_fetch_rejects_redirect_outside_source_host(self):
        class Response:
            url = "https://example.com/islamic-date-today/bangladesh/"
            headers = {"Content-Type": "text/html; charset=UTF-8"}
            content = b"<html>ok</html>"
            text = "<html>ok</html>"
            def raise_for_status(self):
                return None
        class Session:
            def get(self, *args, **kwargs):
                return Response()
        with self.assertRaisesRegex(ValueError, "Unexpected redirect"):
            checker.fetch_page(Session())

    def test_fetch_rejects_non_html_response(self):
        class Response:
            url = checker.SOURCE_URL
            headers = {"Content-Type": "application/json"}
            content = b"{}"
            text = "{}"
            def raise_for_status(self):
                return None
        class Session:
            def get(self, *args, **kwargs):
                return Response()
        with self.assertRaisesRegex(ValueError, "Expected HTML"):
            checker.fetch_page(Session())

    def test_failed_fetch_preserves_existing_calendar_file(self):
        with tempfile.TemporaryDirectory() as directory:
            data_path = Path(directory) / "hijri-calendar.json"
            report_path = Path(directory) / "hijri-check-report.json"
            original = {"schemaVersion":1,"verifiedMonths":[{"hijriYear":1448,"monthNumber":6,"gregorianStartDate":"2026-11-11","status":"verified"}],"decisionHistory":[],"updatedAt":"2026-11-11T00:00:00Z"}
            original_bytes = (json.dumps(original, ensure_ascii=False, indent=2) + "\n").encode()
            data_path.write_bytes(original_bytes)
            with patch.object(checker, "DATA_FILE", data_path), patch.object(checker, "REPORT_FILE", report_path), patch.object(checker, "fetch_page", side_effect=RuntimeError("network unavailable")):
                self.assertEqual(checker.run(), 1)
            self.assertEqual(data_path.read_bytes(), original_bytes)
            self.assertTrue(report_path.exists())
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "failed")
            self.assertIn("network unavailable", report["errors"][0]["message"])

if __name__ == "__main__":
    unittest.main()
