# Official Bangladesh Hijri Calendar Checker

This project-owned checker is intentionally fail-closed. It accepts month-start dates only from a signed/issued Islamic Foundation Bangladesh / National Moon Sighting Committee decision notice discovered through the Foundation's own website and its official Ministry object-storage bucket.

## What it does
- Runs on GitHub Actions every six hours and on manual dispatch.
- Crawls a bounded number of pages on `islamicfoundation.gov.bd`.
- Follows only official Islamic Foundation PDF links (including the Ministry object-storage bucket path).
- Extracts PDF text with PyMuPDF; uses Bengali + English Tesseract OCR only when normal text extraction is unusable.
- Requires an official committee-decision notice and an unambiguous Hijri month, Hijri year, and Gregorian start date.
- Keeps verified month starts and append-only decision/correction history in `hijri-calendar.json`.
- Does not infer a date when the source changes, the PDF is ambiguous, OCR fails, or conflicting notices are found. Such cases appear in the workflow artifact `hijri-check-report`.

## Deployment
1. Commit the project files to the GitHub repository used to deploy this Netlify site.
2. Enable GitHub Actions and allow workflows to write repository contents (the workflow declares `contents: write`; organization/repository policy must also permit it).
3. If Netlify is connected to this repository, a verified JSON change will trigger the normal site deployment. No Firebase, Cloud Functions, or paid service is used.
4. The browser reads `hijri-calendar.json` and stores the last successfully loaded verified copy in local storage. The service worker uses network-first with cache fallback for this JSON file.

## Important limitation
The official Foundation website may change its page structure or publish a notice in a format the parser cannot read. This is expected to fail closed: no calendar date is changed, and the run report requests manual review. The first workflow run must be checked before relying on automated discovery. OCR output is not itself authority; it only assists extraction from an official notice.
