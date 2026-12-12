"""Drive the IRIS Active Taxpayer List (Income Tax) form and save an evidence PDF per row.

Selectors verified live on 2026-12-12 against https://iris.fbr.gov.pk/#verifications:
  Parameter Type  custom select; open .select-box__current, click option label[for="1"]=NTN / [for="2"]=CNIC
  Registration No #regNo   (maxlength is set from the chosen type, so pick the type first)
  Date            #date    (HTML date input, value = yyyy-mm-dd)
  CAPTCHA image   canvas.captcha-canvas (200x30) -> element screenshot -> PNG bytes
  CAPTCHA input   .R2C2C1-Body input[placeholder="Enter "]
  Refresh         app-captcha-for-ovs button
  Verify          .verifyBTN button
  Result          .FLIPPER .back .sc  -> rows of td.LEFT (Title) / td.RIGHT (Value); "No record exists" if none
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from playwright.sync_api import Page, TimeoutError as PwTimeout

ATL = ".TAB.ATL-IT"
SEL = {
    "select_current": f"{ATL} .select-box__current",
    "option": lambda n: f"{ATL} .select-box__list label[for='{n}']",
    "regno": f"{ATL} #regNo",
    "date": f"{ATL} #date",
    "canvas": f"{ATL} canvas.captcha-canvas",
    "captcha_input": f'{ATL} .R2C2C1-Body input[placeholder="Enter "]',
    "refresh": f"{ATL} app-captcha-for-ovs button",
    "verify": f"{ATL} .verifyBTN button",
    "result": f"{ATL} .FLIPPER .back .sc",
}
_OPTION_ID = {"NTN": "1", "CNIC": "2"}
# FBR renders an alert for a bad CAPTCHA; these fragments mark "try again".
_CAPTCHA_FAIL = re.compile(r"captcha|invalid|incorrect|not\s*match", re.I)


@dataclass
class IrisResult:
    status: str = ""                       # Active / Inactive / Not Found / Error / Captcha Failed
    taxpayer_name: str = ""
    business_name: str = ""
    rows: list[tuple[str, str]] = field(default_factory=list)  # all Title/Value pairs IRIS returned
    note: str = ""
    raw_ok: bool = False                   # True if IRIS returned a real result (not a captcha/timeout error)


def open_form(page: Page, url: str, nav_timeout_s: int) -> None:
    page.goto(url, wait_until="domcontentloaded", timeout=nav_timeout_s * 1000)
    page.wait_for_selector("text=Active Taxpayer List (Income Tax)", timeout=nav_timeout_s * 1000)
    page.click("text=Active Taxpayer List (Income Tax)")
    page.wait_for_selector(SEL["regno"], timeout=nav_timeout_s * 1000)


def _select_param_type(page: Page, param_type: str) -> None:
    page.click(SEL["select_current"])
    page.click(SEL["option"](_OPTION_ID[param_type]), timeout=5000)


def fill_row(page: Page, param_type: str, reg_no: str, iso_date: str) -> None:
    _select_param_type(page, param_type)
    page.fill(SEL["regno"], "")
    page.fill(SEL["regno"], reg_no)
    # HTML date input takes yyyy-mm-dd; clear first so the default date is replaced.
    page.fill(SEL["date"], "")
    page.fill(SEL["date"], iso_date)


def captcha_png(page: Page) -> bytes:
    return page.locator(SEL["canvas"]).screenshot()


def refresh_captcha(page: Page) -> None:
    page.click(SEL["refresh"])
    page.wait_for_timeout(600)


def fill_captcha(page: Page, text: str) -> None:
    page.fill(SEL["captcha_input"], "")
    page.fill(SEL["captcha_input"], text)


def submit_and_read(page: Page, result_timeout_s: int) -> IrisResult:
    """Click Verify, then wait for either the result pane or a captcha/error alert."""
    dialog_text = {"msg": ""}
    page.once("dialog", lambda d: (dialog_text.update(msg=d.message), d.accept()))
    page.click(SEL["verify"])
    try:
        page.wait_for_selector(f"{SEL['result']} table, {SEL['result']} tr", timeout=result_timeout_s * 1000)
    except PwTimeout:
        msg = dialog_text["msg"]
        if msg and _CAPTCHA_FAIL.search(msg):
            return IrisResult(status="Captcha Failed", note=msg)
        return IrisResult(status="Error", note=msg or "No result rendered before timeout")
    return _read_result(page)


def _read_result(page: Page) -> IrisResult:
    data = page.evaluate(
        """() => {
            const sc = document.querySelector('.TAB.ATL-IT .FLIPPER .back .sc');
            if (!sc) return { rows: [], text: '' };
            const rows = Array.from(sc.querySelectorAll('tr')).map(tr => {
                const tds = tr.querySelectorAll('td');
                return tds.length >= 2 ? [tds[0].innerText.trim(), tds[1].innerText.trim()] : null;
            }).filter(Boolean);
            return { rows, text: sc.innerText.trim() };
        }"""
    )
    rows = [(str(a), str(b)) for a, b in data.get("rows", [])]
    text = data.get("text", "")
    if not rows and re.search(r"no\s*record\s*exists", text, re.I):
        return IrisResult(status="Not Found", rows=[], note="No record exists", raw_ok=True)
    if not rows:
        return IrisResult(status="Error", note="Result pane empty")
    fields = {k.strip().rstrip(":").lower(): v for k, v in rows}
    status = _status_from(fields)
    return IrisResult(
        status=status,
        taxpayer_name=_first(fields, ["name", "taxpayer name"]),
        business_name=_first(fields, ["business name", "business"]),
        rows=rows, raw_ok=True,
    )


def _first(fields: dict, keys: list[str]) -> str:
    for k in keys:
        if fields.get(k):
            return fields[k]
    return ""


def _status_from(fields: dict) -> str:
    for k in ("status", "atl status", "active taxpayer status", "filer status"):
        v = fields.get(k, "")
        if v:
            low = v.lower()
            if "in-active" in low or "inactive" in low or "non" in low:
                return "Inactive"
            if "active" in low:
                return "Active"
            return v
    return "Unknown"


# ---------------- evidence PDF (mirrors IRIS's own Print output, saved to a file) ----------------

def _pdf_html(title: str, rows: list[tuple[str, str]], not_found: bool) -> str:
    bg = "#FFE0E040" if not_found else "#FAFDF77A"
    printed_on = datetime.now().strftime("%d-%b-%Y %H:%M:%S")
    body_rows = "".join(
        f'<tr><td class="LEFT" style="font-weight:bold;padding:6px 10px;">{html.escape(t)}</td>'
        f'<td class="RIGHT" style="padding:6px 10px;">{html.escape(v)}</td></tr>'
        for t, v in rows
    ) or '<tr><td style="padding:10px;">No record exists</td></tr>'
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>FBR Active Taxpayer Verification</title>
<style>*{{font-family:'Roboto',Arial,sans-serif}} body{{margin:0}}
.wrap{{background:{bg};padding:24px}} h4{{text-align:center;font-size:20px;margin:8px 0}}
.printed{{text-align:right;font-size:13px;margin:0 10px 10px}}
table{{width:100%;font-size:14px;border-collapse:collapse}} td{{border-bottom:1px solid #e3e3e3}}
.head{{text-align:center;font-size:22px;font-weight:bold;color:#0b5d3b}}
.sub{{text-align:center;font-size:12px;color:#555;margin-bottom:10px}}</style></head>
<body><div class="wrap">
<div class="head">Federal Board of Revenue</div>
<div class="sub">Online Verification &mdash; saved from iris.fbr.gov.pk</div>
<h4>{html.escape(title)}</h4>
<div class="printed"><b>Printed On:</b> {printed_on}</div>
<table>{body_rows}</table>
</div></body></html>"""


def save_pdf(page: Page, pdf_path: Path, result: IrisResult,
             title: str = "Active Taxpayer List (Income Tax)") -> bool:
    """Render the verification result to a PDF file using a throwaway page. Returns True on success.

    This reproduces IRIS's own Print layout (FBR header, the Title/Value table, a 'Printed On' stamp) and
    writes it straight to disk, instead of IRIS's window.print() which pops a dialog.
    """
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    doc = _pdf_html(title, result.rows, result.status == "Not Found")
    pdf_page = page.context.new_page()
    try:
        pdf_page.set_content(doc, wait_until="load")
        pdf_page.pdf(path=str(pdf_path), format="A4", print_background=True,
                     margin={"top": "12mm", "bottom": "12mm", "left": "12mm", "right": "12mm"})
        return True
    except Exception:
        # ponytail: page.pdf() is Chromium-only and can refuse in some headed builds; fall back to a PNG snapshot
        try:
            pdf_page.screenshot(path=str(pdf_path.with_suffix(".png")), full_page=True)
        except Exception:
            return False
        return False
    finally:
        pdf_page.close()
