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
ATL_PDF_DIR = PDF_DIR / "atl"
PROFILE_PDF_DIR = PDF_DIR / "profile"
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
    _pdf_mode: str = ""                          # last-logged save_pdf path ("real" / "rebuilt")
    _dom_debugged: bool = False                  # logged the result-area structure once on a parse miss

    _log: deque = field(default_factory=lambda: deque(maxlen=400))
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _stop: threading.Event = field(default_factory=threading.Event)
    _paused: threading.Event = field(default_factory=threading.Event)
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
                "paused": self._paused.is_set(),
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
        self._paused.clear()           # don't leave the loop parked in a pause wait
        self._captcha_submitted.set()  # release a parked CAPTCHA wait

    def pause(self) -> None:
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def await_captcha_solution(self, image_bytes: bytes, attempt: int) -> str:
        """Publish the CAPTCHA image and block until a person submits the digits through the web UI
        (POST /api/iris/captcha). Returns the typed digits, "" to refresh and retry, or CAPTCHA_SKIP to
        abandon the row. The CAPTCHA is always read by a human, never by software."""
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
    ATL_PDF_DIR.mkdir(parents=True, exist_ok=True)
    PROFILE_PDF_DIR.mkdir(parents=True, exist_ok=True)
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
        sel = job.selection
        when = sel.fixed_date or (f"column '{sel.date_column}'" if sel.date_column else "-")
        job.log(f"Loaded {job.input_name}: {len(df)} rows, {len(pending)} to verify")
        job.log(f"Options: ATL={'on' if sel.do_atl else 'OFF'}  Profile={'on' if sel.do_profile else 'OFF'}"
                + (f"  ATL date={when}" if sel.do_atl else ""))

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=False)
            context = browser.new_context()
            # IRIS's printer icon opens a print window and calls window.print()/window.close(). Neutralise
            # both so no OS dialog freezes this headed run AND the window stays open for save_pdf to capture.
            context.add_init_script("window.print = () => {}; window.close = () => {};")
            page = context.new_page()
            iris.open_form(page, CFG["iris_url"], CFG["nav_timeout_seconds"])
            job.log("IRIS form loaded")
            form_ref = {"cur": iris.ATL_FORM}     # open_form lands on the ATL tab
            try:
                for i in pending:
                    if job._stop.is_set():
                        break
                    _wait_if_paused(job)
                    if job._stop.is_set():
                        break
                    _process_row(job, df, i, page, form_ref)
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


def _wait_if_paused(job: IrisJob) -> None:
    if not job._paused.is_set():
        return
    with job._lock:
        job.state = "paused"
    job.log("Paused.")
    while job._paused.is_set() and not job._stop.is_set():
        time.sleep(0.4)
    if not job._stop.is_set():
        with job._lock:
            job.state = "running"
        job.log("Resumed.")


def clear_data() -> dict:
    """Delete all run artifacts (input/verified sheets and every generated PDF). Caller must ensure no job
    is active. The ATL list database and the uploaded source are not touched."""
    work = pdfs = 0
    if WORK_DIR.exists():
        for p in WORK_DIR.glob("*"):
            if p.is_file():
                p.unlink(missing_ok=True)
                work += 1
    if PDF_DIR.exists():
        for p in PDF_DIR.rglob("*"):
            if p.is_file():
                p.unlink(missing_ok=True)
                pdfs += 1
    return {"work": work, "pdfs": pdfs}


def _result_row(row_no: int, dec, **over) -> dict:
    base = {"row": row_no, "type": dec.param_type or "", "id": dec.cleaned_id or "",
            "date": "", "registration": "", "name": "", "business": "", "status": "", "checking_date": "",
            "atl_pdf": "", "profile_name": "", "profile_category": "", "profile_status": "",
            "profile_branches": "", "profile_pdf": ""}
    base.update(over)
    return base


def _push(job: IrisJob, res: dict) -> None:
    with job._lock:
        job.results.append(res)


def _ensure_form(page, form, ref: dict) -> None:
    if ref.get("cur") is form:
        return
    iris.goto_form(page, form, CFG["nav_timeout_seconds"])
    ref["cur"] = form


