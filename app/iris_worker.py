"""Background worker for Tab 2 (IRIS date/PDF verification), with the CAPTCHA solved by a person in the web UI.

The worker runs a visible Chromium (sync Playwright) in its own thread. At each CAPTCHA it parks in
await_captcha_solution(): it publishes the image and blocks until a human submits the digits through
POST /api/iris/captcha. It never calls iris_bot.captcha_solver (the OCR reader) — the CAPTCHA is always
read by a person, just in the browser UI instead of a terminal.
"""
from __future__ import annotations

import json
import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from iris_bot import column_selector as cols
from iris_bot import excel_handler as xl
from iris_bot import iris_client as iris
from iris_bot.validator import decide

HERE = Path(__file__).resolve().parent
WORK_DIR = HERE.parent / "iris_bot" / "work"
PDF_DIR = HERE.parent / "iris_bot" / "pdfs"
CFG = json.loads((HERE.parent / "iris_bot" / "config.json").read_text(encoding="utf-8"))
DUMMY_IDS = {str(x) for x in CFG["dummy_ids"]}
DUMMY_NAMES = {str(x).lower() for x in CFG["dummy_names"]}
CAPTCHA_SKIP = "\x00skip"  # sentinel the UI can send to abandon a row


@dataclass
class IrisJob:
    input_name: str
    input_path: Path
    out_path: Path
    selection: cols.Selection
    input_columns: list[str]

    state: str = "running"                      # running | stopped | done | error
    total: int = 0
    counts: dict = field(default_factory=lambda: {"verified": 0, "skipped_dummy": 0, "failed": 0, "remaining": 0})
    current: dict = field(default_factory=dict)
    results: list[dict] = field(default_factory=list)
    error: str = ""

    _log: deque = field(default_factory=lambda: deque(maxlen=400))
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _stop: threading.Event = field(default_factory=threading.Event)
    _captcha_ready: threading.Event = field(default_factory=threading.Event)
    _captcha_submitted: threading.Event = field(default_factory=threading.Event)
    _captcha_png: bytes = b""
    _captcha_solution: str = ""
    _captcha_attempt: int = 0

    def log(self, msg: str) -> None:
        with self._lock:
            self._log.append(f"{datetime.now():%H:%M:%S}  {msg}")

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self.state,
                "total": self.total,
                "counts": dict(self.counts),
                "current": dict(self.current),
                "results": list(self.results),
                "log": list(self._log),
                "captcha_pending": self._captcha_ready.is_set(),
                "captcha_attempt": self._captcha_attempt,
                "error": self.error,
            }

    # ---- CAPTCHA handoff ----
    def captcha_image(self) -> bytes:
        with self._lock:
            return self._captcha_png

    def submit_captcha(self, text: str) -> bool:
        """Called by the web endpoint. Returns False if no CAPTCHA is awaiting."""
        if not self._captcha_ready.is_set():
            return False
        with self._lock:
            self._captcha_solution = text
        self._captcha_submitted.set()
        return True

    def stop(self) -> None:
        self._stop.set()
        self._captcha_submitted.set()  # release a parked CAPTCHA wait

    def await_captcha_solution(self, image_bytes: bytes, attempt: int) -> str:
        """Publish the image and block until the operator submits digits via the web UI.

        Returns the typed digits, "" to refresh and retry, or CAPTCHA_SKIP to give up on the row.
        """
        with self._lock:
            self._captcha_png = image_bytes
            self._captcha_solution = ""
            self._captcha_attempt = attempt
        self._captcha_submitted.clear()
        self._captcha_ready.set()
        try:
            while not self._captcha_submitted.wait(timeout=0.5):
                if self._stop.is_set():
                    return CAPTCHA_SKIP
            if self._stop.is_set():
                return CAPTCHA_SKIP
            with self._lock:
                answer = self._captcha_solution
        finally:
            self._captcha_ready.clear()
        if answer == CAPTCHA_SKIP:
            return CAPTCHA_SKIP
        return "".join(ch for ch in answer if ch.isdigit())


def start_job(input_name: str, data: bytes, selection: cols.Selection) -> IrisJob:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in Path(input_name).stem if c.isalnum() or c in "-_") or "input"
    in_path = WORK_DIR / f"{safe}.xlsx"
    in_path.write_bytes(data)
    out_path = xl.output_path(in_path, CFG["output_suffix"])
    df_in = xl.read_input(in_path)
    job = IrisJob(input_name=input_name, input_path=in_path, out_path=out_path,
                  selection=selection, input_columns=list(df_in.columns))
    threading.Thread(target=_run, args=(job,), daemon=True).start()
    return job


