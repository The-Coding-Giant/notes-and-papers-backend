# SEO audit and metadata repair

The 2026-11-14 audit found 91 dated-paper records without a year, and 14,857 tracked pages without any Search Console performance metrics. Unknown indexing is not a confirmed indexing failure. Search performance data and the page metadata audit now have separate status/timestamps.

## Verified metadata recovery

`python -m app.cli repair-metadata` creates a read-only preview in `data/reports/`. Add `--apply` to apply evidenced changes, create per-paper audit entries and refresh page issues. The repair fills missing years, recognizes valid eight-digit DDMMYYYY dates and reclassifies explicitly labelled sample papers as mock tests. It preserves existing years, publication status, public slugs and custom metadata. Repeating it does not duplicate changes. The importer uses the same recovery rules so a cached re-import cannot restore the original missing values.

The reviewed plan for the original 91 flags is 70 years plus 3 sample-paper classifications. The other 18 have no reliable year in the available source/header evidence and remain reviewable. Do not replace missing years with the current year or infer years from arbitrary question/booklet codes.

Applied and read-back verified on 2026-11-14: 73 corrections, 73 audit rows, 18 remaining missing-year warnings. Reports: `data/reports/metadata-repair-applied-20261114T163748Z.json` and `data/reports/seo-repair-verification-20261114.json`. Application deployments have not been performed as part of this repair.

Evidence collected in `data/reports/seo-year-pdf-evidence-20261114.json` includes OCR/text from the original PDFs. In particular, AIBE IV, V, VI, VIII, X, XI, XII, XIII and XIV headers identify 2012, 2013, 2014, 2015, 2017, 2017, 2018, 2018 and 2019. The two RBSE filenames carry 16 Jan 2023 and their paper headers show academic session 2022-23. RMS and AIBE XX filenames contain full calendar dates.

Edition references used alongside those original documents:

