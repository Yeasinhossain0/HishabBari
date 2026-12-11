#!/usr/bin/env python3
"""Fetch today's Bangladesh Hijri date from The Islamic Information.

Fail-closed behavior:
- Only the exact Bangladesh Hijri-date page is accepted.
- The page's Gregorian date must be today or at most one day behind in Asia/Dhaka.
- The Hijri date must be explicitly present and valid.
- A current Hijri day is converted to its month-start Gregorian date because
  HisabBari's existing UI consumes verified month-start entries.
- hijri-calendar.json is atomically replaced only after all checks pass.
- No calculated calendar fallback is used.
"""
from __future__ import annotations

import hashlib
import unicodedata
import json
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "hijri-calendar.json"
REPORT_FILE = ROOT / "hijri-check-report.json"
SOURCE_URL = "https://theislamicinformation.com/islamic-date-today/bangladesh/"
SOURCE_HOST = "theislamicinformation.com"
TIMEZONE = ZoneInfo("Asia/Dhaka")
TIMEOUT = (10, 30)
MAX_HTML_BYTES = 5 * 1024 * 1024

GREGORIAN_MONTHS = {
    name.lower(): number for number, name in enumerate(
        ("January", "February", "March", "April", "May", "June", "July",
         "August", "September", "October", "November", "December"), 1
    )
}
WEEKDAYS = {name.lower() for name in
            ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")}
HIJRI_MONTHS = {
    "muharram": (1, "মুহাররম"),
    "safar": (2, "সফর"),
    "rabi al-awwal": (3, "রবিউল আউয়াল"),
    "rabi al-thani": (4, "রবিউস সানি"),
    "jumada al-awwal": (5, "জমাদিউল আউয়াল"),
    "jumada al-ula": (5, "জমাদিউল আউয়াল"),
    "jumada i": (5, "জমাদিউল আউয়াল"),
    "jumada al-thani": (6, "জমাদিউস সানি"),
    "jumada ath-thani": (6, "জমাদিউস সানি"),
    "jumada al-akhirah": (6, "জমাদিউস সানি"),
    "jumada al-akhira": (6, "জমাদিউস সানি"),
    "jumada al-akhir": (6, "জমাদিউস সানি"),
    "jumada ii": (6, "জমাদিউস সানি"),
    "jumada ath thani": (6, "জমাদিউস সানি"),
    "rajab": (7, "রজব"),
    "shaban": (8, "শাবান"),
    "sha'ban": (8, "শাবান"),
    "ramadan": (9, "রমজান"),
    "ramzan": (9, "রমজান"),
    "shawwal": (10, "শাওয়াল"),
    "shawal": (10, "শাওয়াল"),
    "dhul qidah": (11, "জিলকদ"),
    "dhu al-qi'dah": (11, "জিলকদ"),
    "dhul hijjah": (12, "জিলহজ"),
    "dhu al-hijjah": (12, "জিলহজ"),
}


def fetch_page(session: requests.Session) -> tuple[str, str]:
    response = session.get(
        SOURCE_URL,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; HisabBariHijriChecker/2.0)",
            "Accept": "text/html,application/xhtml+xml",
        },
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    final = urlparse(response.url)
    if final.scheme != "https" or final.hostname not in {SOURCE_HOST, "www." + SOURCE_HOST}:
        raise ValueError(f"Unexpected redirect destination: {response.url}")
    if "/islamic-date-today/bangladesh" not in final.path.rstrip("/"):
        raise ValueError(f"Unexpected page path after redirect: {response.url}")
    content_type = response.headers.get("Content-Type", "").lower()
    if "html" not in content_type:
        raise ValueError(f"Expected HTML response, received Content-Type={content_type!r}")
    if len(response.content) > MAX_HTML_BYTES:
        raise ValueError("Source HTML exceeded the maximum permitted size")
    if not response.content:
        raise ValueError("Source returned an empty response")
    return response.text, response.url


