# PDF branding

Every paper is downloaded from its source site (uoronline.com / pyqonline.com, both owned by the project owner), gets the
source watermark replaced by "Notes & Papers", gets the **front cover** (`public/Notes_and_Papers_Front.pdf`) as page 1
and the **back cover** (`public/Notes_and_Papers_Back.pdf`) as the last page, is stored, backed up, and the paper in the
database is switched from "link to the source" to "served from our storage".

## Run it

```powershell
cd notes-and-papers-backend-repo
.\.venv\Scripts\python.exe -m alembic upgrade head                          # adds the backup / branding columns (0004)
.\.venv\Scripts\python.exe -m app.cli brand --dry-run --limit 5             # writes previews to data\branded-preview\, changes nothing
.\.venv\Scripts\python.exe -m app.cli brand --limit 40                      # real run on a few papers
.\.venv\Scripts\python.exe -m app.cli brand                                 # everything that is not branded yet (safe to repeat)
```

Options: `--site uoronline|pyqonline`, `--exam neet`, `--course bca`, `--slug <paper-slug>`, `--limit N`, `--workers N`,
`--force` (redo papers that are already branded, e.g. after changing the cover or the link).

Also available in the admin: **Admin -> Data imports -> PDF branding** (Brand next 200 / Brand all remaining).

Speed: about 0.5 s per paper with 8 workers on uoronline (about 20 minutes for its 2,379 papers); pyqonline is slower
(about 2.7 s per paper with 4 workers, several hours for 6,700). Safe to stop and start again: finished papers are skipped.

A report is written to `data\reports\brand-<time>.json`: failures, papers where no watermark was found, warnings.

## What happens to each paper

1. Download from `original_pdf_url`. Only hosts in `SOURCE_HOST_ALLOWLIST` (also after redirects), 20 MB hard limit,
   must really be a PDF and larger than 2 KB.