def _maybe_debug_empty(job: IrisJob, page, note: str, scope: str) -> None:
    if note in ("Result pane empty", "Profile pane empty", "Profile fields not parsed") and not job._dom_debugged:
        job.log("  couldn't read the result card; its structure (no taxpayer data):")
        job.log("    " + iris.result_dom_debug(page, scope).replace("\n", "\n    "))
        job._dom_debugged = True


def _process_row(job: IrisJob, df, i: int, page, form_ref: dict) -> None:
    row = {c: df.at[i, c] for c in job.input_columns}
    dec = decide(row, job.selection.id_columns, DUMMY_IDS, DUMMY_NAMES)
    row_no = i + 1
    with job._lock:
        job.current = {"row": row_no, "id": dec.cleaned_id, "type": dec.param_type}

    if not dec.verify:
        xl.record(df, i, Remarks=dec.remarks)
        xl.save(df, job.out_path)
        _tally(job, "skipped_dummy")
        job.log(f"row {row_no}: skip ({dec.remarks})")
        _push(job, _result_row(row_no, dec, status="Skipped", name=dec.remarks))
        return

    sel = job.selection
    values = {"Used_Column": dec.used_column, "Detected_Type": dec.param_type, "Cleaned_ID": dec.cleaned_id}
    ui = _result_row(row_no, dec)
    remarks = [dec.remarks]
    any_ok = any_attempt = False

    if sel.do_atl:
        iso_date = cols.row_date(sel, row)
        if not iso_date:
            remarks.append("ATL skipped - no/invalid date")
            job.log(f"row {row_no}: ATL skip (no valid date)")
        else:
            any_attempt = True
            _ensure_form(page, iris.ATL_FORM, form_ref)
            job.log(f"row {row_no}: ATL {dec.param_type} {dec.cleaned_id} on {iso_date}")
            atl = _verify_atl(job, page, dec, iso_date)
            _maybe_debug_empty(job, page, atl.note, iris.ATL_FORM.scope)
            atl_pdf = _save_pdf_atl(job, page, dec, iso_date, atl, row_no) if atl.raw_ok else ""
            values.update(Registration_No=atl.registration_no, Taxpayer_Name=atl.taxpayer_name,
                          Business_Name=atl.business_name, ATL_Status=atl.status, Verified_On_Date=iso_date,
                          Filing_Status_Checking_Date=atl.checking_date,
                          ATL_PDF=(f"pdfs/atl/{atl_pdf}" if atl_pdf else ""))
            if atl.note:
                remarks.append(atl.note)
            any_ok = any_ok or atl.raw_ok
            ui.update(status=atl.status, name=atl.taxpayer_name or atl.note, business=atl.business_name,
                      registration=atl.registration_no, date=iso_date, checking_date=atl.checking_date,
                      atl_pdf=(f"atl/{atl_pdf}" if atl_pdf else ""))
            job.log(f"row {row_no}: ATL {atl.status}" + (" (pdf)" if atl_pdf else ""))

    if sel.do_profile:
        any_attempt = True
        _ensure_form(page, iris.PROFILE_FORM, form_ref)
        job.log(f"row {row_no}: Profile {dec.param_type} {dec.cleaned_id}")
        prof = _verify_profile(job, page, dec)
        _maybe_debug_empty(job, page, prof.note, iris.PROFILE_FORM.scope)
        prof_pdf = _save_pdf_profile(job, page, dec, row_no, prof) if prof.raw_ok else ""
        values.update(prof.fields)
        values["Profile_PDF"] = (f"pdfs/profile/{prof_pdf}" if prof_pdf else "")
        if prof.note:
            remarks.append(prof.note)
        any_ok = any_ok or prof.raw_ok
        ui.update(profile_name=prof.fields.get("Profile_Name", ""),
                  profile_category=prof.fields.get("Profile_Category", ""),
                  profile_status=prof.fields.get("Profile_Registration_Status", "") or prof.status,
                  profile_branches=prof.fields.get("Profile_Branches_Count", ""),
                  profile_pdf=(f"profile/{prof_pdf}" if prof_pdf else ""))
        job.log(f"row {row_no}: Profile {prof.status}" + (" (pdf)" if prof_pdf else ""))

    values["Remarks"] = "; ".join(x for x in remarks if x)
    xl.record(df, i, **values)
    xl.save(df, job.out_path)
    _tally(job, "verified" if any_ok else ("failed" if any_attempt else "skipped_dummy"))
    _push(job, ui)