def parse_source_page(html: str, source_url: str, expected_date: date) -> dict:
    """Parse the current date block only; never search future-event tables."""
    parsed_url = urlparse(source_url)
    if parsed_url.scheme != "https" or parsed_url.hostname not in {SOURCE_HOST, "www." + SOURCE_HOST}:
        raise ValueError("Source must use HTTPS on the allow-listed host")
    if parsed_url.path.rstrip("/") != "/islamic-date-today/bangladesh":
        raise ValueError("Source is not the exact Bangladesh Hijri date page")

    soup = BeautifulSoup(html, "html.parser")
    title = soup.find(string=re.compile(r"Islamic Date Today in Bangladesh", re.I))
    if title is None:
        raise ValueError("Bangladesh Hijri page title was not found")

    # Use a bounded text window after the page title, which contains the live
    # date block before the later events table and FAQ content.
    all_text = " ".join(soup.stripped_strings)
    title_pos = all_text.lower().find("islamic date today in bangladesh")
    if title_pos < 0:
        raise ValueError("Could not locate the Bangladesh date section")
    section = all_text[title_pos:title_pos + 1800]
    if "live hijri date" not in section.lower():
        raise ValueError("Expected live Hijri date section marker was not found")

    gregorian_pattern = re.compile(
        r"\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday),\s*"
        r"(January|February|March|April|May|June|July|August|September|October|November|December)\s+"
        r"(\d{1,2}),\s*(20\d{2})\b", re.I
    )
    # Accept common transliterations used by the source (including
    # Jumada al-Akhirah / Jumada ath-Thani and diacritic variants).
    hijri_pattern = re.compile(
        r"\b(\d{1,2})\s+([A-Za-zÀ-žʻʿ'’.-]+(?:\s+[A-Za-zÀ-žʻʿ'’.-]+){0,3})\s+"
        r"(13\d{2}|14\d{2}|15\d{2})\s+AH\b", re.I
    )
    greg = gregorian_pattern.search(section)
    if not greg:
        raise ValueError("Could not parse the page's current Gregorian date")
    # The current Hijri date must appear before the page's next national-
    # standard metadata block. This prevents matching future event-table dates.
    current_date_block = section[greg.end():]
    metadata_marker = current_date_block.lower().find("national moon sighting standard")
    if metadata_marker >= 0:
        current_date_block = current_date_block[:metadata_marker]
    current_date_block = current_date_block[:500]
    hijri = hijri_pattern.search(current_date_block)
    if not hijri:
        raise ValueError("Could not parse the page's current Hijri date")

    weekday, greg_month_name, greg_day, greg_year = greg.groups()
    gregorian_date = date(int(greg_year), GREGORIAN_MONTHS[greg_month_name.lower()], int(greg_day))
    if gregorian_date.strftime("%A").lower() != weekday.lower():
        raise ValueError("Gregorian weekday does not match the parsed date")
    source_lag_days = (expected_date - gregorian_date).days
    # Some third-party/CDN copies update shortly after Bangladesh midnight.
    # Permit at most one calendar day of lag; never accept future or older data.
    if source_lag_days not in (0, 1):
        raise ValueError(
            f"Source date {gregorian_date.isoformat()} is not current (Asia/Dhaka today "
            f"is {expected_date.isoformat()}); only same-day or one-day-lagged data is accepted"
        )

    hijri_day = int(hijri.group(1))
    hijri_month_text = unicodedata.normalize("NFKD", hijri.group(2).lower())
    hijri_month_text = "".join(ch for ch in hijri_month_text if not unicodedata.combining(ch))
    hijri_month_text = hijri_month_text.replace("’", "'").replace("ʻ", "'").replace("ʿ", "'")
    hijri_month_text = re.sub(r"\s+", " ", hijri_month_text).strip().strip(".,")
    hijri_year = int(hijri.group(3))
    month_info = HIJRI_MONTHS.get(hijri_month_text)
    if not month_info:
        raise ValueError(f"Unsupported Hijri month name: {hijri.group(2)}")
    if not 1 <= hijri_day <= 30:
        raise ValueError(f"Invalid Hijri day number: {hijri_day}")
    if not 1300 <= hijri_year <= 1599:
        raise ValueError(f"Hijri year outside accepted range: {hijri_year}")

    month_number, month_name_bn = month_info
    month_start = gregorian_date - timedelta(days=hijri_day - 1)
    return {
        "hijriYear": hijri_year,
        "sourceGregorianDate": gregorian_date.isoformat(),
        "sourceDateLagDays": source_lag_days,
        "monthNumber": month_number,
        "monthNameBn": month_name_bn,
        "gregorianStartDate": month_start.isoformat(),
        "sourceUrl": SOURCE_URL,
        "sourceSha256": hashlib.sha256(html.encode("utf-8")).hexdigest(),
        "verifiedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "status": "source_validated",
        "verificationMethod": "third_party_bangladesh_live_hijri_page",
    }