2. Remove the source watermarks and add the footer (see below): uoronline scans carry the mark four times; the top, left and right copies are removed, the bottom one becomes the linked footer "Download more Notes & Papers". **Every paper page gets the footer**: where the source mark was, or at the bottom centre when none was found; if the page content reaches the bottom edge, a 30 pt clean strip is added below the page for it. The job fails a paper if any page ends up without the footer. 3. Add both covers, scaled to the paper's page width, with their clickable links.
4. Set the PDF title / author / producer. 5. Compress if needed to stay under `MAX_PDF_MB`.
6. Check: the result opens and has exactly original pages + 2.
7. Store in Backblaze B2 (or `.storage\` locally) under `papers/<sha[:2]>/<sha256>.pdf`, thumbnail under `thumbs/`.
8. Backups: Telegram channel and (optional) Google Drive. 9. Update the database.

Database (`files`): `r2_key` (the storage object key; the column keeps its old name), `backup_telegram_file_id`, `backup_telegram_message_id`,
`backup_drive_file_id`, `sha256`, `size_bytes`, `pages`. (`papers`): `file_id`, `rights_status = owned`,
`branded_at`, `brand_info` (what was done, warnings, or the error), `original_pdf_url` (kept as the source link).
Failed papers stay as they were (link to the source) and get `brand_info.error`; a 404 also sets `missing_from_source`.

Downloads: `GET /papers/<slug>/download` needs a login, then redirects to a signed B2 link that works for
`DOWNLOAD_URL_TTL_SECONDS` (60) seconds. With local storage (no B2 yet) the API streams the file instead.

## Environment variables (backend `.env`)

| Variable | What to set |
|---|---|
| `STORE_FILES` | `true` (already). Turns on stored files and uploads. |
| `BACKBLAZE_KEY_ID`, `BACKBLAZE_APPLICATION_KEY`, `BACKBLAZE_BUCKET`, `BACKBLAZE_ENDPOINT` | Backblaze B2 (bucket and endpoint optional for a one-bucket key). Empty = files go to `.storage\` on this PC (fine for testing, not for production). |
| `STORAGE_PUBLIC_BASE` | Only if the bucket has a public domain (thumbnails). |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BACKUP_CHANNEL_ID` | Backup channel: create a bot with @BotFather, add it to a private channel as **admin**, use the channel id (looks like `-100123...`). Empty = no Telegram backup. |
| `GOOGLE_DRIVE_CREDENTIALS_JSON`, `GOOGLE_DRIVE_FOLDER_ID` | Optional Drive backup: create a Google Cloud service account, put its JSON here (one line) or a file path, share the Drive folder with the service account's email as Editor, paste the folder id. |
| `BRAND_FOOTER_TEXT` | The footer line on every paper page (`Download more Notes & Papers`). |
| `BRAND_LINK_URL` | Where the footer links to. **Read from `.env` only (no fallback; branding refuses to run if empty) and written into every PDF**: keep it on your final domain (`--force` rewrites old files). |
| `BRAND_TEXT` | Brand name stored in the PDF properties (author, producer). |
| `BRAND_FIND_TEXT` | Watermark text(s) to detect, comma separated. |
| `COVER_FRONT_PATH`, `COVER_BACK_PATH` | The two cover PDFs (default `public/...`). |
| `MAX_PDF_MB` | `20`. Source and branded files above this are rejected. |
| `SOURCE_HOST_ALLOWLIST` | `uoronline.com,pyqonline.com`. |
| `BRAND_WORKERS` | Parallel downloads (4 default; 8 is fine for uoronline). |
| `DOWNLOAD_URL_TTL_SECONDS` | `60`. |

The cover pages' links (website `unione.onrender.com`, Instagram, Telegram) come from the cover PDFs themselves; change
the PDFs to change them, then `brand --force`.

## Review of "pdfs changer function" (app.py + watermark_tool.py)

It works: on a real uoronline paper it found the baked-in watermark on all pages and replaced it. Issues found and how the
backend version (`app/pdf/watermark.py`) handles them:

| # | Issue in the original | In the backend version |
|---|---|---|
| 1 | Defaults pointed at someone else's brand and link ("Done by neeraj", neerajdeveloper.vercel.app). | Text and link come from `BRAND_TEXT` / `BRAND_LINK_URL`. |
| 2 | The raster fallback white-boxes the bottom-centre area of **any** page where it sees a ~170x14 pt line of ink: it could erase real text, and it only fits A4 pages. | Only runs for sources configured for it (uoronline), skips a page that has a text layer in that area, and scales its size test with the page width. |
| 3 | No limits on the download: any URL, any size (SSRF and memory risk), and the "is it a PDF" check only looks for `%PDF`. | Host allow-list (also after redirects), 20 MB cap while streaming, minimum size, real PDF check. |
| 4 | Only one watermark string. | Several (`BRAND_FIND_TEXT`). |
| 5 | The PDF was written once per call and the covers could not be added in the same pass. | Works on one open document: watermark, covers, metadata, one save. |
| 6 | Output grew (95 KB -> 132 KB) because of how it saved. | `garbage=4`, deflate, clean; image downsampling only if over the size limit. |
| 7 | No validation of the result. | Page count is checked (original + 2). |
| 8 | Streamlit UI only; not usable for 9,000 files. | Kept for manual one-off fixes. The backend job does the bulk work. |

### Removing every watermark, whatever site it names

`BRAND_REMOVE_ANY_WATERMARK=true` (default). Three layers, all in `app/pdf/watermark.py` and `app/pdf/marks.py`:
1. **Edge marks (top, bottom, left, right):** thin text-like lines in the outer 6% of a scanned page are read by OCR
   (RapidOCR, small ONNX models, installed with `pip install .`). If the text is a website address (`www.`, `http`, `.com`,
   `.in`, `.org`, `online.` ...) it is whited out. A page that has real text there is never touched.
2. **Copies inside the page body:** the picture of each edge mark found in a file (up to two, de-duplicated) is matched against the
   other pages of the same file, and so are the pictures shipped in `app/pdf/marks/` (the small inline `rtuonline.com` and the
   uoronline advertisement block). Each match is whited out (OpenCV template matching, several sizes; weaker matches must also read as a
   web address). Teach it a new one by hand:
   `python -m app.cli learn-mark --pdf file.pdf --page 2 --rect 410,244,499,256 --name sitename --ship`
   (`--rect` is in PDF points; `--ship` stores it under `app/pdf/marks`, which is committed and deployed).
   `app/pdf/marks/uoronline-promo.png` is the multi-line uoronline advertisement some 2018+ papers carry in the page body
   ("http://www.uoronline.com / Whatsapp ... / Send your old paper & get 10/-"); it is removed as one block.
3. **Text-layer PDFs:** any line that is only a web address is removed, plus the strings in `BRAND_FIND_TEXT`.
   `app/pdf/marks/uoronline-promo.png` is the multi-line uoronline advertisement some 2018+ papers carry in the page body ("http://www.uoronline.com / Whatsapp ... / Send your old paper & get 10/-"); it is matched as one picture and removed as a block.
4. **A big slanted site name baked into a low-bit scan** (`app/pdf/tone.py`; some older rtuonline papers carry a large
   diagonal `rtuonline.com` across the page body). In a 2-bit grey scan that mark is one flat light-grey tone while the
   text is darker, so only that tone is cleared, and only inside thick strokes of a long slanted shape. Text under the
   mark stays; thin text edges that share the tone are left alone. Pages that do not match are never touched.
5. **Web addresses anywhere on a scanned page, at any angle** (straight, sideways, slanted or upside down; in digital PDFs also an address inside a line of text) (`_find_body_url_marks`): the text detector finds every line; thin sideways
   lines and short horizontal lines are cut at wide gaps and each piece is read. A piece that reads as a web address
   (`www.`, `http`, `.com` ...) is whited out, whatever site it names and however it is rotated, for example a mark in the
   gutter between two pages printed on one sheet. The sentence beside an inline address is never touched.
6. **Advertisement blocks** on the last page (phone numbers, WhatsApp, Telegram, Paytm and similar lines).
Then the footer is added to every page. Cost: about 1 second per scanned page (OCR on the edge candidates plus picture matching).

Known limits (not bugs, but you should know):
* **A watermark that is not at the edge and not learned yet** stays. It first has to appear at an edge of some paper (it is then
  learned automatically) or be taught with `learn-mark`. A mark that sits across body text cannot be erased without damaging
  that text; picture matching whites out only the mark's own rectangle, so a few pixels of overlapped text can go with it.
  (The slanted flat-tone case in layer 4 is the exception: it is removed without touching the text. Slanted marks in
  8-bit or colour scans are not handled yet and stay.)
* Removing another site's watermark is your decision to take: the replacement footer credits Notes & Papers, but the papers themselves belong to the universities.
* The raster fallback is geometric (a thin line near the bottom). Pages where the watermark sits elsewhere keep it
  (warning "watermark not found on N of M pages").
* Some source links are dead (HTTP 404, mostly old answer-key PDFs on pyqonline). They are reported and flagged
  `missing_from_source`; the paper keeps linking to the source.
* The branded file is the original plus about 0.5 MB for the two covers (the supplied covers are 3 MB each; they are
  rendered once to small JPEGs, 900 px wide).