def _captcha_loop(job: IrisJob, page, form, submit_fn, skip_result, fail_result):
    max_attempts = int(CFG["captcha_max_attempts"])
    for attempt in range(1, max_attempts + 1):
        if job._stop.is_set():
            return skip_result
        png = iris.captcha_png(page, form=form)
        answer = job.await_captcha_solution(png, attempt)
        if answer == CAPTCHA_SKIP:
            return skip_result
        if not answer:
            iris.refresh_captcha(page, form=form)
            continue
        iris.fill_captcha(page, answer, form=form)
        result = submit_fn()
        if result.status == "Captcha Failed":
            job.log(f"  {form.kind} captcha rejected ({attempt}/{max_attempts}); refreshing")
            iris.refresh_captcha(page, form=form)
            continue
        return result
    return fail_result


def _verify_atl(job: IrisJob, page, dec, iso_date) -> iris.IrisResult:
    iris.fill_row(page, dec.param_type, dec.cleaned_id, iso_date, form=iris.ATL_FORM)
    return _captcha_loop(
        job, page, iris.ATL_FORM,
        lambda: iris.submit_and_read(page, CFG["result_timeout_seconds"], form=iris.ATL_FORM),
        iris.IrisResult(status="Skipped - Operator", note="Operator skipped the row"),
        iris.IrisResult(status="Captcha Failed", note="CAPTCHA not accepted"))


def _verify_profile(job: IrisJob, page, dec) -> iris.ProfileResult:
    iris.fill_row(page, dec.param_type, dec.cleaned_id, None, form=iris.PROFILE_FORM)
    return _captcha_loop(
        job, page, iris.PROFILE_FORM,
        lambda: iris.submit_and_read_profile(page, CFG["result_timeout_seconds"], form=iris.PROFILE_FORM),
        iris.ProfileResult(status="Skipped - Operator", note="Operator skipped the row"),
        iris.ProfileResult(status="Captcha Failed", note="CAPTCHA not accepted"))


def _log_pdf_mode(job: IrisJob, mode: str, page, scope: str) -> None:
    if mode != job._pdf_mode:                    # log a change in capture path once, not every row
        if mode == "real":
            job.log("  PDF: capturing IRIS's own print output")
        elif mode == "rebuilt":
            job.log("  PDF: couldn't capture IRIS's print window; using rebuilt layout. Controls seen:")
            job.log("    " + iris.print_controls_debug(page, scope).replace("\n", "\n    "))
        job._pdf_mode = mode


def _save_pdf_atl(job, page, dec, iso_date, result, row_no) -> str:
    safe_id = "".join(c for c in dec.cleaned_id if c.isalnum())
    name = f"{row_no:04d}_{safe_id}_{iso_date}_{result.status.replace(' ', '')}.pdf"
    mode = iris.save_pdf(page, ATL_PDF_DIR / name, result,
                         title="Active Taxpayer List (Income Tax)", scope=iris.ATL_FORM.scope)
    _log_pdf_mode(job, mode, page, iris.ATL_FORM.scope)
    return name if mode else ""


def _save_pdf_profile(job, page, dec, row_no, result) -> str:
    safe_id = "".join(c for c in dec.cleaned_id if c.isalnum())
    name = f"{row_no:04d}_{safe_id}_profile.pdf"
    mode = iris.save_pdf(page, PROFILE_PDF_DIR / name, result,
                         title="Taxpayer Profile Inquiry", scope=iris.PROFILE_FORM.scope)
    _log_pdf_mode(job, mode, page, iris.PROFILE_FORM.scope)
    return name if mode else ""


def _tally(job: IrisJob, key: str) -> None:
    with job._lock:
        job.counts[key] += 1
        job.counts["remaining"] = max(job.counts["remaining"] - 1, 0)
