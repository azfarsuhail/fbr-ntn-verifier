"""Hands-on-CAPTCHA IRIS verification bot.

Fills the IRIS Active Taxpayer List (Income Tax) form for every valid row, pauses for the operator to read
the CAPTCHA, reads the result for the row's date, and saves an FBR evidence PDF. Checkpoints after each row
and resumes if restarted.

  python -m iris_bot.main --file clients.xlsx
  python -m iris_bot.main --file clients.xlsx --id-cols NTN CNIC --date-col Invoice_Date
  python -m iris_bot.main --file clients.xlsx --id-cols Tax_ID --date 15/03/2026 --limit 50
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

# Run from the repo root so the bot can reuse the app's identifier normalizer.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from playwright.sync_api import sync_playwright  # noqa: E402

from iris_bot import column_selector as cols  # noqa: E402
from iris_bot import excel_handler as xl  # noqa: E402
from iris_bot import iris_client as iris  # noqa: E402
from iris_bot.captcha_solver import read_captcha  # noqa: E402
from iris_bot.validator import decide  # noqa: E402

HERE = Path(__file__).resolve().parent


def load_config() -> dict:
    cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    cfg["_dummy_ids"] = {str(x) for x in cfg["dummy_ids"]}
    cfg["_dummy_names"] = {str(x).lower() for x in cfg["dummy_names"]}
    return cfg


def parse_args(argv=None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="IRIS ATL (Income Tax) verification bot (operator types each CAPTCHA)")
    p.add_argument("--file", required=True, help="Input .xlsx/.xls/.csv")
    p.add_argument("--id-cols", nargs="+", metavar="COL",
                   help="ID column name(s)/number(s), priority order (e.g. NTN CNIC). Skips the prompt.")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--date-col", metavar="COL", help="Column holding each row's date")
    g.add_argument("--date", metavar="DD/MM/YYYY", help="One date applied to every row")
    p.add_argument("--limit", type=int, default=0, help="Stop after N verified rows this run (0 = all)")
    p.add_argument("--headless", action="store_true",
                   help="Run the browser hidden. NOTE: FBR's firewall blocks headless browsers, so this "
                        "usually fails; the default (visible) browser is required.")
    return p.parse_args(argv)


def build_selection(df, args) -> cols.Selection:
    sel = cols.from_cli(df, args.id_cols, args.date_col, args.date)
    if sel:
        return sel
    if args.id_cols:  # columns given but no date: ask only for the date
        base = cols.Selection(id_columns=cols.resolve_columns(df, args.id_cols))
        cols.print_columns(df)
        raw = input("\n  Date column or fixed date (DD/MM/YYYY): ").strip()
        iso = cols.parse_date(raw)
        if iso:
            base.fixed_date = iso
        else:
            base.date_column = cols.resolve_columns(df, [raw])[0]
        return base
    return cols.interactive(df)


def run(args) -> int:
    cfg = load_config()
    in_path = Path(args.file)
    if not in_path.exists():
        print(f"File not found: {in_path}")
        return 2

    df_in = xl.read_input(in_path)
    sel = build_selection(df_in, args)
    out_path = xl.output_path(in_path, cfg["output_suffix"])
    df = xl.load_or_init(in_path, out_path)
    pdf_dir = (HERE / cfg["pdf_dir"]) if not Path(cfg["pdf_dir"]).is_absolute() else Path(cfg["pdf_dir"])

    pending = xl.pending_indexes(df)
    print(f"\nInput: {in_path.name}  ({len(df)} rows, {len(pending)} to do)")
    print(f"ID column(s): {', '.join(sel.id_columns)}   "
          f"Date: {sel.fixed_date or sel.date_column or '(none)'}")
    print(f"Output: {out_path.name}   PDFs: {pdf_dir}\n")

    verified = 0
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=args.headless)
        context = browser.new_context()   # explicit context so the PDF step can open a second page
        # Keep IRIS's printer icon from popping an OS dialog / closing its print window before save_pdf reads it.
        context.add_init_script("window.print = () => {}; window.close = () => {};")
        page = context.new_page()
        iris.open_form(page, cfg["iris_url"], cfg["nav_timeout_seconds"])
        try:
            for i in pending:
                row = {c: df.at[i, c] for c in df_in.columns}
                dec = decide(row, sel.id_columns, cfg["_dummy_ids"], cfg["_dummy_names"])
                if not dec.verify:
                    xl.record(df, i, Remarks=dec.remarks)
                    xl.save(df, out_path)
                    print(f"[row {i + 1}] skip: {dec.remarks}")
                    continue

                iso_date = cols.row_date(sel, row)
                if not iso_date:
                    xl.record(df, i, Used_Column=dec.used_column, Detected_Type=dec.param_type,
                              Cleaned_ID=dec.cleaned_id, Remarks="Skipped - No/!invalid date for row")
                    xl.save(df, out_path)
                    print(f"[row {i + 1}] skip: no valid date")
                    continue

                print(f"[row {i + 1}] {dec.param_type} {dec.cleaned_id} on {iso_date}")
                result = verify_one(page, dec, iso_date, cfg)

                pdf_file = ""
                if result.raw_ok:
                    pdf_file = save_evidence(page, pdf_dir, dec, iso_date, result)
                xl.record(
                    df, i,
                    Used_Column=dec.used_column, Detected_Type=dec.param_type, Cleaned_ID=dec.cleaned_id,
                    Taxpayer_Name=result.taxpayer_name, Business_Name=result.business_name,
                    ATL_Status=result.status, Verified_On_Date=iso_date, PDF_File=pdf_file,
                    Remarks="; ".join(filter(None, [dec.remarks, result.note])),
                )
                xl.save(df, out_path)
                print(f"           -> {result.status}  {('pdf: ' + pdf_file) if pdf_file else ''}")

                verified += 1
                if args.limit and verified >= args.limit:
                    print(f"\nReached --limit {args.limit}.")
                    break
                time.sleep(random.uniform(cfg["min_delay_seconds"], cfg["max_delay_seconds"]))
        finally:
            browser.close()

    print(f"\nDone. Verified {verified} row(s) this run. Output saved to {out_path}")
    return 0


def verify_one(page, dec, iso_date, cfg) -> iris.IrisResult:
    """Fill the form once, then loop CAPTCHA attempts: operator reads each image, refresh on failure."""
    iris.fill_row(page, dec.param_type, dec.cleaned_id, iso_date)
    max_attempts = int(cfg["captcha_max_attempts"])
    for attempt in range(1, max_attempts + 1):
        png = iris.captcha_png(page)
        text = read_captcha(png, attempt, max_attempts)
        if text == "skip":
            return iris.IrisResult(status="Skipped - Operator", note="Operator skipped the row")
        if not text:
            iris.refresh_captcha(page)
            continue
        iris.fill_captcha(page, text)
        result = iris.submit_and_read(page, cfg["result_timeout_seconds"])
        if result.status == "Captcha Failed":
            print(f"           captcha rejected ({attempt}/{max_attempts}); refreshing")
            iris.refresh_captcha(page)
            continue
        return result
    print("           all CAPTCHA attempts failed for this row.")
    return iris.IrisResult(status="Captcha Failed",
                           note=f"CAPTCHA not accepted after {max_attempts} attempts")


def save_evidence(page, pdf_dir, dec, iso_date, result) -> str:
    safe_id = "".join(c for c in dec.cleaned_id if c.isalnum())
    status = result.status.replace(" ", "")
    pdf_path = pdf_dir / f"{safe_id}_{iso_date}_{status}.pdf"
    ok = iris.save_pdf(page, pdf_path, result)
    return str(pdf_path.relative_to(HERE.parent)) if ok else ""


if __name__ == "__main__":
    try:
        raise SystemExit(run(parse_args()))
    except KeyboardInterrupt:
        print("\nInterrupted. Progress is saved; rerun the same command to resume.")
        raise SystemExit(130)
