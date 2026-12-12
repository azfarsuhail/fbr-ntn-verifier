# IRIS ATL Bot (date-specific verification with PDF evidence)

A terminal bot that checks taxpayers on FBR's **IRIS 2.0 → Active Taxpayer List (Income Tax)**
(`https://iris.fbr.gov.pk/#verifications`) **as of a specific date** and saves FBR's verification result as a
PDF for each row.

It automates everything except the CAPTCHA. **You type the 6 digits for each row**; the bot fills the form,
reads the result, saves the PDF, and checkpoints. This is deliberate: IRIS's CAPTCHA is FBR's control against
automated bulk lookups, and this project does not defeat it. Reading the CAPTCHA takes a few seconds per row,
and the bot resumes if you stop.

## When to use this vs. the main app

- **Today's status, in bulk, no typing:** use the Streamlit app in the repo root. It matches up to 1,000
  IDs against FBR's downloadable list in seconds, with no CAPTCHA.
- **Status as of a past date, with an FBR PDF per taxpayer:** use this bot. The downloadable list only holds
  today's status, so a date-specific check has to go through IRIS.

## What it does, per row

1. Picks the identifier from your chosen column(s), NTN first then CNIC if you set a fallback.
2. Skips dummy/blank IDs (`0000000`, `9999999999999`, `1234567`, `N/A`, …) without opening IRIS.
3. Detects NTN (7-char, including letter-prefixed like `J123456`) or CNIC (13-digit) and selects the
   Parameter Type.
4. Fills Registration No. and the row's Date.
5. Shows you the CAPTCHA image (opens in your image viewer); you type the digits. On a wrong CAPTCHA it
   refreshes and retries up to 5 times, then records `Captcha Failed` and moves on.
6. Reads the result and saves it as `pdfs/{ID}_{YYYY-MM-DD}_{Status}.pdf` (FBR header, the result table, a
   "Printed On" stamp — the same layout as IRIS's own Print, saved to a file instead of a dialog).
7. Writes a checkpoint to `{input}_verified.xlsx`.

## Install

From the repo root, in the project's virtualenv:

```powershell
.\.venv\Scripts\activate
pip install -r iris_bot\requirements.txt
python -m playwright install chromium
```

## Run

```powershell
# Interactive: it lists the columns with a preview and asks what to use
python -m iris_bot.main --file clients.xlsx

# Non-interactive: NTN with CNIC fallback, date from a column
python -m iris_bot.main --file clients.xlsx --id-cols NTN CNIC --date-col Invoice_Date

# One combined ID column, one date for every row, stop after 50
python -m iris_bot.main --file clients.xlsx --id-cols Tax_ID --date 15/03/2026 --limit 50
```

- `--id-cols` takes column names or the numbers shown in the preview, in priority order.
- `--date-col` uses each row's own date; `--date DD/MM/YYYY` applies one date to all rows.
- A visible browser window opens. **Keep it open and don't type in it** — you enter CAPTCHAs at the terminal.
  (FBR's firewall blocks hidden/headless browsers, so `--headless` normally fails.)

## Output

`{input}_verified.xlsx` is your original sheet plus:

| Column | Meaning |
|---|---|
| Used_Column | which input column the ID came from |
| Detected_Type | NTN or CNIC |
| Cleaned_ID | the normalized identifier sent to IRIS |
| Taxpayer_Name / Business_Name | as IRIS returned |
| ATL_Status | Active / Inactive / Not Found / Captcha Failed / Error |
| Verified_On_Date | the date checked |
| PDF_File | path to the saved evidence PDF |
| Remarks | skip reason or notes |

Saved after every row. Rerun the same command to **resume** — finished and skipped rows are not repeated.

## Files

```
main.py            orchestration, CLI, per-row loop, resume
column_selector.py pick ID column(s) and date (interactive or CLI), date parsing
validator.py       dummy filtering + NTN/CNIC detection (reuses the app's normalizer)
captcha_solver.py  shows the CAPTCHA image and reads your typed digits (no image recognition)
iris_client.py     Playwright form-filling, result reading, evidence PDF
excel_handler.py   read input as text, append result columns, atomic checkpoint + resume
config.json        IRIS URL, dummy patterns, delays, CAPTCHA retry count
pdfs/              saved evidence PDFs (git-ignored: taxpayer data)
```

## Notes

- Random 1.5–3.0 s pause between rows, so it isn't aggressive against IRIS.
- `pdfs/` and `*_verified.xlsx` are git-ignored; they hold taxpayer data. Keep them local.
- Logins/credentials are never used. This reads only the public verification service.
- CAPTCHAs cannot be read by a script here; a person must type them. If you want no typing at all, use the
  main app for today's status instead.
