# Bangladesh Hijri Date Checker

HisabBari obtains the current Bangladesh Hijri date from one third-party source:

- https://theislamicinformation.com/islamic-date-today/bangladesh/

The website describes its date as calibrated to Bangladesh's national moon-sighting standard. This is the website's own claim, not independently verified by HisabBari. It is a third-party website, not an official government publication; HisabBari records it as a third-party source and does not claim independent official verification.

## Workflow
- GitHub Actions runs at 12:10 AM and 8:30 PM Bangladesh time (Asia/Dhaka), and can also be run manually.
- The checker requests only the Bangladesh page, validates the response and parses the current Gregorian and Hijri date block.
- The page Gregorian date must be today in Asia/Dhaka or at most one calendar day behind (to tolerate a delayed third-party/CDN page refresh). Future dates and data more than one day old are rejected. Missing, malformed, unsupported, or invalid values fail the run.
- The parsed Hijri day is converted to the Gregorian start date of that Hijri month because HisabBari consumes month-start entries in `hijri-calendar.json`. The app uses the same midnight Asia/Dhaka date rollover as the source (not its former sunset-based rollover).
- The existing JSON schema and `verifiedMonths` structure are preserved. New entries use `source_validated` to distinguish successful parsing of this third-party source from an official committee decision; legacy `verified` entries remain readable. No astronomical/Umm al-Qura fallback is used.
- The JSON is written atomically only after all checks pass. A failed check leaves the previous calendar file untouched and causes the GitHub Actions job to fail. The checker report is written separately.
- A report is uploaded as the `hijri-check-report` workflow artifact, including failure details.

## Deployment
1. Copy the ZIP contents directly into the root of the GitHub repository (do not create an enclosing project folder). Include the hidden `.github/workflows/` directory and its workflow file.
2. Commit and push the updated files to the GitHub repository connected to the HisabBari deployment.
3. In repository Settings → Actions → General, ensure workflows are allowed to read and write repository contents.
4. Run **Bangladesh Hijri Date Update** manually once and inspect the `hijri-check-report` artifact.
5. A changed `hijri-calendar.json` triggers the normal Netlify deployment if the repository is connected to Netlify.

No Firebase configuration, Cloud Functions, API key, or paid service is required for this workflow.