def _run(job: IrisJob) -> None:
    from playwright.sync_api import sync_playwright
    try:
        df = xl.load_or_init(job.input_path, job.out_path)
        pending = xl.pending_indexes(df)
        with job._lock:
            job.total = len(df)
            job.counts["remaining"] = len(pending)
        job.log(f"Loaded {job.input_name}: {len(df)} rows, {len(pending)} to verify")

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=False)
            context = browser.new_context()
            page = context.new_page()
            iris.open_form(page, CFG["iris_url"], CFG["nav_timeout_seconds"])
            job.log("IRIS form loaded")
            try:
                for i in pending:
                    if job._stop.is_set():
                        break
                    _process_row(job, df, i, page)
                    if not job._stop.is_set():
                        time.sleep(random.uniform(CFG["min_delay_seconds"], CFG["max_delay_seconds"]))
            finally:
                browser.close()
        with job._lock:
            job.state = "stopped" if job._stop.is_set() else "done"
        job.log(f"Finished ({job.state}).")
    except Exception as e:  # surface, don't crash the server thread silently
        with job._lock:
            job.state, job.error = "error", str(e)
        job.log(f"ERROR: {e}")


def _process_row(job: IrisJob, df, i: int, page) -> None:
    row = {c: df.at[i, c] for c in job.input_columns}
    dec = decide(row, job.selection.id_columns, DUMMY_IDS, DUMMY_NAMES)
    with job._lock:
        job.current = {"row": i + 1, "id": dec.cleaned_id, "type": dec.param_type}

    if not dec.verify:
        xl.record(df, i, Remarks=dec.remarks)
        xl.save(df, job.out_path)
        _tally(job, "skipped_dummy")
        job.log(f"row {i + 1}: skip ({dec.remarks})")
        _append_result(job, i, dec, "", "Skipped", dec.remarks)
        return

    iso_date = cols.row_date(job.selection, row)
    if not iso_date:
        xl.record(df, i, Used_Column=dec.used_column, Detected_Type=dec.param_type,
                  Cleaned_ID=dec.cleaned_id, Remarks="Skipped - No/invalid date for row")
        xl.save(df, job.out_path)
        _tally(job, "skipped_dummy")
        job.log(f"row {i + 1}: skip (no valid date)")
        _append_result(job, i, dec, "", "Skipped", "No valid date")
        return

    job.log(f"row {i + 1}: {dec.param_type} {dec.cleaned_id} on {iso_date}")
    result = _verify_one(job, page, dec, iso_date)

    pdf_rel = ""
    if result.raw_ok:
        pdf_rel = _save_pdf(page, dec, iso_date, result)
    xl.record(df, i, Used_Column=dec.used_column, Detected_Type=dec.param_type, Cleaned_ID=dec.cleaned_id,
              Taxpayer_Name=result.taxpayer_name, Business_Name=result.business_name, ATL_Status=result.status,
              Verified_On_Date=iso_date, PDF_File=pdf_rel, Remarks="; ".join(filter(None, [dec.remarks, result.note])))
    xl.save(df, job.out_path)
    _tally(job, "verified" if result.raw_ok else "failed")
    job.log(f"row {i + 1}: {result.status}" + (f" (pdf saved)" if pdf_rel else ""))
    _append_result(job, i, dec, iso_date, result.status, result.taxpayer_name or result.note, pdf_rel)


def _verify_one(job: IrisJob, page, dec, iso_date) -> iris.IrisResult:
    iris.fill_row(page, dec.param_type, dec.cleaned_id, iso_date)
    max_attempts = int(CFG["captcha_max_attempts"])
    for attempt in range(1, max_attempts + 1):
        png = iris.captcha_png(page)
        answer = job.await_captcha_solution(png, attempt)
        if answer == CAPTCHA_SKIP:
            return iris.IrisResult(status="Skipped - Operator", note="Operator skipped the row")
        if not answer:
            iris.refresh_captcha(page)
            continue
        iris.fill_captcha(page, answer)
        result = iris.submit_and_read(page, CFG["result_timeout_seconds"])
        if result.status == "Captcha Failed":
            job.log(f"  captcha rejected ({attempt}/{max_attempts}); refreshing")
            iris.refresh_captcha(page)
            continue
        return result
    return iris.IrisResult(status="Captcha Failed", note=f"CAPTCHA not accepted after {max_attempts} attempts")


def _save_pdf(page, dec, iso_date, result) -> str:
    safe_id = "".join(c for c in dec.cleaned_id if c.isalnum())
    pdf_path = PDF_DIR / f"{safe_id}_{iso_date}_{result.status.replace(' ', '')}.pdf"
    ok = iris.save_pdf(page, pdf_path, result)
    return pdf_path.name if ok else ""


def _tally(job: IrisJob, key: str) -> None:
    with job._lock:
        job.counts[key] += 1
        job.counts["remaining"] = max(job.counts["remaining"] - 1, 0)


def _append_result(job: IrisJob, i: int, dec, iso_date: str, status: str, name: str, pdf: str = "") -> None:
    with job._lock:
        job.results.append({
            "row": i + 1, "type": dec.param_type or "", "id": dec.cleaned_id or "",
            "date": iso_date, "status": status, "name": name, "pdf": pdf,
        })
