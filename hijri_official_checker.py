#!/usr/bin/env python3
"""Fail-closed checker for official Bangladesh Hijri month-start notices.

The checker only accepts PDFs discovered through the Islamic Foundation's own
website and hosted in its official Ministry object-storage bucket. Ambiguous
extraction never changes the verified calendar.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime, date
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
import fitz

ROOT = Path(__file__).resolve().parents[1]
DATA_FILE = ROOT / "hijri-calendar.json"
REPORT_FILE = ROOT / "hijri-check-report.json"
OFFICIAL_HOME = "https://islamicfoundation.gov.bd/"
OFFICIAL_HOST = "islamicfoundation.gov.bd"
OBJECT_HOST = "objectstorage.ap-dcc-gazipur-1.oraclecloud15.com"
OBJECT_PREFIX = "/n/axvjbnqprylg/b/V2Ministry/o/office-islamicfoundation/"
MAX_PAGES = 24
MAX_PDFS = 15
MAX_PDF_BYTES = 10 * 1024 * 1024
TIMEOUT = (10, 25)

BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
MONTHS = {
    "জানুয়ারি": 1, "জানুয়ারি": 1, "ফেব্রুয়ারি": 2, "ফেব্রুয়ারি": 2,
    "মার্চ": 3, "এপ্রিল": 4, "মে": 5, "জুন": 6, "জুলাই": 7,
    "আগস্ট": 8, "অগাস্ট": 8, "সেপ্টেম্বর": 9, "অক্টোবর": 10,
    "নভেম্বর": 11, "ডিসেম্বর": 12,
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5,
    "june": 6, "july": 7, "august": 8, "september": 9,
    "october": 10, "november": 11, "december": 12,
}
HIJRI_MONTHS = [
    (1, ("মুহাররম", "মহররম", "মুহররম", "muharram")),
    (2, ("সফর", "safar")),
    (3, ("রবিউল আউয়াল", "রবিউল আওয়াল", "রবিউল আউয়াল", "রবিউল আউয়াল", "rabiul awal", "rabi al-awwal")),
    (4, ("রবিউস সানি", "রবিউস সানী", "রবিউল আখির", "rabius sani", "rabi al-thani")),
    (5, ("জমাদিউল আউয়াল", "জমাদিউল আউয়াল", "জমাদিউল উলা", "jumada al-awwal")),
    (6, ("জমাদিউস সানি", "জমাদিউস সানী", "জমাদিউল আখির", "jumada al-thani", "jamada al-akhirah")),
    (7, ("রজব", "রজব মাস", "rajab")),
    (8, ("শাবান", "শা'বান", "শাবান মাস", "shaban", "sha'ban")),
    (9, ("রমজান", "রমضان", "রমযান", "ramadan", "ramzan")),
    (10, ("শাওয়াল", "শাওয়াল", "shawwal", "shawal")),
    (11, ("জিলকদ", "জিলক্বদ", "জিলকদ মাস", "dhul qidah", "zilqad")),
    (12, ("জিলহজ", "জিলহজ্জ", "জিলহজ মাস", "dhul hijjah", "zilhajj")),
]
BN_MONTH_NAME = {
    1:"মুহাররম",2:"সফর",3:"রবিউল আউয়াল",4:"রবিউস সানি",
    5:"জমাদিউল আউয়াল",6:"জমাদিউস সানি",7:"রজব",8:"শাবান",
    9:"রমজান",10:"শাওয়াল",11:"জিলকদ",12:"জিলহজ"
}

def norm_digits(value: str) -> str:
    return value.translate(BN_DIGITS)

def allowed_pdf(url: str) -> bool:
    p = urlparse(url)
    return (p.scheme == "https" and (
        (p.hostname == OBJECT_HOST and p.path.startswith(OBJECT_PREFIX)) or
        (p.hostname in {OFFICIAL_HOST, "www." + OFFICIAL_HOST} and p.path.lower().endswith(".pdf"))
    ))

def get(session: requests.Session, url: str):
    try:
        r = session.get(url, timeout=TIMEOUT, headers={"User-Agent":"HisabBari-HijriChecker/1.0"})
        r.raise_for_status()
        return r
    except requests.RequestException as exc:
        print(f"[WARN] Could not fetch {url}: {exc}")
        return None

def discover_pdfs(session: requests.Session):
    queue = [OFFICIAL_HOME, urljoin(OFFICIAL_HOME, "sitemap.xml")]
    seen_pages, pdfs = set(), []
    while queue and len(seen_pages) < MAX_PAGES and len(pdfs) < MAX_PDFS:
        url = queue.pop(0)
        if url in seen_pages:
            continue
        seen_pages.add(url)
        response = get(session, url)
        if not response:
            continue
        content_type = response.headers.get("Content-Type", "").lower()
        if "xml" in content_type or url.endswith("sitemap.xml"):
            soup = BeautifulSoup(response.text, "html.parser")
            for loc in soup.find_all("loc"):
                target = (loc.get_text(strip=True) or "").strip()
                if not target:
                    continue
                if allowed_pdf(target):
                    pdfs.append(target)
                elif urlparse(target).hostname in {OFFICIAL_HOST, "www." + OFFICIAL_HOST} and target not in seen_pages and len(queue) < MAX_PAGES:
                    queue.append(target)
            continue
        soup = BeautifulSoup(response.text, "html.parser")
        for a in soup.find_all("a", href=True):
            target = urljoin(response.url, a["href"].strip())
            if allowed_pdf(target):
                if target not in pdfs:
                    pdfs.append(target)
            elif urlparse(target).hostname in {OFFICIAL_HOST, "www." + OFFICIAL_HOST} and target not in seen_pages and len(queue) < MAX_PAGES:
                # Crawl only pages whose labels/path suggest notices, publications or news.
                label = (a.get_text(" ", strip=True) + " " + target).lower()
                if any(k in label for k in ("notice","news","press","publication","প্রেস","বিজ্ঞপ্তি","চাঁদ","moon","সিদ্ধান্ত")):
                    queue.append(target)
    return pdfs[:MAX_PDFS]

def extract_pdf_text(pdf_bytes: bytes):
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    text = "\n".join(page.get_text("text") for page in doc)
    # OCR is a fallback only when text extraction yields no useful Bengali/English words.
    if not re.search(r"[\u0980-\u09FF]{3,}", text):
        try:
            import pytesseract
            from PIL import Image
            from io import BytesIO
            pages = []
            for page in doc:
                pix = page.get_pixmap(matrix=fitz.Matrix(2.2, 2.2), alpha=False)
                image = Image.open(BytesIO(pix.tobytes("png")))
                pages.append(pytesseract.image_to_string(image, lang="ben+eng"))
            text = "\n".join(pages)
        except Exception as exc:
            print(f"[WARN] OCR unavailable/failed: {exc}")
    return text

def hijri_month_from_text(text: str):
    lower = text.lower()
    hits = []
    for number, names in HIJRI_MONTHS:
        for name in names:
            if name.lower() in lower:
                hits.append((number, name))
                break
    # A decision notice should name exactly one Hijri month as the month being started.
    return hits

def parse_decision(text: str, source_url: str, content_hash: str):
    normalized = norm_digits(text)
    # Restrict acceptance to a decision notice, not a meeting announcement or astronomical forecast.
    if not re.search(r"জাতীয়?\s*চাঁদ\s*দেখা\s*কমিটি|জাতীয়\s*চাঁদ\s*দেখা\s*কমিটি", normalized):
        return None
    if not re.search(r"সভা(?:য়|য়|র)?\s*সিদ্ধান্ত|সিদ্ধান্ত", normalized):
        return None
    if not re.search(r"মাস\s*গণনা\s*শুরু", normalized):
        return None

    hijri_year_match = re.search(r"(\d{4})\s*হিজরি", normalized)
    if not hijri_year_match:
        return None
    hijri_year = int(hijri_year_match.group(1))
    if not 1300 <= hijri_year <= 1600:
        return None

    greg_month_pattern = "|".join(sorted((re.escape(k) for k in MONTHS), key=len, reverse=True))
    hijri_name_to_number = {name.lower(): number for number, names in HIJRI_MONTHS for name in names if not name.endswith(" মাস")}
    hijri_month_pattern = "|".join(sorted((re.escape(name) for _, names in HIJRI_MONTHS for name in names if not name.endswith(" মাস")), key=len, reverse=True))
    start_match = re.search(
        rf"(?:আগামী|পরবর্তী)?\s*(\d{{1,2}})\s*({greg_month_pattern})"
        rf"(?:\s+\S+){{0,3}}\s+থেকে\s+(?:পবিত্র\s*)?({hijri_month_pattern})\s*মাস\s*গণনা\s*শুরু",
        normalized, re.IGNORECASE
    )
    if not start_match:
        return None
    day = int(start_match.group(1))
    greg_month = MONTHS.get(start_match.group(2).lower(), MONTHS.get(start_match.group(2)))
    hijri_month_key = start_match.group(3).lower()
    month_number = hijri_name_to_number.get(hijri_month_key)
    if month_number is None:
        return None
    if not greg_month or not 1 <= day <= 31:
        return None

    # Choose a four-digit Gregorian year near the matched start-date phrase.
    window_start = max(0, start_match.start()-180)
    window = normalized[window_start:start_match.end()+180]
    year_matches = list(re.finditer(r"\b(20\d{2})\b", window))
    if not year_matches:
        return None
    greg_year = int(min(year_matches, key=lambda m: abs((window_start + m.start()) - start_match.start())).group(1))
    try:
        start_date = date(greg_year, greg_month, day).isoformat()
    except ValueError:
        return None

    # Ensure the PDF is the Foundation's official signed/issued release.
    if not re.search(r"ইসলামিক\s*ফাউন্ডেশন", normalized):
        return None
    if not re.search(r"স্বাক্ষর|জনসংযোগ\s*কর্মকর্তা|জনসংযোগ\s*শাখা", normalized):
        return None

    return {
        "hijriYear": hijri_year,
        "monthNumber": month_number,
        "monthNameBn": BN_MONTH_NAME[month_number],
        "gregorianStartDate": start_date,
        "sourceUrl": source_url,
        "sourceSha256": content_hash,
        "verifiedAt": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "status": "verified",
        "verificationMethod": "official_signed_notice_text_or_ocr"
    }

def adjacent_dates_are_valid(entries, candidate):
    """If adjacent months exist, their starts must be 29 or 30 days apart."""
    same_year = [e for e in entries if int(e.get("hijriYear", 0)) == candidate["hijriYear"]]
    current = (candidate["hijriYear"], candidate["monthNumber"])
    for e in same_year:
        delta_month = int(e.get("monthNumber", 0)) - candidate["monthNumber"]
        delta_days = (date.fromisoformat(e["gregorianStartDate"]) - date.fromisoformat(candidate["gregorianStartDate"])).days
        if abs(delta_month) == 1 and not 29 <= abs(delta_days) <= 30:
            return False
    return True

def main():
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    if data.get("schemaVersion") != 1 or not isinstance(data.get("verifiedMonths"), list):
        raise SystemExit("Invalid hijri-calendar.json schema; refusing to modify it.")

    session = requests.Session()
    pdf_urls = discover_pdfs(session)
    report = {
        "checkedAt": datetime.utcnow().replace(microsecond=0).isoformat() + "Z",
        "officialPagesVisited": "bounded crawler",
        "pdfCandidates": len(pdf_urls),
        "verifiedCandidates": [],
        "manualReview": [],
        "errors": []
    }
    if not pdf_urls:
        report["manualReview"].append({"reason": "No official Foundation PDF links were discovered. The site may have changed or blocked automated access; no calendar update was made."})
    candidates = []
    for url in pdf_urls:
        response = get(session, url)
        if not response:
            continue
        if len(response.content) > MAX_PDF_BYTES or not response.content.startswith(b"%PDF"):
            continue
        digest = hashlib.sha256(response.content).hexdigest()
        try:
            text = extract_pdf_text(response.content)
            candidate = parse_decision(text, url, digest)
            if candidate:
                candidates.append(candidate)
            elif re.search(r"চাঁদ\s*দেখা\s*কমিটি|moon\s*sighting", text, re.I):
                report["manualReview"].append({"sourceUrl": url, "reason": "Official-looking notice found but month-start date could not be parsed unambiguously."})
        except Exception as exc:
            report["errors"].append({"sourceUrl": url, "error": str(exc)})

    # If multiple distinct dates are found for the same Hijri month, fail closed.
    by_key = {}
    for candidate in candidates:
        key = (candidate["hijriYear"], candidate["monthNumber"])
        by_key.setdefault(key, set()).add(candidate["gregorianStartDate"])
    conflicts = {key: sorted(values) for key, values in by_key.items() if len(values) > 1}
    if conflicts:
        report["manualReview"].append({"reason": "Conflicting official notice candidates; no update applied.", "conflicts": {f"{k[0]}-{k[1]}": v for k,v in conflicts.items()}})
        candidates = [c for c in candidates if (c["hijriYear"],c["monthNumber"]) not in conflicts]

    changed = False
    for candidate in candidates:
        report["verifiedCandidates"].append(candidate)
        if not adjacent_dates_are_valid(data["verifiedMonths"], candidate):
            report["manualReview"].append({"sourceUrl": candidate["sourceUrl"], "reason": "Adjacent Hijri month starts are not 29/30 days apart; manual verification required."})
            continue
        existing = next((e for e in data["verifiedMonths"] if e.get("hijriYear") == candidate["hijriYear"] and e.get("monthNumber") == candidate["monthNumber"]), None)
        if existing and existing.get("gregorianStartDate") == candidate["gregorianStartDate"] and existing.get("sourceSha256") == candidate["sourceSha256"]:
            continue
        event_type = ("correction" if existing.get("gregorianStartDate") != candidate["gregorianStartDate"] else "reconfirmed") if existing else "new_official_month"
        data["decisionHistory"].append({
            "event": event_type,
            "hijriYear": candidate["hijriYear"],
            "monthNumber": candidate["monthNumber"],
            "oldGregorianStartDate": existing.get("gregorianStartDate") if existing else None,
            "newGregorianStartDate": candidate["gregorianStartDate"],
            "sourceUrl": candidate["sourceUrl"],
            "sourceSha256": candidate["sourceSha256"],
            "verifiedAt": candidate["verifiedAt"]
        })
        if existing:
            data["verifiedMonths"].remove(existing)
        data["verifiedMonths"].append(candidate)
        changed = True

    data["verifiedMonths"].sort(key=lambda e: (int(e["hijriYear"]), int(e["monthNumber"])))
    if changed:
        data["updatedAt"] = datetime.utcnow().replace(microsecond=0).isoformat() + "Z"
        data["status"] = "verified_data_available"
        DATA_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    elif not data["verifiedMonths"]:
        data["status"] = "awaiting_verified_official_notice"

    REPORT_FILE.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["errors"] or report["manualReview"]:
        print("Checker completed with items requiring manual review; verified calendar was not changed for ambiguous candidates.")

if __name__ == "__main__":
    main()