def validate_calendar(data: dict) -> None:
    if data.get("schemaVersion") != 1:
        raise ValueError("Unsupported hijri-calendar.json schemaVersion")
    if not isinstance(data.get("verifiedMonths"), list):
        raise ValueError("hijri-calendar.json verifiedMonths must be an array")
    if not isinstance(data.get("decisionHistory"), list):
        raise ValueError("hijri-calendar.json decisionHistory must be an array")


def adjacent_dates_are_valid(entries: list[dict], candidate: dict) -> bool:
    """Adjacent Hijri months, including year rollover, start 29 or 30 days apart."""
    candidate_index = int(candidate["hijriYear"]) * 12 + int(candidate["monthNumber"])
    candidate_start = date.fromisoformat(candidate["gregorianStartDate"])
    seen = set()
    for entry in entries:
        try:
            year = int(entry["hijriYear"])
            month = int(entry["monthNumber"])
            start = date.fromisoformat(entry["gregorianStartDate"])
            if not 1300 <= year <= 1599 or not 1 <= month <= 12:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ValueError("Existing verifiedMonths contains a malformed entry")
        identity = (year, month)
        if identity in seen:
            raise ValueError("Existing verifiedMonths contains duplicate Hijri months")
        seen.add(identity)
        month_index = year * 12 + month
        month_delta = candidate_index - month_index
        day_delta = (candidate_start - start).days
        if abs(month_delta) == 1 and not 29 <= abs(day_delta) <= 30:
            return False
    return True


def atomic_write_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def run() -> int:
    report = {
        "checkedAt": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "sourceUrl": SOURCE_URL,
        "sourceType": "third_party_website",
        "status": "failed",
        "candidate": None,
        "errors": [],
    }
    try:
        data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
        validate_calendar(data)
        session = requests.Session()
        html, final_url = fetch_page(session)
        today_bd = datetime.now(TIMEZONE).date()
        candidate = parse_source_page(html, final_url, today_bd)
        report["candidate"] = candidate

        entries = data["verifiedMonths"]
        if not adjacent_dates_are_valid(entries, candidate):
            raise ValueError("New month start conflicts with an adjacent stored month (expected 29 or 30 days)")

        existing = next((e for e in entries if
                         int(e.get("hijriYear", -1)) == candidate["hijriYear"] and
                         int(e.get("monthNumber", -1)) == candidate["monthNumber"]), None)
        changed = False
        if existing:
            if existing.get("gregorianStartDate") != candidate["gregorianStartDate"]:
                data["decisionHistory"].append({
                    "event": "source_correction",
                    "hijriYear": candidate["hijriYear"],
                    "monthNumber": candidate["monthNumber"],
                    "oldGregorianStartDate": existing.get("gregorianStartDate"),
                    "newGregorianStartDate": candidate["gregorianStartDate"],
                    "sourceUrl": SOURCE_URL,
                    "sourceSha256": candidate["sourceSha256"],
                    "verifiedAt": candidate["verifiedAt"],
                })
                entries.remove(existing)
                entries.append(candidate)
                changed = True
        else:
            data["decisionHistory"].append({
                "event": "new_month_from_third_party_source",
                "hijriYear": candidate["hijriYear"],
                "monthNumber": candidate["monthNumber"],
                "oldGregorianStartDate": None,
                "newGregorianStartDate": candidate["gregorianStartDate"],
                "sourceUrl": SOURCE_URL,
                "sourceSha256": candidate["sourceSha256"],
                "verifiedAt": candidate["verifiedAt"],
            })
            entries.append(candidate)
            changed = True

        if changed:
            entries.sort(key=lambda e: (int(e["hijriYear"]), int(e["monthNumber"])))
            data["updatedAt"] = candidate["verifiedAt"]
            data["status"] = "third_party_source_data_available"
            data["authority"] = "The Islamic Information Bangladesh page (third-party source; not an official government source)"
            atomic_write_json(DATA_FILE, data)
            report["status"] = "updated"
        else:
            report["status"] = "valid_no_change"

    except Exception as exc:
        report["errors"].append({"type": type(exc).__name__, "message": str(exc)})

    try:
        atomic_write_json(REPORT_FILE, report)
    except Exception as report_exc:
        print(f"ERROR: Could not write checker report: {report_exc}", file=sys.stderr)
        return 1

    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["errors"]:
        print("ERROR: Hijri source check failed; hijri-calendar.json was not updated.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
