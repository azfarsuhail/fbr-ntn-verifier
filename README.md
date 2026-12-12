# FBR NTN Batch Verifier

A local Windows app that checks up to 1,000 Pakistani NTNs/CNICs against **official FBR data**. It produces a
formatted Excel report and a CSV, and keeps the verification history in a local SQLite database.

Everything runs on your computer. The only network traffic is downloading FBR's two public Active Taxpayer
List files. The app never sends per-taxpayer requests to FBR for the bulk check, and it never sends taxpayer
data anywhere.

---

## Web app (FastAPI) — start here

The app now runs as a FastAPI web app with a plain HTML/CSS/JS front end, reachable from any phone, tablet or
computer on your network. It has two tabs:

- **Bulk ATL List Check** — the fast offline matcher: upload a list, pick the NTN/CNIC column, see stats,
  filter and search, download the Excel or CSV report. Matches against FBR's downloadable lists. No CAPTCHA.
- **IRIS Date & PDF Verification** — for each valid NTN/CNIC, runs either or both of two IRIS checks
  (tick the boxes under the file upload; both on by default):
  - **Active Taxpayer List (Income Tax)** — filing status **as of a date** from your sheet
    (Active / Inactive / Not Found), plus Registration No, Name, Business Name and the status-check date.
  - **Taxpayer Profile Inquiry** — the full profile (reference no, category, email, cell, address, registered
    on, tax office, registration status, …) and every Business / Branch row.

  Each check saves FBR's **own** printout as a PDF under `pdfs/atl/…` and `pdfs/profile/…`, and the
  `*_verified.xlsx` gets clickable `ATL_PDF` / `Profile_PDF` hyperlink columns. A visible browser runs on
  the host; when a CAPTCHA appears it is shown in the web page and **you type the 6 digits** — read by a
  person, not by software. Run controls: **Pause / Resume / Stop**, a **Clear unfinished data** button, and
  **Download Complete ZIP** (the hyperlinked sheet next to the `pdfs/` folder, so every link opens the right
  PDF on any computer).

### Run it

```powershell
cd fbr-ntn-verifier
.\.venv\Scripts\activate
pip install -r requirements.txt
python -m playwright install chromium
python -m app.main
```

It binds to `0.0.0.0:8000` and prints your LAN URL on startup. Open `http://127.0.0.1:8000` on this computer,
or `http://<this-pc-ip>:8000` from another device on the same network.