- [Published AIBE paper chronology (X–XIX)](https://cdn.taxmann.com/BookshopFiles/bookfiles/1758364293057_9789371266796_content.pdf), including XV/XVI in 2021 and XVII/XVIII in 2023.
- [AIBE I–XVIII paper contents](https://fliphtml5.com/pyivk/enpt/9789361698194/), corroborating IV–IX and subsequent editions. This is corroboration rather than a reason to infer unrelated exam years.
- [BCI revised AIBE XIX schedule](https://www.allindiabarexamination.com/images/Revised%20Notification%20for%20AIBE-19-22.12.2024.pdf): 22 December 2024.
- [BCI AIBE XX schedule](https://www.allindiabarexamination.com/img/BCA0026X6XSUCPAR.pdf): 30 November 2025.
- [BCI AIBE XXI announcement](https://www.allindiabarexamination.com/img/PressReleaseDated07.01.2026.pdf): 2026.

Follow-up examination of those 18 records identified nine further corrections:

- JEE LMN sets A-D match the 4 April 2015 examination. Multiple questions in each booklet match the [dated Resonance solutions](https://www.resonance.ac.in/answer-key-solutions/JEE-Main/2015/answer-key/Jee-main-paper-1-code-a-solutions-2015-english.pdf).
- JEE RST sets E-F match the 6 April 2014 examination, corroborated by the [dated Career Point paper and solutions](https://cms.careerpoint.ac.in/pdf/que_1733380606.pdf).
- Drug Inspector `microbiology-0000`, `pharmaceutics-0000` and `pharmacology-0000` are subject practice question banks with inline answers and no dated examination header. They are classified as mock tests; no year is invented from their PDF creation timestamps.

Original first-four/last-two page text and OCR are retained in `data/reports/remaining-seo-20261114/fuller-pdf-evidence.json`. Recovery is restricted to the exact reviewed slugs. The eight undated Army papers and one RTU Power System Protection paper still need reliable date evidence. The similarly coded BTU 2022 protection paper has different questions and instructions, so it cannot date the RTU paper. No dated duplicate matches were found in the database. The admin issue link filters to unresolved records and each row links to its metadata editor.

Applied and read-back verified at 17:04 UTC on 2026-11-14: nine further corrections and nine audit entries; missing-year warnings are now **9**, down from 91 originally. Reports: `data/reports/metadata-repair-applied-20261114T170429Z.json` and `data/reports/remaining-seo-20261114/applied-verification.json`. All 14,859 tracked URLs still have unknown Google index evidence. The database changes are live; application code and UI changes remain undeployed.

## 2026-11-17 Army GD rally paper repair (7 papers, issues now 2)

Researched all 9 remaining missing-year papers. Found dated external listings for 7 Army Soldier GD rally papers; Ladakh Scouts [JAL] and RTU Power System Protection (610503) remain unresolvable.

Evidence per slug (all in `app/scrape/metadata.py`):
- **BEG Centre Roorkee (AMB Set B)** → 28 March 2021: listed on SSC Study and TeachingNinja with specific date.
- **Maratha Light Inf Belgaum (BAN Set A)** → 15 January 2023: YouTube tutorial titled "Army GD 15 January 2023 Center Belgaum".
- **RO HQ Jabalpur (JAB Set A)** → 1 November 2020: listed on studyandupdates as RO HQ Jabalpur 01 Nov 2020.
- **RO HQ Pune (PUN Set A)** → 1 November 2020: listed on studyandupdates as RO HQ Pune 01 Nov 2020.
- **Ramgarh Cantt (DAN Set B)** → 2020 (year only): listed on SSC Study and TeachingNinja as Punjab Regt Centre Ramgarh Cantt 2020.
- **Kumaon Regt Ranikhet (LUC Set A)** → 2020 (year only): identical 50-question set to the Ramgarh Cantt 2020 paper (same rally batch, Set A/B pair).
- **MEG Bangalore (BAN Set C)** → 2023 (year only): identical question set to Maratha Light Inf Belgaum 15 January 2023 paper (same rally batch, different set).

Applied with `python -m app.cli repair-metadata --apply` at 2026-11-17; 7 repairs, 7 audit entries, SEO page audit refreshed. Report: `data/reports/metadata-repair-applied-20261117T160127Z.json`.

Remaining 2 unresolvable: Ladakh Scouts [JAL] (no dated listing found on any source) and RTU 6th sem Power System Protection (610503) (rtuonline.com lists this code with no session; neighbouring codes 610604/610605 are Aug 2023 but that is not direct evidence). Do not infer dates without a reliable source.

## Search Console

Configure `GOOGLE_SC_CREDENTIALS_JSON` (service-account JSON) and `GOOGLE_SC_SITE_URL` on the backend and scheduled job. Enable the Search Console API in that account's Google Cloud project and grant the service-account email access to the exact Search Console property. Use the property identifier that actually exists: a URL-prefix identifier includes the trailing slash; a domain property has the form `sc-domain:example.com`.

Confirmed on 2026-11-14: the live backend reports this connection unset, neither named GitHub Actions secret exists, and the user confirmed no setup was completed. Add both values to Render's backend environment and GitHub repository Actions secrets; the Render blueprint and daily workflow expose the names. Do not put private JSON keys in source or chat. See [Google's setup guide](https://developers.google.com/webmaster-tools/v1/prereqs). The latest daily-sync runs also failed before any job steps; the available API access did not expose their underlying reason.

Then run `python -m app.cli seo-sync` or the admin **Sync Search Console** action. The page audit can be refreshed independently. Credentials are never returned by the API. Sync states distinguish not configured, not synced, success and failure; a failed sync preserves saved metrics. A successful sync clears stale metrics from older reporting windows, and uses 28 inclusive reporting dates. CLI failures exit nonzero.

`Not checked` means there is no verified index-status evidence. Performance rows with impressions show that Google served a URL, but their absence does not prove exclusion from the index. Confirm actual index status with [Google's URL Inspection](https://developers.google.com/webmaster-tools/v1/urlInspection.index/inspect); the [Search Analytics API](https://developers.google.com/webmaster-tools/v1/searchanalytics/query) is a performance report, not a complete index inventory.

The admin table's **Check index** action calls `POST /admin/seo/inspect` for one tracked URL. It requires an admin and a configured connection, is limited to 30 requests/minute/IP, and audits successful verdicts. Google `PASS` records indexed, `FAIL`/`NEUTRAL` record not indexed. Missing/reserved verdicts, API errors and quota failures preserve previous evidence. It never requests indexing or checks all 14,859 URLs automatically. Google inspection responses in local verification were fixtures; no live Google connection has been tested.

## Verification

Deployment follow-up on 2026-11-14: backend source `1f28bdf` is live on Render; frontend source `5c48de6` is live on Vercel (`dpl_6zwt2DzLozuLjbHkU94NuMTx7651`, READY, production domain aliased). Authenticated live admin and SEO HTML now show the rankings and new SEO controls; sampled JS/CSS assets return 200. Anonymous admin requests redirect to login and chat requests return 401. These checks supersede earlier pending-deployment statements above. Live evidence is retained in `data/reports/deployment-20261114/`; Google remains unconfigured and nine metadata warnings remain.

An isolated PostgreSQL check exercised preview/apply/idempotence, audit rows, preservation of existing/custom data, valid and invalid date handling, metadata issue refresh, missing/failed/successful/empty Search Console states, stale-metric clearing, API permissions and combined URL/issue/index filters. Frontend render checks verified honest unavailable/unknown labels and metadata/filter links. Backend Ruff, changed-file frontend lint and frontend TypeScript passed. Google responses in the isolated checks were fixtures, not a live Google integration test.