- The IRIS tab opens a Chromium window **on the host computer** (FBR's firewall blocks hidden browsers), so
  Tab 2 drives the machine running the server, while you read and type each CAPTCHA from any device's browser.
- Progress, a live log, a results table, and downloads for the checkpointed `*_verified.xlsx` and a `.zip` of
  the generated PDFs are all on the IRIS tab.

### Access from other devices

The computer running the server always gets in. For other devices on the network, set one of these in a
`.env` file next to `config.py`:

- `FBR_APP_PASSWORD=<12+ chars>` — other devices sign in once with this password (the default, fail-closed:
  with no password set, remote devices are refused).
- `FBR_OPEN_ACCESS=1` — **no password at all**; anyone who can reach the server is in. Only use this on a
  **trusted private LAN** — never behind a Cloudflare tunnel or any internet-facing proxy.

`.env` is git-ignored; credentials never get committed.

### Project layout (web app)

```
app/
  main.py            FastAPI routes for both tabs, LAN banner on startup
  iris_worker.py     background IRIS worker; parks at each CAPTCHA for the web UI to answer
  static/            index.html, styles.css, app.js (semantic HTML, vanilla JS)
iris_bot/            IRIS form-filling, validation, Excel checkpoint, evidence PDF (see iris_bot/README.md)
processors/ services/ database/   shared bulk-check engine, reused by both the web app and the CLI
```

The old Streamlit interface (`app.py`) still works but is **legacy**. It also has a few screens not yet in
the web app (manual IRIS profile queue, logs viewer, history/delete, password-gated remote access, manual
dataset file import). To run it: `pip install "streamlit>=1.40"` then `streamlit run app.py`.

---

## 1. What FBR actually exposes (investigated 11 Dec 2026)

| Need | Official source | Access | How this app uses it |
|---|---|---|---|
| Income Tax ATL | `https://download.fbr.gov.pk/IT/ATL_IT.xlsx`, linked from fbr.gov.pk → *Download Active Taxpayer List (ATL)* (`/Downloads/?id=3901`) | **Public file, no login, no CAPTCHA.** About 171 MB. 21 sheets (`Part1…Part21`), about 8.3M rows. FBR updates it weekly. | Downloaded automatically, cached, indexed locally |
| Sales Tax ATL | `https://download.fbr.gov.pk/ST/ATL_ST.xlsx` (`/Downloads/?id=77772`) | **Public file, no login, no CAPTCHA.** About 6 MB, about 187k rows | Downloaded automatically, cached, indexed locally |
| Taxpayer Profile Inquiry | IRIS → *Online Verifications* → *Taxpayer Profile Inquiry* (`https://iris.fbr.gov.pk/#verifications`) | **CAPTCHA on every lookup. FBR documents no API.** | **Human-assisted**: a person looks each record up on IRIS and enters the result in the app |
| Single ATL lookups (IT / ST) | IRIS *Active Taxpayer List (Income Tax / Sales Tax)* | CAPTCHA on every lookup | Not used. The downloadable lists answer the same question for the whole batch at once |
| IRIS "Active Taxpayer Lists - Downloads" | IRIS | "Verify Captcha to Enable Downloads" | Fallback: download by hand, then use **Datasets → Import** |
| Legacy portal `e.fbr.gov.pk/esbn/Verification` | — | Now shows "please visit IRIS" for income-tax verification | Not used |
| SMS `ATL <CNIC/NTN>` to 9966 | — | Manual, one per message | Not used |

**Observed file layouts** (the parser finds the header row on every sheet and matches columns by name):

* **Income Tax ATL**: `SR_NO | NTN | NAME | BUSINESS_NAME`. The `NTN` cell can hold any of these forms:
  `1234567-8` (NTN + check digit), `A123456-7`, `3520212345671` (CNIC), `1234567 / 3520212345671` (NTN and
  CNIC), or `1234567 / AB1234567` (NTN and passport number). The file has no taxpayer-category column.
* **NTNs are 7 characters, and about 35% start with a letter** (`A`–`K`, `Z`, …) followed by 6 digits, in
  both lists.
* **Sales Tax ATL**: `SR | NTN | CNIC | NAME | BUSINESSNAME`. The file has no STRN column.

**Limits that follow from what FBR publishes:**

* **Sales tax registration** comes only from a human-verified IRIS profile. It is **never** inferred from the
  Sales Tax ATL. Until someone checks IRIS, the value is `Unknown`.
* **Taxpayer type**: when a CNIC is involved, either as the input or on the ATL row, the type is `Individual`,
  because FBR publishes CNICs only for individuals. Company and AOP come only from the IRIS profile. Otherwise
  the type stays `Unknown`.
* **Inactive**: the ATL lists only active taxpayers. When an identifier is absent from a list it was checked
  against, the app reports **`Not Found`**. It never reports `Inactive`.
* Many individuals appear on the Income Tax ATL **by CNIC only**. A 7-digit NTN of such a person shows
  `Not Found`, and the record's remarks say so. Check those people by CNIC.
* Passport numbers and registration/incorporation numbers are not supported as input.

## 2. Status meanings

| Field | Values |
|---|---|
| Income Tax / Sales Tax ATL | **Active**: on the official list. **Not Found**: the list was loaded and searched, and the identifier is absent. **Unknown**: not checked, no list loaded, or an error occurred. **Inactive**: never produced automatically. |
| Sales Tax Registration | **Registered** / **Not Registered**: only from a human-verified IRIS profile. **Unknown**: otherwise. |
| Profile Verification | **Verified**: a person confirmed the profile on IRIS. **Pending**: waiting for that check. **Failed**: IRIS showed no record, or the identifier is invalid. |

A failed check is never reported as inactive or unregistered.

## 3. Install (Windows)

You need Python 3.12 or newer from python.org.

```powershell
cd fbr-ntn-verifier
py -3 -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

## 4. Run

```powershell
.\.venv\Scripts\activate
streamlit run app.py
```

The app opens at http://127.0.0.1:8501. It listens only on this computer (see `.streamlit/config.toml`).
**Home** lists the four steps below and highlights the next one to do. The app works on a phone as well as a
desktop: on a phone, the page menu is behind the `»` button at the top left.

1. **Update FBR lists** (on Home or the FBR lists page): the computer running the app downloads both lists
   straight from FBR. Nobody needs to download or upload them, including users connected through the tunnel.
   * The first Income Tax import takes about 5–8 minutes: a 171 MB download, then about 3 minutes to parse.
   * Later clicks download a list only when FBR has published a newer file. The app compares Last-Modified and
     size, then the SHA-256 checksum, so an unchanged list is skipped in seconds.
   * Only one update runs at a time. If someone else already started one, you'll see "An update is already
     running".
   * If FBR's server is slow, the app retries and resumes the download. Progress and retries appear on the Logs
     page.
   * Last resort, only if updates keep failing: download the file from FBR yourself and use **Only if the update
     keeps failing: load a file yourself** (`.xlsx`, `.csv` or `.zip`).
2. **Check a list**:
   1. Upload an `.xlsx`, `.xls` or `.csv` file. A blank template is available on the page.
   2. Confirm or change the detected NTN/CNIC column, and review the rows that can't be read or that repeat a
      number.
   3. Under **Options**, choose which checks to run and which numbers to include: all, only those missing data,
      or only those that failed.
   4. Tick the confirmation box and click **Run check**.
3. **Results**: filter and search the results, then download the **Excel report** (or **More → CSV file**).
   * **Table** colours each status.
   * **Cards** show one taxpayer per card with three status badges. On phones, Cards is the default view.
4. **Manual checks**: for each taxpayer waiting for a profile check, open IRIS, copy the number into IRIS (you
   solve the CAPTCHA), record what IRIS shows, and save. Do this one taxpayer at a time, or edit many rows as a
   table. Run the check again to include those results in the report.
5. **Privacy**: see past checks and history, or delete all local data (and, optionally, the downloaded lists).
6. **Logs**: a live view of `data/app.log`. It refreshes every 2 seconds, and you can filter to warnings and
   errors, search, or download the file. If a page fails, the app shows a short message and writes the full
   error, with its traceback, to the log.

### Logs

Everything the app does is written to `data/app.log`. The file rotates at 5 MB, and the app keeps 4 files, so
at most 20 MB. The log records:

* dataset checks, downloads, imports and failures;
* rejected input files;
* each verification job's settings and outcome, including warnings when a list isn't loaded;
* manual IRIS saves;
* sign-ins, wrong passwords and refused remote access;
* any unhandled error, with its traceback.

Full NTNs and CNICs are never logged. To get more detail, set `FBR_LOG_LEVEL=DEBUG` in `.env`.

### Use from other devices on your network

By default the app listens only on this computer. To open it from a phone or laptop on the same Wi-Fi/LAN:

1. Set `FBR_APP_PASSWORD` in `.env` (at least 12 characters). Other devices must sign in with it. This
   computer's own browser at `127.0.0.1` never asks.
2. Start the app listening on the network:
   ```powershell
   streamlit run app.py --server.address 0.0.0.0
   ```
3. Find this computer's private IP (`ipconfig`, e.g. `192.168.10.9`) and open `http://<that-ip>:8501` on the
   other device.

Notes:
* If Windows Firewall asks whether Python may accept connections, allow it. The rule is for Python, not this
  app. If the network is marked **Public**, allow it there too, or switch the network to **Private**.
* On a LAN the connection is plain HTTP, so the password and data cross the network unencrypted. Use it only on
  a network you trust, or use the Cloudflare Tunnel below, which is HTTPS.
* The app writes a warning to the log when it isn't bound to `127.0.0.1`, as a reminder that it is reachable.

### Remote access with Cloudflare Tunnel

The app keeps listening on `127.0.0.1` only. `cloudflared`, running on the same computer, forwards the tunnel to
it. Because the app holds taxpayer data, every request that arrives through a tunnel or proxy must sign in with a
password. **If no password is set, remote access is refused.** Your own browser on the computer never needs the
password.

1. Set a password of at least 12 characters in `.env`, then restart the app:
   ```
   FBR_APP_PASSWORD=choose-a-long-passphrase
   ```
2. Start the app (`streamlit run app.py`), then start a tunnel.
   * **Quick test** (random temporary URL, no Cloudflare account needed):
     ```powershell
     cloudflared tunnel --url http://127.0.0.1:8501
     ```
   * **Permanent hostname** (named tunnel). In `%USERPROFILE%\.cloudflared\config.yml`:
     ```yaml
     tunnel: <tunnel-id>
     credentials-file: C:\Users\<you>\.cloudflared\<tunnel-id>.json
     ingress:
       - hostname: ntn.example.com
         service: http://127.0.0.1:8501
       - service: http_status:404
     ```
     Then run `cloudflared tunnel run <tunnel-name>`.
3. **Recommended:** put the hostname behind **Cloudflare Access** (Zero Trust → Access → Applications →
   Self-hosted) and allow only your team's email addresses. Visitors then sign in to Cloudflare first, and to the
   app second.

Notes:
* Ten wrong passwords from one IP address lock that address out for 15 minutes. All sign-in attempts are logged.
* Remote users can sign out on the **Privacy** page.
* `cloudflared` must run on the same computer, not in a Docker container that can't reach the host's
  `127.0.0.1`.
* Cloudflare's free plan rejects uploads over **100 MB**. Client lists are far smaller, but the 171 MB Income
  Tax ATL file can't be loaded by hand through the tunnel. You don't need to: **Update FBR lists** downloads it
  on the server.
* Behind any proxy, the app treats every request as remote. It is local only when the browser opens
  `127.0.0.1` / `localhost` directly. This also blocks DNS-rebinding tricks.

## 5. Reports

**Master Report.xlsx** has six sheets: All Results, Summary Statistics, Invalid Identifiers, Duplicate
Identifiers, Pending Verification and Processing Errors. Each sheet has:

* a frozen header row and filters;
* sized columns;
* colour-coded statuses;
* identifiers stored as text, so leading zeros are kept;
* the verification date and the data source for each record.

The Summary sheet also lists each dataset's publication date, download time, URL and checksum.

**Master Report.csv** is the same data in one flat table, encoded as UTF-8 with a BOM. If you open the CSV
directly in Excel, it shows 13-digit CNICs in scientific notation. Use the `.xlsx` file in Excel.

## 6. Identifier rules

* `35202-1234567-1`, `3520212345671` → CNIC, 13 digits, which cannot start with 0.
* `1234567`, `1234567-8`, `A123456`, `a123456-7` → NTN. The check digit is dropped because the ATL lists
  match on the 7-character NTN. Letters are upper-cased.
* `123456` (6 digits) → NTN with the leading zero restored (`0123456`). The row is flagged so you can confirm
  it, because spreadsheets often drop leading zeros.
* `12345678` (8 digits, no dash) → invalid. It is ambiguous, so write it as `1234567-8`.
* `3.52E+12` → invalid: Excel already lost the digits, so fix the source file.
* Input files are read entirely as text. Identifiers are never turned into numbers.
* NTN and CNIC lookups are kept separate, so a 7-digit NTN can never match a CNIC.

## 7. Project layout

```
app.py                      Streamlit UI: 7 pages, top navigation, phone-friendly cards, remote sign-in
config.py                   paths, official URLs, limits (overridable via .env)
processors/
  identifier_validator.py   normalize/validate NTN & CNIC, log masking
  file_handler.py           read input as text, detect the identifier column
  income_tax_atl.py         IT ATL layout → typed index entries
  sales_tax_atl.py          ST ATL layout → typed index entries
  taxpayer_profile.py       human-assisted IRIS profile workflow
  result_merger.py          status rules (Active / Not Found / Unknown …), summary stats
  export_handler.py         Master Report.xlsx / .csv
services/
  fbr_client.py             HEAD + resumable download (FBR's server drops long transfers), retries with back-off
  dataset_manager.py        cache, checksum, parse (xlsx/csv/zip), atomic import
  verification_service.py   the batch pipeline and processing modes
  access.py                 local-vs-remote detection, password check, lockout
  app_logging.py            rotating log file, reader for the Logs page
database/
  db.py                     SQLite schema
  models.py                 enums + pydantic models
  repository.py             all SQL
data/                       SQLite DB, cached ATL files, app.log   (git-ignored)
exports/                    saved reports                          (git-ignored)
tests/                      pytest, synthetic data only
```

**Storage.** SQLite has the tables `taxpayers`, `verifications`, `datasets` and `processing_jobs`, plus
`atl_entries`, the indexed copy of the active lists.

* `taxpayers` has a unique key on the identifier, so each taxpayer is stored once. Every run adds rows to
  `verifications`, which keeps the full history.
* Importing a list replaces the old one in a single transaction. If the new file is corrupt, the previous list
  stays active.
* The indexed lists use about 0.5–1 GB of disk space. Only the current raw file of each list is kept.

## 8. Tests

```powershell
.\.venv\Scripts\python -m pytest -q
```

The tests cover:

* CNIC, NTN and invalid identifiers, and keeping leading zeros;
* duplicate rows;
* matching against the Income Tax and Sales Tax lists, including records missing from a list;
* NTN and CNIC never matching each other;
* Unknown when a check is off or no list is loaded, and the Pending profile status;
* CSV and Excel input, including corrupt and oversized files;
* the Excel and CSV reports;
* network failures, HTML returned instead of a file, and resuming an interrupted download;
* dataset caching, and keeping the previous list when an import fails;
* telling local from remote requests (tunnel, proxy, DNS rebinding), password lockout;
* log parsing and filtering, and dropping Windows disconnect noise.

All test data is synthetic.

## 9. Security & compliance

* The app uses official FBR sources only and no third-party APIs. It never bypasses a CAPTCHA and never calls
  undocumented IRIS endpoints.
* It stores no credentials, because none are needed. It sends one HEAD request and one download per list, with
  polite retries.
* The UI listens on 127.0.0.1 only. Remote use through a tunnel requires `FBR_APP_PASSWORD`, and Cloudflare
  Access is recommended on top (see "Remote access with Cloudflare Tunnel"). Streamlit usage statistics are off.
* Report cells that start with `=`, `+`, `-` or `@` get a leading apostrophe, so Excel cannot run them as formulas.
* Logs mask identifiers to their last 4 digits.
* Taxpayer data stays in `data/`, which git ignores. You can delete it from **Privacy**.
* You are responsible for handling taxpayer data in line with FBR's terms of use and applicable Pakistani law.

## 10. If FBR changes something

* **The file URL moves.** Set `FBR_ATL_INCOME_URL` / `FBR_ATL_SALES_URL` in `.env`, or use the manual import.
* **The columns change.** Parsing fails with "No header row with columns ['NTN'] found …", and the previously
  imported list stays active. Update `REQUIRED_COLUMNS` / `entries_from_row` in `processors/*_atl.py`.
* **FBR publishes an official profile API.** Add it in `processors/taxpayer_profile.py`. The rest of the
  pipeline already reads profile results from the `taxpayers` table.
